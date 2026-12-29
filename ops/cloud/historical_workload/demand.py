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


def cap_dates(directories):
    """Exact leads only. A dated cap link cannot establish a national spell."""
    from .online import resource
    from squad_pipeline.international_discovery import level
    by_player=defaultdict(list)
    for page in directories:
        pid=page.get('cap_player')
        if not pid or not page.get('sha256') or resource(page['url'])!='caps':continue
        label=page['team']
        if level(label)!='SENIOR':continue
        dates={r['day'] for r in page['match_links'] if r.get('provider')=='11v11'
               and resource(r['url'])=='eleven' and team(label) in map(team,r['teams'])}
        if dates:by_player[pid].append((label,sorted(dates),page['sha256']))
    return by_player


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
    cap_leads=cap_dates(inputs['directories'])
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
            if not meta['accepted']:
                for label,dates,token in cap_leads.get(p,()):
                    hits=[(d,plus(d,1)) for d in dates if any(a<=d<b and c=='FIRST_TEAM'
                          for a,b,c,*_ in x['periods'])]
                    add('calendar','career:'+label,hits,[p,token,hits])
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
            if not meta['accepted']:
                from .discovery import national_questions
                national_questions(inputs.get('calendar_index',{}).get('national',{}),ranges,x,u,rank,result)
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
        evidence=dict(competition=key[0],season=key[1],units=sorted(set(jobs[key])),url=req['url'],sha256=token)
        decisions[stamp]=evidence
        if token in removed:
            evidence['status']='WITHDRAWN'
            continue
        try:
            matches=fields.read('catalogue',token,season_fields,*key)['matches']
        except (ValueError,KeyError,TypeError) as exc:
            evidence.update(status='UNAVAILABLE',reason=str(exc)[:100])
            continue
        dates=[]
        for f in matches:
            if not f.get('kickoff') or not f.get('url'):continue
            try:day=madrid(f['kickoff'])
            except (ValueError,TypeError):continue
            dates.append(day)
            for unit in units:
                c,period=unit.split(':')
                if c not in (str(f['home']['id']),str(f['away']['id'])):continue
                w=unit_window(dict(club_id=int(c),unit=period))
                if w['start']<=day<w['end_exclusive']:
                    leads[f['url']].append(dict(unit=unit,fixture=f,source=dict(url=req['url'],sha256=token,edition=key[1])))
        from ..historical_calendar_review import edition_count
        n=edition_count(key[1],dates)
        evidence.update(status='PARTIAL' if n else 'EDITION_DRIFT' if dates else 'EMPTY',
                        count=len(matches),in_edition=n,other_dates=len(dates)-n)
    official=read_directories(db,inputs,fields,removed,leads,decisions)
    for m,n,cid,opp,k,comp in db.execute('''SELECT m.match_id,s.provider_match_id,m.home_id,m.away_id,m.kickoff,m.competition_id
            FROM matches m JOIN canonical_fixture_sources s USING(match_id)
            WHERE s.domain='CLUB' AND s.provider='FotMob' '''):
        if not k or not str(n).isdigit() or not cid or not opp:continue
        url='https://www.fotmob.com/match/'+str(n)
        if url in leads:continue
        for row in inputs['matrix']['units']:
            if row['data_accepted'] or int(row['club_id']) not in (cid,opp):continue
            window=unit_window(row)
            if window['start']<=madrid(k)<window['end_exclusive']:
                unit=str(row['club_id'])+':'+row['unit']
                f=dict(home=dict(id=cid),away=dict(id=opp),kickoff=k,competition_key=str(comp),provider_match_id=str(n),url=url)
                leads[url].append(dict(unit=unit,fixture=f,source=dict(url=url,sha256=digest([m,n]),match=m)))
    from .physical import calendar_bindings
    from .discovery import national_index, official_gaps
    return dict(leads=dict(leads),bindings=calendar_bindings(db,leads),decisions=decisions,national=national_index(db,inputs,fields,removed),
                official_gaps=official_gaps(official,leads),missing=[list(k) for k in jobs if not any(
        (d['competition'],d['season'])==k and d.get('in_edition') for d in decisions.values())])


