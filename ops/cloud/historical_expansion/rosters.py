"""Independent senior league registers and named international appearance leads."""
from collections import defaultdict
from datetime import datetime
import json
import sqlite3
import re
from urllib.parse import urljoin, unquote
from ops.cloud.historical_workload.identity import key, team
from ops.cloud.historical_workload.view import active,plus
from .intake import previous, data, require, service, stopped, write
from .tenure import text
from .official import evidence, identity_matches, age as age_on

HOST = 'https://www.national-football-teams.com'
CLUB = re.compile(re.escape(HOST)+r'/club/[1-9]\d*/(\d{4})_1/[\w-]+[.]html')


def members(raw,club,season):
    h = re.findall('(?is)<h1[^>]*>(.*?)</h1>',raw)
    labels = {club,club+' FC',club+' CF'}
    if len(h)!=1 or text(h[0]) not in {name+' '+season for name in labels}:
        return
    name = text(h[0])[:-8]
    parts = re.split(r'(?is)<h2\b[^>]*>(.*?)</h2>',raw)
    blocks = [parts[i+1] for i in range(1,len(parts),2) if text(parts[i])=='Players of '+name+' in '+season]
    if len(blocks)!=1:
        return
    for tr in re.findall('(?is)<tr.*?</tr>',blocks[0]):
        cols = [text(v) for v in re.findall('(?is)<t[dh]\\b[^>]*>(.*?)</t[dh]>',tr)]
        links = re.findall(r'(?is)href="(/player/[1-9]\d*/[\w-]+[.]html)"[^>]*>(.*?)</a>',tr)
        if len(cols)!=8 or cols[5]!=season or len(links)!=1 or not cols[6].isdigit():
            continue
        path,label = links[0]
        try:
            born = datetime.strptime(cols[2].replace('Sept','Sep'),'%d %b %Y').date()
        except ValueError:
            continue
        yield (' '.join(reversed(text(label).split(', '))),born,int(cols[6]),urljoin(HOST,path),cols)


def history(page):
    return re.findall('(?is)<li class="pm-row(?: older)?">(.*?)</li>',page)


def compatible_label(left,right):
    if key(left)==key(right):
        return bool(key(left))
    a,b = ([key(word) for word in value.split() if key(word)] for value in (left,right))
    if not a or not b:
        return False
    # Abbreviated names only qualify as leads. Require the full surname
    # and a common given-name initial or an exact single-name token.
    if min(len(a),len(b))==1:
        return a[0]==b[0] and len(a[0])>=4
    return a[-1]==b[-1] and a[0][0]==b[0][0]


def variant(label,born,records,usage,total):
    # First rule out competing identities without using the name at all.
    matches = []
    for pid,dates in records.items():
        if usage.get(pid)!=total or total<=0:
            continue
        stamped = sorted((day,age,mid,token) for day,age,mid,token,_ in dates if type(age)==int)
        if len({row[0] for row in stamped})<2 or any(age_on(born,d)!=a for d,a,_,_ in stamped):
            continue
        matches.append((pid,stamped))
    if len(matches)!=1:
        return None,None
    pid,stamped = matches[0]
    return pid,dict(method='UNIQUE_LEAGUE_COUNT_AND_DATED_AGES',register_name=label,
                    birthdays_checked=len(stamped),panels=[stamped[0],stamped[-1]])


