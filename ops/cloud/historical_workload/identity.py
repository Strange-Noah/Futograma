"""Verified party keys. A spelling is a search key, never a merge decision."""
import re
import unicodedata
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo
from squad_pipeline.international_store import digest


def key(value):
    s=unicodedata.normalize('NFKD',str(value or '').casefold().translate(str.maketrans('ıøłđ','iold')))
    return ''.join(c for c in s if c.isalnum())


GROUPS=({'southkorea','korearepublic','republicofkorea','korearep'},
        {'czechrepublic','czechia','czechrep'},{'burkina','burkinafaso'},
        {'bosherz','bosniaandherzegovina','bosniaherzegovina'},{'southafrica','safrica'},
        {'congodr','drcongo','democraticrepublicofthecongo'},
        {'turkey','turkiye'},{'ivorycoast','cotedivoire'},{'usa','unitedstates','unitedstatesofamerica'})


def labels(s):
    k=key(s)
    return next((group for group in GROUPS if k in group),{k})


def team(s):
    return min(labels(s))


def national_label(value,tier):
    """Use a separate verified level column when a display label omits the age."""
    from squad_pipeline.international_discovery import level
    stated=level(value)
    if stated not in ('SENIOR',tier):return None
    base=re.sub(r'\b(?:U|Under)[ -]?\d{2}\b','',value,flags=re.I)
    return tier,team('Republic of Ireland' if key(base)=='ireland' else base)


def exact(s):
    """Token boundaries matter within a sheet even when search keys collide."""
    return tuple(key(w) for w in re.findall(r'[^\W_]+',unicodedata.normalize('NFC',s),re.UNICODE))


def person(s,side=None):
    words=re.findall(r'[^\W_]+',s or '',re.UNICODE)
    if side and team(side)==team('South Korea') and 2<=len(words)<=3:
        # Only a dated Korean squad can resolve a family-name order candidate.
        return tuple(sorted(map(key,words)))
    return key(s)


def madrid(stamp):
    t=datetime.fromisoformat(stamp)
    if t.tzinfo is None:
        raise ValueError('NAIVE_KICKOFF')
    return t.astimezone(ZoneInfo('Europe/Madrid')).date().isoformat()


def competition(value,stamp):
    v=str(value)
    date=str(stamp)[:10]
    if '2026-06-11'<=date<='2026-07-20' and v in ('77','FIFA_WORLD_CUP','OFFICIAL_COMPETITION:FIFA_WORLD_CUP'):
        return 'FIFA_WORLD_CUP'
    if '2025-12-21'<=date<='2026-01-19' and v in ('OFFICIAL_COMPETITION:AFCON','OFFICIAL_COMPETITION:CAF_AFCON'):
        return 'CAF_AFCON'
    if v in ('9806','OFFICIAL_COMPETITION:UEFA_NATIONS_LEAGUE','UEFA_NATIONS_LEAGUE'):
        return 'UEFA_NATIONS_LEAGUE'
    if v in ('UEFA_U21_QUALIFICATION','OFFICIAL_COMPETITION:UEFA_U21_QUALIFICATION','OFFICIAL_COMPETITION:UEFA_U21_QUALIFIER'):
        return 'UEFA_U21_QUALIFICATION'
    if v in ('INTERNATIONAL_FRIENDLY','OFFICIAL_COMPETITION:SENIOR_FRIENDLY'):
        return 'SENIOR_FRIENDLY'
    if '2023-09-01'<=date<'2026-04-01':
        for conf,pattern in (
            ('CONMEBOL',r'South America qualifying'),
            ('AFC',r'Asia (?:2nd|3rd|4th) round group [A-I]'),
            ('CAF',r'Africa 1st round group [A-I]'),
            ('UEFA',r'Europe group [A-L]')):
            if re.fullmatch('FIFA_WORLD_CUP_QUALIFYING:FIFA World Cup '+pattern,v):
                return 'OFFICIAL_COMPETITION:FIFA_WCQ_'+conf
    if '2024-06-20'<=date<='2024-07-15' and v in ('OFFICIAL_COMPETITION:COPA_AMERICA',
            'OFFICIAL_COMPETITION:CONMEBOL_COPA_AMERICA'):
        return 'COPA_AMERICA'
    return v


