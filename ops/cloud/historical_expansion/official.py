"""Retain annual career evidence at year precision and explicit transfer dates at day precision."""
from collections import defaultdict
from datetime import date,datetime
import json
import re
from urllib.parse import unquote
from ops.cloud.historical_workload.identity import key
from ops.cloud.historical_workload.view import plus,active
from squad_pipeline.international_discovery import payload
from squad_pipeline.international_store import digest
from .intake import data, previous, require, read
from .tenure import table,text,spells


def age(born,day):
    then = date.fromisoformat(day)
    return then.year-born.year-((then.month,then.day)<(born.month,born.day))


def dated_players(db,job):
    archives = previous(job.work)
    names = defaultdict(set)
    days = defaultdict(list)
    for unit,mid,cid,url,day,home,token in db.execute("""
        select s.unit,s.match_id,s.club_id,r.locator,m.local_date,m.home_id,r.detail_sha
        from intake_sides s join intake_sources r using(native,match_id)
        join matches m using(match_id) join appearance_audit a using(unit,native)
        where a.review='[]' and s.review='[]' order by m.local_date"""):
        raw = data(archives[url],job.work)
        require(archives[url]['sha256']==token,'ROW_DIGEST')
        panel = payload(raw.decode('utf8'))['content']['lineup']
        club = panel['homeTeam' if home==cid else 'awayTeam']
        require(int(club['id'])==cid,'CLUB_LABEL')
        for person in club['starters']+club['subs']:
            pid = int(person['id'])
            for label in (person['name'],' '.join(person.get(k) or '' for k in ('firstName','lastName'))):
                if len(label.split())>=2:
                    names[cid,key(label)].add(pid)
            days[cid,pid].append((day,person.get('age'),mid,token,unit))
    return names,days


def identity_matches(label,born,cid,names,days):
    possible = names.get((cid,key(label)),set())
    if not born or len(possible)!=1 or len(label.split())<2:
        return None
    pid, = possible
    checked = [r for r in days[cid,pid] if type(r[1])==int]
    if len(checked)<2 or any(age(born,r[0])!=r[1] for r in checked):
        return None
    return pid


def full_name_match(label,born,cid,aliases,days):
    """Full given name and at least one surname must appear as exact ordered words."""
    tokens = [key(v) for v in label.split()]
    choices = set()
    for pid,short in aliases.get(cid,set()):
        words = [key(v) for v in short.split()]
        if len(words)<2 or words[0]!=tokens[0]:
            continue
        remaining = iter(tokens)
        if not all(word in remaining for word in words):
            continue
        stamped = [(d,a) for d,a,*_ in days[cid,pid] if type(a)==int]
        if len({d for d,_ in stamped})>=2 and all(age(born,d)==a for d,a in stamped):
            choices.add(pid)
    return next(iter(choices)) if len(choices)==1 else None


def evidence(db,events,pid,cid,start,end,status,observed,proof,precision,method):
    if not start<end:
        return False
    current = events[str(pid)]
    if any(c!=cid and lo<end and hi>start for c,lo,hi,_,_ in current):
        return False
    if any(c==cid and lo<=start and end<=hi for c,lo,hi,_,_ in current):
        return False
    if db.execute("""select 1 from player_match_minutes p join matches m using(match_id)
          where p.player_id=? and club_id<>? and m.local_date>=? and m.local_date<? and p.minutes>0""",
                  (pid,cid,start,end)).fetchone():
        return False
    row = [cid,start,end,status,proof['sha256']]
    db.execute('insert into club_management_events values(?,?,?,?,?,?,?,?,?,?,?)',
               (digest([pid,row]),cid,pid,status,start,end,observed,'VERIFIED',precision,
                json.dumps(proof,ensure_ascii=False),method))
    current.append(row)
    return True


