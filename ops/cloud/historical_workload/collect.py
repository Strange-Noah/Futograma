"""Use the same bounded HTTP transport for live, previously unseen public links."""
from collections import Counter, defaultdict
import re
import time
from ops.cloud.historical_collection import HistoricalService
from ops.cloud.historical_reviewed_sources import approved_url
from ops.cloud.historical_squad_material import SKY, sky_request
from squad_pipeline.cloud.quality import sha
from squad_pipeline.core import ROOT
from squad_pipeline.live_parse import canon
from squad_pipeline.source_interface import EvidenceStore, SourceRequest


def catalogue_tasks(db,matrix,queue):
    from ops.cloud import historical_catalogue as cat
    sources = cat.index([ROOT/'.cloud'])
    details = cat.retained_details(ROOT/'.cloud')
    active = {str(k) for _,_,(kind,k),_ in queue if kind in ('minutes','lineup')}
    diffs,urls,review = {},{},{}
    for row in matrix['units']:
        if row['data_accepted']:
            continue
        unit = str(row['club_id'])+':'+row['unit']
        try:
            d = cat.compare(db,row,sources)
            review[unit] = dict(missing=len(d['missing_from_candidate']),held=d['unverified'],bound=len(d['bound']),season_complete=d['season_complete'])
            for item in d['missing_from_candidate']:
                mid = 'catalogue:'+str(item['fixture']['provider_match_id'])
                urls[item['fixture']['url']] = mid
                queue.append([1,1,['lineup',mid],[[unit,None,99,1,item['fixture']['kickoff'][:10],item['source']['sha256']]]])
            for item in d['bound']:
                if str(item['match']) in active:
                    urls[item['fixture']['url']] = str(item['match'])
                    d['missing_from_candidate'].append(item)
            diffs[unit] = d
        except (KeyError,TypeError,ValueError,IndexError,AttributeError) as exc:
            review[unit] = dict(reason=str(exc)[:120])
    return {req.target_url:(req,items,urls[req.target_url]) for req,items in cat.gap_routes(diffs)},details,review


def personal_targets(views,careers):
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
                    if not (spell['lo']<=day<=spell['hi'] and any(a<=day<b and kind in ('FIRST_TEAM','UNKNOWN')
                            for a,b,kind,*_ in x['periods'])):
                        continue
                    if any(r[0]==day and r[1]=='N' and r[3] is not None for r in x['included']+x['unattributed']+x['supplementary']):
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
    group = team_labels(label)
    for name in ('Turkey','Korea Republic','Burkina Faso','Czech Republic','Venezuela'):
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