def build(db,frozen,careers,management,anchors):
    """Install only missing FK parents supported by a frozen entity AND independent record."""
    names=defaultdict(set)
    players=defaultdict(list)
    teams=defaultdict(list)
    numbers=defaultdict(set)
    created=[]
    conflicts=[]
    active=set()
    for pid,name in db.execute('SELECT player_id,display_name FROM players'):
        active.add(pid)
        players[str(pid)].append(['players',name])
    for pid,name in db.execute('SELECT player_id,source_name FROM verified_name_aliases'):
        players[str(pid)].append(['alias',name])
    for row in db.execute('SELECT provider,provider_player_id,player_id FROM verified_identity_links'):
        numbers[str(row[0]),str(row[1])].add(str(row[2]))
    for unit,obj in frozen.items():
        for r in obj['facts']['players']:
            p=str(r['player_id'])
            players[p].append(['frozen',r['display_name'],unit,digest(r)])
    for obj in frozen.values():
        for r in obj.get('profiles',[]):
            numbers[r['provider'],str(r['provider_player_id'])].add(str(r['player_id']))
    verified={k:frozenset(v) for k,v in numbers.items()}
    for p,rows in careers.items():
        for spell in rows:
            if str(spell.get('pid'))!=p or not spell.get('native') or not spell.get('source') or not spell.get('path'):
                continue
            native=str(spell['native'])
            numbers['FotMob',native].add(p)
            players[p].append(['career',spell.get('roster_name'),spell['team'],native,spell['lo'],spell['hi'],spell['source'],spell['path']])
    for p,refs in players.items():
        frozen_names={r[1] for r in refs if r[0]=='frozen' and r[1]}
        spans=[r for r in refs if r[0]=='career' and r[1]]
        backed=any(numbers['FotMob',r[3]]=={p} and key(r[1]) in {key(x) for x in frozen_names} for r in spans)
        if int(p) not in active and frozen_names and (backed or management.get(p)):
            if len({key(x) for x in frozen_names})==1:
                db.execute('INSERT INTO players(player_id,display_name) VALUES(?,?)',(int(p),sorted(frozen_names)[0]))
                active.add(int(p))
                created.append(p)
            else:conflicts.append(['frozen',p])
        for r in refs:
            if not r[1] or int(p) not in active:continue
            if r[0]=='career' and numbers['FotMob',r[3]]!={p}:
                conflicts.append(['native',p,r[3]])
                continue
            names[key(r[1])].add(int(p))
            if r[0]=='career':
                names[person(r[1],r[2])].add(int(p))
    for r in db.execute("SELECT team_key,display_name,level FROM football_teams WHERE team_type='NATIONAL'"):
        teams[team(r[1])].append(list(r))
    for obj in frozen.values():
        for r in obj['facts']['national_teams']:
            teams[team(r['display_name'])].append([r['team_key'],r['display_name'],r.get('level'),'frozen'])
    for r in db.execute('SELECT * FROM football_team_provider_ids'):
        teams['provider:'+r['provider']+':'+str(r['provider_team_id'])].append(dict(r))
    index=dict(players=dict(players),teams=dict(teams),created=created,conflicts=conflicts,
               native=[[k,n,sorted(v)] for (k,n),v in sorted(numbers.items())],
               management={p:digest(x) for p,x in management.items()},anchors=anchors)
    return dict(names=names,index=index,verified=verified),index


def candidates(names,label,side):
    return set(names.get(key(label),())) | set(names.get(person(label,side),()))


