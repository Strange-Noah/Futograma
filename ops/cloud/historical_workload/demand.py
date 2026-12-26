"""Discover dated obligations independently of the prior task list."""
from collections import defaultdict
from .identity import team, madrid
from .view import plus, physical_keys, occurrence_context, club_keys
from squad_pipeline.international_store import digest
from ops.cloud.historical_batch import unit_window


def partition(person, spans, external, internal):
    """Dates on either edge and competing or uncertain claims stay live."""
    outside=external.get(person,[])
    inside=internal.get(person,[])
    for a,b in spans:
        bounds={a,b}
        for _,lo,hi,*_ in outside+inside:
            for edge in (lo,hi):
                if edge and a<=edge<b:
                    bounds.update([edge,plus(edge,1)])
        points=sorted(bounds)
        for lo,hi in zip(points,points[1:]):
            other=[x for x in outside if x[1]<=lo and (not x[2] or lo<x[2])]
            mine=[x for x in inside if x[1]<=lo and (not x[2] or lo<x[2])]
            edge=any(lo in x[1:3] for x in outside+inside)
            low=not mine and not edge and len({x[0] for x in other})==1 and all(
                x[3] in ('FIRST_TEAM','LOAN_IN') and x[4] and x[2] for x in other)
            yield lo,hi,low,other


def windows(ranges):
    result=[]
    for a,b in sorted(ranges):
        if result and a<=result[-1][1]:
            result[-1][1]=max(result[-1][1],b)
        else:result.append([a,b])
    return result


def dated_targets(views,external,spells,records,low):
    inside=defaultdict(list)
    for c,p,a,b,t,*status in spells:
        inside[str(p)].append([c,a,b,(status or ['FIRST_TEAM'])[0],t])
    for u,g in views.items():
        for p,x in g.items():
            for a,b,cohort,status,*_ in x['periods']:
                if cohort=='FIRST_TEAM' or status=='CONFLICT':
                    inside[p].append([u.split(':')[0],a,b,status,u])
    for r in records:
        if r.get('day') and any(x[3] in ('FIRST_TEAM','CONFLICT','LOAN_IN') for x in r.get('candidates',())):
            inside[r['player_id']].append(['claim',r['day'],plus(r['day'],1),'CONFLICT',r.get('evidence')])
    def trim(tasks):
        held=defaultdict(list)
        for name,requests in list(tasks.items()):
            allowed=[]
            for row in requests:
                unit,p,rank,weight,spans,dep,*tail=row
                keep=[]
                for a,b,sleep,other in partition(p,spans,external,inside):
                    if sleep:
                        held[p,digest(other)].append([a,b])
                    else:keep.append([a,b])
                if keep:allowed.append([unit,p,rank,weight,windows(keep),dep,*tail])
            if allowed:tasks[name]=allowed
            else:del tasks[name]
        if low is not None:
            for (p,t),ranges in sorted(held.items()):
                low.append(dict(player=p,windows=windows(ranges),evidence=t,check=dict(
                    state='EXTERNAL_SENIOR_EVIDENCE',route='LOW_FREQUENCY')))
    return trim


def discover(db, inputs, views, careers):
    """Index open dates against team seasons, player histories and observed games.

    No fixture id is required for a lead. A team calendar is never proof of
    membership, a player page is never proof of a complete team calendar.
    """
    result=defaultdict(list)
    context,squads=occurrence_context(db,inputs.get('snapshots',{}))
    aliases=physical_keys(context)
    clubs=club_keys(context,squads)
    by_team=defaultdict(list)
    for (domain,m),r in context.items():
        if domain=='N' and r['day'] and m not in aliases:
            for side in r['sides']:
                by_team[side].append([r['day'],m])
    labels={k:team(t) for k,t in db.execute("SELECT team_key,display_name FROM football_teams WHERE team_type='NATIONAL' AND level='SENIOR'")}
    units={}
    for r in inputs['matrix']['units']:
        w=unit_window(r)
        units[str(r['club_id'])+':'+r['unit']]=dict(start=w['start'],end=w['end_exclusive'],
            catalogue=r.get('fixture_catalogue_completion','UNKNOWN'),accepted=r['data_accepted'],club={},membership=[],identity=[],national={})
    verified={str(p) for p, in db.execute("SELECT DISTINCT player_id FROM verified_identity_links WHERE provider='FotMob'")}
    matches=defaultdict(list)
    for mid,a,b,day,comp in db.execute('SELECT match_id,home_id,away_id,local_date,competition_id FROM matches'):
        if day:
            for c in (a,b):
                if c:matches[str(c)].append([day,mid,comp])
    directory=defaultdict(set)
    for d in inputs['directories']:
        for item in d.get('match_links',[]):
            for side in item['teams']:directory[team(side)].add((item['day'],item['url']))
    leads=defaultdict(list)
    for p,m in db.execute("SELECT DISTINCT player_id,match_id FROM international_acquisition_queue WHERE player_id IS NOT NULL AND match_id IS NOT NULL"):
        r=context.get(('N',m))
        if r and r.get('day'):leads[str(p)].append([r['day'],aliases.get(m,m)])
    for u,g in views.items():
        meta=units[u];cid=u.split(':')[0]
        for day,m,comp in matches[cid]:
            if meta['start']<=day<meta['end']:
                meta['club'][m]=[day,comp,clubs.get(m,m),len(squads.get(('C',m,cid),{}))]
        for rank,x in enumerate(sorted(g.values(),key=lambda x:(-x['priority'],x['player']))):
            p=x['player']
            def add(kind,key,days,stamp):
                if days:result[kind,key].append([u,p,rank,x['priority'],windows(days),digest(stamp)])
            periods=[(a,b) for a,b,c,*_ in x['periods'] if c not in ('EXCLUDED','YOUTH')]
            unclear=[(a,b) for a,b,c,*_ in x['periods'] if c=='UNKNOWN']
            if unclear:
                meta['membership'].append(p)
                add('management',p,unclear,[p,unclear,x['management']])
            if not periods:continue
            if p not in verified:
                meta['identity'].append(p)
                add('history',p,periods,[p,'identity',x.get('name')])
            known={aliases.get(m,m):x['stages'].get(m) for m in x['stages']}
            ranges=defaultdict(list)
            for r in careers.get(p,[]):
                for a,b in periods:
                    start=max(a,r['lo']);end=min(b,plus(r['hi'],1))
                    if start<end:ranges[team(r['team'])].append([start,end])
            for label,a,b,*_ in x['links']:
                if label in labels:
                    for lo,hi in periods:
                        if a<hi and (not b or lo<b):ranges[labels[label]].append([max(a,lo),min(b or hi,hi)])
            days=set()
            for side,spans in ranges.items():
                spans=windows(spans)
                def eligible(d):return any(a<=d<b for a,b in spans)
                for day,mid in by_team[side]:
                    if eligible(day) and known.get(mid) not in ('PLAYED','NOT_PLAYED','MINUTES'):
                        days.add((day,mid))
                meta['national'].setdefault(side,dict(directory=len(directory[side]),matches=len(by_team[side]),coverage='UNVERIFIED'))
            for day,mid in leads[p]:
                if any(a<=day<b for a,b in periods) and known.get(mid) not in ('PLAYED','NOT_PLAYED','MINUTES'):
                    days.add((day,mid))
            for day,mid in sorted(days):
                add('lineup',mid,[(day,plus(day,1))],[p,mid,day,known.get(mid)])
    return result,units


