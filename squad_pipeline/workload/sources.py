"""Extract claims, never decide whether a sheet or a database is complete."""
import html
from functools import lru_cache
import json
import re
from collections import Counter
from urllib.parse import urlsplit

from ..live_parse import Tree, canon, uk_datetime, sky_competition
from ..six_player_extract import take, text, players, clock
from ..competition_identity import COMP, italian_supercup
from ..international_discovery import payload, level
from ..multi_source_dataset import norm

START, SUB, UNUSED = "STARTER", "SUBSTITUTE_USED", "UNUSED_SUBSTITUTE"
RED = {"red", "second-yellow", "yellow-red", "red-card", "yellow-red-card"}


def actor(name, shirt, role, native=None, minutes=None, state=None):
    return dict(name=name, shirt=str(shirt or ""), role=role, native=native,
                state=state or (START if role == "starters" else None),
                reported=minutes, derived=None, issues=[], events=[])


def times(rows, duration, *, authorized=False):
    """A pair with inconsistent clocks invalidates only dependent intervals."""
    ins, outs = Counter(), Counter()
    incoming = []
    for r in rows:
        for action, t in r["events"]:
            if action == "in":
                ins[t] += 1
                incoming.append((t or -1, r))
            if action == "out":
                outs[t] += 1
    bad = {t for t in ins.keys() | outs.keys() if ins[t] != outs[t]}
    extra = sorted(t for t, _ in incoming)[5:] if not authorized else []
    for r in rows:
        start = [t for a,t in r["events"] if a == "in"]
        end = [t for a,t in r["events"] if a in ("out", "red")]
        if start and r["role"] == "bench":
            r["state"] = SUB
        if (len(start) > 1 or len(end) > 1 or start and r["role"] == "starters"
                or end and not r["state"]):
            r["issues"].append("sequence")
        for a,t in r["events"]:
            if t is None or a != "red" and t in bad or t is not None and duration and t > duration:
                r["issues"].append("clock")
            if a != "red" and t in extra:
                r["issues"].append("authorization")
        # An unmarked starter alone cannot establish the end of an interval.
        if not r["events"] or not duration or r["issues"] or not r["state"]:
            continue
        a = start[0] if start else 0
        b = end[0] if end else duration
        if a <= b:
            r["derived"] = b-a
        else:
            r["issues"].append("negative")


def minute(value,*,halftime=False):
    if halftime or str(value).strip().upper() in {"HT","HALF TIME","HALF-TIME"}:
        return 45
    c=clock(value)
    if c:
        return c["base"]


def sky(raw, url, catalog, representative=False):
    tree = Tree(raw).root
    h = tree.one("sdc-site-match-header")
    label = h.one("sdc-site-match-header__detail-fixture").txt()
    names = [x.txt() for x in h.all("sdc-site-match-header__team-name-block-target")]
    score = [x.txt() for x in h.all("sdc-site-match-header__team-score-block")]
    extra = representative and h.attrs.get("data-status") == "8"
    final = h.attrs.get("data-status") == "4" or extra
    duration = 120 if extra else 90 if final and "Extra Time" not in label else None
    when = uk_datetime(h.one("sdc-site-match-header__detail-time").txt())
    competition = sky_competition(label)
    sides = [[], []]
    for col in tree.all("sdc-site-team-lineup__col"):
        title = canon(col.one("sdc-site-team-lineup__team-name").txt())
        choices = [i for i,n in enumerate(names) if canon(n) == title]
        if not choices and url in catalog:
            choices=[i for i,t in enumerate(catalog[url]) if i<len(names)
                     and canon(t["full"])==canon(names[i]) and t["short"] and canon(t["short"])==title]
        if len(choices) != 1 or choices[0] > 1:
            continue
        rows = sides[choices[0]]
        for group in col.all("sdc-site-team-lineup__players"):
            role = "bench" if "players--subs" in group.attrs.get("class","") else "starters"
            numbers = group.all("sdc-site-team-lineup__player-number")
            people = group.all("sdc-site-team-lineup__player-name")
            for i, node in enumerate(people):
                shirt = numbers[i].txt() if len(numbers) == len(people) else ""
                name = " ".join((node.one("sdc-site-team-lineup__player-initial").attrs.get("title",""),
                                 node.one("sdc-site-team-lineup__player-surname").txt())).strip()
                r = actor(name, shirt, role)
                for e in node.all("sdc-site-team-lineup__event"):
                    icon = e.one("sdc-site-team-lineup__item-event-icon")
                    marks = re.findall(r"icon--([\w-]+)", icon.attrs.get("class",""))
                    if len(marks) != 1:
                        r["issues"].append("untyped")
                        continue
                    typ = marks[0]
                    kind = "red" if typ in RED else {"sub-on":"in", "sub-off":"out"}.get(typ)
                    if kind:
                        r["events"].append((kind, minute(e.one("sdc-site-team-lineup__event_time").txt())))
                rows.append(r)
        times(rows, duration)
    return dict(provider="Sky", native=url.rsplit("/",1)[-1], names=names, **(dict(fixture_label=label) if representative else {}),
                ids=[t["id"] for t in catalog.get(url, [])], comp=COMP.get(competition), label=competition,
                kickoff=when, score="-".join(score), final=final, duration=duration, sides=sides)


