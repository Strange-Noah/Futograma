"""Use the same bounded HTTP transport for live, previously unseen public links."""
from collections import Counter, defaultdict
import re
import time
from ops.cloud.historical_collection import HistoricalService
from ops.cloud.historical_reviewed_sources import approved_url
from ops.cloud.historical_squad_material import SKY, sky_request
from squad_pipeline.cloud.quality import sha
from squad_pipeline.core import ROOT
from squad_pipeline.source_interface import EvidenceStore, SourceRequest


def catalogue_tasks(db,matrix,queue,inputs=None):
    from .demand import club_routes
    active={str(k) for _,_,(kind,k),_ in queue if kind in ('minutes','lineup')}
    return club_routes(db,inputs or {},active) if matrix and inputs else ({},{},{})


def personal_targets(views,careers,*,retained=()):
    """Use explicit player history games to request a team sheet, even with no calendar entry."""
    from ops.cloud.historical_national import madrid
    from .view import plus
    targets = defaultdict(list)
    for unit,group in views.items():
        for rank,x in enumerate(sorted(group.values(),key=lambda v:(-v['priority'],v['player']))):
            p = x['player']
            for spell in careers.get(p,[]):
                for game in spell.get('games',[]):
                    if game.get('conflicts'):
                        continue
                    try:
                        day = madrid(game['kickoff'])
                    except (ValueError,TypeError,KeyError):
                        continue
                    if not spell['lo']<=day<=spell['hi']:continue
                    if retained:
                        # A known row for the reporting player does not close the other players.
                        if game.get('provider_match_id') not in retained:continue
                    elif (not any(a<=day<b and kind in ('FIRST_TEAM','UNKNOWN') for a,b,kind,*_ in x['periods'])
                          or any(r[1]=='N' and r[2]=='fotmob:'+str(game.get('provider_match_id')) and r[3] is not None
                                 for r in x['included']+x['unattributed']+x['supplementary'])):
                        continue
                    ids = [spell['team_id'],game.get('opponent_id')]
                    names = [spell['team'],game['opponent']]
                    v = game.get('minutes')
                    mid = game['provider_match_id']
                    if ((v is None and game.get('played') is not True) or (v is not None and
                            (type(v) not in (int,float) or v<=0 or v>120 or int(v)!=v)) or game.get('played') is False
                            or not all(re.fullmatch('[1-9][0-9]*',str(z)) for z in [mid,*ids,game.get('competition')])
                            or ids[0]==ids[1]):
                        continue
                    if not game['home']:
                        ids.reverse()
                        names.reverse()
                    claim = dict(native=mid,pid=p,provider_player=spell['native'],represented=spell['team_id'],
                                 teams=names,ids=ids,day=day,kickoff=game['kickoff'],competition=game['competition'],
                                 minutes=int(v) if v is not None else None,path=game['path'],sha256=game.get('page_sha256') or spell['source'],url=game.get('url'))
                    item = [unit,p,rank,x['priority'],[[day,plus(day,1)]],x['dependency'],claim]
                    if item not in targets['fotmob:'+mid]:
                        targets['fotmob:'+mid].append(item)
    return targets


def directory_label(label):
    """11v11 senior directory spelling only. Team IDs still need independent binding."""
    from ops.cloud.historical_national import team_labels
    from .identity import team
    if team(label)==team('USA'):return 'USA'
    group = team_labels(label)
    for name in ('Turkey','Korea Republic','Burkina Faso','Czech Republic','Venezuela',
                 'Congo DR','Cape Verde Islands'):
        if group == team_labels(name):
            return name
    return label


def exhausted(record,dependency,route=None):
    if record.get('status')=='FOUND' and record.get('sha256'):
        return False
    if route and record.get('route') and route!=record['route']:
        return False
    if record.get('dependency')!=dependency:
        return False
    return (record.get('status')=='NOT_FOUND' or record.get('tries',0)>=2
            or (record.get('status')=='UNAVAILABLE' and record.get('reason') in ('HTTP_404','HTTP_410')))


def retained_leads(previous, current):
    """A later original cannot attest links seen only in a legacy extract."""
    for old in previous:
        new=current.get(old['url'])
        if old.get('sha256') or not new or not new.get('sha256'):continue
        links=[x for x in old.get('match_links',()) if x not in new.get('match_links',())]
        if links:yield dict(old,retained_extract=True,sha256=None,match_links=links)


