"""Rebuild clocks from an accepted sheet and individually settled actors.

Never reads staging/pending sheets and never manufactures missing minutes.
"""
from collections import Counter
import json
import re


def replay(data,facts,reported=None):
    if not data['complete_events'] or not data['complete_squad']:return
    if set(data.get('issues',()))-{'ADDED_TIME_NUMERIC_MINUTES_UNRESOLVED_FOR_TWO_PLAYERS'}:return
    players=data['players']
    if reported:
        players=[dict(p,reported_minutes=reported[p['player_id']]) if p['player_id'] in reported and
                 p.get('reported_minutes') is None else p for p in players]
    if len({p['player_id'] for p in players})!=len(players) or len(players)<12:return
    if sum(p['role']=='starters' for p in players)!=11:return
    full=set()
    for p in players:
        if p['role']=='starters' and not p['exit']:
            n=p.get('reported_minutes')
            if n is not None:full.add(n)
    # Independently reported full-game values, not the team sum or a league default.
    if len(full)!=1 or not full<={90,120}:return
    length,=full
    if sum(p['role']=='starters' and not p['exit'] and p.get('reported_minutes')==length for p in players)<2:return
    red={}
    swaps=Counter()
    for x in data['events']:
        kind=x['type'].lower()
        t=x.get('time') or x.get('base') or (x.get('clock') or {}).get('base')
        if kind in ('sub','substitution'):
            if not isinstance(t,int) or not 0<=t<=length:return
            swaps[t]+=1
        elif kind=='card' and x.get('card') in ('Red','YellowRed','SecondYellow'):
            pid=x['player']['id']
            if pid in red or not pid:return
            red[pid]=t
        elif kind not in ('yellow','goal','assist') and not (kind=='card' and x.get('card')=='Yellow'):return
    incoming=Counter();outgoing=Counter()
    side=[]
    for p in players:
        pid=p['player_id']
        actual=facts.get(pid)
        if not actual or actual[0]!=p['status']:return
        start=p['role']=='starters'
        a=(p['entry'] or {}).get('base')
        b=(p['exit'] or {}).get('base')
        if start and (a is not None or p['status']!='STARTER'):return
        if not start and (p['status']=='SUBSTITUTE_USED')!=(a is not None):return
        if not start and a is None and (b is not None or p['status']!='UNUSED_SUBSTITUTE'):return
        if a is not None and b is not None and a>b:return
        events=[]
        if a is not None:incoming[a]+=1;events.append(('in',a))
        if b is not None:
            if pid in red:
                if red[pid]!=b:return
                events.append(('red',b))
            else:outgoing[b]+=1;events.append(('out',b))
        if pid in red and b is None:return
        side.append(dict(role=p['role'],events=events,player_id=pid))
    if swaps!=incoming or swaps!=outgoing or red.keys()-facts.keys():return
    from .dimensions import sheet
    if sheet(side,length)!=tuple(sorted(red.values())):return
    return length,side


def additional(db,m,c,scope,routes):
    from . import instant
    from .resolve import score
    from collections import defaultdict
    game=db.execute('select * from matches where match_id=?',(m,)).fetchone()
    values=defaultdict(set)
    side=int(game['away_id']==c)
    for uid,raw in db.execute("""select b.claim,f.payload from wl_binding b join wl_claim f on b.claim=f.id
          where b.mid=? and b.domain='CLUB' and not exists(select 1 from wl_superseded where old=b.claim)""",(m,)):
        f=json.loads(raw)
        if not f.get('personal') or not f.get('final') or f['provider']!='FotMob':continue
        if not routes.admissible(dict(f,claim=uid)) or str(f['ids'][side])!=str(c):continue
        if not f['source'].get('acquired_at') or instant(f['source']['acquired_at'])>scope.until:continue
        if instant(f['kickoff'])!=instant(game['kickoff']) or not score(f['score']) or score(f['score'])!=score(game['result']):continue
        for r in f['sides'][side]:
            if r.get('reported') is None or routes.protected(f,r):continue
            ids={p for p, in db.execute("""select player_id from verified_identity_links where provider='FotMob' and provider_player_id=?
                    union select player_id from validation_player_aliases where provider_key=?""",(str(r['native']),'fotmob:'+str(r['native'])))}
            if len(ids)==1:values[ids.pop()].add(r['reported'])
    return {p:next(iter(v)) for p,v in values.items() if len(v)==1}


def accepted(db,scope=None):
    from . import instant
    from .routing import Routes
    tables={t for t, in db.execute("select name from sqlite_master where type='table'")}
    if not {'validation_match_sheets','matches','player_match_minutes'}<=tables:return
    if 'match_state' not in {x[1] for x in db.execute('pragma table_info(matches)')}:return
    routes=Routes(db)
    for c,m,source,h,body,day in db.execute("""select s.club_id,s.match_id,s.provider,s.source_sha256,
            s.payload_json,g.local_date from validation_match_sheets s join matches g using(match_id)
            where g.match_state='COMPLETED' and s.club_id in (g.home_id,g.away_id)"""):
        try:
            d=json.loads(body)
            if (d['provider'],d['club_id'],d['match_id'],d['source']['sha256'])!=(source,c,m,h):continue
            if not re.fullmatch('[0-9a-f]{64}',h):continue
            if d.get('available_date') and d['available_date']<day:continue
            if d['source'].get('url') in routes.network:continue
            if scope:
                stamp=d['source'].get('acquired_at')
                if stamp and instant(stamp)>scope.until:continue
                if max(day,d.get('available_date') or day)>scope.end:continue
            facts={p:(s,n) for p,s,n in db.execute('select player_id,participation_status,minutes from player_match_minutes where club_id=? and match_id=?',(c,m))}
            result=replay(d,facts)
            if not result and scope and all(p.get('reported_minutes') is None for p in d['players']):
                result=replay(d,facts,additional(db,m,c,scope,routes))
            if result:yield m,c,h,*result
        except (KeyError,TypeError,ValueError,IndexError):continue
