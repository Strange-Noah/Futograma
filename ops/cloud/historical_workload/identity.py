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
        {'capeverde','capeverdeislands','caboverde'},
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


def report_pairs(observations):
    """Pair accepted observations on the same game, side, player and role."""
    corroborated = defaultdict(list)
    seen = defaultdict(set)
    def signature(x):
        return x['match'], x['team'], x['player'], x['role']
    for x in observations:
        if x.get('source') == '11v11':
            number = x['native'].rsplit('-',1)[-1]
            if x.get('player'):
                seen[number].add(x['player'])
            continue
        if (x.get('source') not in ('Sky','FotMob') or not x.get('player')
                or x['outcome'] not in ('EXISTING','RECONCILED','ADD','FILL') ):
            continue
        corroborated[signature(x)].append(x)
    for x in observations:
        if (x.get('source')!='11v11' or x['outcome'] not in ('EXISTING','RECONCILED','ADD','FILL')
                or not x.get('player') or x['candidates']!=[x['player']] ):
            continue
        number = x['native'].rsplit('-',1)[-1]
        if not re.fullmatch('[1-9][0-9]*',number) or seen[number]!={x['player']}:
            continue
        specific = (x.get('career') or {}).get('specific_game')
        if len(x['name'].split())<2 and not specific:
            continue
        for other in corroborated[signature(x)]:
            if other['sha256']==x['sha256']:
                continue
            if other['source']=='Sky' and key(other['name'])!=key(x['name']):
                continue
            yield x,other


def lineup_pairs(observations):
    """Identify an unmatched shirt by exclusion on paired starting XIs.

    A residual is a witness, not an alias. Require a bijection on both
    provider numbers across matches before using it for a different game.
    """
    sheets=defaultdict(lambda:defaultdict(lambda:defaultdict(list)))
    left_ids=defaultdict(set)
    right_ids=defaultdict(set)
    pairings=defaultdict(set)
    reverse=defaultdict(set)
    for row in observations:
        src=row.get('source')
        if src not in ('11v11','FotMob') or not row.get('native'):continue
        if src=='11v11' and row.get('player') and not row.get('identity_anchor'):
            left_ids[row['native'].rsplit('-',1)[-1]].add(row['player'])
        if row.get('role')=='STARTER' and row.get('team') and row.get('match') and row.get('day'):
            sheets[row['match'],row['team'],row['day']][src][row['sha256']].append(row)

    def starters(rows):
        if len(rows)!=11 or len({r['native'] for r in rows})!=11:return
        lineup={exact(r['name']):r for r in rows}
        if len(lineup)==11 and () not in lineup:return lineup

    pending=[]
    for group in sheets.values():
        if not group.get('11v11') or not group.get('FotMob'):continue
        for a in group['11v11'].values():
            left=starters(a)
            if not left:continue
            for b in group['FotMob'].values():
                right=starters(b)
                if not right:continue
                common=left.keys() & right.keys()
                # Count even unbound teammates and other exact XIs when
                # checking uniqueness. A rejected proposal can still contradict.
                pairs=[(left[n],right[n]) for n in common]
                if len(common)==10:
                    pairs.append((left[next(iter(left.keys()-common))],
                                  right[next(iter(right.keys()-common))]))
                for first,second in pairs:
                    number=first['native'].rsplit('-',1)[-1]
                    pairings[number].add(second['native'])
                    reverse[second['native']].add(number)
                if len(common)!=10:continue
                if any(left[n].get('player') and right[n].get('player') and
                       left[n]['player']!=right[n]['player'] for n in common):continue
                x=left[next(iter(left.keys()-common))]
                y=right[next(iter(right.keys()-common))]
                if (x.get('player') or x.get('outcome') not in ('NO_NAME_MATCH','DATED_EVIDENCE_REQUIRED')
                        or not x.get('closed_side') or not y.get('player')
                        or y.get('outcome') not in ('EXISTING','RECONCILED','ADD','FILL')
                        or (x.get('candidates') and x['candidates']!=[y['player']])
                        or any(left[n].get('player')==y['player'] for n in common)
                        or x['sha256']==y['sha256']):continue
                number=x['native'].rsplit('-',1)[-1]
                if not re.fullmatch('[1-9][0-9]*',number):continue
                left_ids[number].add(y['player'])
                right_ids[y['player']].add(number)
                pending.append((x,y,number,digest(sorted(common))))
    for x,y,number,peer_digest in pending:
        if (left_ids[number]=={y['player']} and right_ids[y['player']]=={number}
                and pairings[number]=={y['native']} and reverse[y['native']]=={number}):
            yield x,y,peer_digest


