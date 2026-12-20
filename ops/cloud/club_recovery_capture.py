"""Freeze original response bytes for later offline validation. Never package a database."""
import base64
import hashlib
import json
import os
import re
import sqlite3
import subprocess
from datetime import date, datetime, timezone, timedelta

from squad_pipeline.cloud.github_store import GitHubStore
from squad_pipeline.cloud.hosted_guard import require_hosted
from squad_pipeline.cloud.quality import readonly, sha, pack
from squad_pipeline.cloud.driver import validate_monotonic
from squad_pipeline.live_sources import Client
from ops.cloud import paired_recovery as pa


def main():
    if not __debug__:raise RuntimeError('ASSERTIONS_REQUIRED')
    env=os.environ
    ref=env['GITHUB_REF_NAME']
    if (not re.fullmatch('codex/current-cup-replay-[0-9]+',ref)
            or env['GITHUB_REPOSITORY']!='Strange-Noah/Futograma-data'
            or env['FUTBOL_AUTHORITY_HANDOVER']!='UNCONFIRMED'
            or env['FUTBOL_CLOUD_ENABLED']!='false'
            or subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()!=env['REVIEWED_APP']):
        raise RuntimeError('ISOLATED_CANDIDATE_ONLY')
    root=require_hosted()/'.cloud'
    root.mkdir(exist_ok=True)
    store=GitHubStore(os.environ['GITHUB_REPOSITORY'],os.environ['GITHUB_TOKEN'])
    head,p=store.restore(root/'current.sqlite')
    assert head==os.environ['EXPECTED_HEAD'] and p['current']['database']['sha256']==os.environ['EXPECTED_DATABASE']
    db=readonly(root/'current.sqlite')
    db.row_factory=sqlite3.Row
    def rows(q,args=()):return [tuple(x) for x in db.execute(q,args)]
    def show(label,**obj):print(label,json.dumps(obj,ensure_ascii=False,default=str),flush=True)
    from collections import Counter
    import gzip,tarfile
    from collections import defaultdict
    from squad_pipeline.live_parse import catalogs
    from squad_pipeline.live_sources import CLUB_FEEDS
    from squad_pipeline.source_redirects import fetch_fixture_discovery
    from ops.cloud import automatic_club_backfill as auto,club_gap_review as gap
    from ops.cloud import independent_sheet as check
    from squad_pipeline import club_duplicate as dup
    conf=json.loads(env['RECOVERY'])
    last_run=conf['run']
    report=json.loads(base64.b64decode(store.api('GET',store.base+'/contents/reports/production/latest.json?ref=production-reports')['content']))
    assert report['after']['version']==p['current']['version'] and str(report['run_id'])==str(last_run)
    by=report['club_calendar']['by_club']
    def unpack(asset,wanted):
     path=pa.retrieve(store,asset,root)
     body={}
     with tarfile.open(path) as arc:
      for item in arc:
       if not item.isfile() or item.size>8000000:continue
       raw=arc.extractfile(item).read()
       h=hashlib.sha256(raw).hexdigest()
       if h in wanted:body[h]=raw
     return body
    last=json.loads(db.execute("select payload_json from live_runs where finished_at is not null order by finished_at desc limit 1").fetchone()[0])['club_recovery']['calendar']
    catalog={sha:(cid,dt) for cid,c in last['clubs'].items() for dt,sha in c['captures']}
    asset=pa.metadata(store,'daily-evidence-'+str(last_run))
    pages=unpack(asset,catalog)
    assert len(pages)==len(catalog)
    from ops.cloud.verified_sides import final_sheet
    from squad_pipeline.canonical_fixture import instant,score_fields
    from squad_pipeline.identity_sources import key
    links={}
    for h,raw in pages.items():
     cid,dt=catalog[h]
     if dt in last['clubs'][cid]['explicit_empty']:continue
     for item in catalogs(raw.decode(),'Sky',int(cid),dt):
      if item['date'][:7]==dt[:7]:
       links[int(cid),item['catalog_provider_id']]=(item,h)
    info,path=auto.download(json.loads(auto.PIN.read_text()),root)
    _,_,_,_,scope,_,_=auto.decode(db,info,path)
    wanted=defaultdict(list)
    def add(url,purpose):
        if purpose not in wanted[url]:wanted[url].append(purpose)
    targets=[]
    for cid,data in by.items():
        for key,status in data['unresolved'].items():
            native=key[4:]
            if (int(cid),native) not in links:continue
            item,h=links[int(cid),native]
            targets.append((native not in conf['first'],int(cid),native,status,item,h,data['matched_by_scope'].get(native)))
    for _,cid,native,status,item,h,mid in sorted(targets,key=lambda z:z[:3]):
        add(item['url'],'season_directory')
    tasks=[dict(r) for r in db.execute("select * from match_retry_queue where state!='RESOLVED'")]
    for task in tasks:
        if task['provider'] not in ('Sky','Torlytics','FotMob'):continue
        src=json.loads(task['evidence_json']).get('source') or {}
        saved=rows('select 1 from cloud_evidence_blobs where payload_sha256=?',(src.get('sha256'),))
        if not saved or task['provider']=='FotMob':add(task['url'],'independent_club_directory' if task['provider']=='FotMob' else 'match_detail')
        for fid,claims in gap.shortlist(scope,task['club_id'],task['match_date']).items():
            if task['last_error']!=dup.ERROR:add(claims[0]['url'],'independent_club_directory')
    for cid,(slug,_) in CLUB_FEEDS.items():
        add('https://torlytics.de/verein/'+slug,'schedule_'+str(cid))
    for url in conf.get('outside',[]):add(url,'independent_club_directory')
    for url in conf.get('review',[]):add(url,'match_detail')
    for url in conf.get('extra',[]):add(url,'official_identity')
    client=Client('batch-'+env['GITHUB_RUN_ID'],budget=len(wanted)*4+32,allowed_hosts={'www.fotmob.com','www.skysports.com','www.psg.fr','www.fcbarcelona.com','www.inter.it','www.mancity.com','torlytics.de','fcbayern.com','www.uefa.com'},timeout=12)
    bundle=root/'club-sources.jsonl.gz'
    counts=Counter()
    baseline=Counter()
    show('SCOPE',targets=len(targets),urls=len(wanted),months=len(pages))
    with gzip.open(bundle,'wt',encoding='utf-8',compresslevel=5) as out:
        print(json.dumps(dict(schema=1,source_head=head,database=env['EXPECTED_DATABASE'],code=env['REVIEWED_APP'],run=last_run)),file=out)
        def save(group,rec,b):
            assert hashlib.sha256(b).hexdigest()==rec['sha256']
            print(json.dumps([group,dict(rec,headers={k:v for k,v in rec.get('headers',{}).items() if k.lower()=='location'}),base64.b64encode(b).decode()]),file=out)
            counts[group]+=1
        for h,body in pages.items():
            save('catalog',dict(sha256=h,origin=asset['digest'],club=catalog[h][0],month=catalog[h][1]),body)
        for url,requests in wanted.items():
            purpose=requests[0]
            try:
                if purpose in ('official_identity','independent_club_directory'):
                    rec,raw=fetch_fixture_discovery(client,url,purpose)
                else:rec,raw=client.fetch(url,purpose,conditional=False)
                if rec['status']!='SUCCESS' or rec['url']!=url:
                    show('HOLD',url=url,reason=rec['status'])
                    continue
                save('source',rec,raw)
                for _,club,native,status,item,h,mid in targets:
                    if item['url']!=url or status!='UNVERIFIED_SHEET':continue
                    try:
                        check.check(db,club,mid,item,dict(sha256=h),rec,raw)
                        reason='VERIFIED'
                    except Exception as e:reason=type(e).__name__+':'+str(e)[:70]
                    baseline[reason]+=1
                    show('SIDE',club=club,mid=mid,native=native,reason=reason)
            except (RuntimeError,LookupError,ValueError,OSError) as e:
                show('HOLD',url=url,reason=repr(e)[:100])
    show('FULL',counts=baseline,requests=client.calls)
    assert counts['source'] and bundle.stat().st_size<180000000
    assert store.head()==(head,p)
    assert GitHubStore(store.repository,env['GITHUB_TOKEN'],ref).head()[0]==env['GITHUB_SHA']
    tag='club-sources-'+env['GITHUB_RUN_ID']
    assert env['GITHUB_RUN_ATTEMPT']=='1'
    rel=store.api('POST',store.base+'/releases',dict(tag_name=tag,target_commitish=env['GITHUB_SHA'],
        name=tag,draft=True,prerelease=True,body='Reviewed club source responses. Evidence only. No authority pointer.'))
    asset=store.upload(rel['id'],bundle)
    check=root/'verify.gz'
    store.download(asset['id'],check)
    assert sha(bundle)==sha(check)
    store.api('PATCH',store.base+'/releases/'+str(rel['id']),dict(draft=False,prerelease=True))
    show('FINAL',tag=tag,asset=asset['id'],sha256=sha(bundle),bytes=bundle.stat().st_size,counts=counts)


if __name__=='__main__':main()