def collect(db, base, history, refs, stock, work, prior, queue, careers, previous, matrix=None):
    from ops.cloud import historical_national as national
    from squad_pipeline.international_store import digest
    if 'transport' in prior and prior['transport']=='ARCHIVE_ONLY':
        from ops.cloud.historical_material_index import select_material
        return select_material(base,refs,stock,queue,prior)
    saved = dict(history.get('refs',{}))
    refs.update(saved)
    service = HistoricalService(EvidenceStore(work/'workload-sources'),'historical-workload',
                {'www.11v11.com','www.skysports.com','www.fotmob.com'},max_calls=240,max_bytes=32000000)
    state = dict(prior,origin_holds={**prior.get('origin_holds',{}),**history.get('holds',{})})
    service.configure(state,sha(ROOT/'squad_pipeline/source_interface.py'),time.monotonic()+500)
    clubs,details,review = catalogue_tasks(db,matrix,queue) if matrix else ({},{},{})
    teams = {k:label for k,label in db.execute("SELECT team_key,display_name FROM football_teams WHERE team_type='NATIONAL' AND level='SENIOR'")}
    matches = {str(mid):(d,canon(teams[h]),canon(teams[a])) for mid,d,h,a in db.execute(
            'SELECT match_id,madrid_date,home_team_key,away_team_key FROM international_matches')
            if h in teams and a in teams}
    tasks,by_match,calendar = {},defaultdict(set),defaultdict(set)
    links,weights,targets = defaultdict(set),Counter(),defaultdict(set)
    for total,n,(kind,key),requests in queue:
        name = kind+':'+str(key)
        tasks[name] = dict(kind=kind,key=key,targets=requests,dependency=digest(['live-v3',kind,key,requests]),
                           routes=[],state='NO_SOURCE',weight=total+n)
        if kind in ('minutes','lineup'):
            by_match[str(key)].add(name)
        elif kind=='calendar':
            label = teams.get(key) or (key[7:] if key.startswith('career:') else None)
            if label:
                for req in requests:
                    year = int(req[0].split(':')[1][:4])+1
                    directory_name = directory_label(label)
                    calendar[canon(directory_name),year].add(name)
                    for url in national.routes(directory_name,year):
                        targets[url].add(directory_name)
                        links[url].add(name)
        elif kind in ('history','management'):
            tasks[name]['state'] = 'PROFILE_LOOKUP'
        else:
            raise ValueError('UNKNOWN_LIVE_TASK')
    personal = {}
    for key in list(by_match):
        if not re.fullmatch(r'fotmob:[1-9][0-9]*',key):
            continue
        native = key.split(':')[1]
        url = 'https://www.fotmob.com/match/'+native
        target = tasks['lineup:'+key]
        claims = [r[6] for r in target['targets']]
        personal[url] = claims
        links[url].add('lineup:'+key)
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
        dep = digest(sorted(tasks[n]['dependency'] for n in links[url]))
        # A changed rank does not refresh a missing provider page. Key the
        # HTTP result separately from per-player parsing and attribution.
        route = digest(['public-url-v1',url,sorted({tasks[n]['key'] for n in links[url]})])
        old = refs.get(url,{})
        if old.get('sha256') in stock[0]:
            r = dict(old,url=url,action='CACHE')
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
        done[url] = r
        return r
    def priority(url):
        return (-sum(tasks[n]['weight'] for n in links[url]),url)
    directories = {d['url']:d for d in base['directories']}
    directory_log = []
    for url in sorted(targets,key=priority):
        if len(targets[url])!=1 or approved_url(url)!='www.11v11.com':
            continue
        label, = targets[url]
        if url in directories and directories[url].get('match_links'):
            done[url] = dict(url=url,action='CACHE',status='INDEX',sha256=directories[url].get('sha256'))
            continue
        ref = get(url)
        path = stock[0].get(ref.get('sha256'))
        if path and sha(path)==ref['sha256']:
            try:
                items = national.match_links(path.read_bytes(),label,'2024-07-01','2026-07-01')
                directories[url] = dict(url=url,match_links=items,team=label,sha256=ref['sha256'])
                directory_log.append([url,'LINKS',len(items)])
            except (OSError,ValueError,KeyError,TypeError,IndexError) as exc:
                directory_log.append([url,str(exc)[:80],0])
    base['directories'] = list(directories.values())
    paired = defaultdict(set)
    for mid,value in matches.items():
        paired[value].add(mid)
    routes = set(clubs)|set(personal)
    for directory in directories.values():
        for item in directory.get('match_links',[]):
            url = item['url']
            if item.get('provider')!='11v11' or approved_url(url)!='www.11v11.com':
                continue
            a,b = map(canon,item['teams'])
            day = item['day']
            year = int(day[:4])+int(day[5:7]>='07')
            mids = paired[day,a,b]
            if len(mids)==1:
                links[url].update(by_match[next(iter(mids))])
            for n in calendar[a,year]|calendar[b,year]:
                if any(len(req)<5 or any(lo<=day<hi for lo,hi in req[4]) for req in tasks[n]['targets']):
                    links[url].add(n)
            if links[url]:
                routes.add(url)
    for mid,url in db.execute("""SELECT match_id,url FROM international_acquisition_queue WHERE provider='Sky'
                  UNION SELECT b.match_id,p.source_url FROM international_match_provider_ids b
                  JOIN persistent_source_evidence p USING(evidence_id) WHERE b.provider='Sky'"""):
        mid = str(mid)
        if mid in matches and by_match[mid] and url and SKY.fullmatch(url):
            links[url].update(by_match[mid])
            routes.add(url)
    candidates = {x['url']:x for x in base.get('club',[])}
    for url in sorted(routes,key=priority):
        r = get(url)
        if url in personal and r.get('sha256'):
            base.setdefault('personal',{})[url] = dict(claims=personal[url],sha256=r['sha256'])
        if url in clubs and r.get('sha256'):
            req,items,key = clubs[url]
            units = sorted({x['unit'] for x in items})
            candidates[url] = dict(url=url,unit=units[0],competition=str(items[0]['fixture']['competition_key']),
                result=dict(sha256=r['sha256'],directories=sorted({x['source']['sha256'] for x in items}),units=units))
    base['club'] = list(candidates.values())
    for url,r in done.items():
        for name in sorted(links[url]):
            tasks[name]['routes'].append([url,r.get('action'),r.get('status'),r.get('sha256')])
    return dict(refs=saved,calendar_batch=directory_log,holds=service.checkpoint(state,int(time.time())),ledger=ledger,
                calls=service.client.calls,bytes=service.bytes,waiting=len(deferred),tasks=tasks,catalogue=review,
                profile_records=history.get('profile_records',{}),pages=history.get('pages',{}),prior_actions=history.get('actions',{}).get('tasks',{}))


