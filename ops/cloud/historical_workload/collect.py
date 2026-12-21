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