def club_routes(db,inputs,active):
    from squad_pipeline.source_interface import SourceRequest
    from squad_pipeline.canonical_fixture import instant
    data=inputs.get('calendar_index',{})
    leads=data.get('leads',{});routes={};review={}
    from .physical import catalogue,calendar_locate
    index=catalogue(db)
    gaps=sheet_gaps(db)
    for url,rows in leads.items():
        f=rows[0]['fixture']
        m,ambiguous=calendar_locate(f,index,data.get('bindings',{}))
        native=str(f['provider_match_id'])
        if url!='https://www.fotmob.com/match/'+native or not native.isdigit():continue
        sides=[str(f[side]['id']) for side in ('home','away')]
        review[url]=dict(matches=sorted(m),units=sorted({x['unit'] for x in rows}),fixture=f)
        if ambiguous:
            review[url]['issue']='AMBIGUOUS_FIXTURE'
            continue
        mid=next(iter(m),None)
        for r in rows:
            cid=r['unit'].split(':')[0]
            r['gaps']=gaps.get((mid,cid),[['sheet',None]])
        rows=[r for r in rows if r['gaps']]
        if not rows:continue
        context=dict(domain='CLUB',home_id=str(f['home']['id']),away_id=str(f['away']['id']),
                     competition_id=str(f['competition_key']),kickoff=f['kickoff'])
        req=SourceRequest('FotMob','match',url,'Club calendar gap',expected_ids={'match':native},context=context,policy='LIVE_ALLOWED')
        routes[url]=(req,rows,mid or 'catalogue:'+native)
    return routes,{},review


def directory_type(url):
    import re
    from ..historical_catalogue import ROUTES
    from ..historical_official import owns_calendar
    from ..historical_scope import native_season,calendar_exception
    if re.fullmatch(r'https://www\.11v11\.com/teams/[a-z]+(?:-[a-z]+)*/tab/matches/season/202[56]/',url):
        return 'directory'
    if re.fullmatch(r'https://www\.fotmob\.com/teams/[1-9]\d*/fixtures',url):return 'team'
    if url.startswith('https://www.fotmob.com/leagues/'):
        for n,slug in ROUTES.items():
            for season in ('2024/25','2025/26'):
                if not calendar_exception(n,season) and url==f'https://www.fotmob.com/leagues/{n}/overview/{slug}?season={native_season(n,season)}':
                    return 'competition'
    if url.startswith(('https://www.psg.fr/','https://www.mancity.com/')):
        for provider,cid in [('PSG',9847),('Mancity',8456)]:
            if any(owns_calendar(provider,url,cid,s) for s in ('2024-25','2025-26')):return 'official'


def directories(db,inp):
    from ..historical_catalogue import season_scope,ROUTES
    from ..historical_official import ADAPTERS
    for r in inp['matrix']['units']:
        if r['data_accepted']:continue
        cid=str(r['club_id']);u=cid+':'+r['unit']
        scope,league=season_scope(db,r)
        if not league or not str(r.get('fixture_catalogue_completion','')).startswith('PASS'):
            season=r['unit'][:-3].replace('/','-')
            yield u,f'https://www.fotmob.com/teams/{cid}/fixtures',cid,season
            for provider,owner,prefix in [('PSG','9847','/en/mens-football/fixtures/season/'),('Mancity','8456','/results/mens/season-')]:
                if cid==owner:
                    yield u,'https://'+ADAPTERS[provider][0]+prefix+season,cid,season
        for n,edition in scope:
            if int(n) in ROUTES:
                yield u,f'https://www.fotmob.com/leagues/{n}/overview/{ROUTES[int(n)]}?season={edition}',n,edition


def team_fields(raw,cid):
    from squad_pipeline.international_discovery import team_fixture_hints,team_payload
    text=raw.decode()
    details=team_payload(text,cid)[0]['details']
    if details.get('gender') not in ('male',None):raise ValueError('TEAM_GENDER')
    fixtures=team_fixture_hints(text,{},dict(provider_team_id=cid,level='CLUB'),'2024-06-30','2026-07-01')
    out=[]
    for r in fixtures:
        native=r['provider_match_id']
        if not native.isdigit() or not r['competition_key'].isdigit():continue
        if not r['url'].endswith(('#'+native,'/match/'+native)):continue
        r.update(url='https://www.fotmob.com/match/'+native,score=r['discovery_claim']['status'].get('scoreStr'),domain='CLUB')
        out.append(r)
    return dict(matches=out)


def directory_fields(raw,label):
    from ..historical_national import match_links
    return dict(links=match_links(raw,label,'2024-07-01','2026-07-01'))


def cap_fields(raw,label):
    """A player table may prepend a cap number. Keep the match score separate from shootout notes."""
    from ..historical_national import match_links
    return dict(links=match_links(raw,label,'2024-07-01','2026-07-01',personal=True))