def score_header(header):
    m=re.fullmatch(r'(\d+)\s+(?:\((\d+)\)\s*)?(.+)',header)
    return (int(m[1]),int(m[2]) if m[2] else None,m[3].strip()) if m else (None,None,header)


def relink(links):
    records={digest(a):a for a in links}
    return [records[k] for k in sorted(records)]


def discover(db,observations,anchors,paths,existing,aliases):
    """Bridge only raw provider evidence with a separate, already verified ID."""
    other=defaultdict(list)
    for a in anchors:
        if a['source']=='FotMob' and a.get('player') and a['outcome']=='EXISTING' and a['sha256'] in paths:
            other[a['match'],a['team'],a['role'],a['player']].append(a)
    result=[]
    for o in observations:
        if o.get('source')!='11v11' or o.get('identity_anchor') or o['outcome']!='EXISTING' or not o.get('player'): continue
        if o['candidates']!=[o['player']] or len(o['name'].split())<2:continue
        for a in other[o['match'],o['team'],o['role'],o['player']]:
            if a['sha256']==o['sha256'] or key(a['name'])!=key(o['name']): continue
            mapped={str(x[0]) for x in db.execute("SELECT player_id FROM verified_identity_links WHERE provider='FotMob' AND provider_player_id=?",(a['native'],))}
            if mapped!={a['player']}:continue
            token=a['sha256']
            if token not in existing:continue
            panel=existing[token]
            people=[x for x in panel['players'] if x['native']==a['native']]
            if len(people)!=1 or people[0]['role']!=o['role'] or key(people[0]['name'])!=key(o['name']):continue
            match=db.execute('SELECT * FROM international_matches WHERE match_id=?',(o['match'],)).fetchone()
            if not match or match['madrid_date']!=a['day']:continue
            if not db.execute("""SELECT 1 FROM football_team_provider_ids WHERE provider='FotMob'
                     AND team_key=? AND provider_team_id=? AND evidence_id IS NOT NULL
                     AND (valid_from IS NULL OR valid_from<=?) AND (end_exclusive IS NULL OR end_exclusive>?)""",
                     (a['team'],str(people[0]['club']),a['day'],a['day'])).fetchone():continue
            from datetime import timezone
            stamp=panel['general'].get('matchTimeUTCDate')
            if not stamp or datetime.fromisoformat(stamp)!=datetime.fromisoformat(match['kickoff_utc']):continue
            result.append(dict(source='11v11',number=o['native'].rsplit('-',1)[-1],side=o['side'],player=o['player'],
                               match=o['match'],physical=aliases.get(o['match'],o['match']),method='DUAL_REPORT',
                               proof=[o['sha256'],token,'FotMob'],locator=o['location'],role=o['role'],path=people[0]['path']))
    return relink(result)


def withdrawn(link,removed):
    """Proof may contain structured career witnesses alongside raw tokens."""
    def intersects(value):
        if isinstance(value,dict):
            return any(map(intersects,value.values()))
        if isinstance(value,(tuple,list)):
            return any(map(intersects,value))
        return isinstance(value,str) and value in removed
    return bool(removed and intersects(link.get('proof')))


def invalidated(anchors,removed):
    """Keep a row live if it has another independent proof."""
    return bool(anchors and removed and all(
        isinstance(a,dict) and a.get('method')=='DUAL_REPORT'
        and withdrawn(a,removed) for a in anchors))


def withdraw_observations(material,removed):
    """Retain the source observation and reopen only broken dependencies."""
    reopened=[]
    if not removed:return reopened
    for token,cached in material.items():
        for o in cached['output']['observations']:
            if o.get('source')!='11v11' or not invalidated(o.get('anchors'),removed):continue
            reopened.append([token,o['match'],o.get('player'),o['day'],o['outcome'],o['anchors']])
            o.update(outcome='DATED_EVIDENCE_REQUIRED',player=None,anchors=[],identity_anchor=None)
    return reopened
