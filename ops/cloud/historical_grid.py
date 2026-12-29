"""Read-only independent club coverage grid. No absence or participation writer."""
from collections import Counter, defaultdict
from datetime import datetime
import json
import re

from .historical_workload.engine import resume


def one_event(x,y):
    """Group for work only. No identifier is replaced in the database."""
    if x['day']!=y['day'] or x['competition']!=y['competition'] or x['side']!=y['side']:
        return False
    if not x['score'] or x['score']!=y['score'] or not x['time'] or not y['time']:
        return False
    if x['opponent'] and y['opponent'] and x['opponent']!=y['opponent']:
        return False
    return (abs((datetime.fromisoformat(x['time'])-datetime.fromisoformat(y['time'])).total_seconds())<=1800
            and len(x['xi'] & y['xi'])>=7)


def sheet_refs(evidence,role):
    verified=evidence.get('verification') or {}
    if verified:
        if verified.get('decision')!='ACCEPT' or verified.get('conflicts') or verified.get('missing'):
            return set()
    elif evidence.get('status')!=role or evidence.get('issues'):
        return set()
    return {(s['provider'],str(s['provider_match_id']),s['sha256'])
            for s in evidence.get('sources',[evidence.get('source') or {}])
            if s.get('complete_squad') is True and s.get('source_identity_verified') is True
            and s.get('provider') and s.get('provider_match_id')
            and re.fullmatch('[0-9a-f]{64}',s.get('sha256') or '')}


def roster(observations,minutes,metadata,refs=None):
    """Do not use a bare completeness flag, a starter count or a zero alone."""
    rows={str(p):(role,name,path,t) for p,role,name,path,t in observations}
    expected={str(p):r for p,r in minutes.items() if r[0]!='NOT_IN_MATCHDAY_SQUAD'}
    tags=Counter(x[0] for x in rows.values())
    reasons=[]
    if len(rows)!=len(observations) or rows.keys()!=expected.keys():
        reasons.append('PLAYER_SET')
    if tags['starters']!=11 or not tags['bench']:
        reasons.append('XI_BENCH')
    if not all(name and path and re.fullmatch('[a-f0-9]{64}',token or '')
               for _,name,path,token in rows.values()):
        reasons.append('LOCATOR')
    for p,(role,played,mins) in expected.items():
        if (p not in rows or role not in ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE')
                or rows[p][0]!=('starters' if role=='STARTER' else 'bench')
                or played!=int(role!='UNUSED_SUBSTITUTE')
                or (role=='UNUSED_SUBSTITUTE' and mins!=0)):
            reasons.append('ROLE')
            break
    valid={s.get('sha256') for s in metadata.get('source_evidence',[])
           if s.get('complete_squad') is True and s.get('source_identity_verified') is True}
    tokens={r[-1] for r in rows.values()}
    shared=set.intersection(*(refs.get(p,set()) for p in expected)) if expected and refs else set()
    if (len(tokens)!=1 or not tokens<=valid) and not shared:
        reasons.append('FULL_SHEET_BINDING')
    return dict(issues=reasons,counts=dict(tags),shared=sorted(shared),tokens=sorted(t for t in tokens if t))


def cell(facts,sheets,listed):
    if facts:
        if len(facts)>1:
            return 'OVERLAP'
        minutes,role=facts[0]
        if role in ('NOT_IN_MATCHDAY_SQUAD','ABSENT_COMPLETE_SQUAD'):
            return 'EXPLICIT_OUT'
        if role=='UNUSED_SUBSTITUTE' and minutes==0:
            return 'UNUSED'
        if role in ('STARTER','SUBSTITUTE_USED'):
            return 'APPEARED' if minutes is not None else 'MINUTES_OPEN'
        return 'STATUS_OPEN'
    if listed:
        return 'LISTED_REVIEW'
    if any(not sheet['issues'] for sheet in sheets):
        return 'OUTSIDE_RETAINED_LIST'
    return 'SHEET_REVIEW'