def collect(db, base, history, refs, stock, work, prior, queue, careers, previous, *, catalogue=None, fetch=None, consume=None, evidence=None, aliases=None, registry=None, routing=None):
    from ops.cloud import historical_national as national
    from squad_pipeline.international_store import digest
    from ops.cloud.historical_material_index import select_material
    from .identity import team as party_team
    windows=None if prior.get('offline') and 'inventory' in prior else prior.get('windows')
    attempts=history.get('attempts',{})
    edges=(routing or {}).get('edges',{})
    def edge(n,u):
        return edges.get(n,{}).get(u) or [digest([u,tasks[n]['dependency'],prior.get('captures',{}).get(u),
            prior.get('bodies',{}).get(u)]),'DISCOVERED',None]
    if isinstance(stock,dict):
        stock=(stock,{})
    aliases=aliases or {}
    scope={w[0] for w in windows or []}
    saved = dict(history.get('refs',{}))
    refs.update(saved)
    service = HistoricalService(EvidenceStore(work/'workload-sources'),'historical-workload',
                {'www.11v11.com','www.skysports.com','www.fotmob.com'},max_calls=60,max_bytes=48*1024*1024,transport=fetch)
    state = dict(prior,origin_holds={**prior.get('origin_holds',{}),**history.get('holds',{})})
    service.configure(state,sha(ROOT/'squad_pipeline/source_interface.py'),time.monotonic()+500)
    clubs,details,review = catalogue or ({},{},{})
    teams = {k:label for k,label in db.execute("SELECT team_key,display_name FROM football_teams WHERE team_type='NATIONAL' AND level='SENIOR'")}
    matches = {str(mid):(d,party_team(teams[h]),party_team(teams[a])) for mid,d,h,a in db.execute(
            'SELECT match_id,madrid_date,home_team_key,away_team_key FROM international_matches')
            if h in teams and a in teams}
    tasks,by_match,calendar = {},defaultdict(set),defaultdict(set)
    links,weights,targets = defaultdict(set),Counter(),defaultdict(set)
    for total,n,(kind,key),requests in queue:
        name = kind+':'+str(key)
        tasks[name] = dict(kind=kind,key=key,targets=requests,dependency=digest(['live-v3',kind,key,requests]),
                           routes=[],state='NO_SOURCE',weight=total+n)
        if kind in ('minutes','lineup'):
            by_match[aliases.get(str(key),str(key))].add(name)
        elif kind=='calendar':
            label = teams.get(key) or (key[7:] if key.startswith('career:') else None)
            if label:
                for req in requests:
                    year = int(req[0].split(':')[1][:4])+1
                    directory_name = directory_label(label)
                    calendar[party_team(directory_name),year].add(name)
                    for url in national.routes(directory_name,year):
                        targets[url].add(directory_name.casefold())
                        links[url].add(name)
        elif kind in ('history','management'):
            tasks[name]['state'] = 'PROFILE_LOOKUP'
        else:
            raise ValueError('UNKNOWN_LIVE_TASK')
    # A retained fixture is a direct route for all demands about the same game.
    # A player page is shared across clubs and intervals, never a negative lineup.
    for row in evidence or ():
        mid=row.get('match')
        if mid and row.get('url') and row.get('sha256') in stock[0]:
            links[row['url']].update(by_match.get(aliases.get(mid,mid),()))
    if windows is not None:
        targets={u:s for u,s in targets.items() if u in scope}
    personal = {}
    for key in list(by_match):
        if not re.fullmatch(r'fotmob:[1-9][0-9]*',key):
            continue
        native = key.split(':')[1]
        url = 'https://www.fotmob.com/match/'+native
        target = tasks.get('lineup:'+key)
        if not target:continue
        claims = [r[6] for r in target['targets'] if len(r)>6]
        personal[url] = claims
        links[url].add('lineup:'+key)
    for n in tasks:
        for url,(_,state,token) in edges.get(n,{}).items():
            # Route enumeration has already checked the unique ordered pair,
            # score and adjacent date. A local calendar date may differ from Madrid.
            if (state=='AVAILABLE' and tasks[n]['kind'] in ('lineup','minutes')
                    and url.startswith('https://www.11v11.com/matches/')):
                links[url].add(n)
            if state=='AVAILABLE' and '/match/' in url and 'fotmob.com/' in url and url not in clubs and tasks[n]['kind'] in ('lineup','minutes'):
                links[url].add(n)
                personal.setdefault(url,[])
    retained={u.rsplit('/',1)[-1] for u in prior.get('captures',{}) if 'fotmob.com/match/' in u}
    if retained:
        for key,reqs in personal_targets(previous,careers,retained=retained).items():
            url='https://www.fotmob.com/match/'+key.split(':')[1]
            for r in reqs:
                for label in ('history:','management:'):
                    name=label+r[1]
                    if name in tasks and any(a<=r[6]['day']<b for x in tasks[name]['targets'] for a,b in x[4]):
                        links[url].add(name)
            if links[url]:
                combined=personal.get(url,[])+[r[6] for r in reqs]
                personal[url]=list({digest(c):c for c in combined}.values())
    clubs={url:item for url,item in clubs.items() if by_match.get(item[2])}
    for url,(_,_,key) in clubs.items():
        links[url].update(by_match[key])
        if url in details:
            folder,obj = details[url]
            token = obj['content_sha256']
            stock[0][token] = folder/obj['locator']
            refs[url] = dict(url=url,status='FOUND',sha256=token)
    for token,urls in stock[1].items():
        if token in stock[0]:
            for url in urls:
                if SKY.fullmatch(url) or url in targets or url in clubs or url in personal or '11v11.com/matches/' in url:
                    refs.setdefault(url,dict(url=url,status='FOUND',sha256=token))
    ledger,done,deferred = [],{},set()
    def get(url):
        if url in done:
            return done[url]
        if routing and prior.get('offline') and links[url] and all(
                attempts.get(n,{}).get(url,[])[:1]==edge(n,url)[:1] for n in links[url]):
            done[url]=dict(url=url,action='REUSE',status='RETAINED',demands=sorted(links[url]))
            return done[url]
        dep = digest(sorted(tasks[n]['dependency'] for n in links[url]))
        # A changed rank does not refresh a missing provider page. Key the
        # HTTP result separately from per-player parsing and attribution.
        route = digest(['public-url-v1',url,sorted({tasks[n]['key'] for n in links[url]})])
        old = refs.get(url,{})
        token=prior.get('captures',{}).get(url) or prior.get('bodies',{}).get(url)
        if token and token in prior.get('withdrawn',[]):
            resolved=dict(url=url,action='SKIP',status='WITHDRAWN')
        elif token and routing:
            resolved=(dict(url=url,action='CACHE',status='FOUND',sha256=token) if token in stock[0]
                      else dict(url=url,action='MISS',status='MISSING_BODY'))
        else:resolved=select_material(prior,url,stock[0])
        if resolved:
            r=resolved
        elif old.get('sha256') in stock[0]:
            r = dict(old,url=url,action='CACHE')
        elif prior.get('offline'):
            r = dict(url=url,status='NOT_LOADED',action='MISS')
        elif exhausted(old,dep,route) or (old.get('reason') in ('HTTP_404','HTTP_410') and
                                    old.get('status')=='UNAVAILABLE' and old.get('route')==route):
            r = dict(old,action='RETAINED')
        elif service.client.calls>=service.client.budget or service.bytes>=service.max_bytes or time.monotonic()>=service.deadline:
            r = dict(url=url,status='BUDGET_EXHAUSTED',action='DEFERRED')
        else:
            try:
                req = SourceRequest('FotMob','match',url,'Verified career match detail',
                    expected_ids={'match':personal[url][0]['native']},context={'domain':'NATIONAL'},
                    policy='LIVE_ALLOWED') if url in personal else clubs[url][0] if url in clubs else sky_request(url,True) if SKY.fullmatch(url) else SourceRequest(
                    'Official','historical_report',url,'Reviewed public report',policy='LIVE_ALLOWED')
                resp = service.acquire(req)
                r = dict(url=url,status=resp.outcome,action='REQUEST',reason=getattr(resp,'reason',None))
                if r.get('reason')=='OFFLINE_MISS':
                    r.update(status='NOT_LOADED',action='MISS')
                if resp.outcome=='FOUND':
                    art = resp.artifact
                    path = service.store.root/art.locator
                    if not path.resolve().is_relative_to(work.resolve()) or sha(path)!=art.content_sha256:
                        raise RuntimeError('CAPTURE_CHANGED')
                    r.update(sha256=art.content_sha256,size=path.stat().st_size)
                    stock[0][art.content_sha256] = path
            except (OSError,ValueError,KeyError,TypeError) as exc:
                r = dict(url=url,status='RETRY',action='REQUEST',reason=str(exc)[:90])
            if r['status']!='BUDGET_EXHAUSTED':
                r.update(dependency=dep,route=route,tries=1+(old.get('tries',0) if old.get('dependency')==dep else 0))
                saved[url] = refs[url] = r
                ledger.append(r)
        if r.get('status')=='BUDGET_EXHAUSTED':
            deferred.add(url)
        if r.get('sha256'):
            r['prior_body']=r['sha256'] in prior.get('index',{}).get('hashes',[])
        r['demands']=sorted(links[url])
        r['native']=url.rstrip('/').split('-')[-1] if '/teams/' not in url else None
        refs[url]=r
        done[url]=r
        return r
    def priority(url):
        return (-sum(tasks[n]['weight'] for n in links[url]),url)
    directories = {d['url']:d for d in base['directories']}
    directory_log = []
    paired = defaultdict(set)
    for mid,value in matches.items():
        paired[value].add(aliases.get(mid,mid))
    routes = set(clubs)|set(personal)
    for mid,url in db.execute("""SELECT match_id,url FROM international_acquisition_queue WHERE provider='Sky'
                  UNION SELECT b.match_id,p.source_url FROM international_match_provider_ids b
                  JOIN persistent_source_evidence p USING(evidence_id) WHERE b.provider='Sky'"""):
        mid = str(mid)
        if mid in matches and by_match[aliases.get(mid,mid)] and url and SKY.fullmatch(url):
            links[url].update(by_match[aliases.get(mid,mid)])
            routes.add(url)
    for r in (routing or {}).get('reports',{}).values():
        links[r['url']].update(set(r['live']).intersection(tasks))
    routes.update(u for u,owners in links.items() if owners and SKY.fullmatch(u))
    candidates = {x['url']:x for x in base.get('club',[])}
    stopped=False
    disclosed={}
    def visit(url):
        nonlocal stopped
        if url in done:return
        # Check direct needs again after projection. A calendar or player
        # discovery link can still justify the same material independently.
        for n in list(links[url]):
            t=tasks[n]
            if t['kind'] not in ('lineup','minutes') or t['key'] not in matches:continue
            if all(x[1] and db.execute(
                    'SELECT 1 FROM international_appearances WHERE match_id=? AND player_id=? AND minutes IS NOT NULL',
                    (t['key'],x[1])).fetchone() for x in t['targets']):
                links[url].discard(n)
        if not links[url]:return
        if stopped and url not in prior.get('bodies',{}) and url not in prior.get('captures',{}):
            done[url]=dict(url=url,status='STOPPED',action='DEFERRED')
            return
        r = get(url)
        if consume and url in disclosed and r.get('sha256'):
            d,item=disclosed[url]
            stopped=consume(d,item,r) or stopped
        if url in personal and r.get('sha256'):
            base.setdefault('personal',{})[url] = dict(claims=personal[url],sha256=r['sha256'])
        if url in clubs and r.get('sha256'):
            req,items,key = clubs[url]
            units = sorted({x['unit'] for x in items})
            candidates[url] = dict(url=url,unit=units[0],competition=str(items[0]['fixture']['competition_key']),
                result=dict(sha256=r['sha256'],directories=sorted({x['source']['sha256'] for x in items}),units=units))
    def expand(directory):
        for item in directory.get('match_links',[]):
            url = item['url']
            if item.get('provider')!='11v11' or approved_url(url)!='www.11v11.com':
                continue
            a,b = map(party_team,item['teams'])
            day = item['day']
            year = int(day[:4])+int(day[5:7]>='07')
            mids = paired[day,a,b]
            if len(mids)==1:
                mid=next(iter(mids))
                links[url].update(by_match[aliases.get(mid,mid)])
            for n in calendar[party_team(item['teams'][0]),year]|calendar[party_team(item['teams'][1]),year]:
                if any(len(req)<5 or any(lo<=day<hi for lo,hi in req[4]) for req in tasks[n]['targets']):
                    links[url].add(n)
            if links[url] and (windows is None or any(t==directory['url'] and a<=day<b for t,a,b in windows)):
                routes.add(url)
                disclosed[url]=(directory,item)

    def order(u):
        if u not in disclosed or not windows:
            return (0,'',priority(u))
        d,x=disclosed[u]
        return (next(i for i,(t,a,b) in enumerate(windows) if t==d['url'] and a<=x['day']<b),x['day'],priority(u))

    def inspect_directory(url):
        if len(targets[url])!=1 or approved_url(url)!='www.11v11.com':
            return
        label, = targets[url]
        if url in directories and directories[url].get('match_links') and (url not in prior.get('captures',{}) or prior.get('offline') and directories[url].get('sha256')==prior['captures'][url]):
            done[url] = dict(url=url,action='CACHE',status='INDEX',sha256=directories[url].get('sha256'),demands=sorted(links[url]))
            return
        ref = get(url)
        path = stock[0].get(ref.get('sha256'))
        if path and sha(path)==ref['sha256']:
            try:
                items = national.match_links(path.read_bytes(),label,'2024-07-01','2026-07-01')
                if windows is not None:
                    items=[x for x in items if any(t==url and a<=x['day']<b for t,a,b in windows)]
                directories[url] = dict(url=url,match_links=items,team=label,sha256=ref['sha256'])
                directory_log.append([url,'LINKS',len(items)])
            except (OSError,ValueError,KeyError,TypeError,IndexError) as exc:
                directory_log.append([url,str(exc)[:80],0])

    for url in sorted(targets,key=lambda u:([w[0] for w in windows].index(u) if windows else 0,priority(u))):
        if stopped:
            done[url]=dict(url=url,status='STOPPED',action='DEFERRED')
            continue
        inspect_directory(url)
        if url in directories:
            expand(directories[url])

    for url,directory in directories.items():
        if url not in targets:
            expand(directory)
    fragments=list(retained_leads(base['directories'],directories))
    for fragment in fragments:expand(fragment)
    base['directories'] = list(directories.values())+fragments
    for url in sorted(routes,key=order):
        visit(url)
    base['club'] = list(candidates.values())
    if registry is not None:
        profile_work(service,work,prior,history,tasks,registry,careers,stock[0],done,links)
    for url,r in done.items():
        for name in sorted(links[url]):
            if r.get('action')!='REUSE':
                attempts.setdefault(name,{})[url]=[edge(name,url)[0],r.get('status'),r.get('sha256'),r.get('reason')]
            if r.get('action')=='REUSE' and url in attempts.get(name,{}):
                _,status,token,_=attempts[name][url]
                tasks[name]['routes'].append([url,'REUSE',status,token])
            else:tasks[name]['routes'].append([url,r.get('action'),r.get('status'),r.get('sha256')])
    saved.update(refs)
    return dict(attempts=attempts,refs=saved,requests=list(done.values()),selected=sum(bool(done.get(u,{}).get('sha256')) for u in routes),
                stopped=stopped,unselected=sorted(set(disclosed)-set(routes)),calendar_batch=directory_log,holds=service.checkpoint(state,int(time.time())),ledger=ledger,
                calls=service.client.calls,bytes=service.bytes,waiting=len(deferred),tasks=tasks,catalogue=review,
                profile_records=history.get('profile_records',{}),pages=history.get('pages',{}),prior_actions=history.get('actions',{}).get('tasks',{}))


