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
    from squad_pipeline.international_fotmob import payload
    conf=json.loads(env['SUPPLEMENT'])
    prior,path=auto.download(conf['prior'],root,scope='reports/production/season-recovery.json')
    origins=conf['origins']
    with gzip.open(path,'rt',encoding='utf-8') as prior_stream:
        next(prior_stream)
        wanted={r['sha256'] for k,r,_ in map(json.loads,prior_stream) if k=='catalog'}
    if wanted-set(origins):
        report=json.loads(base64.b64decode(store.api('GET',store.base+'/contents/reports/production/latest.json?ref=production-reports')['content']))
        assert p['current']['version']==report['after']['version']
        with tarfile.open(pa.retrieve(store,pa.metadata(store,'daily-evidence-'+str(report['run_id'])),root)) as arc:
            for member in arc:
                if not member.isfile() or not member.name.endswith('.json') or member.size>500000:continue
                try:m=json.load(arc.extractfile(member))
                except ValueError:continue
                if isinstance(m,dict) and m.get('sha256') in wanted:origins[m['sha256']]=m['url']
    client=Client('sources-'+env['GITHUB_RUN_ID'],budget=4*len(conf['requests'])+20,
                  allowed_hosts={'www.fotmob.com','torlytics.de','www.psg.fr','www.uefa.com','www.inter.it','fcbayern.com','www.fcbarcelona.com'},timeout=10)
    urls=set()
    counts=Counter()
    bundle=root/'club-sources.jsonl.gz'
    with gzip.open(path,'rt',encoding='utf-8') as original,gzip.open(bundle,'wt',encoding='utf-8',compresslevel=5) as out:
        header=json.loads(next(original))
        assert header['source_head']==head and header['database']==env['EXPECTED_DATABASE']
        header.update(parent=prior['digest'],extension=env['REVIEWED_APP'])
        print(json.dumps(header),file=out)
        for line in original:
            kind,rec,raw=json.loads(line)
            if kind=='catalog':
                rec['url']=conf['origins'][rec['sha256']]
                assert rec['url'].startswith('https://www.skysports.com/')
                print(json.dumps([kind,rec,raw]),file=out)
            else:
                urls.add(rec['url'])
                out.write(line)
        for url,purpose in conf['requests'].items():
            if url in urls:continue
            try:
                r,b=fetch_fixture_discovery(client,url,purpose) if 'fotmob.com/' in url or purpose=='official_identity' else client.fetch(url,purpose,conditional=False)
                assert r['status']=='SUCCESS' and r['url']==url and r['sha256']==hashlib.sha256(b).hexdigest()
                safe=dict(r,headers={k:v for k,v in r.get('headers',{}).items() if k.lower()=='location'})
                print(json.dumps(['source',safe,base64.b64encode(b).decode()]),file=out)
                counts[purpose]+=1
                if '/fixtures/' in url and '/teams/' in url:
                    cid=url.split('/teams/')[1].split('/')[0]
                    data=payload(b.decode())['fallback']['team-'+cid]
                    def walk(z):
                        if isinstance(z,dict):
                            if 'pageUrl' in z and 'home' in z and 'away' in z:yield z
                            for v in z.values():yield from walk(v)
                        if isinstance(z,list):
                            for v in z:yield from walk(v)
                    matches=list(walk(data))
                    show('SEASON',club=cid,fields=list(data),sample=matches[:1],count=len(matches))
            except (AssertionError,ValueError,RuntimeError,LookupError,OSError,TypeError) as exc:
                show('HOLD',url=url,reason=repr(exc)[:85])
    assert counts['independent_club_directory'] and bundle.stat().st_size<180000000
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
