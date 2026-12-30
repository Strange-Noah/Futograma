"""Independent whole-unit readback and static export of the expansion, without altering its parent."""
from contextlib import closing
from collections import Counter
from pathlib import Path
import gzip
import json
import sqlite3
from tempfile import TemporaryDirectory
from ops.cloud.historical_acceptance import policy
from ops.cloud.historical_coverage import next_review
from ops.cloud.historical_frozen_scope import verify_scope
from ops.cloud.historical_national import CLOSED, VERSION
from ops.cloud.historical_static import build_local, project
from ops.cloud.historical_workload.engine import resume
from ops.cloud.historical_workload_export import build
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_store import digest
from .intake import read, require, write
from .review import engine_reports


def validate_unit(db,projection,u,review,second,views):
    """Reverse each date from source observations, not from generated membership labels."""
    freeze=review['freeze']
    w=freeze['unit']
    club=w['club_id']
    lo,hi=w['start'],w['end_exclusive']
    fixtures=verify_scope(db,freeze,w)
    require('blocked' not in review['receipt'] and review['receipt'].get('review'),'R6_OPEN')
    require(next_review(digest(review),digest(second),set(),2)=='UNCHANGED','REVIEW_CHANGED')
    required={p for p,v in views.items() if any(x[2]=='FIRST_TEAM' for x in v['periods'])}
    investigated={}
    for pid,fp,raw in db.execute('select pid,fingerprint,body from intake_investigation where unit=?',(u,)):
        item=json.loads(raw)
        require(digest(item)==fp and item['status'] in CLOSED and item['documents'] and not item['missing'],'NATIONAL_GAP')
        investigated[str(pid)]=[fp,item['status']]
    require(set(investigated)==required,'NATIONAL_POPULATION')
    roster=set(freeze['player_ids'])
    observed=set()
    for p,mid,role,n in db.execute("""select p.player_id,p.match_id,p.participation_status,p.minutes from
          player_match_minutes p join matches using(match_id) where p.club_id=? and local_date>=? and local_date<?""",
          (club,lo,hi)):
        require(mid in fixtures and str(p) in fixtures[mid] and p in roster,'FACT_OUTSIDE_SQUAD')
        require(n is not None and (n==0)==(role=='UNUSED_SUBSTITUTE') and (p,mid) not in observed,'INVALID_CLUB_CLOCK')
        observed.add((p,mid))
    require(len(observed)==sum(map(len,fixtures.values())),'OBSERVATION_COUNT')
    expected=set()
    for pid,day,kind,mid,n,status in db.execute("""select pid,day,domain,mid,minutes,state from intake_assignment
                    where cid=? and day>=? and day<?""",(club,lo,hi)):
        require(n is not None and (status not in ('UNKNOWN','RETURN_UNVERIFIED','CONFLICT')
                                  or (kind=='C' and n==0)),'UNRESOLVED_MANAGEMENT')
        owner=db.execute("""select 1 from club_management_events where player_id=? and club_id=?
            and effective_from<=? and end_exclusive>? and status in ('FIRST_TEAM','FIRST_TEAM_INJURED','LOAN_IN')
            and verification_status='VERIFIED'""",(pid,club,day,day)).fetchone()
        require(bool(owner)==(status=='INCLUDED'),'DAY_OWNER')
        if owner:
            expected.add((pid,day,kind,mid,n))
    actual=list(map(tuple,projection.execute("""select player_id,match_day,domain,match_id,minutes
                          from workload where unit=?""",(u,))))
    require(len(actual)==len(expected) and set(actual)==expected,'DELIVERY_LOAD')
    require(len({(p,d)for p,d,_,_,n in actual if n})==sum(1 for x in actual if x[-1]),'DUPLICATE_DAY')
    dispositions=[]
    extras=[]
    for p,d,mid,n in db.execute("""select a.player_id,m.madrid_date,a.match_id,a.minutes from
            international_appearances a join international_matches m using(match_id) where m.madrid_date>=?
            and m.madrid_date<? order by a.match_id,a.player_id""",(lo,hi)):
        included=(p,d,'N',mid,n) in expected
        if p in roster:
            dispositions.append([mid,p,'FORMAL' if included else 'SUPPLEMENTARY_OBSERVATION',n])
        elif included:
            extras.append([mid,p,n])
    return dict(version=VERSION,dispositions=dispositions,investigations=investigated,
                managed_not_in_squad_union=extras,limited=True,calendar=review['calendar'],
                scope='Positive evidence only. Partial international histories. No synthetic absences.'),actual