def transfer_kind(entry):
    label = ' '.join(str(entry.get('transferType') or '').lower().replace('_', ' ').split())
    returned = any(x in label for x in ('back from loan', 'return from loan', 'end of loan'))
    flag = any(entry.get(k) is True for k in ('onLoan', 'isLoan', 'loan', 'isOnLoan'))
    if returned:
        return 'CONFLICT' if flag else 'RETURN'
    return 'LOAN_IN' if flag or 'loan' in label else 'FIRST_TEAM'


def internal_reserve(parent, alternate, club):
    """A named reserve can coexist with its independently dated first team."""
    from ops.cloud.historical_membership import internal_spell
    from squad_pipeline.six_club_validation import CLUBS
    def normalize(row):
        if not row.get('teamName') and not row.get('name') and isinstance(row.get('team'),str):
            return dict(row,teamName=row['team'])
        return row
    a,b = normalize(parent),normalize(alternate)
    # A return describes how a player joined the parent, not a loan
    # to its reserve side. Keep this normalization local to this comparison.
    if transfer_kind(a) == 'RETURN':
        a = dict(a,transferType=None)
    return (club in CLUBS and bool(a.get('teamName') or a.get('name'))
            and transfer_kind(a) == transfer_kind(b) == 'FIRST_TEAM'
            and internal_spell(a,b,club))