def apply(db,job,events,names,days,bindings):
    root = job.work/'register-national-football-teams'
    db.executescript("""
        CREATE TABLE intake_register(club_id INTEGER,season TEXT,pid INTEGER,profile TEXT,state TEXT,proof TEXT);
        CREATE TABLE intake_caps(pid INTEGER,day TEXT,source TEXT,report TEXT,entry TEXT,PRIMARY KEY(pid,report));
    """)
    observed = defaultdict(set)
    for cid,pid,name in db.execute('select distinct club_id,player_id,source_name from squad_observations'):
        observed[cid,pid].add(name)
        names[cid,key(name)].add(pid)
    seen = defaultdict(set)
    checked = {}
    ids = defaultdict(set)
    captures = previous(root)
    for url,rec in captures.items():
        match = CLUB.fullmatch(url)
        if not match:
            continue
        season = next((s for s in job.scope['seasons'] if s[:4]==match[1]),None)
        if not season:
            continue
        raw = data(rec,root).decode()
        for team in job.teams.values():
            cid = team['id']
            usage = dict(db.execute("""select p.player_id,count(distinct m.match_id)
                 from player_match_minutes p join matches m using(match_id) join intake_sides s using(match_id,club_id)
                 where p.club_id=? and m.competition_id=? and p.played=1 and s.unit like ? group by p.player_id""",
                 (cid,team['league'],'%:'+season+'-%')))
            panels = {p:dates for (c,p),dates in days.items() if c==cid}
            for label,born,total,profile,cells in members(raw,team['name'],season):
                pid = identity_matches(label,born,cid,names,days)
                variant_proof = None
                if not pid:
                    pid,variant_proof = variant(label,born,panels,usage,total)
                    if not pid or (names.get((cid,key(label))) and names[cid,key(label)]!={pid}):
                        continue
                    labels = sorted(observed[cid,pid])
                    if not any(compatible_label(name,label) for name in labels):
                        continue
                    if key(label) not in {key(v) for v in labels} and len(labels)!=1:
                        continue
                    variant_proof.update(labels=labels)
                if total<=0:
                    continue
                league = list(db.execute("""select m.match_id from player_match_minutes p join matches m using(match_id)
                     join intake_sides s using(match_id,club_id) where p.player_id=? and p.club_id=?
                     and m.competition_id=? and p.played=1 and s.unit like ?""",
                     (pid,cid,team['league'],'%:'+season+'-%')))
                if len(league)!=total or len(set(x[0] for x in league))!=total:
                    continue
                seen[profile].add((pid,born))
                ids[pid].add(profile)
                proof = dict(provider='National Football Teams',url=url,sha256=rec['sha256'],name=label,
                     season=season,club_id=cid,profile=profile,location='Players of club',row=cells,league_matches=total,variant=variant_proof)
                checked[cid,season,pid,profile] = (born,rec['response_timestamp'][:10],proof)
    per_season = defaultdict(set)
    for cid,season,pid,profile in checked:
        per_season[cid,season,pid].add(profile)
    verified = defaultdict(list)
    for (cid,season,pid,profile),(born,observed,proof) in checked.items():
        if len(seen[profile])!=1 or len(ids[pid])!=1 or len(per_season[cid,season,pid])!=1:
            continue
        verified[key(proof['name']),born].append((pid,proof))
        count = 0
        # Only grant observed first team days. No seasonal interpolation,
        # national transfer-day assignment or inference from a gap in selection.
        for day,age,mid,token,unit in days[cid,pid]:
            if unit.split(':')[1].split('-')[0]!=season or age is None or day>observed:
                continue
            if active(events[str(pid)],day).get(cid):
                continue
            witness = dict(proof,sheet=token,match=mid,precision='MATCH_DAY')
            if evidence(db,events,pid,cid,day,plus(day,1),'FIRST_TEAM',observed,witness,'DAY',
                        'INDEPENDENT_SENIOR_REGISTER_AND_MATCHDAY'):
                count+=1
        db.execute('insert into intake_register values(?,?,?,?,?,?)',
                   (cid,season,pid,profile,'OBSERVED_DAYS' if count else 'CORROBORATED',json.dumps(dict(proof,added=count))))
    for url,rec in previous(job.work/'caps').items():
        match = re.fullmatch(r'https://www[.]11v11[.]com/players/([\w-]+-([1-9]\d*))/?',unquote(url))
        if not match:
            continue
        page = data(rec,job.work/'caps').decode()
        names = re.findall('(?is)<h1[^>]*>(.*?)</h1>',page)
        birth = re.search(r'(?is)Date of birth</b></td>\s*<td>([^<]+)</td>',page)
        if len(names)!=1 or not birth:
            continue
        try:
            born = datetime.strptime(birth[1],'%d %B %Y').date()
        except ValueError:
            continue
        rows = verified.get((key(text(names[0])),born),[])
        if len({pid for pid,_ in rows})!=1:
            continue
        for pid,proof in rows:
            bindings[match[2]].append(dict(source='11v11',number=match[2],player=str(pid),match=None,
              day=None,represented=None,locator='players/'+match[1],method='DOB_AND_SENIOR_REGISTER',
              proof=[rec['sha256'],proof['sha256']],registration=proof))
    for profile,people in seen.items():
        if len(people)!=1 or profile not in captures:
            continue
        (pid,born), = people
        if len(ids[pid])!=1:
            continue
        rec = captures[profile]
        page = data(rec,root).decode()
        if 'Date of birth: </span><time datetime="'+born.isoformat()+'"' not in page:
            continue
        for line in history(page):
            day = re.search(r'<time datetime="(\d{4}-\d{2}-\d{2})"',line)
            report = re.findall(r'href="(/matches/report/[1-9]\d*/[\w-]+[.]html)"',line)
            if not day or len(report)!=1 or not '2024-07-01'<=day[1]<'2026-07-01':
                continue
            db.execute('insert into intake_caps values(?,?,?,?,?)',
                       (pid,day[1],rec['sha256'],urljoin(HOST,report[0]),text(line)))


