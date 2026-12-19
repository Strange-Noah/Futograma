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


    from ops.cloud.retained_scope import discover
    def archive_for(tag):
        rel=store.api('GET',store.base+'/releases/tags/'+tag)
        [asset]=[a for a in rel['assets'] if a['name'] in ('daily-evidence.tar.gz','daily-with-audits.tar.gz')]
        assert asset['size']<180000000 and rel['tag_name']==tag and not rel['draft'] and asset['digest'].startswith('sha256:')
        return pa.retrieve(store,asset,root)
    import shutil
    db.close()
    trial=root/'trial.sqlite'
    shutil.copyfile(root/'current.sqlite',trial)
    db=sqlite3.connect(trial)
    db.row_factory=sqlite3.Row
    db.execute('pragma foreign_keys=on')
    db.execute('attach database ? as original',((root/'current.sqlite').as_uri()+'?mode=ro',))
    def assert_original():
        for cols,table in [('*','player_match_minutes'),('*','verified_identity_links'),('*','players'),('*','canonical_fixtures')]:
            assert not rows(f'select {cols} from original.{table} except select {cols} from main.{table}'),table
        assert not rows('pragma foreign_key_check') and rows('pragma integrity_check')==[('ok',)]
    from ops.cloud.verified_sides import batch
    from squad_pipeline.international_fotmob import payload
    from ops.cloud.build_pages import stage_data
    from squad_pipeline.cloud.all_match_export import export_all_matches
    import copy
    plan=json.loads(os.environ['PLAN'])
    plan.pop('required',None)
    primary=plan['archive']
    captured=[]
    cl=Client('sides-'+os.environ['GITHUB_RUN_ID'],budget=94,allowed_hosts={'www.fotmob.com','www.uefa.com','www.inter.it','www.skysports.com','torlytics.de'},timeout=9)
    archive=archive_for(plan['tag']['tag'])
    assert sha(archive)==plan['tag']['digest'].split(':')[1]
    first=plan['first']
    last=datetime.now(timezone.utc).date().isoformat()
    scope,_=discover(archive,db,first,last)
    retained={}
    inputs={}
    def remember(rec,body):
        if rec['url'].startswith('https://www.fotmob.com/matches/') and rec['status']=='SUCCESS':
            try:fid=str(payload(body)['general']['matchId'])
            except Exception:return
            if rec['url'].endswith('#'+fid) and rec['sha256']==hashlib.sha256(body.encode()).hexdigest():
                retained[rec['url'],fid]=(rec,body.encode())
    for rec,body in records(archive):remember(rec,body)
    for tag in sorted({x[2] for x in primary}):
        arc=archive_for(tag)
        wanted={x[3]:x for x in primary if x[2]==tag}
        assert {x[4] for x in wanted.values()}=={'sha256:'+sha(arc)}
        for rec,body in records(arc):
            remember(rec,body)
            if rec['sha256'] not in wanted:continue
            n,k,_,h,digest,status=wanted.pop(rec['sha256'])
            assert h==hashlib.sha256(body.encode()).hexdigest() and k in units[n-1]['keys']
            captured.append((rec,body.encode()))
            if n in plan.get('support',[]):inputs['sample',tasks[k]['provider'],n]=(rec,body.encode(),tasks[k])
            if tasks[k]['provider']=='Torlytics' and n in plan['alternate']:inputs['Torlytics',n]=(rec,body.encode(),tasks[k])
            elif tasks[k]['provider']=='Sky':inputs[n]=(rec,body.encode())
        assert not wanted
    show('ARCHIVES',retained=len(retained),primary=len(inputs))
    accepted=batch(db,cl,units,plan,inputs,scope,retained,first,last,show)
    show('TOTAL',units=[a['n'] for a in accepted],count=len(accepted),rows=sum(a['rows'] for a in accepted),minutes=sum(a['minutes'] for a in accepted),calls=cl.calls)
    import gzip
    from squad_pipeline.core import ROOT
    from squad_pipeline.international_discovery import profile_hints
    db.close()
    assert accepted and store.head()==(head,p)
    allowed={u for u in plan['targets']+plan['observations']+plan['support']}
    selected={str(i):{k:u[k] for k in ('date','club','fixture','keys')} for i,u in enumerate(units,1) if i in allowed}
    dates={(u['club'],u['date']) for u in selected.values()}
    dates.update((x['club'],x['day']) for x in plan['calendar'])
    dates.update(map(tuple,plan['samples']))
    wanted={str(fid) for fid,claims in scope.items() if any(
        (int(c['represented_team_provider_id']),c['kickoff'][:10]) in dates for c in claims)}
    profiles=[]
    for rec,body in records(archive):
        url=rec.get('requested_url') or rec['url']
        match=re.fullmatch('https://www[.]fotmob[.]com/players/([0-9]+)',url)
        if not match:continue
        try:hints=profile_hints(body,rec,first,last,include_club=True)
        except (ValueError,KeyError,TypeError):continue
        if hints['provider_player_id']==match[1] and any(str(m['provider_match_id']) in wanted for m in hints['matches']):
            profiles.append((rec,body.encode()))
    assert profiles
    bundle=root/'club-sources.jsonl.gz'
    header=dict(schema=1,plan=plan,units=selected,as_of=last,source_head=head,
                code=env['REVIEWED_APP'],frozen=env['FROZEN'],origin=env['BASE'])
    counts=Counter()
    with gzip.open(bundle,'wt',encoding='utf-8',compresslevel=5) as stream:
        print(json.dumps(header),file=stream)
        def emit(group,r,b):
            assert hashlib.sha256(b).hexdigest()==r['sha256']
            # Keep only response headers required to check redirects.
            r=dict(r,headers={k:v for k,v in r.get('headers',{}).items() if k.lower()=='location'})
            print(json.dumps([group,r,base64.b64encode(b).decode()]),file=stream)
            counts[group]+=1
        for rec,body in profiles:emit('profile',rec,body)
        for rec,body in captured:emit('primary',rec,body)
        for (url,fid),(rec,b) in retained.items():
            if fid in wanted:emit('match',rec,b)
        for rec in cl.records:
            path=(ROOT/rec['path']).resolve()
            assert path.is_relative_to((cl.raw_dir/cl.run_id).resolve())
            emit('request',rec,path.read_bytes())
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