def periods(data,native,observed,targets,*,anchors=()):
    """Use interior days of senior spells. Never infer a return after a loan."""
    from datetime import date
    from .view import plus
    if str(data.get('id'))!=native or data.get('isCoach') or data.get('gender')!='male':
        return []
    through = date.fromisoformat(observed[:10]).isoformat()
    spells = []
    for r in data['careerHistory']['careerItems']['senior']['teamEntries']:
        try:
            cid = int(r['teamId'])
            a = date.fromisoformat(r['startDate'][:10]).isoformat()
            b = date.fromisoformat(r['endDate'][:10]).isoformat() if r.get('endDate') else through
            if b>a:
                spells.append((a,min(b,through),cid,r))
        except (ValueError,TypeError,KeyError):
            continue
    result = []
    for a,b,cid,r in spells:
        if ((targets is not None and cid not in targets) or cid<=0 or str(r.get('participantId'))!=native or r.get('teamGender')!='male'
                or r.get('hasUncertainData') is not False):
            continue
        if not r.get('endDate'):
            primary = data.get('primaryTeam') or {}
            if not r.get('active') or str(primary.get('teamId',primary.get('id')))!=str(cid):
                continue
        transfer = transfer_kind(r)
        if transfer == 'CONFLICT':
            continue
        loan = transfer == 'LOAN_IN'
        lo,hi = plus(a,1),b
        # A first-team anchor verifies the side, never the endpoints.
        anchored = any(c == cid and a < d < b for d,c,_ in anchors)
        for s,e,other,alternate in spells:
            if other!=cid and e>=lo and s<hi and not loan:
                if (anchored and internal_reserve(r,alternate,cid)
                        and not any(c != cid and max(a,s)<d<min(b,e) for d,c,_ in anchors)):
                    continue
                if s<=a:
                    lo = max(lo,plus(e,1))
                else:
                    hi = min(hi,s)
        if lo<hi:
            result.append([cid,lo,hi,'LOAN_IN' if loan else 'FIRST_TEAM'])
    return result


def snapshot_profiles(db,snapshots):
    """Read-only career locators. Don't import any links or entities into the candidate."""
    from squad_pipeline.international_store import digest
    local = {str(n):str(p) for n,p in db.execute("SELECT provider_player_id,player_id FROM verified_identity_links "
                                              "WHERE provider='FotMob'")}
    names = {str(p):n for p,n in db.execute("SELECT player_id,display_name FROM players")}
    by_id,by_native = defaultdict(set),defaultdict(set)
    claims = {}
    bad = set()
    for unit,obj in snapshots.items():
        frozen = set(obj['frozen_roster']['player_ids'])
        players = {x['player_id']:x.get('display_name') for x in obj['facts']['players']}
        for r in obj.get('profiles',[]):
            if r['player_id'] not in frozen or r['provider']!='FotMob':
                continue
            p,n = str(r['player_id']),str(r['provider_player_id'])
            by_id[p].add(n)
            by_native[n].add(p)
            label = players.get(r['player_id'])
            if p in names and (not label or names[p]!=label):
                bad.add(p)
            if not re.fullmatch('[1-9][0-9]*',n) or r.get('evidence_json') in (None,'','null','{}','[]'):
                continue
            claims[p] = dict(native=n,unit=unit,database=obj['original']['sha256'],link=digest(r))
    return {p:r for p,r in claims.items() if p not in bad and p not in local.values() and r['native'] not in local
            and len(by_id[p])==1 and len(by_native[r['native']])==1}


def senior_days(rows,native,observed,anchors,national,primary=None):
    """Confirm individual days inside a documented senior spell with internal team overlap."""
    from datetime import date
    from .view import plus
    from squad_pipeline.six_club_validation import CLUBS
    from ops.cloud.historical_membership import internal_spell,reserve_name
    if not anchors:
        return []
    spells = []
    for item in rows:
        # Career feeds use team or teamName depending on the page schema.
        if not item.get('teamName') and not item.get('name') and isinstance(item.get('team'),str):
            item = dict(item,teamName=item['team'])
        try:
            a = date.fromisoformat(item['startDate'][:10]).isoformat()
            # A future move cannot invalidate an earlier, closed appointment.
            if a>observed[:10] and item.get('active') is False:continue
            b = date.fromisoformat((item.get('endDate') or observed)[:10]).isoformat()
            if b<a or not item.get('teamId'):
                return []
            spells.append((a,b,item))
        except (ValueError,TypeError,KeyError):
            return []
    result = []
    for a,b,row in spells:
        cid = row['teamId']
        if (cid not in CLUBS or str(row.get('participantId'))!=native or row.get('teamGender')!='male'
                or row.get('hasUncertainData') is not False or b>observed[:10]
                or row.get('active') is not (not bool(row.get('endDate')))):
            continue
        others = [(s,e,r) for s,e,r in spells if r is not row and s<=b and e>=a and r.get('teamId')!=cid]
        if not row.get('endDate') and primary is not None:
            # The current profile may point at the club's own reserve side.
            if str(primary.get('teamId',primary.get('id')))!=str(cid):
                if (not primary.get('teamId') or primary.get('onLoan') or
                        not reserve_name(row,primary,cid)):
                    continue
        if not others and not primary:continue
        # One dated first-team appearance can corroborate only its own day.
        if any(row.get(k) for k in ('onLoan','isLoan','loan','isOnLoan')) or 'loan' in str(row.get('transferType')).lower():continue
        positives = sorted({d for d,c,m in anchors if c==cid and a<d<b})
        # Disallow bridging an intervening external tenure or a loan return.
        for d in sorted(set(positives)|national):
            if not a<d<b:
                continue
            left = max((x for x in positives if x<=d),default=None)
            right = min((x for x in positives if x>=d),default=None)
            if (not left and right and d in national and primary and
                str(primary.get('teamId'))==str(cid) and row.get('active') and
                others and all(e<d and internal_spell(row,r,cid) for s,e,r in others)):
                # The explicit, uninterrupted senior entry covers this day.
                # Earlier completed reserve entries do not end it.
                left=d
            if not left or not right or any(left<=t<=right and c!=cid for t,c,m in anchors):
                continue
            if any(s<=right and e>=left and not internal_spell(row,r,cid) for s,e,r in others):
                continue
            refs = sorted({m for t,c,m in anchors if c==cid and t in (left,right)})
            result.append([cid,d,plus(d,1),refs])
    return result


def dated_anchors(db):
    anchors,national = defaultdict(list),defaultdict(set)
    for p,d,c,m in db.execute("""SELECT p.player_id,m.local_date,p.club_id,m.match_id
                FROM player_match_minutes p JOIN matches m USING(match_id)
                WHERE p.minutes>0 AND p.participation_status IN ('STARTER','SUBSTITUTE_USED')
                AND m.match_state='COMPLETED' AND p.club_id IN (m.home_id,m.away_id)
                AND m.local_date IS NOT NULL ORDER BY m.local_date,m.match_id"""):
        anchors[str(p)].append((d,c,m))
    for p,d in db.execute("""SELECT a.player_id,m.madrid_date FROM international_appearances a
                JOIN international_matches m USING(match_id) WHERE a.minutes>0 AND m.madrid_date IS NOT NULL"""):
        national[str(p)].add(d)
    return anchors,national


def senior_fields(raw):
    from squad_pipeline.identity_sources import next_data
    data=next_data(raw.decode())['data']
    return {k:data.get(k) for k in ('id','name','gender','isCoach','primaryTeam','careerHistory')}