def season_fields(raw,competition,season):
    from squad_pipeline.international_discovery import competition_fixture_hints
    return dict(matches=competition_fixture_hints(raw.decode('utf8'),competition,season))


def calendars(db,inputs,fields,removed):
    """Read each relevant edition once, including competitions absent from SQL."""
    from ..historical_catalogue import season_scope
    jobs=defaultdict(list)
    for row in inputs['matrix']['units']:
        unit=str(row['club_id'])+':'+row['unit']
        if not row['data_accepted']:
            for key in season_scope(db,row)[0]:jobs[key].append(unit)
    decisions={};leads=defaultdict(list)
    for stamp,item in inputs.get('inventory',{}).get('catalogues',{}).items():
        req=item['request'];token=item['content_sha256']
        key=(str(req['expected_ids']['competition']),req['context']['season'])
        # Provider editions can straddle two seasons. Use the edition
        # only to authorize decoding. Join the resulting event by date.
        units=sorted({u for group in jobs.values() for u in group}) if key in jobs else []
        if not units:continue
        evidence=dict(competition=key[0],season=key[1],units=units,url=req['url'],sha256=token)
        decisions[stamp]=evidence
        if token in removed:
            evidence['status']='WITHDRAWN'
            continue
        try:
            matches=fields.read('catalogue',token,season_fields,*key)['matches']
        except (ValueError,KeyError,TypeError) as exc:
            evidence.update(status='UNAVAILABLE',reason=str(exc)[:100])
            continue
        evidence.update(status='PARTIAL',count=len(matches))
        for f in matches:
            if not f.get('kickoff') or not f.get('url'):continue
            try:day=madrid(f['kickoff'])
            except (ValueError,TypeError):continue
            for unit in units:
                c,period=unit.split(':')
                if c not in (str(f['home']['id']),str(f['away']['id'])):continue
                w=unit_window(dict(club_id=int(c),unit=period))
                if w['start']<=day<w['end_exclusive']:
                    leads[f['url']].append(dict(unit=unit,fixture=f,source=dict(url=req['url'],sha256=token,edition=key[1])))
    return dict(leads=dict(leads),decisions=decisions,missing=[list(k) for k in jobs if not any(
        (d['competition'],d['season'])==k for d in decisions.values())])


def club_routes(db,inputs,active):
    from squad_pipeline.source_interface import SourceRequest
    from squad_pipeline.canonical_fixture import instant
    data=inputs.get('calendar_index',{})
    leads=data.get('leads',{});routes={};review={}
    known=defaultdict(set)
    empty={m for m, in db.execute('SELECT match_id FROM matches EXCEPT SELECT match_id FROM player_match_minutes')}
    for mid,a,b,k,s,d in db.execute('SELECT match_id,home_id,away_id,kickoff,scheduled_kickoff,local_date FROM matches'):
        for cid in (a,b):
            if cid:
                for clock in (k,s):
                    if clock:known[str(cid),instant(clock)].add(mid)
    for url,rows in leads.items():
        f=rows[0]['fixture']
        m=set().union(*(known[x['unit'].split(':')[0],instant(x['fixture']['kickoff'])] for x in rows))
        native=str(f['provider_match_id'])
        if url!='https://www.fotmob.com/match/'+native or not native.isdigit():continue
        review[url]=dict(matches=sorted(m),units=sorted({x['unit'] for x in rows}),fixture=f)
        if m and not m.intersection(active|empty):continue
        if len(m)>1:continue
        context=dict(domain='CLUB',home_id=str(f['home']['id']),away_id=str(f['away']['id']),
                     competition_id=str(f['competition_key']),kickoff=f['kickoff'])
        req=SourceRequest('FotMob','match',url,'Club calendar gap',expected_ids={'match':native},context=context,policy='LIVE_ALLOWED')
        routes[url]=(req,rows,next(iter(m)) if m and not m.intersection(empty) else 'catalogue:'+native)
    return routes,{},review