def canonical(label):
    # Provider-specific senior names. Northern Ireland and Chinese Taipei remain separate.
    k=team(label)
    return {'ireland':'republicofireland','china':'chinapr'}.get(k,k)


def same_score(first,second,x,y,home,away,score):
    pair=canonical(first),canonical(second)
    actual=canonical(home),canonical(away)
    if not all(pair) or pair[0]==pair[1]:
        return False
    score=(score or '').replace(' ','')
    return (pair==actual and x+'-'+y==score) or (pair==actual[::-1] and y+'-'+x==score)


def reconcile(db,job):
    """Keep every lead. A nearby date alone never resolves a match or credits minutes."""
    db.execute("""create table intake_scope(pid integer,day text,report text,state text,mid text,
               primary key(pid,report))""")
    queue = defaultdict(list)
    for pid,day,source,report,line in db.execute('select * from intake_caps order by day,pid'):
        pairs = re.findall(r'Match report: (.+?) vs[.] (.+?) (\d+)[–-](\d+)(?: |$)',line)
        known = []
        if len(pairs)==1:
            home,away,x,y = pairs[0]
            for mid,h,a,score in db.execute("""
                select m.match_id,h.display_name,g.display_name,m.score
                from international_matches m join international_appearances a using(match_id)
                join football_teams h on m.home_team_key=h.team_key
                join football_teams g on m.away_team_key=g.team_key
                where a.player_id=? and abs(julianday(m.madrid_date)-julianday(?))<=1
                and h.level='SENIOR' and g.level='SENIOR'""",(pid,day)):
                if same_score(home,away,x,y,h,a,score):
                    known.append(mid)
        state = 'CORROBORATED_FIXTURE' if len(known)==1 else 'REPORT_REVIEW'
        if not pairs:
            state = 'LABEL_REVIEW'
        if state!='CORROBORATED_FIXTURE':
            managed = bool(db.execute("""select 1 from club_management_events where player_id=?
                       and effective_from<=? and ?<end_exclusive""",(pid,day,day)).fetchone())
            queue[report].append(dict(pid=pid,local_day=day,source=source,lead=line,
                                      management_hint=managed,state=state))
        db.execute('insert into intake_scope values(?,?,?,?,?)',
                   (pid,day,report,state,known[0] if len(known)==1 else None))
    write(job.work/'caps-review.json',queue)


def collect(job,limit):
    """Continue only verified, player-linked senior roster histories."""
    from squad_pipeline.source_interface import SourceRequest
    from contextlib import closing
    folder = job.work/'register-national-football-teams'
    found = previous(folder)
    with closing(sqlite3.connect((job.work/'candidate.sqlite').as_uri()+'?mode=ro',uri=True)) as db:
        targets = list(db.execute("""select profile,sum(json_extract(proof,'$.league_matches')) as played
                from intake_register group by profile order by played desc,profile"""))
    client = service(folder,HOST.split('/')[-1],limit+2)
    for url,_ in [(u,n) for u,n in targets if u not in found][:limit]:
        require(re.fullmatch(re.escape(HOST)+r'/player/[1-9]\d*/[\w-]+[.]html',url),'PROFILE_HOST')
        res = client.acquire(SourceRequest('National Football Teams','player_history',url,
                             'Disclosed senior international history',policy='LIVE_ALLOWED'))
        print('register',url.split('/')[-2],res.outcome,res.reason,flush=True)
        if stopped(client,res,folder):
            break