def return_days(rows, native, national, anchors, known):
    """Only the explicitly dated first day back, after a contiguous confirmed loan."""
    from .view import plus
    for r in rows:
        if (transfer_kind(r) != 'RETURN' or str(r.get('participantId')) != native
                or r.get('hasUncertainData') is not False or r.get('teamGender')!='male'):
            continue
        day=(r.get('startDate') or '')[:10]
        club=r.get('teamId')
        if day not in national or not any(c==club and lo==plus(day,1) and role=='FIRST_TEAM'
                                         for c,lo,hi,role in known):
            continue
        prior=[x for x in rows if x.get('endDate') and x['endDate'][:10]==plus(day,-1)]
        if len(prior)!=1:
            continue
        loan=prior[0]
        if (not loan.get('teamId') or loan['teamId']==club or transfer_kind(loan)!='LOAN_IN'
                or loan.get('teamGender')!='male' or str(loan.get('participantId'))!=native
                or loan.get('hasUncertainData') is not False or not loan.get('startDate')
                or loan['startDate'][:10]>=day or any(d==day and c!=club for d,c,_ in anchors)):
            continue
        if any(x is not r and (x.get('startDate') or '')[:10]<=day
               <=(x.get('endDate') or '9999-12-31')[:10] for x in rows):
            continue
        yield [club,day,plus(day,1),[]]


def restate_returns(inputs, player, token, rows, known, *, native, observed=None):
    """Replace only exact legacy loan-in projections of documented returns.

    An external loan can end the parent interval early. No return date is
    inferred at the end of that loan. Preserve other origins and day anchors.
    """
    from .view import plus
    changes = []
    for row in rows:
        if (transfer_kind(row) != 'RETURN' or not row.get('startDate')
                or row.get('hasUncertainData') is not False
                or str(row.get('participantId')) != str(native)):
            continue
        try:
            club = int(row['teamId'])
            # An active return has no contractual end. Match only the
            # original projection through this capture, never today's date.
            end = row.get('endDate')
            if not end:
                if not observed or not row.get('active'):
                    continue
                end = observed
            start, end = plus(row['startDate'],1), plus(end,0)
        except (KeyError, ValueError, TypeError):
            continue
        valid = [x for x in known if x[0] == club and x[1] == start and x[2] <= end
                 and x[3] == 'FIRST_TEAM']
        if len(valid) != 1:
            continue
        old = [club,start,end,'LOAN_IN',token]
        new = [*valid[0],token]
        touched = False
        for key in ('management','external'):
            group = inputs.get(key,{}).get(player,[])
            if old in group:
                group[:] = [x for x in group if x != old]
                if new not in group:
                    group.append(new)
                touched = True
        stale = [club,int(player),start,end,token,'LOAN_IN']
        group = inputs.get('spells',[])
        if stale in group:
            group[:] = [x for x in group if x != stale]
            amended = [club,int(player),start,new[2],token,new[3]]
            if amended not in group:
                group.append(amended)
            touched = True
        if touched:
            changes.append([player,old,new])
    return changes


def refresh_days(db,inputs,fields):
    """Re-evaluate senior evidence after new fixtures. An appearance alone cannot grant a period."""
    from squad_pipeline.six_club_validation import CLUBS
    versions=inputs.get('inventory',{}).get('profiles',{})
    if not versions:return []
    anchors,national=dated_anchors(db)
    verified=defaultdict(set)
    for n,p in db.execute("SELECT provider_player_id,player_id FROM verified_identity_links WHERE provider='FotMob'"):
        verified[str(n)].add(str(p))
    spells=inputs.setdefault('spells',[])
    covered=defaultdict(list)
    for c,p,a,b,t,*_ in spells:
        covered[str(p)].append((c,a,b))
    changed=[]
    for url,(observed,_,pid,t) in sorted(versions.items()):
        p=str(pid)
        if (not re.fullmatch(r'https://www\.fotmob\.com/players/[1-9]\d*',url)
                or not observed or t not in fields.paths or inputs['captures'].get(url)!=t):continue
        native=url.rsplit('/',1)[1]
        scoped=[r for r in inputs.get('_club_identity',{}).values()
                if r['player']==p and r.get('native')==native]
        if verified[native]!={p} and (verified[native] or not scoped):continue
        def missing(cid,day):
            return not any(c==cid and a<=day<b for c,a,b in covered[p])
        unresolved = (any(missing(c,d) for d,c,m in anchors[p]) or
                      any(not any(a<=d<b for c,a,b in covered[p]) for d in national[p]))
        retained_loan = any(str(pid) == p and token == t and status == ['LOAN_IN']
                            for _,pid,_,_,token,*status in spells)
        if not unresolved and not (verified[native] and (anchors[p] or retained_loan)):
            continue
        try:
            data=fields.read('senior-fields',t,senior_fields)
            if str(data['id'])!=native or data['isCoach'] or data['gender']!='male':continue
            rows=data['careerHistory']['careerItems']['senior']['teamEntries']
            known=periods(data,native,observed,CLUBS,anchors=anchors[p] if verified[native] else ())
            primary=data.get('primaryTeam') or {}
            days=senior_days(rows,native,observed,anchors[p],national[p],primary)
            if verified[native]:
                days.extend(return_days(rows,native,national[p],anchors[p],known))
            if not verified[native]:
                # A match-specific cross-source identity is valid only on
                # the corroborated day, inside a dated senior registration.
                from .identity import exact
                from .view import plus
                for claim in scoped:
                    c,d=claim['club'],claim['day']
                    if not data.get('name'):continue
                    allowed=claim.get('spellings',[exact(claim['label'])])
                    if exact(data['name']) not in {tuple(label) for label in allowed}:continue
                    status={s for club,a,b,s in known if c==club and a<=d<b}
                    # A documented internal overlap can prove this exact
                    # first-team game, never an intervening national date.
                    if not status and any(c==club and a==d and claim['match'] in games
                                          for club,a,_,games in days):
                        status.add('FIRST_TEAM')
                    if len(status)!=1 or not missing(c,d):continue
                    row=[c,int(p),d,plus(d,1),t,status.pop()]
                    spells.append(row)
                    covered[p].append((c,d,plus(d,1)))
                    refs=[claim['match'],claim['token'],claim['locator']]
                    if 'anchor' in claim:refs.append(claim['anchor'])
                    changed.append([row,refs])
                continue
        except (KeyError,ValueError,TypeError,AttributeError):continue
        amended = restate_returns(inputs,p,t,rows,known,native=native,observed=observed)
        if amended:
            inputs.setdefault('_return_restatements',[]).extend(amended)
            covered[p]=[(c,a,b) for c,pid,a,b,*_ in spells if str(pid)==p]
        for c,a,b,status in known:
            if a>='2026-07-01' or b<='2024-07-01':continue
            inside = {d for d,cid,m in anchors[p] if c==cid and a<=d<b}
            # Earlier projections can consist of isolated match days even
            # when the same edition explicitly contains a continuous spell.
            wider = (len(inside)>=2 and not any(cid==c and lo<=a and b<=hi
                                                for cid,lo,hi in covered[p]))
            if not wider and not any(a<=day<b and missing(c,day) for day in national[p]|inside):continue
            row=[c,int(p),a,b,t,status]
            if row in spells:continue
            spells.append(row)
            covered[p].append((c,a,b))
            changed.append([row,[]])
        for c,a,b,refs in days:
            if '2024-07-01'<=a<'2026-07-01' and missing(c,a):
                row=[c,int(p),a,b,t,'FIRST_TEAM']
                spells.append(row)
                covered[p].append((c,a,b))
                changed.append([row,refs])
    return changed


