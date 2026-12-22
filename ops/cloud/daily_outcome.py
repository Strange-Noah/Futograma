"""Run-bound evidence. A successful promotion and transport have distinct receipts."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3


def identity(context=None):
    if context is not None:
        return context.run,str(context.attempt)
    return (os.environ.get('GITHUB_RUN_ID','local'),os.environ.get('GITHUB_RUN_ATTEMPT','1'))


def obligations(recovery,audit):
    outstanding=[]
    if recovery.get('engine'):
        if not recovery.get("phases") or not recovery["phases"][-1].get("coverage"):
            outstanding.append(dict(scope="coverage",state="UNAVAILABLE"))
        for phase in recovery.get('phases',[])[-1:]:
            for x in phase.get('coverage',[]):
                if not x.get('complete'):
                    outstanding.append(dict(scope='coverage',club=x['club'],period=x['period'],reasons=x.get('reasons',[])))
        if recovery.get('conflicts'):
            outstanding.append(dict(scope='conflicts',count=recovery['conflicts']))
        if recovery.get('collection')!='COMPLETE':
            outstanding.append(dict(scope='collection',state=recovery.get('collection','UNKNOWN')))
        if not audit or audit.get('operational_errors'):
            outstanding.append(dict(scope='audit',state='UNAVAILABLE'))
        return outstanding
    backfill=recovery.get('verified_backfill',{})
    for label,stage in [('verified',backfill),('season',backfill.get('season',{})),
                        ('associations',backfill.get('source_associations',{}))]:
        state=stage.get('state',stage.get('status','NOT_RUN'))
        if label=='associations' and 'source_associations' in backfill:state='CHECKED'
        if state in ('DEFERRED','DISABLED','UNAVAILABLE','NOT_RUN','FAILED','HELD'):
            outstanding.append(dict(scope=label,state=state,reason=stage.get('reason')))
        for row in stage.get('results',[])+stage.get('groups',[])+stage.get('remaining',[]):
            if row.get('state') in ('CONFLICT','HELD','UNCHANGED_HOLD','PARTIAL'):
                outstanding.append(dict(scope=label,state=row['state'],unit=row.get('unit',row.get('n'))))
    if recovery.get('calendar_error') or not recovery.get('calendar'):
        outstanding.append(dict(scope='calendar',state=recovery.get('calendar_error','NOT_RUN')))
    if recovery.get('state') in ('NO_BUDGET','OPEN'):
        outstanding.append(dict(scope='discovery',state=recovery['state']))
    if not audit:outstanding.append(dict(scope='audit',state='NOT_RUN'))
    for row in audit.get('operational_errors',[])+audit.get('clubs',[]):
        if row.get('coverage_state')!='VERIFIED':
            outstanding.append(dict(scope='audit',club=row.get('club_id'),
                                    state=row.get('coverage_state','ERROR')))
    return outstanding


def save(database,work,result,context=None):
    recovery=result.get('club_recovery',{})
    audit=result.get('audits',{})
    pending=obligations(recovery,audit)
    record=dict(run=list(identity(context)),origin=context.origin if context else "hosted",club_recovery=recovery,audits=audit,remaining=pending,
                club_exit=result.get('club_exit'),next_action='RESUME_DUE_SCOPES' if pending else 'NORMAL')
    raw=json.dumps(record,ensure_ascii=False,allow_nan=False)
    with closing(sqlite3.connect(database)) as db,db:
        db.execute("""CREATE TABLE IF NOT EXISTS daily_outcome(
            run TEXT, attempt TEXT, payload TEXT, PRIMARY KEY(run,attempt))""")
        db.execute('INSERT OR REPLACE INTO daily_outcome VALUES(?,?,?)',(*identity(context),raw))
        if context is None and db.execute("SELECT 1 FROM sqlite_master WHERE name='live_runs'").fetchone():
            last=db.execute("SELECT run_id,payload_json FROM live_runs WHERE finished_at IS NOT NULL ORDER BY finished_at DESC,rowid DESC LIMIT 1").fetchone()
            if last:
                payload=json.loads(last[1])
                payload.update(club_recovery=recovery,audits=audit)
                db.execute('UPDATE live_runs SET payload_json=? WHERE run_id=?',(json.dumps(payload),last[0]))
    (Path(work)/'daily-outcome.json').write_text(raw)


def read_outcome(path):
    with closing(sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='daily_outcome'").fetchone():return {}
        row=db.execute('SELECT payload FROM daily_outcome WHERE run=? AND attempt=?',identity()).fetchone()
        return json.loads(row[0]) if row else {}


def snapshot(path):
    from squad_pipeline.club_calendar import roster
    with closing(sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True)) as db:
        db.row_factory=sqlite3.Row
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        canonical={(k,m) for k,m in db.execute('SELECT domain,match_id FROM canonical_fixtures')}
        sides={(m,c):roster(db,m,c) for m,c in db.execute(
            'SELECT DISTINCT match_id,club_id FROM player_match_minutes')}
        if 'club_source_checks' in tables:
            from .independent_sheet import certified,RULE
            for raw, in db.execute("SELECT detail FROM club_source_checks WHERE scope=? AND state='VERIFIED'",(RULE,)):
                proof=json.loads(raw)
                side=proof.get('mid'),proof.get('club')
                if sides.get(side)=='UNVERIFIED_SHEET' and certified(db,str(side[1]),proof['native'],side[0]):
                    sides[side]='COMPLETE'
        tasks={}
        for table,key in [('match_retry_queue','match_key'),('international_acquisition_queue','task_key')]:
            if table in tables:
                tasks.update({(table,k):s for k,s in db.execute('SELECT '+key+',state FROM '+table)})
        sums={}
        for domain,table in [('CLUB','player_match_minutes'),('NATIONAL','international_appearances')]:
            if table in tables:
                sums[domain]=tuple(db.execute('SELECT count(*),coalesce(sum(minutes),0),count(*)-count(minutes) FROM '+table).fetchone())
        return canonical,sides,tasks,sums


def compare(old,new,counts,before,after):
    a,x,q,u=snapshot(old)
    b,y,r,v=snapshot(new)
    for domain in ('CLUB','NATIONAL'):
        entry=counts[domain]
        entry['first_rows_existing']=sum(k[0]==domain and k in a and k not in before for k in after)
        entry['new']=sum(k[0]==domain for k in b-a)
        for i,name in enumerate(('net_rows','net_minutes','net_unknown')):
            entry[name]=v.get(domain,(0,0,0))[i]-u.get(domain,(0,0,0))[i]
    counts['TOTAL']={k:counts['CLUB'][k]+counts['NATIONAL'][k] for k in counts['CLUB']}
    counts['sides']={state:dict(total=sum(s==state for s in y.values()),
        entered=sum(s==state and x.get(k)!=state for k,s in y.items()),
        left=sum(s==state and y.get(k)!=state for k,s in x.items()))
        for state in sorted(set(x.values())|set(y.values()))}
    def tasks(a,b):
        pending={k for k,s in b.items() if s!='RESOLVED'}
        return dict(new=len(pending-a.keys()),reopened=sum(a.get(k)=='RESOLVED' for k in pending),
            closed=sum(s!='RESOLVED' and b.get(k)=='RESOLVED' for k,s in a.items()),
            missing=len(a.keys()-b.keys()),remaining=len(pending))
    counts['tasks']=tasks(q,r)
    counts['queues']={t:tasks({k:s for k,s in q.items() if k[0]==t},{k:s for k,s in r.items() if k[0]==t})
                      for t in ('match_retry_queue','international_acquisition_queue')}
    return counts