def repeated_links(db,observations,paths,aliases):
    """Two separate encounters can attest an ID even when a third report won the fact."""
    from hashlib import sha256
    from squad_pipeline.minute_policy import PLAYED, select

    groups=defaultdict(dict)
    checked={}
    def valid(token):
        if token not in checked:
            path=paths.get(token)
            try:
                checked[token]=bool(path and sha256(path.read_bytes()).hexdigest()==token)
            except OSError:
                checked[token]=False
        return checked[token]

    from itertools import chain
    established=((x,y,None) for x,y in report_pairs(observations))
    for x,y,peers in chain(established,lineup_pairs(observations)):
        if (y['source']!='FotMob' or not x.get('unambiguous') or x.get('role') not in PLAYED
                or not x.get('day') or x['day']!=y.get('day') or not x.get('match')
                or not x.get('team') or not x.get('side') or not y.get('native')
                or y.get('candidates')!=[y['player']] or x.get('location')!='players/'+x['native']
                or any(r.get('identity_anchor') or r.get('anchors') or r.get('revoked') for r in (x,y))):
            continue
        p=y['player']
        number=x['native'].rsplit('-',1)[-1]
        mapped={str(r[0]) for r in db.execute("""SELECT player_id FROM verified_identity_links
                WHERE provider='FotMob' AND provider_player_id=?""",(y['native'],))}
        if mapped!={p}:continue
        if db.execute("""SELECT 1 FROM verified_identity_links WHERE provider='11v11'
                AND provider_player_id=? AND CAST(player_id AS TEXT)<>?""",(number,p)).fetchone():continue
        fact=db.execute("""SELECT a.minutes FROM international_matches m
                JOIN international_appearances a USING(match_id)
                WHERE m.match_id=? AND m.madrid_date=? AND a.player_id=?
                AND a.represented_team_key=? AND a.participation_status=?""",
                (x['match'],x['day'],p,x['team'],x['role'])).fetchone()
        if not fact:continue
        minutes=[x.get('minutes'),y.get('minutes'),fact[0]]
        if not all(type(v) in (int,float) and 0<v<=150 for v in minutes):continue
        if not select([dict(status=x['role'],minutes=v) for v in minutes])['accepted']:continue
        tokens=[x['sha256'],y['sha256']]
        career=x.get('career') or {}
        game=career.get('specific_game')
        if career:
            if str(career.get('identity'))!=str(y['native']):continue
            tokens.append(career.get('source'))
        if game:
            if not y.get('source_match') or str(game.get('provider_match_id'))!=str(y['source_match']):continue
            tokens.append(game.get('page_sha256'))
        if not all(map(valid,tokens)):continue
        mid=x['match']
        group=(number,x['location'],x['side'],x['team'],p,str(y['native']),bool(peers))
        groups[group][x['day'],mid,*tokens]=dict(day=x['day'],match=mid,physical=aliases.get(mid,mid),
            role=x['role'],minutes=minutes,reports=tokens[:2],profiles=sorted(set(tokens[2:])),**(dict(teammate_count=10,teammate_digest=peers) if peers else {}))

    for (number,locator,side,own,p,native,residual),events in groups.items():
        # Keep the entire independent basis out of future self-justifying replays.
        witnesses=[]
        days,physical,reports=set(),set(),set()
        for k in sorted(events):
            event=events[k]
            if (event['day'] in days or event['physical'] in physical
                    or reports.intersection(event['reports'])):continue
            witnesses.append(event)
            days.add(event['day'])
            physical.add(event['physical'])
            reports.update(event['reports'])
        if len(witnesses)<2:continue
        first=witnesses[0]
        profiles={t for w in witnesses for t in w['profiles']}
        yield dict(source='11v11',number=number,side=side,player=p,method='DUAL_REPORT',
            match=first['match'],physical=first['physical'],role=first['role'],locator=locator,
            proof=[*first['reports'],'FotMob',*sorted((reports|profiles)-set(first['reports']))],
            report_witnesses=witnesses,provider_player=native,represented=own,
            **(dict(lineup_residual=True) if residual else {}))


def independent_target(link,row,physical=None):
    """Never let a repeated ID establish one of its own witnesses."""
    witnesses=link.get('report_witnesses')
    if not witnesses:return True
    if row.get('team') and row['team']!=link['represented']:return False
    if row.get('location') and row['location']!=link['locator']:return False
    if 'candidates' in row and row['candidates']!=[link['player']]:
        if not link.get('lineup_residual') or row['candidates']!=[]:return False
    return (row.get('sha256') not in link['proof'] and all(
        row.get('day')!=w['day'] and row.get('match')!=w['match']
        and physical!=w['physical'] for w in witnesses))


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
            from ..historical_discovery import clock_relation
            stamp=panel['general'].get('matchTimeUTCDate')
            if clock_relation(stamp,match['kickoff_utc'])!='COMPATIBLE':continue
            result.append(dict(source='11v11',number=o['native'].rsplit('-',1)[-1],side=o['side'],player=o['player'],
                               match=o['match'],physical=aliases.get(o['match'],o['match']),method='DUAL_REPORT',
                               proof=[o['sha256'],token,'FotMob'],locator=o['location'],role=o['role'],path=people[0]['path']))
    result.extend(repeated_links(db,observations,paths,aliases))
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
            if o.get('source') not in ('11v11','Sky') or not invalidated(o.get('anchors'),removed):continue
            reopened.append([token,o['match'],o.get('player'),o['day'],o['outcome'],o['anchors']])
            o.update(outcome='NO_NAME_MATCH' if o.get('source')=='Sky' else 'DATED_EVIDENCE_REQUIRED',
                     player=None,anchors=[],identity_anchor=None)
    return reopened
