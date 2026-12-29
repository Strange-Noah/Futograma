"""Date-bounded secondary evidence. A name or match appearance alone never grants tenure."""
from collections import Counter, defaultdict
from datetime import datetime
import html
import json
import re
from urllib.parse import unquote
from ops.cloud.historical_workload.identity import key
from ops.cloud.historical_workload.view import plus
from squad_pipeline.international_store import digest
from .intake import previous, data, require


def text(s):
    return ' '.join(html.unescape(re.sub('<[^>]+>',' ',s)).split())


def table(page,section):
    match = re.search(r'(?is)>'+re.escape(section)+r'</h\d>.*?<table\b[^>]*>(.*?)</table>',page)
    if not match:
        return []
    return [[text(c) for c in re.findall(r'(?is)<td\b[^>]*>(.*?)</td>',row)]
            for row in re.findall(r'(?is)<tr\b[^>]*>(.*?)</tr>',match[1]) if '<td' in row]


def date_value(raw):
    return datetime.strptime(raw,'%d %b %Y').date().isoformat()


def spells(rows,label,through):
    """Do not project a parent-club spell across a loan or assume a return."""
    values = []
    for row in rows:
        require(len(row)==4 and row[1], 'UNDATED_HISTORY')
        side,joined,left,kind = row
        start = date_value(joined)
        end = date_value(left) if left else through
        require(start<=end and kind in ('','L','T'), 'REGISTRATION_REVIEW')
        values.append((key(side),start,min(end,through),kind))
    for name,a,b,kind in values:
        if name!=key(label) or kind=='T':
            continue
        end = b
        for other,first,last,other_kind in values:
            if other==name or last<=a or first>=b:
                continue
            if kind=='L' and not other_kind and first<=a:
                continue
            end = min(end,first)
        if plus(a,1)<end:
            yield (plus(a,1),end,'LOAN_IN' if kind=='L' else 'FIRST_TEAM')


def register(db,job,events):
    from .official import age
    db.execute('create table intake_careers(number TEXT,player_id INTEGER,club_id INTEGER,state TEXT,proof TEXT)')
    names=defaultdict(set)
    for pid,name in db.execute('select distinct player_id,source_name from squad_observations'):
        names[key(name)].add(pid)
    competitions = {str(n):label for n,label in db.execute('select competition_id,name from competitions')}
    aliases = job.scope.get('season_labels',{})
    stats = defaultdict(Counter)
    dates = defaultdict(set)
    for cid,pid,league,unit,role,day in db.execute("""
          select p.club_id,p.player_id,m.competition_id,s.unit,p.participation_status,m.local_date
          from player_match_minutes p join intake_sides s using(match_id,club_id)
          join matches m using(match_id) join appearance_audit a using(unit,native)
          where p.minutes>0 and s.review='[]' and a.review='[]'"""):
        season = unit.split(':')[1].split('-')[0].replace('/','-')
        stats[cid,pid,str(league),season][role]+=1
        dates[cid,pid,str(league),season].add(day)
    bindings=defaultdict(list)
    for url,rec in previous(job.work/'caps').items():
        route = re.fullmatch(r'https://www[.]11v11[.]com/players/([\w-]+-([1-9]\d*))/?',unquote(url))
        if not route:
            continue
        slug,number = route.groups()
        page = data(rec,job.work/'caps').decode()
        title = re.findall(r'(?is)<h1\b[^>]*>(.*?)</h1>',page)
        if len(title)!=1:
            continue
        label = text(title[0])
        ids = names.get(key(label),set())
        if len(ids)!=1 or len(label.split())<2:
            continue
        pid, = ids
        hist = table(page,'Club history')
        summary = table(page,'Club stats')
        if not hist or not summary:
            continue
        birth = re.search(r'(?is)Date of birth</b></td>\s*<td>([^<]+)</td>',page)
        try:
            born = datetime.strptime(birth[1],'%d %B %Y').date() if birth else None
        except ValueError:
            born = None
        for t in job.teams.values():
            cid,league = t['id'],str(t['league'])
            aliases_for_club = {key(t['name']),*(key(a) for a in t.get('career_labels',[]))}
            seniors = []
            for row in summary:
                if len(row)<5 or key(row[1]) not in aliases_for_club:
                    continue
                season,side,tournament,started,sub = row[:5]
                if aliases.get(tournament,tournament)!=competitions.get(league):
                    continue
                observed = stats.get((cid,pid,league,season))
                if not observed or not started.isdigit() or (sub and not sub.isdigit()):
                    continue
                if int(started)>0 and (int(started),int(sub or 0))==(observed['STARTER'],observed['SUBSTITUTE_USED']):
                    seniors.append(row[:5])
            if not seniors:
                continue
            proof = dict(provider='11v11',number=number,url=url,sha256=rec['sha256'],name=label,
                         league=league,verified_stats=seniors,history=hist,location='Club history + Club stats')
            if len({r[1] for r in seniors})!=1:
                continue
            witness=dict(source='11v11',number=number,player=str(pid),match=None,day=None,represented=None,
                         locator='players/'+slug,method='SENIOR_LEAGUE_STARTS_AND_SUBS',proof=[rec['sha256']],
                         registration=proof)
            bindings[number].append(witness)
            observed_on = rec['response_timestamp'][:10]
            decision = 'INTERVAL_REVIEW'
            try:
                ranges=list(spells(hist,seniors[0][1],observed_on))
            except (ValueError,TypeError):
                ranges=[]
            for lo,hi,status in ranges:
                # Hold potential academy joins for a separate promotion or adult move record.
                if not born or age(born,plus(lo,-1))<18:
                    decision='YOUTH_BOUNDARY_REVIEW'
                    continue
                confirmed = [r for r in seniors if any(lo<=day<hi for day in dates[cid,pid,league,r[0]])]
                if not confirmed:
                    continue
                if any(c!=cid and start<hi and end>lo for c,start,end,_,_ in events[str(pid)]):
                    decision='OVERLAP_REVIEW'
                    continue
                if any(c!=cid and p==pid and any(lo<=d<hi for d in days)
                       for (c,p,competition,season),days in dates.items()):
                    decision='CROSS_CLUB_REVIEW'
                    continue
                span = [cid,lo,hi,status,rec['sha256']]
                events[str(pid)].append(span)
                db.execute('insert into club_management_events values(?,?,?,?,?,?,?,?,?,?,?)',
                           (digest([pid,span]),cid,pid,status,lo,hi,observed_on,'VERIFIED','DAY',
                            json.dumps(proof),'SENIOR_CAREER_AND_EXACT_SEASON_USAGE'))
                decision = 'DATED_INTERIOR'
            db.execute('insert into intake_careers values(?,?,?,?,?)',
                       (number,pid,cid,decision,json.dumps(proof)))
    return bindings
