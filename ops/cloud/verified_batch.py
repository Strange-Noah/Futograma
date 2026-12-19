"""Build a private, restorable acceptance candidate from an exact production parent."""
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
    if (not re.fullmatch('codex/current-cup-(audit|replay)-[0-9]+',ref)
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
    assert set(tasks)=={k for u in units for k in u['keys']}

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
    primary=plan['archive']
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
            if n in plan.get('support',[]):inputs['sample',tasks[k]['provider'],n]=(rec,body.encode(),tasks[k])
            if tasks[k]['provider']=='Torlytics' and n in plan['alternate']:inputs['Torlytics',n]=(rec,body.encode(),tasks[k])
            elif tasks[k]['provider']=='Sky':inputs[n]=(rec,body.encode())
        assert not wanted
    show('ARCHIVES',retained=len(retained),primary=len(inputs))
    accepted=batch(db,cl,units,plan,inputs,scope,retained,first,last,show)
    show('TOTAL',units=[a['n'] for a in accepted],count=len(accepted),rows=sum(a['rows'] for a in accepted),minutes=sum(a['minutes'] for a in accepted),calls=cl.calls)
    assert accepted
    if plan.get('required'):
        by_id={str(item['n']):item for item in accepted}
        for n,(count,minutes) in plan['required'].items():
            assert (by_id[n]['rows'],by_id[n]['minutes'])==(count,minutes),n
    assert_original()
    national=[t for t, in rows("select name from sqlite_master where type='table' and (name like 'international_%' or name like 'national_%')")]
    for t in national+['matches','player_match_minutes','player_affiliations','canonical_fixture_sources']:
        assert not rows(f'select * from original.{t} except select * from main.{t}'),t
        if t in national:assert not rows(f'select * from main.{t} except select * from original.{t}'),t
    changes={x[0] for x in rows('select match_key from (select * from original.match_retry_queue except select * from main.match_retry_queue)')}
    assert changes=={a['key'] for a in accepted if 'key' in a}
    assert rows('select count(*) from main.match_retry_queue')==rows('select count(*) from original.match_retry_queue')
    assert not rows('select player_id,match_id,club_id from player_match_minutes group by 1,2,3 having count(*)>1')
    delta=rows('select player_id,club_id,local_date,minutes,match_id from (select * from player_match_minutes except select * from original.player_match_minutes) join matches using(match_id)')
    assert len(delta)==sum(x['rows'] for x in accepted) and {(x[4],x[1]) for x in delta}=={(a['mid'],a['club']) for a in accepted}
    for a in accepted:
        assert rows('select count(*) from player_match_minutes join matches using(match_id) where club_id=? and local_date=?',(a['club'],a['day']))==[(a['rows'],)]
    def totals(schema):
        sums=Counter()
        data=rows(f'select player_id,club_id,local_date,minutes from {schema}.player_match_minutes join {schema}.matches using(match_id)')
        data+=rows(f'select a.player_id,null,madrid_date,a.minutes from {schema}.international_appearances a join {schema}.international_matches using(match_id)')
        for pid,club,day,m in data:
            if day and m:
                sums[pid,club,day]+=m
                if club is not None:sums[pid,None,day]+=m
        return sums
    before,after=map(totals,('original','main'))
    expected=Counter()
    checks=set()
    for pid,club,day,m,mid in delta:
        expected[pid,club,day]+=m
        start=date.fromisoformat(day)
        for w in (7,14,28):
            for i in range(w):
                end=start+timedelta(days=i)
                if end.isoformat()<=last:checks.add((pid,club,w,end))
    for pid,club,w,end in checks:
        days=[(end-timedelta(days=i)).isoformat() for i in range(w)]
        diff=sum(expected[pid,club,d] for d in days)
        for group in (club,None):
            assert sum(after[pid,group,d]-before[pid,group,d] for d in days)==diff
    show('WINDOWS',pairs=len(checks),national=national,closed=len(changes),remaining=len(tasks)-len(changes))
    db.close()
    app=os.environ['REVIEWED_APP']
    assert not validate_monotonic(root/'current.sqlite',trial)['corrections']
    bundle=root/'reviewed'
    bundle.mkdir()
    path=bundle/'candidate.sqlite'
    shutil.copyfile(trial,path)
    assert sha(path)==sha(trial)
    with readonly(path) as verify_db:
        assert verify_db.execute('pragma integrity_check').fetchone()[0]=='ok'
        assert not verify_db.execute('pragma foreign_key_check').fetchall()
    assert store.restore(root/'previous.sqlite',previous=True)==(head,p)
    asof=last
    ptr=copy.deepcopy(p)
    ptr['current']['code_commit']=app
    ptr['current']['database']['sha256']=sha(path)
    ptr['current']['version']='isolated-'+os.environ['GITHUB_RUN_ID']
    out=root/'output'
    export_all_matches(path,out,head,ptr,asof,True)
    gate=stage_data(out/'data',root/'preview',ptr,head,app)
    browser=json.loads((root/'preview/data/browser.json').read_bytes())
    assert len(browser['clubs'])==6 and all(a["mid"] in json.dumps(browser) for a in accepted)

    assert store.head()==(head,p)
    shutil.copytree(cl.raw_dir/cl.run_id,bundle/'sources')
    receipt=dict(head=head,parent=p['current']['version'],app=app,day=last,plan=plan,accepted=accepted,sha256=sha(path),windows=len(checks),gate=gate,closed=sorted(changes))
    (bundle/'verification.json').write_text(json.dumps(receipt,ensure_ascii=False,default=str))
    show('FINAL',sha256=sha(path),gate=gate,clubs=len(browser['clubs']),players=len(browser['players']),roster=sum(x['squad'] for x in accepted),outside=sum(x['outside'] for x in accepted))

    if ref.startswith('codex/current-cup-replay-'):
        from ops.cloud.platform import ensure_ref
        target=env['FUTBOL_DATA_REF']
        assert re.fullmatch('acceptance/verified-club-sides-[0-9]+(-r[0-9]+)?',target)
        assert plan.get('required') and env['GITHUB_RUN_ATTEMPT']=='1'
        assert GitHubStore(store.repository,env['GITHUB_TOKEN'],ref).head()[0]==env['GITHUB_SHA']
        assert store.head()==(head,p)
        ensure_ref(store,target,head)
        dest=GitHubStore(store.repository,env['GITHUB_TOKEN'],target)
        assert dest.head()==(head,p)
        compressed=root/'candidate.gz'
        pack(path,compressed)
        new,staged=dest.publish(path,compressed,head,app)
        assert staged['previous']==p['current'] and staged['current']['code_commit']==app
        check=root/'restored.sqlite'
        assert dest.restore(check)==(new,staged) and sha(check)==sha(path)
        assert store.head()==(head,p)
        export_all_matches(check,root/'readback',new,staged,asof,False)
        verified=stage_data(root/'readback/data',root/'site-check',staged,new,app)
        show('RESTORED',target=target,head=new,version=staged['current']['version'],sha=sha(check),gate=verified)


if __name__=='__main__':main()