def profiles(db,supplemental=None,history_pages=None):
    import base64
    import gzip
    import hashlib
    import json
    from squad_pipeline.identity_sources import next_data
    from squad_pipeline.six_club_validation import CLUBS
    records = {}
    for path in sorted((ROOT/'.cloud').rglob('senior-directory.json')):
        if not path.is_symlink():
            for key,r in json.loads(path.read_bytes()).items():
                if r.get('status')=='FOUND' and str(r.get('observed'))>=str(records.get(key,{}).get('observed','')):
                    records[key] = r
    links = {str(n):p for n,p in db.execute("SELECT provider_player_id,player_id FROM verified_identity_links WHERE provider='FotMob'")}
    links.update({v['native']:int(p) for p,v in (supplemental or {}).items()})
    spells,review,careers = [],[],{}
    anchors,national=dated_anchors(db)
    diagnostics,external = {},{}
    for k,rec in records.items():
        try:
            native = str(rec['task']['native'])
            if (not native.isdigit() or str(links.get(native))!=str(k)
                    or not re.fullmatch(r'https://www\.fotmob\.com/players/'+native+r'(?:/[A-Za-z0-9-]+)?/?',rec['url'])):
                continue
            raw = gzip.decompress(base64.b64decode(rec['body'],validate=True))
            if hashlib.sha256(raw).hexdigest()!=rec['sha256']:
                raise RuntimeError('PROFILE_HASH')
            data = next_data(raw.decode())['data']
            try:
                careers[str(k)] = national_rows(raw,native,k,rec)
            except (ValueError,KeyError,TypeError,AttributeError,IndexError) as error:
                review.append([str(k),'international:'+str(error)[:72]])
            history = periods(data,native,rec['observed'],None)
            valid = [x for x in history if x[0] in CLUBS]
            for c,a,b,status in valid:
                if a<'2026-07-01' and b>'2024-07-01':
                    spells.append([c,int(k),a,b,rec['sha256'],status])
            senior = data['careerHistory']['careerItems']['senior']['teamEntries']
            external[str(k)] = [[c,a,b,kind,rec['sha256']] for c,a,b,kind in history
                              if c not in CLUBS and a<'2026-07-01' and b>'2024-07-01']
            need = [(d,c,m) for d,c,m in anchors[k] if not any(cid==c and a<=d<b for cid,a,b,_ in valid)]
            if need and str(data.get('id'))==native and data.get('gender')=='male' and not data.get('isCoach'):
                details = dict(source=rec['sha256'],uncovered=len(need),anchors=[],entries=[
                    {key:r.get(key) for key in ('teamId','teamName','team','name','teamGender','active','hasUncertainData',
                    'startDate','endDate','transferType','loan','isLoan','isOnLoan','onLoan')} for r in senior])
                diagnostics[k] = details
                allowed = [r for r in senior if r.get('endDate') or
                     str((data.get('primaryTeam') or {}).get('teamId',(data.get('primaryTeam') or {}).get('id')))==str(r.get('teamId'))]
                if len(allowed)==len(senior):
                    for c,a,b,refs in senior_days(senior,native,rec['observed'],anchors[k],national[k]):
                        if a<'2026-07-01' and b>'2024-07-01' and not any(cid==c and lo<=a<hi for cid,lo,hi,_ in valid):
                            spells.append([c,int(k),a,b,rec['sha256'],'FIRST_TEAM'])
                            details['anchors'].append([c,a,refs])
        except (ValueError,KeyError,TypeError,AttributeError,OSError) as exc:
            review.append([str(k),str(exc)[:80]])
    from .history import merge
    merge(careers,history_pages or {})
    return dict(spells=spells,captures=len(records),review=review,covered=sorted(records),careers=careers,
                snapshot_links=supplemental or {},senior_review=diagnostics,external=external)


