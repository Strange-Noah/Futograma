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


def collect(db, base, history, refs, stock, work, prior, queue):
    saved = history.get('refs',{})
    refs.update(saved)
    service = HistoricalService(EvidenceStore(work/'workload-sources'),'historical-workload',
                {'www.11v11.com','www.skysports.com'},max_calls=240,max_bytes=32000000)
    state = dict(prior,origin_holds={**prior.get('origin_holds',{}),**history.get('holds',{})})
    service.configure(state,sha(ROOT/'squad_pipeline/source_interface.py'),time.monotonic()+500)
    score = Counter()
    teams = {k:canon(label) for k,label in db.execute("SELECT team_key,display_name FROM football_teams WHERE team_type='NATIONAL' AND level='SENIOR'")}
    for total,n,(kind,key),requests in queue:
        if kind=='calendar' and key in teams:
            score[teams[key]] += total+n
    matches = {mid:(d,teams[h],teams[a]) for mid,d,h,a in db.execute(
            'SELECT match_id,madrid_date,home_team_key,away_team_key FROM international_matches')
            if h in teams and a in teams}
    required = Counter()
    for _,gap in base['missing']:
        if gap[0] in ('CALLUP_OR_COMPLETE_SHEET','POSITIVE_PARTICIPATION_MINUTES'):
            mid = gap[1][2]
            if mid in matches:
                required[matches[mid]] += 1
    routes = {}
    for directory in base['directories']:
        for item in directory.get('match_links',[]):
            url = item['url']
            if item.get('provider')!='11v11' or url in refs:
                continue
            a,b = map(canon,item['teams'])
            if not (score[a]+score[b] or required[item['day'],a,b]):
                continue
            if approved_url(url)=='www.11v11.com':
                routes[url] = (required[item['day'],a,b],score[a]+score[b])
    for mid,url in db.execute("""SELECT match_id,url FROM international_acquisition_queue WHERE provider='Sky'
                  UNION SELECT b.match_id,p.source_url FROM international_match_provider_ids b
                  JOIN persistent_source_evidence p USING(evidence_id) WHERE b.provider='Sky'"""):
        if mid in matches and required[matches[mid]] and url and SKY.fullmatch(url) and url not in refs:
            routes[url] = (required[matches[mid]],0)
    for token,urls in stock[1].items():
        if token in stock[0]:
            for url in urls:
                routes.pop(url,None)
    ledger = []
    for url in sorted(routes,key=lambda u:(routes[u],u),reverse=True):
        if service.client.calls>=service.client.budget or service.bytes>=service.max_bytes or time.monotonic()>=service.deadline:
            break
        req = sky_request(url,True) if SKY.fullmatch(url) else SourceRequest(
                'Official','historical_report',url,'Reviewed public report',policy='LIVE_ALLOWED')
        try:
            response = service.acquire(req)
            r = dict(url=url,status=response.outcome)
            if response.outcome == 'BUDGET_EXHAUSTED':
                continue
            if response.outcome == 'FOUND':
                art = response.artifact
                path = service.store.root/art.locator
                if not path.resolve().is_relative_to(work.resolve()) or sha(path)!=art.content_sha256:
                    raise RuntimeError('CAPTURE_CHANGED')
                r.update(sha256=art.content_sha256,size=path.stat().st_size)
                stock[0][art.content_sha256] = path
        except (OSError,ValueError) as exc:
            r = dict(url=url,status=type(exc).__name__)
        ledger.append(r)
        saved[url] = refs[url] = r
    return dict(refs=saved,holds=service.checkpoint(state,int(time.time())),ledger=ledger,
                calls=service.client.calls,bytes=service.bytes,waiting=len(routes)-len(ledger))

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


def profiles(db):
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
    spells,review = [],[]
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
            for c,a,b,status in periods(data,native,rec['observed'],CLUBS):
                if a<'2026-07-01' and b>'2024-07-01':
                    spells.append([c,int(k),a,b,rec['sha256'],status])
        except (ValueError,KeyError,TypeError,AttributeError,OSError) as exc:
            review.append([str(k),str(exc)[:80]])
    return dict(spells=spells,captures=len(records),review=review,covered=sorted(records))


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
        'Europe/Stockholm':['Solna','Gothenburg'],'Europe/Vilnius':['Kaunas'],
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
        'America/New_York':['Charlotte NC','Tampa FL','Orlando FL','Foxborough MA','Philadelphia PA','Miami Gardens FL'],
        'America/Chicago':['Houston TX'],'America/Sao_Paulo':['São Paulo','Brasilia'],
        'America/Caracas':['Maturín'],'Africa/Casablanca':['Berkane','Fès'],'Atlantic/Reykjavik':['Reykjavík']}
    for zone,cities in additional.items():
        if zone in available:
            values.update({city:zone for city in cities})
    for name in ('Cordoba','Santa Cruz','Santiago','Freiburg','Landover'):
        values.pop(name,None)
    return values


def acquire_histories(db,store,work,source,previous,prior,history,covered):
    """Resolve unknown dates from stored native IDs and signed profile captures."""
    from ops.cloud.historical_membership import registered_profiles
    from ops.cloud.historical_batch import write
    days = defaultdict(set)
    priority = Counter()
    visited = set(covered)
    for row in history.get('profile_records',{}).values():
        if row['status'] not in ('RETRY','FOUND'):
            visited.add(str(row['task']['player']))
    natives = defaultdict(set)
    for native,pid in db.execute("SELECT provider_player_id,player_id FROM verified_identity_links WHERE provider='FotMob'"):
        if re.fullmatch(r'[1-9]\d*',str(native)):
            natives[str(pid)].add(native)
    for group in previous.values():
        for k,r in group.items():
            if k in visited or len(natives[k])!=1:
                continue
            for d,kind,mid,value,role in r['unattributed']:
                days[k].add(d)
                priority[k] += (value or 0)+1
    tasks = {k:[dict(date=d) for d in sorted(days[k])] for k in sorted(days,key=lambda k:(-priority[k],k))}
    counters = dict(requested=len(tasks),calls=0,found=0,remaining=0)
    if not tasks:
        return counters
    service = HistoricalService(EvidenceStore(work/'career-captures'),'historical-senior',
                                {'www.fotmob.com'},max_calls=115,max_bytes=32000000)
    state = dict(prior,origin_holds=history.get('holds',{}))
    service.configure(state,sha(ROOT/'squad_pipeline/source_interface.py'),time.monotonic()+300)
    service.profile_limit = 114
    service.profile_bytes = service.max_bytes
    folder = work/'career-material'
    folder.mkdir(exist_ok=True)
    try:
        records = registered_profiles(db,tasks,source.get('directory_archives',{}),store,folder,service)
    except (ValueError,OSError,KeyError,TypeError) as exc:
        counters['reason'] = str(exc)[:100]
        records = {}
    found = {k:r for k,r in records.items() if r.get('status')=='FOUND'}
    if found:
        write(work/'senior-directory.json',found)
    history['profile_records'] = {**history.get('profile_records',{}),
        **{k:{f:v for f,v in r.items() if f!='body'} for k,r in records.items()}}
    history['holds'].update(service.checkpoint(state,int(time.time())))
    history['calls'] += service.client.calls
    history['bytes'] += service.bytes
    counters.update(calls=service.client.calls,found=len(found),remaining=len(tasks.keys()-records.keys()))
    return counters
