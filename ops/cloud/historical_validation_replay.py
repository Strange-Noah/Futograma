"""Read-only B14 comparator and isolated workload diagnostics."""
from collections import Counter,defaultdict
from copy import deepcopy
import gzip,json
from squad_pipeline.international_store import digest
from squad_pipeline.cloud.quality import sha
from .historical_local_state import read
from .historical_workload import engine as e
from .historical_workload.history import merge,season_index,demands
from .historical_workload.view import trace_scope
from .historical_workload.collect import personal_targets
from .historical_target_audit import audit
from .historical_local import require


def snapshots(root,h):
    out={}
    for key,meta in h['latest_delivery']['snapshot_check'].items():
        path=root/'static'/meta['asset']
        require(sha(path)==meta['sha256'],'STATIC_HASH')
        out[key]=json.loads(gzip.decompress(path.read_bytes()))
        require(e.verify_snapshot(out[key],key,meta['database'])==meta['freeze'],'FREEZE')
    return out


def cold_projection(db,v,f,matrix,careers):
    # The checksummed B14 management input for each player includes historical
    # snapshot events whose complete SQLite source is in the disaster layer.
    events={}
    for group in v.values():
        for pid,x in group.items():
            require(events.setdefault(pid,x['management'])==x['management'],'MANAGEMENT_DRIFT')
    for obj in f.values():
        obj['events']=[]
    cold=e.views(db,matrix,[],{},f,careers,retained_management=events)[0]
    warm,_,changed=e.views(db,matrix,[],cold,f,careers,retained_management=events)
    require(not changed and digest(cold)==digest(warm)==digest(v),'PROJECTED_KEY_DRIFT')
    return cold


def summary(views):
    totals={}
    keys=set()
    for unit,g in views.items():
        rows=sorted(g.values(),key=lambda x:(-x['priority'],x['player']))
        included=[(x['player'],r) for x in rows for r in x['included']]
        for p,(day,kind,mid,v,role) in included:
            require((p,kind,mid) not in keys,'DUPLICATE_LOAD')
            keys.add((p,kind,mid))
        minutes=sum(row[3] for p,row in included if row[3] is not None)
        require(minutes==sum(x['Total'] for x in rows),'MINUTES')
        totals[unit]=[len(rows),len(included),minutes,sum(x['Total'] for x in rows[:11]),
                      sum(len(x['rolling']) for x in rows)]
    require(list(map(sum,zip(*totals.values())))==[889,16128,807985,552525,2667],'BASELINE')
    return totals


def run_stage(root,scope):
    from .historical_dependencies import hydrate
    from .historical_local_state import save
    from contextlib import closing
    import sqlite3
    folder=hydrate(root,scope)
    state=read(folder/'progress.json')
    require(state['batches'],'NO_COMMITTED_TRANSACTION')
    batch=state['batches'][-1]
    trace=read(folder/(batch['id']+'-trace.json'))
    report=read(folder/batch['result'])['report']
    require(sha(folder/'candidate.sqlite')==state['database']==report['output_sha256'],'BATCH_DRIFT')
    calls={k.rsplit('.',1)[-1] for k in trace['trace']}
    mandatory=set('execute prepare stage verify restore_candidate batch apply schedule recommend collect acquire_histories replay formal club_formal delta views destinations settle persist replay_checkpoint'.split())
    require(mandatory<=calls,'BYPASS:'+str(mandatory-calls))
    with closing(sqlite3.connect((folder/'candidate.sqlite').as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory=sqlite3.Row
        require(db.execute('pragma integrity_check').fetchone()[0]=='ok' and not db.execute('pragma foreign_key_check').fetchone(),'SQL')
        view=e.resume(db,'views')
        rows=e.resume(db,'partial')
        actual=sorted([[u,p,*r] for u,g in view.items() for p,x in g.items() for r in x['included']])
        require(digest(actual)==report['workload'][1],'ACTUAL_WORKLOAD')
        fixed=e.resume(db,'fixed-priority')
        prior=sqlite3.connect((folder/'base.sqlite').as_uri()+'?mode=ro&immutable=1',uri=True)
        prior.row_factory=sqlite3.Row
        history=e.resume(db,'http')
        links=[]
        for op,mid,p,t,role,mins in report['diff']['national']['facts']:
            require({'promote','verify_participation'}<=calls,'BYPASS_FACT')
            row=db.execute("SELECT * FROM international_appearances WHERE match_id=? AND player_id=?",(mid,p)).fetchone()
            proofs=[dict(r) for r in db.execute("""SELECT e.evidence_id,p.body_sha256,p.source_url
                FROM international_fact_evidence e JOIN persistent_source_evidence p USING(evidence_id)
                WHERE e.match_id=? AND e.player_id=?""",(mid,p))]
            require(proofs and row and row['minutes']==mins and row['represented_team_key']==t,'FACT_MISSING')
            old=prior.execute('SELECT * FROM international_appearances WHERE match_id=? AND player_id=?',(mid,p)).fetchone()
            observations=[x for x in rows['observations'] if x.get('match')==mid and x.get('player')==str(p)
                          and x.get('outcome')==op and x['sha256'] in {z['body_sha256'] for z in proofs}]
            require(observations,'SOURCE_TRACE')
            origin=observations[0]
            native=origin['native']
            if origin['source']=='11v11':native='11v11:'+native.rsplit('-',1)[-1]
            key='appearance:'+mid+':'+native
            q=db.execute('SELECT r.entity_key,r.event_id,t.new_state,t.result_json FROM quality_records r '
                         'JOIN quality_transitions t USING(event_id,entity_key) WHERE r.entity_key=?',(key,)).fetchone()
            require(q,'QUALITY_MISSING')
            units=[dict(unit=u,periods=g[str(p)]['periods'],top=str(p) in fixed[u]) for u,g in view.items()
                   if str(p) in g and any(v[1]=='N' and v[2]==mid for v in g[str(p)]['included'])]
            links.append(dict(previous=dict(old) if old else None,decision=op,quality=dict(q),units=units,
                              origin=origin,row=dict(row),proofs=proofs,keys=[z for z in actual if z[1]==p and z[3]=='N' and z[4]==mid]))
        prior.close()
        from .historical_target_audit import funnel
        audit=funnel(history,rows,links)
        result=dict(identification=e.resume(db,'party-index'),reviews={k:rows.get(k) for k in ('resolved','rounds','withdrawn','bridge_count','report_reads','panels','reopened')},audit=audit,requests=history['requests'],parsed=rows['parsed'],hits=rows['hits'],
            career_hash=digest(e.resume(db,'careers')),input=scope['input'],trace=trace,report=report,links=links,observations=rows['observations'],
            fixtures=rows['fixtures'],identities=e.resume(db,'identity-links'),total=sum(z[5] or 0 for z in actual),
            members=sum(map(len,view.values())),units=len(view),queue=e.resume(db,'queue'),actions=e.resume(db,'http').get('actions',{}))
        save(folder/(batch['id']+'-verified.json'),result)
        print(batch['id'],len(links),report['net'],len(actual),result['total'],digest(links))