def periods(data,native,observed,targets):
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
        if (cid not in targets or str(r.get('participantId'))!=native or r.get('teamGender')!='male'
                or r.get('hasUncertainData') is not False):
            continue
        if not r.get('endDate'):
            primary = data.get('primaryTeam') or {}
            if not r.get('active') or str(primary.get('teamId',primary.get('id')))!=str(cid):
                continue
        loan = any(r.get(k) is True for k in ('onLoan','isLoan','loan','isOnLoan')) or 'loan' in str(r.get('transferType','')).lower()
        lo,hi = plus(a,1),b
        for s,e,other,_ in spells:
            if other!=cid and e>=lo and s<hi and not loan:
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


def senior_days(rows,native,observed,anchors,national):
    """Confirm individual days inside a documented senior spell with internal team overlap."""
    from datetime import date
    from .view import plus
    from ops.cloud.historical_membership import internal_spell
    from squad_pipeline.six_club_validation import CLUBS
    if not anchors:
        return []
    spells = []
    for item in rows:
        # Career feeds use team or teamName depending on the page schema.
        if not item.get('teamName') and not item.get('name') and isinstance(item.get('team'),str):
            item = dict(item,teamName=item['team'])
        try:
            a = date.fromisoformat(item['startDate'][:10]).isoformat()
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
        if not any(internal_spell(row,r,cid) for _,_,r in others):
            continue
        positives = sorted({d for d,c,m in anchors if c==cid and a<d<b})
        for d in sorted(set(positives)|national):
            if not a<d<b:
                continue
            left = max((x for x in positives if x<=d),default=None)
            right = min((x for x in positives if x>=d),default=None)
            if not left or not right or any(left<=t<=right and c!=cid for t,c,m in anchors):
                continue
            if any(s<=right and e>=left and not internal_spell(row,r,cid) for s,e,r in others):
                continue
            refs = sorted({m for t,c,m in anchors if c==cid and t in (left,right)})
            result.append([cid,d,plus(d,1),refs])
    return result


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
            valid = periods(data,native,rec['observed'],CLUBS)
            for c,a,b,status in valid:
                if a<'2026-07-01' and b>'2024-07-01':
                    spells.append([c,int(k),a,b,rec['sha256'],status])
            senior = data['careerHistory']['careerItems']['senior']['teamEntries']
            outside = {r.get('teamId') for r in senior if type(r.get('teamId')) is int
                       and r['teamId']>0 and r['teamId'] not in CLUBS}
            external[k] = [[c,a,b,kind,rec['sha256']] for c,a,b,kind in periods(data,native,rec['observed'],outside)
                           if a<'2026-07-01' and b>'2024-07-01']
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
    scoped = {'Lower.com Field, Columbus':'America/New_York','Q2 Stadium, Austin':'America/Chicago',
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
              'Karaiskakis Stadium, Piraeus':'Europe/Athens',
              'Fuladshahr Stadium, Fuladshahr':'Asia/Tehran',
              'Hazza bin Zayed Stadium, Al Ain':'Asia/Dubai'}
    name = names[0]
    if name not in scoped:
        return zones
    city,zone = name.split(', ')[-1],scoped[name]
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
        'Europe/Warsaw':['Wrocław'],'Europe/Stockholm':['Solna','Gothenburg'],'Europe/Vilnius':['Kaunas'],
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
        'Europe/Berlin':['Munich','Düsseldorf','Stuttgart','Mainz'],
        'Europe/Vienna':['Linz','Salzburg'],'Europe/Budapest':['Debrecen','Zalaegerszeg'],'Europe/Istanbul':['Konya'],
        'Europe/Sarajevo':['Zenica'],'Europe/Malta':["Ta'Qali"],'Europe/Chisinau':['Chișinău'],
        'Asia/Seoul':['Goyang','Suwon'],'Asia/Baghdad':['Basra'],'Asia/Almaty':['Astana'],
        'America/New_York':['Landover','East Rutherford NJ','Charlotte NC','Tampa FL','Orlando FL','Foxborough MA','Philadelphia PA','Miami Gardens FL'],
        'America/Chicago':['Houston TX'],'America/Sao_Paulo':['São Paulo','Brasilia'],
        'America/Argentina/Buenos_Aires':['Buenos Aires'],'America/Caracas':['Maturín'],'Africa/Casablanca':['Berkane','Fès'],'Atlantic/Reykjavik':['Reykjavík']}
    for zone,cities in additional.items():
        if zone in available:
            values.update({city:zone for city in cities})
    for name in ('Cordoba','Santa Cruz','Santiago','Freiburg'):
        values.pop(name,None)
    return values