def build(db,snapshots,*,active=None):
    """Enumerate days before joining players. Never derive the calendar from appearances."""
    groups=resume(db,'views')
    discovery=resume(db,'unit-discovery')
    obs=defaultdict(list)
    stats=defaultdict(dict)
    for c,m,p,role,name,path,t in db.execute("""SELECT s.club_id,s.match_id,s.player_id,
            s.role,s.source_name,s.json_path,r.sha256 FROM squad_observations s
            LEFT JOIN raw_artifacts r USING(artifact_id)"""):
        obs[c,m].append((p,role,name,path,t))
    refs=defaultdict(dict)
    for c,m,p,role,played,mins,ev in db.execute("""SELECT club_id,match_id,player_id,
            participation_status,played,minutes,evidence_json FROM player_match_minutes"""):
        stats[c,m][str(p)]=(role,played,mins)
        refs[c,m][str(p)]=sheet_refs(json.loads(ev or '{}'),role)
    output={}
    for u,g in groups.items():
        if active is not None and u not in active:continue
        cid=int(u.split(':')[0])
        info=discovery[u]
        frozen=u in snapshots
        if frozen:
            fixtures=snapshots[u]['facts']['club_fixtures']
        else:
            cur=db.execute("""SELECT * FROM matches WHERE ? IN (home_id,away_id)
                AND local_date>=? AND local_date<? AND match_state='COMPLETED'""",
                (cid,info['start'],info['end']))
            fixtures=[dict(zip([x[0] for x in cur.description],row)) for row in cur]
        events={}
        for f in fixtures:
            m=f['match_id']
            side='home' if f['home_id']==cid else 'away'
            events[m]=dict(day=f['local_date'],time=f['kickoff'],side=side,competition=f['competition_id'],
                opponent=f['away_id' if side=='home' else 'home_id'],score=re.sub(r'\s','',f['result'] or '').replace(':','-'),
                xi={p for p,r in stats[cid,m].items() if r[0]=='STARTER'})
        members={}
        for m,r in events.items():
            peers={k for k,t in events.items() if k==m or (not frozen and one_event(r,t))}
            members[m]=tuple(sorted(peers))
        covers=defaultdict(list)
        for m,key in members.items():
            if not all(members[other]==key for other in key):
                raise ValueError('AMBIGUOUS_GROUP')
            covers[key].append(m)
        report=[]
        for key in sorted(covers,key=lambda k:(events[k[0]]['day'],k)):
            d=events[key[0]]['day']
            reviews={} if frozen else {m:roster(obs[cid,m],stats[cid,m],
                json.loads(next(iter(db.execute('SELECT metadata_json FROM matches WHERE match_id=?',(m,))))[0] or '{}'),refs[cid,m])
                for m in key}
            cells={};other=Counter()
            for p,x in g.items():
                spans=[s[2] for s in x['periods'] if s[0]<=d<s[1]]
                if len(spans)!=1:
                    raise ValueError('PARTITION')
                own=[[mins,role] for day,kind,m,mins,role in x['included'] if kind=='C' and m in key and day==d]
                if spans[0]!='FIRST_TEAM':
                    other[spans[0]]+=1
                    continue
                listed=any(p in stats[cid,m] or any(str(r[0])==p for r in obs[cid,m]) for m in key)
                value=cell(own,reviews.values(),listed)
                if frozen and not own:
                    value='SNAPSHOT_ONLY'
                cells[p]=value
            report.append(dict(day=d,ids=list(key),cells=cells,other=dict(other),review=reviews))
        reverse=[[p,m,mins] for p,x in g.items() for day,kind,m,mins,role in x['included']
                 if kind=='C' and (m not in events or events[m]['day']!=day)]
        outside=[[p,m,r[2]] for m in events for p,r in stats[cid,m].items()
                 if r[1] and r[2] and not any(p in t['cells'] for t in report if m in t['ids'])] if not frozen else []
        output[u]=dict(frozen=frozen,events=report,reverse=reverse,positive_outside=outside,
            discovered_only=sorted(set(info['club'])-events.keys()),calendar_only=sorted(events.keys()-set(info['club'])),
            counts=dict(Counter(v for t in report for v in t['cells'].values())))
    return output