def deliver(job):
    work=job.work
    path=work/'candidate.sqlite'
    raw=read(work/'audit.json')
    require(raw['ordinary_export']=='PASS' and sha(path)==raw['candidate'],'STALE_ORDINARY_AUDIT')
    dest=work/'delivery'
    dest.mkdir(exist_ok=True)
    products={}
    accepted={}
    blocked={}
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)) as db, \
            closing(sqlite3.connect((work/'construction.sqlite').as_uri()+'?mode=ro&immutable=1',uri=True)) as projection:
        db.row_factory=sqlite3.Row
        views=resume(db,'views')
        units=list(map(tuple,db.execute('select unit,club_id,start,end_exclusive from intake_units order by 1')))
        for task,scope in db.execute('select task,units from intake_remaining'):
            for u in json.loads(scope) or list(views):
                blocked.setdefault(u,[]).append(task)
        for u,cid,report in engine_reports(db,work,views,units):
            if u in blocked:
                continue
            original=db.execute('select fingerprint,report from intake_audit where unit=?',(u,)).fetchone()
            record=json.loads(original['report'])
            require(digest(record)==original['fingerprint'],'PRIOR_REVIEW')
            try:
                country,load=validate_unit(db,projection,u,record,report,views[u])
                freeze=record['freeze']
                w=freeze['unit']
                receipt=record['receipt']
                decision=dict(data_accepted=True,stable=True,unit=u,players=len(freeze['player_ids']),
                           sqlite_sha256=raw['candidate'],frozen_union_sha256=freeze['freeze_sha256'],
                           review_sha256=receipt['review'],metrics=record['metrics'],national_coverage=country,
                           policy=policy()['version'],policy_sha256=digest(policy()),receipt=receipt)
                result,out=build_local(u,w,dict(sha256=raw['candidate']),path,freeze,decision,dest,None)
                require(out and result['status']=='STATIC_EQUIVALENT','STATIC_EQUIVALENCE')
                snapshot=json.loads(gzip.decompress(out.read_bytes()))
                require(snapshot['facts']==project(path,w,freeze['player_ids']),'SNAPSHOT_READBACK')
                # A positive national day can precede the player's first squad appearance.
                # Include the underlying evidence separately without adding to the observed union.
                extra=country['managed_not_in_squad_union']
                if extra:
                    rows=project(path,w,sorted({row[1] for row in extra}))
                    wanted={(mid,p,n)for mid,p,n in extra}
                    games={mid for mid,p,n in extra}
                    others=[v for v in rows['national_appearances'] if (v['match_id'],v['player_id'],v['minutes']) in wanted]
                    require(len(others)==len(wanted),'UNLISTED_LOAD')
                    snapshot['managed_extra']=dict(appearances=others,
                          fixtures=[v for v in rows['national_fixtures'] if v['match_id'] in games],
                          players=[v for v in rows['players'] if v['player_id'] in {p for _,p,_ in extra}])
                snapshot['dated_view']=views[u]
                out.write_bytes(gzip.compress(json.dumps(snapshot,sort_keys=True,ensure_ascii=False).encode(),mtime=0))
                require(snapshot==json.loads(gzip.decompress(out.read_bytes())),'STATIC_BUNDLE')
                products[u]=dict(file=out.name,sha256=sha(out),bytes=out.stat().st_size,
                    review=original['fingerprint'],facts=result['facts_sha256'],roster=decision['players'],
                    periods=digest(views[u]),counts=result['counts'],unlisted=len(extra),
                    coverage=dict(Counter(x[1] for x in country['investigations'].values())),
                    minutes={kind:sum(n for p,d,k,mid,n in load if k==kind)for kind in ('C','N')})
                accepted[u]=snapshot
                print('independent',u,products[u]['minutes'],flush=True)
            except ValueError as exc:
                blocked[u]=[str(exc)]
                print('blocked',u,str(exc),flush=True)
        # A filtered export has no construction rows. The original candidate is kept intact.
        if accepted:
            with closing(sqlite3.connect(':memory:')) as copy, closing(sqlite3.connect(':memory:')) as output:
                copy.row_factory=sqlite3.Row
                db.backup(copy)
                from ops.cloud.historical_workload.engine import persist
                persist(copy,'views',{u:views[u]for u in accepted})
                build(copy,output,accepted)
                dst=dest/'Futograma-history.sqlite'
                dst.write_bytes(output.serialize())
            with closing(sqlite3.connect(dst.as_uri()+'?mode=ro&immutable=1',uri=True)) as result:
                require(result.execute('pragma integrity_check').fetchone()[0]=='ok' and
                        not result.execute('pragma foreign_key_check').fetchall(),'DELIVERY_INTEGRITY')
                require(dict(result.execute('select unit,frozen from units'))==dict.fromkeys(accepted,1),'FREEZE')
                for u in accepted:
                    for table in ('roster','workload','periods','appearances'):
                        sql='select * from '+table+' where unit=?'
                        require(Counter(result.execute(sql,(u,)))==Counter(projection.execute(sql,(u,))),'STATIC_'+table)
    index=dict(accepted=len(accepted),units=products,blocked=blocked,open_units=sorted(blocked),
               candidate=raw['candidate'],policy=policy(),total=len(units),
               sqlite_sha256=sha(dst) if accepted else None)
    require(len(accepted)+len(blocked)==len(units),'UNIT_ACCOUNTING')
    write(dest/'acceptance.json',index)
    print('delivered',len(accepted),'pending',sorted(blocked))