def read_directories(db,inputs,fields,removed,leads,decisions):
    from ..historical_official import official_rows
    from ..historical_catalogue import season_scope
    official=[]
    for url,r in inputs.get('directory_sources',{}).items():
        t=r['sha256']
        if t in removed or r['route'] not in ('directory','caps') or r.get('parent') in removed:continue
        try:
            decoder=cap_fields if r['route']=='caps' else directory_fields
            links=fields.read('directory',t,decoder,r['subject'])['links']
            page=dict(team=r['subject'],url=url,sha256=t,match_links=links)
            # Only the captured player's own, still anchored page may reopen dates.
            if (r['route']=='caps' and r.get('player') and r.get('parent') in fields.paths
                    and r.get('url')==url and r.get('status')=='CAPTURED'):
                page['cap_player']=str(r['player'])
            inputs['directories'].append(page)
        except (ValueError,KeyError,TypeError):continue
    for u,url,cid,season in directories(db,inputs):
        kind=directory_type(url)
        if kind not in ('team','official'):continue
        token=inputs.get('captures',{}).get(url)
        if not token or token in removed or token not in fields.paths:continue
        e=decisions.setdefault(token,dict(url=url,sha256=token,units=[],competition='',season=season))
        e['units'].append(u)
        try:
            row=dict(unit=u.split(':')[1],club_id=int(cid))
            w=unit_window(row)
            if kind=='official':
                rows=official_rows(e,fields.paths[token],int(cid),season)
                e.update(status='OFFICIAL',count=len(rows),fixtures=rows)
                for fixture in rows:
                    if w['start']<=madrid(fixture['time'])<w['end_exclusive']:
                        official.append((u,dict(url=url,sha256=token,id=fixture.get('id')),fixture))
                continue
            matches=fields.read('team-calendar',token,team_fields,cid)['matches']
            e.update(status='PARTIAL',count=len(matches))
            allowed={k for k,year in season_scope(db,row)[0]}
            from ..historical_catalogue import DOMESTIC
            for f in matches:
                if f['competition_key'] not in allowed and int(f['competition_key']) not in DOMESTIC:continue
                if w['start']<=madrid(f['kickoff'])<w['end_exclusive']:
                    leads[f['url']].append(dict(unit=u,fixture=f,source=dict(url=url,sha256=token,edition=season)))
        except (ValueError,TypeError,KeyError,IndexError,AttributeError) as ex:
            e.update(status='UNAVAILABLE',reason=str(ex)[:70])
    return official


def inspect_side(observations,players,*,verified_roster=False):
    """A minute row on either side is not a certificate of roster completeness."""
    starters={p for p,k in observations if k=='starters' and p}
    bench={p for p,k in observations if k=='bench' and p}
    unresolved=[p for p,k in observations if not p]
    actual={p: (role,n) for p,role,n in players}
    holes=[]
    if not starters:holes.append(['starters',None])
    if not bench:holes.append(['bench',None])
    if unresolved or starters&bench:holes.append(['identity',None])
    for p in sorted(starters|bench|set(actual)):
        role,value=actual.get(p,(None,None))
        if role=='NOT_IN_MATCHDAY_SQUAD' and p not in starters|bench:continue
        if p in starters and role!='STARTER':holes.append(['starter',p])
        elif p in bench and role not in ('SUBSTITUTE_USED','UNUSED_SUBSTITUTE'):holes.append(['use',p])
        elif role in ('STARTER','SUBSTITUTE_USED') and value is None:holes.append(['minutes',p])
        if role in ('STARTER','SUBSTITUTE_USED') and p not in starters|bench:holes.append(['unlisted',p])
    # A short XI is a reason to inspect coverage, never a decision about a
    # player's participation. A verified exceptional roster may be shorter.
    if not holes and not verified_roster and len(starters)!=11:
        holes.append(['partial',None])
    return holes


def sheet_gaps(db):
    listed=defaultdict(list);clock=defaultdict(list)
    for m,c,p,k in db.execute('SELECT match_id,club_id,player_id,role FROM squad_observations'):
        listed[m,str(c)].append((p,k))
    for m,c,p,k,n in db.execute('SELECT match_id,club_id,player_id,participation_status,minutes FROM player_match_minutes'):
        clock[m,str(c)].append((p,k,n))
    return {key:inspect_side(listed[key],clock[key]) for key in set(listed)|set(clock)}


def management_targets(views,external,spells,paid,keys):
    inside=defaultdict(list)
    for c,p,a,b,t,*kind in spells:inside[str(p)].append([c,a,b,(kind or ['FIRST_TEAM'])[0],t])
    for u,g in views.items():
        for p,x in g.items():
            for a,b,cohort,status,*_ in x['periods']:
                if cohort=='FIRST_TEAM' or status=='CONFLICT':inside[p].append([u.split(':')[0],a,b,status,u])
    spans=defaultdict(dict);held=[];seen=set()
    for u,g in views.items():
        for p,x in g.items():
            for day,domain,m,n,role in x['unattributed']:
                key=keys.get((p,domain,m))
                if not n or n<=0 or key in paid or not key or (u,key) in seen:continue
                seen.add((u,key))
                for start,end,cohort,status,*_ in x['periods']:
                    if not start<=day<end or cohort!='UNKNOWN':continue
                    for a,b,low,proof in partition(p,[(start,end)],external,inside):
                        if not a<=day<b:continue
                        row=dict(unit=u,player=p,day=day,match=m,domain=domain,minutes=n,
                                 key=key,interval=[a,b],dependency=digest([status,a,b,proof,x['management']]))
                        if low:held.append(row)
                        else:spans[u,p,a,b][key]=row
    return [list(v.values()) for k,v in sorted(spans.items())],held