def detail_zones(detail,zones):
    # Full venue disambiguation. Never resolve a homonymous city on its own.
    names = detail.get('labels',{}).get('Venue',[])
    if len(names)!=1:
        return zones
    scoped = {'Geodis Park, Nashville':'America/Chicago','PayPal Park, San Jose':'America/Los_Angeles',
              'City Ground':'Europe/London','Independence Park, Kingston':'America/Jamaica',
              'Toyota Stadium, Aichi':'Asia/Tokyo','Yongin Mireu Stadium, Yongin':'Asia/Seoul',
              'Olympic City Stadium, Tashkent':'Asia/Tashkent','Al Bayt Stadium, Al Khor':'Asia/Qatar',
              'Allegiant Stadium, Las Vegas':'America/Los_Angeles',
              'MetLife Stadium, East Rutherford NJ':'America/New_York',
              'Prince Moulay Abdellah Stadium, Rabat':'Africa/Casablanca',
              'Estadi Ciutat de València, València':'Europe/Madrid',
              'Red Bull Arena, Leipzig':'Europe/Berlin',
              'Tüpraş Stadium, Istanbul':'Europe/Istanbul',
              'Stadiumi Fadil Vokrri, Pristina':'Europe/Belgrade',
              'RheinEnergieStadion, Cologne':'Europe/Berlin',
              'Lower.com Field, Columbus':'America/New_York','Q2 Stadium, Austin':'America/Chicago',
              'Estadio Nacional Julio Martínez Prádanos, Santiago':'America/Santiago',
              'Estadio Cuauhtemoc, Puebla':'America/Mexico_City','Nature Energy Park, Odense':'Europe/Copenhagen',
              'Saitama Stadium, Saitama':'Asia/Tokyo','Saitama Stadium 2002, Saitama':'Asia/Tokyo',
              'Panasonic Stadium Suita, Suita':'Asia/Tokyo','Xiamen Egret Stadium, Xiamen':'Asia/Shanghai',
              'Bahrain National Stadium, Riffa':'Asia/Bahrain',
              'Mercedes-Benz Stadium, Atlanta GA':'America/New_York',
              'Sports Illustrated Stadium, Harrison NJ':'America/New_York',
              'Gürsel Aksel Stadium, Izmir':'Europe/Istanbul',
              'Samsun 19 Mayıs Stadium, Tekkeköy':'Europe/Istanbul',
              'RHG Enertürk Enerji Stadium, Kayseri':'Europe/Istanbul',
              'Rams Park, Istanbul':'Europe/Istanbul',
              'Chobani Stadium, Istanbul':'Europe/Istanbul',
              'Atatürk Spor Kompleksi Matli Stadyumu, Bursa':'Europe/Istanbul',
              'Kenan Stadium, Chapel Hill':'America/New_York',
              'Inter Miami CF Stadium, Fort Lauderdale':'America/New_York',
              'Arena Kombëtare, Tirana':'Europe/Tirane',
              'Hisor Central Stadium, Hisor':'Asia/Dushanbe',
              'SoFi Stadium, Inglewood CA':'America/Los_Angeles',
              'Lumen Field, Seattle WA':'America/Los_Angeles',
              'Estadi de la FAF, Encamp':'Europe/Andorra',
              'Estadio Más Monumental, Buenos Aires':'America/Argentina/Buenos_Aires',
              'TQL Stadium, Cincinnati':'America/New_York',
              'Chase Stadium, Fort Lauderdale FL':'America/New_York',
              'Pratt and Whitney Stadium, East Hartford':'America/New_York',
              'Subaru Park, Chester PA':'America/New_York',
              'Stade Olympique Alassane Ouattara, Ebimpé':'Africa/Abidjan',
              'Bingu National Stadium, Lilongwe':'Africa/Blantyre',
              "Ben M'Hamed El Abdi Stadium, El Jadida":'Africa/Casablanca',
              'Hammadi Agrebi Stadium, Radès':'Africa/Tunis',
              'Stade El Bachir, Mohammédia':'Africa/Casablanca',
              "Grand Stade d'Al Hoceima, Al Hoceima":'Africa/Casablanca',
              'Karaiskakis Stadium, Piraeus':'Europe/Athens',
              'Fuladshahr Stadium, Fuladshahr':'Asia/Tehran',
              'Hazza bin Zayed Stadium, Al Ain':'Asia/Dubai'}
    # A full stadium label identifies the venue, including when city spellings
    # vary. Do not add ambiguous bare city names to the global timezone table.
    scoped.update({
        'Stadion Śląski, Chorzów':'Europe/Warsaw','Stadion Poznań, Poznań':'Europe/Warsaw',
        'St Jakob Park, Basel':'Europe/Zurich','Kybunpark, St Gallen':'Europe/Zurich',
        'Saputo Stadium, Montréal':'America/Toronto','Swansea.com Stadium':'Europe/London',
        'Stadium MK, Milton Keynes':'Europe/London','Volksparkstadion, Hamburg':'Europe/Berlin',
        'Europa-Park Stadion, Freiburg':'Europe/Berlin','Deutsche Bank Park, Frankfurt':'Europe/Berlin',
        'Rhein-Neckar-Arena, Sinsheim':'Europe/Berlin','Estadio Mestalla, Valencia':'Europe/Madrid',
        'Estadio de la Cerámica, Villarreal':'Europe/Madrid','Estadio Riazor, La Coruña':'Europe/Madrid',
        'Estadio Nuevo Arcángel, Córdoba':'Europe/Madrid','Heliodoro Rodriguez Lopez, Santa Cruz':'Atlantic/Canary',
        'Pankritio Stadium, Heraklion':'Europe/Athens','Ramaz Shengelia Stadium, Kutaisi':'Asia/Tbilisi',
        'Huntington Bank Field, Cleveland OH':'America/New_York',
        'Camping World Stadium, Orlando':'America/New_York','Snapdragon Stadium, San Diego CA':'America/Los_Angeles',
        'Oakland-Alameda County Coliseum, Oakland':'America/Los_Angeles','Toyota Field, San Antonio':'America/Chicago',
        'South Field, Provo, Utah':'America/Denver','ScottsMiracle-Gro Field, Columbus':'America/New_York',
        'Estadio Corona, Torreón':'America/Monterrey',
        'Arena Fonte Nova, Salvador':'America/Bahia','Estádio Couto Pereira, Curitiba':'America/Sao_Paulo',
        'Hocine Aït Ahmed Stadium, Tizi Ouzou':'Africa/Algiers','Mohamed Hamlaoui Stadium, Constantine':'Africa/Algiers',
        'Levy Mwanawasa Stadium, Ndola':'Africa/Lusaka','Obed Itani Chilume Stadium, Francistown':'Africa/Gaborone'})
    import unicodedata
    def folded(s):
        return ' '.join(''.join(c for c in unicodedata.normalize('NFD',s.casefold())
                                 if not unicodedata.combining(c)).split())
    name=names[0]
    if not isinstance(name,str):return zones
    matches={z for label,z in scoped.items() if folded(label)==folded(name)}
    if len(matches)!=1:return zones
    city,zone=name.split(', ')[-1],matches.pop()
    return {**zones,city:zone if zones.get(city,zone)==zone else None}


def venue_map():
    from zoneinfo import available_timezones
    labels = defaultdict(set)
    available = available_timezones()
    for key in available:
        if key.split('/')[0] in ('Europe','America','Asia','Africa','Australia','Pacific','Atlantic'):
            labels[key.split('/')[-1].replace('_',' ')].add(key)
    values = {city:next(iter(z)) for city,z in labels.items() if len(z)==1}
    additional = {
        'America/Guayaquil':['Quito','Guayaquil'],
        'Europe/Warsaw':['Wrocław','Kraków'],'Europe/Stockholm':['Solna','Gothenburg'],'Europe/Vilnius':['Kaunas'],
        'America/Denver':['Salt Lake City'],'America/Bogota':['Bogotá'],
        'Asia/Tbilisi':['Batumi'],'Africa/Dakar':['Diamniadio'],
        'Europe/London':['Glasgow','Wembley Stadium','Emirates Stadium','Villa Park','Cardiff City Stadium'],
        'Europe/Rome':['Milan','Udine','Reggio Emilia','Bergamo'],
        'Europe/Lisbon':['Porto','Faro-Loulé'],
        'Europe/Zagreb':['Split','Osijek','Varaždin','Rijeka'],
        'Europe/Madrid':['Barcelona','Murcia','Elche','Valladolid','Seville'],
        'Europe/Zurich':['Geneva'],'Europe/Brussels':['Leuven','Genk','Anderlecht','Gent','Liège'],
        'Europe/Amsterdam':['Eindhoven','Groningen','Rotterdam'],
        'Europe/Paris':['Décines-Charpieu','Nantes','Lille'],
        'Europe/Berlin':['Munich','Dortmund','Düsseldorf','Stuttgart','Mainz'],
        'Europe/Vienna':['Linz','Salzburg'],'Europe/Budapest':['Debrecen','Zalaegerszeg'],'Europe/Istanbul':['Konya','Izmit'],
        'Europe/Sarajevo':['Zenica'],'Europe/Malta':["Ta'Qali"],'Europe/Chisinau':['Chișinău'],
        'Asia/Seoul':['Goyang','Suwon'],'Asia/Baghdad':['Basra'],'Asia/Almaty':['Astana'],
        'America/New_York':['Landover','East Rutherford NJ','Charlotte NC','Tampa FL','Orlando FL','Foxborough MA','Philadelphia PA','Miami Gardens FL'],
        'America/Chicago':['St Louis','Minneapolis','Houston TX'],'America/Sao_Paulo':['São Paulo','Brasilia'],
        'America/Asuncion':['Asunción'],'America/Argentina/Buenos_Aires':['Buenos Aires'],'America/Caracas':['Maturín'],'Africa/Casablanca':['Berkane','Fès','Tangiers','Tangier','Marrakech','Fez'],'Atlantic/Reykjavik':['Reykjavík']}
    for zone,cities in additional.items():
        if zone in available:
            values.update({city:zone for city in cities})
    for name in ('Cordoba','Santa Cruz','Santiago','Freiburg'):
        values.pop(name,None)
    return values