def review_listings(db,grid,read):
    """Verify every player-bound native panel, not just fixture-level references."""
    from hashlib import sha256
    from .historical_workload.facts import club_detail
    native=defaultdict(set)
    owners=defaultdict(set)
    for p,key in db.execute("SELECT player_id,provider_player_id FROM verified_identity_links WHERE provider='FotMob'"):
        native[str(p)].add(str(key))
        owners[str(key)].add(str(p))
    for u,unit in grid.items():
        if unit['frozen']:
            continue
        for event in unit['events']:
            if 'SHEET_REVIEW' not in event['cells'].values() or len(event['ids'])!=1:
                continue
            m=event['ids'][0]
            refs={str(r[0]) for r in db.execute("""SELECT provider_match_id FROM canonical_fixture_sources
                WHERE domain='CLUB' AND provider='FotMob' AND match_id=?""",(m,))}
            tokens=event['review'][m]['tokens']
            if len(refs)!=1 or len(tokens)!=1:
                continue
            token=tokens[0]
            if not re.fullmatch('[0-9a-f]{64}',token):
                continue
            body=read(token)
            if not body:
                continue
            if sha256(body).hexdigest()!=token:
                raise ValueError('GRID_BODY_DIGEST')
            target=refs.pop()
            panel=club_detail(body,target)
            players=[x for x in panel['players'] if str(x['club'])==u.split(':')[0]]
            ids={x['native']:x for x in players}
            if (len(players)!=len(ids) or len(ids)<=11 or any(x['state']=='IDENTITY_REVIEW' for x in players)
                    or sum(x['group']=='starters' for x in players)!=11):
                continue
            starters={p for p,role in db.execute('SELECT player_id,role FROM squad_observations '
                'WHERE match_id=? AND club_id=?',(m,u.split(':')[0])) if role=='starters'}
            if {str(p) for p in starters}!={p for x in players if x['group']=='starters' for p in owners[x['native']]}:
                continue
            event['panel']=dict(source=token,provider_match_id=target,listed=len(players),hits={})
            for p,value in event['cells'].items():
                if value!='SHEET_REVIEW' or len(native[p])!=1:
                    continue
                key=next(iter(native[p]))
                if owners[key]!={p}:
                    continue
                if key not in ids:
                    event['cells'][p]='OUTSIDE_NATIVE_LIST'
                else:
                    item=ids[key]
                    play=(item['role']!='LISTED' or any(key in s['players'] for s in panel['swaps']))
                    event['cells'][p]='CHECK_APPEARANCE' if play else 'LISTED_ONLY'
                    event['panel']['hits'][p]=[key,item['path'],item['state']]
        unit['counts']=dict(Counter(v for e in unit['events'] for v in e['cells'].values()))


def review_reports(db,grid,read):
    """Count exact retained report lineups independently, leaving unmatched names open."""
    from hashlib import sha256
    from squad_pipeline.live_parse import sky_detail,canon
    for u,unit in grid.items():
        if unit['frozen']:
            continue
        cid=int(u.split(':')[0])
        for event in unit['events']:
            if 'SHEET_REVIEW' not in event['cells'].values() or len(event['ids'])!=1:
                continue
            m=event['ids'][0]
            row=db.execute('SELECT home_id,away_id,kickoff,result FROM matches WHERE match_id=?',(m,)).fetchone()
            sources={}
            labels=defaultdict(set)
            for pid,raw,name,alias,role in db.execute("""SELECT p.player_id,p.evidence_json,a.display_name,
                    s.source_name,s.role FROM player_match_minutes p JOIN players a USING(player_id)
                    JOIN squad_observations s USING(player_id,club_id,match_id)
                    WHERE p.club_id=? AND p.match_id=?""",(cid,m)):
                for label in (name,alias):
                    if label:
                        labels[role,canon(label)].add(pid)
                j=json.loads(raw or '{}')
                for s in j.get('sources',[j.get('source') or {}]):
                    if (s.get('provider')=='Sky' and s.get('sha256') in event['review'][m]['tokens']
                            and s.get('complete_squad') is True and s.get('source_identity_verified') is True
                            and s.get('url') and s.get('http_status')==200):
                        sources[s['sha256']]=s
            for token,src in sorted(sources.items()):
                if not re.fullmatch('[a-f0-9]{64}',token or ''):
                    continue
                body=read(token)
                if not body:
                    continue
                if sha256(body).hexdigest()!=token:
                    raise ValueError('GRID_REPORT_DIGEST')
                result=event.setdefault('reports',{})
                try:
                    f,teams=sky_detail(body.decode(),dict(src,path=token,response_timestamp=src.get('acquired_at')))
                    own=[s for s in teams if s['club_id']==cid and s['complete_squad']]
                    if (len(own)!=1 or (f['home_id']==cid)!=(row[0]==cid)
                            or re.sub(r'\s','',row[3]).replace(':','-')!=f['score']
                            or abs((datetime.fromisoformat(f['kickoff'])-datetime.fromisoformat(row[2])).total_seconds())>1800):
                        result[token]=dict(state='FIXTURE_REVIEW')
                        continue
                except (KeyError,ValueError,TypeError,AttributeError):
                    result[token]=dict(state='PARSER_REVIEW')
                    continue
                players=own[0]['players']
                ids=[labels[p['role'],canon(p['name'])] for p in players]
                exact=all(len(s)==1 for s in ids) and len(set.union(*ids))==len(players)
                result[token]=dict(state='EXACT_ROSTER' if exact else 'NAME_REVIEW',
                    listed=len(players),unique=sum(len(s)==1 for s in ids))
                if exact:
                    listed=set.union(*ids)
                    for p,val in event['cells'].items():
                        if val=='SHEET_REVIEW' and int(p) not in listed:
                            event['cells'][p]='OUTSIDE_REPORT_LIST'
        unit['counts']=dict(Counter(v for e in unit['events'] for v in e['cells'].values()))