def acquire_histories(db,store,work,source,previous,prior,history,covered,supplemental=None,archive=None):
    if prior.get('transport')=='ARCHIVE_ONLY':
        from ops.cloud.historical_discovery import biographies
        from .facts import cross_source
        return cross_source(source['anchors'])+source.get('verified_ids',[])+biographies(dict(profiles=source['profiles'],
            objects={p['sha256']:archive[p['sha256']].read_bytes() for p in source['profiles']}))
    """Resolve unknown dates from stored native IDs and signed profile captures."""
    from ops.cloud.historical_membership import registered_profiles
    from ops.cloud.historical_batch import write
    days = defaultdict(set)
    priority = Counter()
    visited = set(covered)
    for row in history.get('profile_records',{}).values():
        if row['status'] not in ('RETRY','FOUND') and row.get('dependency')==history['tasks'].get('management:'+str(row['task']['player']),{}).get('dependency',''):
            visited.add(str(row['task']['player']))
    natives = defaultdict(set)
    for native,pid in db.execute("SELECT provider_player_id,player_id FROM verified_identity_links WHERE provider='FotMob'"):
        if re.fullmatch(r'[1-9]\d*',str(native)):
            natives[str(pid)].add(str(native))
    for p,r in (supplemental or {}).items():
        natives[p].add(r['native'])
    for task in history['tasks'].values():
        if task['kind'] not in ('management','history'):
            continue
        k = task['key']
        if k in visited or len(natives[k])!=1:
            continue
        for req in task['targets']:
            if req[0]=='unmapped' and any(x['evidence']==req[5] and x['day']==req[4][0][0]
                    for x in history.get('low_frequency',[])):
                continue
            for a,b in req[4]:
                days[k].add(a)
            priority[k] += task['weight']
    tasks = {k:[dict(date=d) for d in sorted(days[k])] for k in sorted(days,key=lambda k:(-priority[k],k))}
    counters = dict(requested=len(tasks),calls=0,found=0,remaining=0)
    from .history import demands,walk
    pages=history.setdefault('pages',{})
    pending=demands(history['tasks'],pages,natives)
    if not tasks and not pending:
        return counters
    prior_roots={path.parent.parent for path in (archive or {}).values()
                 if path.parent.name=='bodies' and path.parent.parent.name=='career-captures'}
    service = HistoricalService(EvidenceStore(work/'career-captures',archives=prior_roots),'historical-senior',
                                {'www.fotmob.com','pub.fotmob.com'},max_calls=115,max_bytes=32000000)
    state = dict(prior,origin_holds=history.get('holds',{}))
    service.configure(state,sha(ROOT/'squad_pipeline/source_interface.py'),time.monotonic()+300)
    service.profile_limit = 114
    service.profile_bytes = service.max_bytes
    counters['pagination']=len(pending)
    for target in pending:
        if service.client.calls>=service.profile_limit or service.bytes>=service.profile_bytes:
            break
        old=pages.get(target['player'])
        if old and old.get('pages') and old['pages'][-1].get('cursor') and 'pub.fotmob.com' in service.holds:
            continue
        report=walk(service,target,work/'career-index',prior=old)
        pages[target['player']]=report
        if report['errors'] and report['errors'][-1].startswith('BUDGET_EXHAUSTED') and not service.holds:
            break
    folder = work/'career-material'
    folder.mkdir(exist_ok=True)
    try:
        records = registered_profiles(db,tasks,source.get('directory_archives',{}),store,folder,service)
    except (ValueError,OSError,KeyError,TypeError) as exc:
        counters['reason'] = str(exc)[:100]
        records = {}
    history['profile_deferred'] = sorted(tasks.keys()-records.keys())
    import base64,gzip
    for p in tasks:
        if p not in (supplemental or {}) or p in records or service.client.calls>=service.profile_limit:
            continue
        link = supplemental[p]
        native = link['native']
        days = [x['date'] for x in tasks[p]]
        url = 'https://www.fotmob.com/players/'+native
        task = dict(player=int(p),native=native,provider='FotMob',snapshot=link)
        req = SourceRequest('FotMob','player_history',url,'Verified historical roster identity',
            expected_ids={'player':native},context=dict(start=min(days),cutoff=max(days),include_club=True),
            policy='LIVE_ALLOWED')
        try:
            got = service.acquire(req)
            if got.outcome=='BUDGET_EXHAUSTED':
                break
            if got.outcome=='FOUND':
                artifact = got.artifact
                meta = artifact.metadata
                raw = service.store.read(artifact)
                records[p] = dict(task=task,status='FOUND',url=meta.get('returned_resource_url') or url,
                    observed=meta['response_timestamp'],sha256=artifact.content_sha256,origin='FROZEN_PROFILE',
                    body=base64.b64encode(gzip.compress(raw,mtime=0)).decode())
            else:
                retry = got.outcome in ('TEMPORARILY_FAILED','RATE_LIMITED')
                records[p] = dict(task=task,status='RETRY' if retry else 'EXHAUSTED',reason=got.outcome)
        except (ValueError,OSError,TypeError,KeyError) as exc:
            records[p] = dict(task=task,status='RETRY',reason=str(exc)[:80])
    found = {k:r for k,r in records.items() if r.get('status')=='FOUND'}
    if found:
        write(work/'senior-directory.json',found)
    for k,r in records.items():
        r['dependency'] = history['tasks'].get('management:'+str(k),history['tasks'].get('history:'+str(k),{})).get('dependency')
    history['profile_records'] = {**history.get('profile_records',{}),
        **{k:{f:v for f,v in r.items() if f!='body'} for k,r in records.items()}}
    history['holds'].update(service.checkpoint(state,int(time.time())))
    history['calls'] += service.client.calls
    history['bytes'] += service.bytes
    counters.update(calls=service.client.calls,found=len(found),remaining=len(tasks.keys()-records.keys()))
    return counters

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
                or not t.get('startDate') or t.get('hasUncertainData') or level(t['team'])!='SENIOR'):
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
                        home=m['isHomeTeam'],minutes=m.get('minutesPlayed'),opponent_id=str(m.get('opponentTeamId') or ''),
                        competition=str(m.get('leagueId') or ''),played=m.get('playedInMatch'),url=meta.get('url'),
                        page_sha256=meta['sha256'],path=path)
            if game not in item['games']:
                item['games'].append(game)
        item['games']=join(item['games'])
        timeline.append(item)
    return timeline