def profile_work(service,work,prior,history,tasks,registry,careers,paths,done,links):
    from .history import demands,walk,merge
    from squad_pipeline.international_store import digest
    pages=history.setdefault('pages',{})
    records=history.setdefault('profile_records',{})
    active={k:v for k,v in tasks.items() if v['kind'] in ('management','history')}
    # Any dated unmet need may use a retained player page. This does not
    # authorize an online request outside the original profile tasks.
    eligible=tasks if prior.get('inventory') and prior.get('offline') else active
    natives=defaultdict(set)
    for provider,native,people in registry['index']['native']:
        if provider=='FotMob' and len(people)==1 and native.isdigit():
            natives[people[0]].add(native)
    for name,task in active.items():
        pid=task['key']
        spans=careers.get(pid,[])
        for span in spans:
            task['routes'].append(['career/'+pid,'INDEX','FOUND',span['source']])
        for club,person,a,b,source,role in prior.get('spells',[]):
            if str(person)==pid and any(a<hi and lo<b for r in task['targets'] for lo,hi in r[4]):
                task['routes'].append(['management/'+str(club),'INDEX',role,source])
        if spans:
            records[pid]=dict(status='FOUND',sha256=spans[0]['source'],dependencies=digest(spans),
                              paths=[x['path'] for x in spans])
    for target in demands(eligible,pages,natives):
        pid=target['player']
        url='https://www.fotmob.com/players/'+target['native']
        names=[name for name,t in eligible.items() if any(x[1]==pid for x in t['targets'])]
        links[url].update(names)
        previous=pages.get(pid,{})
        inv=prior.get('inventory',{})
        alternatives={}
        for other in inv.get('alternates',{}).get(url,[]):
            if other not in paths or not inv['observed'].get(other):continue
            record=dict(sha256=other,url=url,observed=inv['observed'][other])
            try:
                rows=prior['_fields'].read('alternate-profile',other,national_rows,target['native'],pid,record)
                alternatives[other]=rows
                if other not in previous.get('alternates',{}):merge(careers,{pid:dict(careers=rows)})
                outcome='REUSED' if rows else 'NO_SENIOR_PERIOD'
            except (KeyError,ValueError,IndexError,TypeError) as exc:outcome='REVIEW:'+str(exc)[:60]
            for name in names:tasks[name]['routes'].append([url,'ARCHIVE',outcome,other])
        token=prior.get('captures',{}).get(url)
        if prior.get('offline') and token not in paths and not previous.get('captures'):
            done[url]=dict(url=url,status='NOT_LOADED',action='MISS',demands=names)
            continue
        # A different interval or identity can reuse a page without opening the raw body.
        versions=prior.get('inventory',{}).get('profiles',{})
        from .adapters import revision
        stamp=digest([revision(walk),token,versions.get(url),target['native'],pid,
                      [(a,prior.get('captures',{}).get(a)) for a in [r['cursor'] for r in previous.get('pages',[]) if r.get('cursor')]]])
        if prior.get('offline') and previous.get('binding')==stamp and (previous['target']['start']<=target['start'] or not any(a and a in prior['captures'] for a in [r.get('cursor') for r in previous.get('pages',[])])):
            if previous['state']=='WINDOW_REACHED' and previous['target']['start']>target['start']:
                previous.update(state='PARTIAL',errors=['MISSING_PAGE'])
            done[url]=dict(url=url,status=previous['state'],action='REUSE',sha256=token,demands=names)
            continue
        report=walk(service,target,work/'player-history',online=not prior.get('offline'),
                    prior=previous or None,archive=(prior.get('captures',{}),paths,versions))
        report['binding']=digest([revision(walk),token,versions.get(url),target['native'],pid,
            [(a,prior.get('captures',{}).get(a)) for a in [r['cursor'] for r in report.get('pages',[]) if r.get('cursor')]]])
        if '_fields' in prior and token:
            prior['_fields'].trace.append(['history',token,report['binding'],'READ'])
        report['alternates']=alternatives
        pages[pid]=report
        if report.get('careers'):
            merge(careers,{pid:report})
        done[url]=dict(url=url,status=report['state'],action='CACHE' if token else 'REQUEST',
                       sha256=token or report.get('captures',{}).get(url,{}).get('content_sha256'),demands=names)


def profile_links(source, paths, fields=None):
    from ops.cloud.historical_discovery import biographies
    from .facts import cross_source
    links=cross_source(source['anchors'])+source.get('verified_ids',[])
    from .adapters import revision
    from squad_pipeline.international_store import digest
    for p in source['profiles']:
        t=p['sha256']
        if t not in paths:continue
        key=digest([revision(biographies),p])
        cache=fields.cache if fields else {}
        if fields:fields.trace.append(['biography',t,key,'READ' if key not in cache else 'REUSE'])
        if key not in cache:cache[key]=biographies(dict(profiles=[p],objects={t:paths[t].read_bytes()}))
        links.extend(cache[key])
    return links


def national_rows(raw,native,pid,record,pages=()):
    from .history import join
    from squad_pipeline.identity_sources import next_data
    from squad_pipeline.international_discovery import level
    from datetime import date
    d = next_data(raw.decode())['data']
    if str(d.get('id'))!=native or d.get('gender')!='male' or d.get('isCoach'):
        return []
    timeline = []
    through = date.fromisoformat(record['observed'][:10]).isoformat()
    rows=[]
    for meta,label,group in [(record,'recentMatches',d.get('recentMatches')),
                             (record,'initialMatchesPage.matches',(d.get('initialMatchesPage') or {}).get('matches')),
                             *((meta,'matches',group) for meta,group in pages)]:
        rows.extend((meta,label+'['+str(i)+']',r) for i,r in enumerate(group or []) if isinstance(r,dict))
    section = (d.get('careerHistory',{}).get('careerItems',{}).get('national team') or {})
    for i,t in enumerate(section.get('teamEntries') or []):
        if (str(t.get('participantId'))!=native or not t.get('teamId') or not t.get('team')
                or not t.get('startDate') or t.get('hasUncertainData') or t.get('teamGender','male')!='male'):
            continue
        try:
            lo = date.fromisoformat(t['startDate'][:10]).isoformat()
            hi = date.fromisoformat(t['endDate'][:10]).isoformat() if t.get('endDate') else through
        except (ValueError,TypeError):
            continue
        if lo>hi or hi<'2024-07-01' or lo>='2026-07-01':
            continue
        item = dict(pid=str(pid),native=native,roster_name=d.get('name'),team=t['team'],team_id=str(t['teamId']),
                    lo=lo,hi=min(hi,through),source=record['sha256'],path='national team/teamEntries/'+str(i),games=[])
        for meta,path,m in rows:
            if str(m.get('teamId'))!=item['team_id'] or not m.get('id'):
                continue
            stamp = (m.get('matchDate') or {}).get('utcTime') if isinstance(m.get('matchDate'),dict) else None
            if not isinstance(stamp,str) or not '2024-06-30'<=stamp[:10]<'2026-07-01':
                continue
            name = m.get('opponentTeamName')
            if not name or not isinstance(m.get('isHomeTeam'),bool):
                continue
            game = dict(provider_match_id=str(m['id']),kickoff=stamp,opponent=name,
                        result={k:m.get(k) for k in ('homeScore','awayScore','teamName','leagueName','matchPageUrl')},
                        level=level(t['team']),
                        home=m['isHomeTeam'],minutes=m.get('minutesPlayed'),opponent_id=str(m.get('opponentTeamId') or ''),
                        competition=str(m.get('leagueId') or ''),played=m.get('playedInMatch'),url=meta.get('url'),
                        page_sha256=meta['sha256'],path=path)
            if game not in item['games']:
                item['games'].append(game)
        item['games']=join(item['games'])
        timeline.append(item)
    return timeline