def tor(raw, url):
    event = next(e for e in (json.loads(s) for s in re.findall(
        r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',raw,re.S))
                 if isinstance(e,dict) and e.get("@type") == "SportsEvent")
    names = [event[k+"Team"]["name"] for k in ("home","away")]
    label = event.get("organizer",{}).get("name")
    final = text(take(r'match-score__state">(.*?)</span>',raw)) == "Ende"
    duration = 90 if final and not re.search(r"Verlängerung|nach Verl|120\s*\+",raw,re.I) else None
    score = text(take(r'match-score__value">(.*?)</span>',raw))
    stats = {}
    for tab in re.findall(r'<table class="data-table werte-table">(.*?)</table>',raw,re.S):
        for tr in re.findall(r"<tr>(.*?)</tr>",tab,re.S):
            n = text(take(r'<td class="num">(.*?)</td>',tr))
            if n.isdigit():
                stats[html.unescape(take(r'<a href="([^"]+)"',tr))] = int(n)
    sides = [[],[]]
    for side, body in re.findall(r'<div class="lineup-col lineup-col--(home|away)">(.*?)(?=<div class="lineup-col lineup-col--|\Z)',raw,re.S):
        i = int(side == "away")
        if canon(text(take(r'<h3 class="lineup-col__title">(.*?)<span',body))) != canon(names[i]):
            continue
        rows = sides[i]
        for role,section in (("starters","lineup-section--xi"),("bench","lineup-list--bench")):
            for p in players(take(r'<ol class="lineup-list '+section+r'">(.*?)</ol>', body)):
                u = p["provider_player_url"]
                rows.append(actor(p["name"],p["shirt"],role,u,stats.get(u)))
        for ev in re.findall(r'<li class="event event--'+side+r'">(.*?)</li>',raw,re.S):
            typ = take(r'event__icon--([a-z-]+)',ev)
            u = html.unescape(take(r'event__name">.*?<a href="([^"]+)"',ev))
            at = minute(text(take(r'event__minute">(.*?)</span>',ev)))
            if typ == "sub":
                name = text(take(r'event__sub-out">(.*?)</span>',ev)).replace("↓ raus:","")
                hits = [r for r in rows if norm(r["name"]) == norm(name)]
                for r in hits:
                    r["events"].append(("out",at if len(hits)==1 else None))
                for r in rows:
                    if r["native"] == u:
                        r["events"].append(("in",at))
            if typ in RED:
                for r in rows:
                    if r["native"] == u:
                        r["events"].append(("red",at))
        times(rows,duration)
    return dict(provider="Torlytics",native=url,names=names,ids=[],comp=COMP.get(label),
                label=label,kickoff=event["startDate"],score=score,final=final,
                duration=duration,sides=sides)


def fot(raw, url):
    from .availability import extract
    unavailable = [[], []]
    d = payload(raw)  # decode before binding a fixture
    g, h, c = d["general"], d.get("header",{}), d["content"]
    native = str(g["matchId"])
    if urlsplit(url).fragment != native or g.get("gender") != "male":
        raise ValueError("wrong_fixture")
    teams = [g[k+"Team"] for k in ("home","away")]
    ids = [str(t["id"]) for t in teams]
    status = h.get("status") or {}
    if h.get("teams") and [str(t["id"]) for t in h["teams"]] != ids:
        raise ValueError("ordered_teams")
    if status.get("utcTime") and status["utcTime"] != g["matchTimeUTCDate"]:
        from . import instant
        if instant(status["utcTime"]) != instant(g["matchTimeUTCDate"]):
            raise ValueError("kickoff")
    l = c.get("lineup") or {}
    sides = [[],[]]
    for i,k in enumerate(("homeTeam","awayTeam")):
        side = l.get(k) or {}
        if str(l.get("matchId")) != native or str(side.get("id")) != ids[i]:
            continue
        unavailable[i] = extract(side)
        for section,role in (("starters","starters"),("subs","bench")):
            for p in side.get(section) or []:
                if not isinstance(p,dict):
                    continue
                pid = str(p.get("id") or "")
                stat = (c.get("playerStats") or {}).get(pid) or {}
                r = actor(p.get("name",""),p.get("shirtNumber"),role,pid)
                for sub in (p.get("performance") or {}).get("substitutionEvents") or []:
                    if sub.get("type") in ("subIn","subOut"):
                        r["events"].append(("in" if sub["type"]=="subIn" else "out",minute(str(sub.get("time")),halftime=sub.get("isHalfTime") is True)))
                        if role=="bench" and sub["type"]=="subIn":
                            r["state"]=SUB
                if role=="bench" and p.get("isUnusedSubstitute") is True and not r["events"]:
                    r.update(state=UNUSED,reported=0)
                if pid and str(stat.get("id")) == pid and str(stat.get("teamId")) == ids[i]:
                    vals = {v["stat"].get("value") for group in stat.get("stats") or []
                            for v in (group.get("stats") or {}).values() if v.get("key") ==
                            "minutes_played" and v.get("stat")}
                    if len(vals)==1:
                        r["reported"] = vals.pop()
                    elif vals:
                        r["issues"].append("stat_conflict")
                if role == "bench" and isinstance(r["reported"],(int,float)) and r["reported"] > 0:
                    r["state"] = SUB
                sides[i].append(r)
    code = (status.get("reason") or {}).get("short")
    national = [g.get(k+"TeamIsNationalTeam") for k in ("home","away")]
    return dict(provider="FotMob",native=native,ids=ids,names=[t["name"] for t in teams],
                revision=g.get("revisionId"),replaces_revision=g.get("correctsRevisionId"),
                comp=(222 if italian_supercup(g.get("leagueId"),g.get("leagueName"),country=g.get("countryCode"),
                      parent=g.get("parentLeagueId")) and national==[False,False] else
                      competition(g.get("parentLeagueId") or g.get("leagueId"),g.get("leagueName"))),
                country=g.get("countryCode"),label=g.get("leagueName"),
                score=status.get("scoreStr"),final=bool(g.get("finished") and status.get("finished")),
                duration={"FT":90,"AET":120}.get(code),kickoff=g["matchTimeUTCDate"],
                national=national==[True,True],sides=sides,
                **({"absence_panel":unavailable} if any(unavailable) and national==[False,False] else {}))


def personal(d, m):
    own, other = str(m["teamId"]), str(m["opponentTeamId"])
    national = (d.get("careerHistory") or {}).get("careerItems",{}).get("national team",{})
    nt = any(str(t.get("participantId"))==str(d["id"]) and str(t.get("teamId"))==own
             for t in national.get("teamEntries",[]))
    if type(m.get("isHomeTeam")) is not bool or own == other:
        raise ValueError("team")
    i = int(not m["isHomeTeam"])
    played, bench = m.get("playedInMatch"), m.get("onBench")
    n = m.get("minutesPlayed")
    state = "APPEARED" if played is True else UNUSED if played is False and bench is True and n==0 else None
    flags={m[k] for k in ("started","isStarter","inStartingLineup") if type(m.get(k)) is bool}
    if m.get('subbedIn') is True:
        flags.add(False)
    if played is True and len(flags)==1:
        state=START if flags.pop() else SUB
    if played is True and len(flags)>1:
        state="APPEARED"
    if played is False and bench is False and m.get("inMatchdaySquad") is False and n==0:
        state="NOT_IN_MATCHDAY_SQUAD"
    if state is None:
        return
    p = actor(d.get("name",""),None,"unknown",str(d["id"]),n,state)  # no role inferred from minutes
    sides = [[],[]]
    sides[i].append(p)
    names, ids = [m["teamName"],m["opponentTeamName"]], [own,other]
    if i:
        names.reverse()
        ids.reverse()
    score = [m.get("homeScore"),m.get("awayScore")]
    if not all(type(s) is int and s>=0 for s in score):
        return
    return dict(provider="FotMob",native=str(m["id"]),ids=ids,names=names,comp=(
                222 if not nt and italian_supercup(m["leagueId"],m.get("leagueName"),country=m.get("countryCode"),personal=True)
                else competition(m["leagueId"],m.get("leagueName"))),country=m.get("countryCode"),
                label=m["leagueName"],score="-".join(map(str,score)),final=True,duration=None,
                kickoff=m["matchDate"]["utcTime"],national=nt,sides=sides,personal=True)


def competition(native,label):
    if str(native)=="222":return None
    # Native keys are provider-scoped. Italian and French cup keys overlap.
    verified = {("141","Coppa Italia"):COMP["Coppa Italia"],
                ("134","Coupe de France"):COMP["Coupe de France"],
                ("10703","FIFA Intercontinental Cup"):"FIFA_INTERCONTINENTAL_CUP",
                ("8924","DFL Supercup"):"DFL_SUPERCUP"}
    return verified.get((str(native),label), native if str(native)!="141" else None)


def official(raw,url):
    raw=raw.replace('\\"','"')
    def part(name):
        match=re.search('"'+name+'":',raw)
        if match:
            return json.JSONDecoder().raw_decode(raw[match.end():])[0]
    info=part("matchInfo")
    if not info:
        return
    end=part("matchDetails") or {}
    teams={t["position"]:t for t in info["contestant"]}
    ordered=[teams[k] for k in ("home","away")]
    stats=part("lineUp") or []
    sides=[[],[]]
    for i,team in enumerate(ordered):
        for squad in stats:
            if squad.get("contestantId")!=team["id"]:
                continue
            for p in squad.get("player") or []:
                stat={x["type"]:str(x["value"]) for x in p.get("stat") or [] if "value" in x}
                n=stat.get("minsPlayed","")
                mins=int(n) if n.isdigit() else None
                role="bench" if p["position"]=="Substitute" else "starters"
                st=None
                if role=="bench" and mins and mins>0:
                    st=SUB
                if (role=="bench" and stat.get("formationPlace")=="0" and mins in (None,0)
                        and p.get("substitution") in (False,[]) and not p.get("goals") and not p.get("cards")):
                    st=UNUSED
                    mins=0
                name=" ".join((p.get("firstName") or "",p.get("lastName") or "")).strip()
                sides[i].append(actor(name,p.get("shirtNumber"),role,p["playerId"],mins,st))
    label=info["competition"]["name"]
    ft=(end.get("scores") or {}).get("ft",{})
    return dict(provider="Official",native=str(info["id"]),names=[t["name"] for t in ordered],
                ids=[t["id"] for t in ordered],comp=competition("10703",label) if label=="FIFA Intercontinental Cup" else COMP.get(label),
                label=label,score=str(ft.get("home"))+"-"+str(ft.get("away")),
                kickoff=info["date"]+"T"+info["time"],final=info.get("postMatch")=="1" and end.get("matchStatus")=="Played",
                duration=90 if info.get("numberOfPeriods")==2 and info.get("periodLength")==45 else None,
                sides=sides)


def dated_events(profile, observed):
    """Only explicit transfer dates. An omitted roster row conveys nothing."""
    from datetime import date
    entries=profile.get("transfers") or []
    if isinstance(entries,dict):
        entries=entries.get("transfers") or []
    for row in entries:
        if not isinstance(row,dict) or row.get("hasUncertainData") or row.get("isRumour"):
            continue
        if str(row.get("playerId",profile["id"]))!=str(profile["id"]):
            continue
        typ=str(row.get("transferType") or row.get("type") or "").lower().replace("_"," ").strip()
        if typ not in {"loan","on loan","transfer","permanent","free transfer","end of loan","loan return","return from loan"}:
            continue
        try:
            when=date.fromisoformat((row.get("transferDate") or row.get("date"))[:10]).isoformat()
            a=int(row.get("fromTeamId") or row["fromTeam"]["id"])
            b=int(row.get("toTeamId") or row["toTeam"]["id"])
        except (TypeError,ValueError,KeyError):
            continue
        if when>observed or a==b or min(a,b)<=0:
            continue
        native=row.get("transferId") or row.get("id")
        loan=typ in {"loan","on loan"}
        back=typ in {"end of loan","loan return","return from loan"}
        yield (native,a,when,"LOAN_OUT" if loan else "MANAGEMENT_ENDED" if back else "TRANSFERRED_OUT","DAY",row)
        yield (native,b,when,"LOAN_IN" if loan else "FIRST_TEAM","EXPLICIT_RETURN_DAY" if back else "EXPLICIT_SIGNING_DAY",row)
    for row in ((profile.get("careerHistory") or {}).get("careerItems") or {}).get("senior",{}).get("teamEntries",[]):
        if str(row.get("participantId"))!=str(profile["id"]) or row.get("hasUncertainData") or row.get("teamGender")!="male":
            continue
        if row.get("registrationConfirmed") is not True:
            continue
        try:
            when=date.fromisoformat(row["startDate"][:10]).isoformat()
            team=int(row["teamId"])
        except (TypeError,KeyError,ValueError):
            continue
        if when<=observed:
            yield row.get("registrationId"),team,when,"FIRST_TEAM","EXPLICIT_SIGNING_DAY",row


@lru_cache(maxsize=96)
def article(raw):
    return re.sub(r'\s+',' ',html.unescape(re.sub('<[^<>]+>',' ',
        re.sub(r'(?is)<(script|style).*?</\1>',' ',raw)))).strip()


def ticker(raw,url):
    """Use the document's canonical event, not the requested URL as identity."""
    from . import instant
    if not re.fullmatch(r'https://www\.bundesliga\.com/(?:en/bundesliga/matchday|de/bundesliga/spieltag)/\d{4}-\d{4}/\d+/[^/]+/liveticker',url):
        raise ValueError('event_url')
    if set(re.findall(r'<link rel="canonical" href="([^"]+)"',raw))!={url}:
        raise ValueError('wrong_target')
    def unique(expr):
        values=set(re.findall(expr,raw))
        if len(values)!=1:raise ValueError('event_metadata')
        return values.pop()
    at=instant(unique(r'"startDate":"([^"]+)"'))
    teams=[unique('"'+side+r'Team":\{"@type":"SportsTeam","name":"([^"]+)"') for side in ('home','away')]
    heading=article(raw).split(' | ')[:3]
    label=('Spieltag '+url.split('/')[-3] if '/de/' in url else 'Matchday '+url.split('/')[-3])
    if '/de/' in url:heading=article(raw).removeprefix('Liveticker | ').split(' | ')[:3]
    if heading!=[' - '.join(teams),label,'Bundesliga']:
        raise ValueError('event_title')
    return at,teams


def explicit_absence(text,name,unique_surname):
    """Return a positive statement offset. A missing row is never evidence."""
    import unicodedata
    def fold(s):
        return ''.join(c for c in unicodedata.normalize('NFD',s) if not unicodedata.combining(c)).lower()
    words=fold(name).split()
    if not words:return
    subject=re.escape(' '.join(words))
    if unique_surname:subject='(?:'+subject+'|'+re.escape(words[-1])+')'
    clause=(r"(?:is |was |remains |will be )?(?:sidelined|suspended|out for (?:the |today)|"
            r"not fit enough to (?:play|feature)|misses out today due to|unavailable for (?:this|the|today)|"
            r"ruled out of (?:today|this|the match)|will be out until further notice)")
    clause+=r"|(?:fallt (?:heute |weiterhin |verletzt )?aus|fehlt (?:heute|verletzt|gesperrt|krankheitsbedingt)|ist (?:verletzt|gesperrt)|steht (?:heute )?nicht zur verfugung)"
    for sentence in re.finditer(r'[^.!?©]+',text):
        s=fold(sentence[0])
        for m in re.finditer(r'\b'+subject+r'\b(?: \(pictured\))? (?:'+clause+r"|who [^.!?]{1,115}will be unable to feature versus)\b",s.replace(', who ',' who ')):
            if not re.search(r'\b(vielleicht|nicht|fraglich|konnte|if|could|may|potentially|possibly|whether|not|might|previously|last week)\b',s[max(0,m.start()-32):m.start()]):
                return [sentence.start()+m.start(),sentence.start()+m.end()]


def series(text,name,raw):
    from datetime import datetime
    dates=set(re.findall(r'"datePublished":"(\d{4}-\d\d-\d\d)',raw))
    if len(dates)!=1:return
    end=dates.pop()
    if norm(name) not in norm(text[:1050]):return
    words='one two three four five six seven eight nine ten'.split()
    for m in re.finditer(r"\bon (\d{1,2} [A-Za-z]+),? and has missed (?:the team.s |his side.s )?subsequent (\w+) (?:games|matches) in all competitions",text,re.I):
        if norm(name.split()[-1]) not in norm(text[max(0,m.start()-175):m.start()]):continue
        count=words.index(m[2])+1 if m[2] in words else int(m[2]) if m[2].isdigit() else 0
        if not count:continue
        start=datetime.strptime(m[1]+' '+end[:4],'%d %B %Y').date().isoformat()
        if start<end:return start,end,count,m.span()