def apply(db,job,events,bindings):
    names,days = dated_players(db,job)
    # For a player moved between two senior clubs, a league-usage match
    # may be unavailable at the receiving club. Verify DOB against the panels.
    for url,rec in previous(job.work/'caps').items():
        match = re.fullmatch(r'https://www[.]11v11[.]com/players/[\w-]+-([1-9]\d*)/?',unquote(url))
        if not match:
            continue
        source = data(rec,job.work/'caps').decode()
        birth = re.search(r'(?is)Date of birth</b></td>\s*<td>([^<]+)</td>',source)
        title = re.findall(r'(?is)<h1\b[^>]*>(.*?)</h1>',source)
        if not birth or len(title)!=1:
            continue
        try:
            born = datetime.strptime(birth[1],'%d %B %Y').date()
        except ValueError:
            continue
        label = text(title[0])
        number = match[1]
        observed = rec['response_timestamp'][:10]
        history = table(source,'Club history')
        for team in job.teams.values():
            cid = team['id']
            pid = identity_matches(label,born,cid,names,days)
            if not pid or db.execute('select 1 from intake_careers where club_id=? and player_id=?',(cid,pid)).fetchone():
                continue
            if any(x['player']!=str(pid) for x in bindings.get(number,())):
                continue
            try:
                intervals = list(spells(history,team['name'],observed))
            except (TypeError,ValueError):
                continue
            for start,end,role in intervals:
                if age(born,plus(start,-1))<18:
                    continue
                anchors = [x for x in days[cid,pid] if start<=x[0]<end and x[1] is not None]
                if len(anchors)<2 or not db.execute("""select 1 from player_match_minutes p join matches m using(match_id)
                   where p.player_id=? and p.club_id=? and m.competition_id=? and p.minutes>0 and m.local_date>=?
                   and m.local_date<?""",(pid,cid,team['league'],start,end)).fetchone():
                    continue
                proof = dict(url=url,provider='11v11',sha256=rec['sha256'],name=label,number=number,
                             history=history,anchors=[anchors[0],anchors[-1]],location='Club history + Date of birth')
                if evidence(db,events,pid,cid,start,end,role,observed,proof,'DAY','DATED_TRANSFER_AND_PANEL_AGE'):
                    db.execute('insert into intake_careers values(?,?,?,?,?)',
                               (number,pid,cid,'DATED_INTERIOR',json.dumps(proof)))
    from . import rosters
    rosters.apply(db,job,events,names,days,bindings)
    index=job.work/'official-sources.json'
    if not index.exists():
        return
    aliases = defaultdict(set)
    for cid,pid,label in db.execute('select distinct club_id,player_id,source_name from squad_observations'):
        aliases[cid].add((pid,label))
    for spec in read(index):
        cid = int(spec['team'])
        team = job.teams[str(cid)]
        require(re.fullmatch('[a-z0-9-]+',spec['name']) and spec['url'].startswith('https://'),'CLUB_PROFILE_INPUT')
        root = job.work/spec['name']
        pages = previous(root)
        if spec['url'] not in pages:
            continue
        roster = data(pages[spec['url']],root).decode()
        for url,rec in pages.items():
            if not url.startswith(spec['url']+'/') or url.split('/',3)[-1] not in roster:
                continue
            raw = data(rec,root).decode()
            visible = text(re.sub('(?is)<script.*?</script>|<style.*?</style>','',raw))
            header = re.search(r'Full name (.*?) Place of birth .*? Date of birth (\d\d/\d\d/\d{4})',visible)
            if not header:
                continue
            born = datetime.strptime(header[2],'%d/%m/%Y').date()
            pid = identity_matches(header[1],born,cid,names,days)
            if not pid and not names.get((cid,key(header[1]))):
                pid = full_name_match(header[1],born,cid,aliases,days)
            if not pid:
                continue
            rows = re.findall(r'class="container__name">([^<]+)</span><span[^>]+class="container__date">([^<]+)',raw)
            if not rows or key(rows[0][0])!=key(team['name']):
                continue
            ongoing = re.fullmatch(r'(\d{4})\s*[-–]\s*',rows[0][1])
            if not ongoing:
                continue
            # The first year is ambiguous. A year is not an exact registration
            # date. Limit these assertions to positively observed first-team days.
            first = int(ongoing[1])
            observed = rec['response_timestamp'][:10]
            count = 0
            for day,years,mid,token,unit in days[cid,pid]:
                if not (first<int(day[:4]) and day<=observed and years is not None):
                    continue
                if active(events[str(pid)],day).get(cid):
                    continue
                proof = dict(provider='Club',url=url,sha256=rec['sha256'],name=header[1],career=rows,
                             match=mid,sheet=token,precision='YEAR',location='Personal details + Career')
                if evidence(db,events,pid,cid,day,plus(day,1),'FIRST_TEAM',observed,proof,'DAY','SENIOR_CAREER_AND_MATCHDAY'):
                    count+=1
            if count:
                db.execute('insert into intake_careers values(?,?,?,?,?)',
                           (None,pid,cid,'SENIOR_MATCHDAYS',json.dumps(dict(url=url,days=count,career=rows))))
