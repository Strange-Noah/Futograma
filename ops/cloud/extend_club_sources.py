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
    from ops.cloud.retained_scope import records

    baseline=json.loads(base64.b64decode(store.api('GET',store.base+'/contents/'+os.environ['BASE']+'?ref='+os.environ['FROZEN'])['content']))
    units=baseline['units']
    tasks={r['match_key']:dict(r) for r in db.execute("select * from match_retry_queue where state!='RESOLVED'")}


    from ops.cloud import automatic_club_backfill as auto, verified_sides as sides
    from ops.cloud.club_card import CATALOGS
    from ops.cloud.club_gap_review import shortlist
    from squad_pipeline.source_redirects import fetch_fixture_discovery
    import gzip
    import shutil
    import copy
    spec=json.loads(env['EXTENSION'])
    prior,path=auto.download(json.loads(auto.PIN.read_text()),root)
    _,_,_,_,scope,_,_=auto.decode(db,prior,path)
    n=spec['id']
    club=spec['club']
    day=spec['day']
    item=units[n-1]
    assert (club,day,spec['fixture'])==(item['club'],item['date'],item['fixture'])
    assert spec['key'] in item['keys']
    t=tasks[spec['key']]
    rec=json.loads(t['evidence_json'])['source']
    assert t['provider']=='Sky' and rec['sha256']==spec['primary'] and rec['url']==t['url']
    [(payload,)]=rows('select payload_gzip from cloud_evidence_blobs where payload_sha256=?',(rec['sha256'],))
    captures=[('primary',rec,gzip.decompress(payload))]
    card=spec['card']
    directory=CATALOGS[club][1]
    assert card['club']==club and card['url'].startswith(directory+'/')
    cl=Client('sides-'+env['GITHUB_RUN_ID'],budget=10,allowed_hosts={'www.fotmob.com','www.fcbarcelona.com'},timeout=15)
    [(fid,claims)]=shortlist(scope,club,day).items()
    src,raw=fetch_fixture_discovery(cl,claims[0]['url'],'independent_club_directory')
    assert src['sha256']==spec['secondary'] and src['url'].endswith('#'+str(fid))
    captures.append(('match',src,raw))
    for url,wanted in [(directory,card['index']),(card['url'],card['digest'])]:
        r,b=fetch_fixture_discovery(cl,url,'official_identity')
        assert r['url']==url and r['sha256']==wanted
        captures.append(('request',r,b))
    plan=copy.deepcopy(prior['plan'])
    assert n not in plan['targets']+plan['observations']+[x['id'] for x in plan['calendar']]
    plan['targets'].append(n)
    plan['archive'].append([n,spec['key'],head,spec['primary'],'sha256:'+spec['primary'],'REVIEW_CANDIDATE'])
    plan.setdefault('club_cards',[]).append(card)
    bundle=root/'club-sources.jsonl.gz'
    counts=Counter()
    with gzip.open(path,'rt',encoding='utf-8') as original,gzip.open(bundle,'wt',encoding='utf-8',compresslevel=5) as stream:
        header=json.loads(next(original))
        assert header['plan']==prior['plan'] and str(n) not in header['units']
        header['units'][str(n)]={k:item[k] for k in ('date','club','fixture','keys')}
        header.update(plan=plan,parent_digest=prior['digest'],source_head=head,code=env['REVIEWED_APP'])
        print(json.dumps(header),file=stream)
        for line in original:stream.write(line)
        for group,r,b in captures:
            assert r['status']=='SUCCESS' and r['sha256']==hashlib.sha256(b).hexdigest()
            safe=dict(r,headers={k:v for k,v in r.get('headers',{}).items() if k.lower()=='location'})
            print(json.dumps([group,safe,base64.b64encode(b).decode()]),file=stream)
            counts[group]+=1
    db.close()
    trial=root/'trial.sqlite'
    shutil.copyfile(root/'current.sqlite',trial)
    with sqlite3.connect(trial) as tmp:
        tmp.row_factory=sqlite3.Row
        tmp.execute('pragma foreign_keys=on')
        replay,u,plan,data,sc,retained,skips=auto.decode(tmp,dict(plan=plan,digest=sha(bundle)),bundle)
        accepted=sides.batch(tmp,replay,u,plan,data,sc,retained,plan['first'],datetime.now(timezone.utc).date().isoformat(),show,active={n})
        assert len(accepted)==1 and accepted[0]['n']==n and accepted[0]['mid']==item['fixture']
        assert accepted[0]['primary']==spec['primary'] and accepted[0]['secondary']==spec['secondary']
        assert auto.equivalent(tmp,spec,auto.facts(tmp,spec))
        assert not tmp.execute('pragma foreign_key_check').fetchone()
        assert tmp.execute('pragma integrity_check').fetchone()[0]=='ok'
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
