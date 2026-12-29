"""Rebuild dated squads on a disposable audit copy. No production or approval capability."""
from collections import Counter
from datetime import datetime
import json
from squad_pipeline.international_store import digest
from squad_pipeline.roster_initialization import PeriodUnit, initialize
from squad_pipeline.six_club_experiment import fact
from squad_pipeline import quality_pipeline
from .historical_batch import unit_window
from .historical_calendar_review import directory_diff, advancement
from .historical_frozen_scope import verify_scope, bound_population
from .historical_integrity import refs
from .historical_workload.engine import resume


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def equivalent(left, right, a, b, aliases=()):
    """Check both ordered teams, competition, clock, all starters and every appearance."""
    for k in ('competition_id','local_date','match_state'):
        if not left[k] or left[k] != right[k]:
            return False
    if left['match_state'] != 'COMPLETED' or not left['result'] or (
            left['result'].replace(' ','') != (right['result'] or '').replace(' ','')):
        return False
    try:
        instants=[datetime.fromisoformat(x['kickoff']) for x in (left,right)]
    except (TypeError,ValueError,KeyError):
        return False
    if any(not t.tzinfo for t in instants) or abs((instants[0]-instants[1]).total_seconds())>1800:
        return False
    for side in ('home','away'):
        key=side+'_id'
        if left[key] and right[key]:
            if left[key]!=right[key]:
                return False
        else:
            labels=[json.loads(x['metadata_json'] or '{}').get(side+'_team') for x in (left,right)]
            if not all(labels) or (labels[0]!=labels[1] and not any(set(labels)<=set(group) for group in aliases)):
                return False
    if sum(x[0]=='STARTER' for x in a.values())!=11:
        return False
    for pid in set(a)|set(b):
        x,y=a.get(pid),b.get(pid)
        if x is None or y is None:
            if (x or y)!=('UNUSED_SUBSTITUTE',0):
                return False
        elif (x[0] not in ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE')
              or (x[0]=='UNUSED_SUBSTITUTE' and (x[1]!=0 or y[1]!=0)) or x[0]!=y[0] or None in (x[1],y[1]) or abs(x[1]-y[1])>5
              or (x[1]>0)!=(y[1]>0)):
            return False
    return True


def project_pairs(db, cid, ids, aliases, *, retained=()):
    """Join only proven aliases. Caller owns a private scratch transaction and the immutable parent."""
    check(db.in_transaction and len(ids)==2 and len(set(ids))==2,'PAIR_REQUIRED')
    rows=[dict(db.execute('SELECT * FROM matches WHERE match_id=?',(mid,)).fetchone()) for mid in ids]
    panels=[{p:(s,n) for p,s,n in db.execute('SELECT player_id,participation_status,minutes FROM player_match_minutes WHERE club_id=? AND match_id=?',(cid,m))} for m in ids]
    check(all(cid in (r['home_id'],r['away_id']) for r in rows) and equivalent(*rows,*panels,aliases=aliases),'PAIR_EVIDENCE')
    for mid,panel in zip(ids,panels):
        obs={p:role for p,role in db.execute('SELECT player_id,role FROM squad_observations WHERE club_id=? AND match_id=?',(cid,mid))}
        check(panel.keys()==obs.keys() and all((obs[p]=='starters')==(panel[p][0]=='STARTER') for p in obs),'PAIR_SHEET')
    primary,other=ids
    delta=set(panels[1])-set(panels[0])
    check(not db.execute('SELECT 1 FROM validation_match_aliases WHERE match_id=?',(other,)).fetchone(),'DEPENDENT_ALIAS')
    # Use the accepted per-player value even if its source has the secondary ID.
    replace=set()
    seen=set()
    for pid,mid,role,minutes in retained:
        if mid not in ids:
            continue
        check(pid not in seen and pid in panels[ids.index(mid)] and
              any(panel.get(pid)==(role,minutes) for panel in panels),'PAIR_REFERENCE_CHANGED')
        seen.add(pid)
        if pid not in delta and panels[0][pid]!=(role,minutes):
            replace.add(pid)
    archive={}
    for table in ('squad_observations','player_match_minutes','matches'):
        prior=[dict(r) for r in db.execute('SELECT * FROM '+table+' WHERE match_id=?',(other,))]
        archive[table]=prior
        if table!='matches':
            check(all(r['club_id']==cid for r in prior),'OTHER_SIDE_PRESENT')
            archive['replaced_'+table]=[]
            for pid in sorted(replace):
                key=(primary,cid,pid)
                clause=' WHERE match_id=? AND club_id=? AND player_id=?'
                archive['replaced_'+table].append(dict(db.execute('SELECT * FROM '+table+clause,key).fetchone()))
                db.execute('DELETE FROM '+table+clause,key)
            for pid in sorted(delta|replace):
                db.execute('UPDATE '+table+' SET match_id=? WHERE match_id=? AND player_id=?',(primary,other,pid))
        db.execute('DELETE FROM '+table+' WHERE match_id=?',(other,))
    return dict(primary=primary,other=other,union=len(set(panels[0])|delta),archive=archive)


def add_unused(db,cid,match,source,entry,pos):
    """Never infer non-use from absence, or introduce a new person."""
    check(source['match']==match['match_id'] and source['rows'][pos]==entry
          and sum(r['id']==entry['id'] for r in source['rows'])==1 and
          sum(r['role']=='starters' for r in source['rows'])==11,'BENCH_PANEL')
    check(db.in_transaction and entry['id'] and entry['basis'] in ('VERIFIED_FOTMOB_UNUSED','CLUB_ALIAS_SHIRT')
          and entry.get('witness') and entry['role']=='bench' and entry['status']=='UNUSED_SUBSTITUTE'
          and entry['minutes']==0 and source['sha256'] and not source['partial'] and not source['issues'],'BENCH_EVIDENCE')
    pid=int(entry['id'])
    mid=match['match_id']
    check(not db.execute('SELECT 1 FROM player_match_minutes WHERE match_id=? AND player_id=?',(mid,pid)).fetchone(),'BENCH_PREIMAGE')
    proof=next(v for t,v in refs(db,mid,match) if t==source['sha256'])
    proof=dict(proof,player=entry['name'],index=pos,witness=entry['witness'],shirt=entry['shirt'])
    store_unused(db,cid,match,entry,pos,proof)


def store_unused(db,cid,match,entry,pos,proof):
    pid=int(entry['id'])
    mid=match['match_id']
    check(db.in_transaction and entry['role']=='bench' and entry['status']=='UNUSED_SUBSTITUTE'
          and entry['minutes']==0 and proof.get('sha256') and proof.get('url') and entry.get('witness'),
          'UNVERIFIED_EXTRA_BENCH')
    check(not db.execute('SELECT 1 FROM player_match_minutes WHERE match_id=? AND player_id=?',
                         (mid,pid)).fetchone(),'BENCH_PREIMAGE')
    q=quality_pipeline.verify_participation(db,mid,dict(provider_player_id=str(pid),name=entry['name'],
             minutes=0,participation_status='UNUSED_SUBSTITUTE'),proof,match['local_date'],'BACKFILL')
    check(q['decision']=='ACCEPT','BENCH_QUALITY')
    row=dict(club_id=cid,match_id=mid,player_id=pid,status='UNUSED_SUBSTITUTE',minutes=0,derived_minutes=0,
             minute_method='VERIFIED_NONAPPEARANCE',source_refs=[proof],observations=[dict(verification=q,identity=entry)])
    check(fact(db,row,match['local_date'])=='INSERTED','BENCH_WRITE')
    key=(cid,mid,pid)
    aid=db.execute('SELECT artifact_id FROM player_match_minutes WHERE club_id=? AND match_id=? AND player_id=?',key).fetchone()[0]
    db.execute('INSERT INTO squad_observations VALUES(?,?,?,?,?,?,?,?,?)',
               (*key,'bench',entry['shirt'],entry['name'],'lineup/'+str(pos),aid,
                proof.get('response_timestamp') or proof.get('acquired_at')))


def dates(db,row):
    k=str(row['club_id'])+':'+row['unit']
    w=unit_window(row)
    active={k:(w['start'],w['end_exclusive'])}
    state=resume(db,'reviewed-calendar')
    entries=[x for x in state['calendar'] if x['unit']==k]
    check(entries and state.get('digest') and not directory_diff(db,entries,active) and
          not advancement(db,active),'CLUB_CALENDAR_UNBOUND')
    return {x['day']:x for x in entries}


def rebuild(db,row,events,*,old=None):
    """Record unresolved sources as holes. A partial union is never a valid freeze."""
    w=unit_window(row)
    unit=PeriodUnit(season=row['unit'].split('-')[0],half=row['unit'].split('-')[1],**w)
    cid=unit.club_id
    days=dates(db,row)
    check(len(events)==len(days) and set(days)=={e['day'] for e in events},'SCOPE_DATES')
    fixtures=[]
    squads=[]
    held=[]
    for e in events:
        d=e['day']
        check(len(e['ids'])==1,'UNRESOLVED_CLUB_PAIR')
        mid,=e['ids']
        fixtures.append(dict(match_id=mid,on=d,state='COMPLETED',source=days[d]))
        match=dict(db.execute('SELECT * FROM matches WHERE match_id=?',(mid,)).fetchone())
        check(match['local_date']==d and cid in (match['home_id'],match['away_id']),'SCOPE_MATCH')
        panel={str(p):(r,s,n)for p,r,s,n in db.execute("""SELECT o.player_id,o.role,m.participation_status,m.minutes
              FROM squad_observations o JOIN player_match_minutes m USING(match_id,club_id,player_id)
              WHERE o.club_id=? AND o.match_id=?""",(cid,mid))}
        def matches(s):
            return (not s['partial'] and not s['issues'] and len(s['rows'])==len(panel)
                    and {x['id'] for x in s['rows']}==set(panel)
                    and all(panel[x['id']][0]==x['role'] for x in s['rows']))
        valid=[s for s in e['sources'] if matches(s)]
        if not valid or e['tasks'] or sum(v[0]=='starters' for v in panel.values())!=11:
            held.append([d,'SHEET_OR_TIMELINE',len(e['tasks'])])
            continue
        token=valid[0]['sha256']
        meta=next(v for t,v in refs(db,mid,match)if t==token)
        proof=dict(sha256=token,url=meta.get('report_url') or meta['url'])
        if valid[0].get('secondary'):
            proof['secondary']=valid[0]['secondary']
            proof['supplemented_partial']=valid[0].get('primary_partial',False)
        squads.append(dict(match_id=mid,on=d,club_id=cid,source=proof,complete_squad=True,
                  admission='EXISTING_VERIFIED_FIXTURE_AND_SOURCE',players=[
                  dict(canonical_player_id=int(p),role=r[0],provider_key='canonical:'+p)
                  for p,r in sorted(panel.items())]))
    f=initialize('HISTORICAL_SQUAD_UNION',unit,catalogue=fixtures,squads=squads,catalogue_complete=True)
    if old:
        previous=bound_population(old)
        for p,v in previous['players'].items():
            if set(v['observed_dates'])-set(f['players'].get(p,{}).get('observed_dates',())):
                held.append([p,'LOST_OBSERVATIONS'])
    if held or not f['observed_population_accepted']:
        return dict(held=held,complete=len(squads),days=len(days),freeze=None)
    verify_scope(db,f,w)
    return dict(held=[],complete=len(days),days=len(days),freeze=f)


def validate_calendar(db, matrix, package, aliases):
    """Use the registered directory. Later spellings must preserve every structured field."""
    from .historical_calendar_review import active_windows
    state=resume(db,'reviewed-calendar')
    check(digest(package)==state['digest'] and package['calendar_sha256']==state['directory']
          and package['review']==state['source'],'CALENDAR_VERSION')
    key=lambda row:(row['unit'],row['day'])
    old={key(r):r for r in package['calendar']}
    current={key(r):r for r in state['calendar']}
    check(len(old)==len(package['calendar'])==len(state['calendar']) and old.keys()==current.keys(),
          'CALENDAR_KEYSET')
    labels={}
    for r in old.values():
        side=r['side']
        if r['labels']:
            labels.setdefault((r['unit'].split(':')[0],r['teams'][side]),set()).add(r['labels'][side])
    for event,r in current.items():
        before=old[event]
        check(dict(r,labels=before['labels'])==before,'CALENDAR_CHANGED')
        if r['labels']!=before['labels']:
            a,b=before['labels'] or before['teams'],r['labels'] or r['teams']
            check(len(a)==len(b)==2 and all(x==y or (pos==r['side'] and
                  labels.get((event[0].split(':')[0],x))=={y}) or any({x,y}<=set(group) for group in aliases)
                  for pos,(x,y) in enumerate(zip(a,b))),'CALENDAR_ALIAS')
    active=active_windows(dict(matrix=matrix))
    check({k for k,d in old}==set(active) and not directory_diff(db,state['calendar'],active)
          and not advancement(db,active),'CALENDAR_GAPS')
    return dict(source=state['digest'],calendar=digest(state['calendar']),counts=dict(Counter(k for k,d in old)))


def recalculate(db,matrix,previous,frozen):
    """Rebuild from the current resolved management spans, never mixing in superseded ones."""
    from .historical_workload.engine import compare_frozen
    from .historical_workload.view import views
    records={}
    for people in previous.values():
        for pid,person in people.items():
            for cid,start,end,kind,proof in person['management']:
                r=[cid,int(pid),start,end,proof,kind]
                records[digest(r)]=r
    current,_,_=views(db,matrix,list(records.values()),{},frozen,resume(db,'careers'))
    compare_frozen(frozen,current)
    return current


def check_delta(old,new,archive,added):
    """A roster-only revision may add unused players, never change prior match loads."""
    mapping={x['other']:x['primary'] for x in archive}
    def facts(view):
        result={}
        for u,g in view.items():
            for p,person in g.items():
                for field in ('included','supplementary','unattributed'):
                    for d,domain,mid,n,role in person[field]:
                        key=u,p,domain,mapping.get(mid,mid)
                        check(key not in result,'AMBIGUOUS_PHYSICAL_KEY')
                        result[key]=d,n,role,field
        return result
    a,b=facts(old),facts(new)
    check(all(b.get(k)==v for k,v in a.items()),'WORKLOAD_REGRESSION')
    fresh=set(b)-set(a)
    expected={(k,str(pid),'C',mid) for k,mid,pid,*_ in added}
    check(fresh==expected and all(b[k][1:3]==(0,'UNUSED_SUBSTITUTE') for k in fresh),'UNEXPECTED_INCREMENT')
    return dict(retained=len(a),listed=len(fresh),prior=digest(sorted(a.items())),current=digest(sorted(b.items())))


def register_unused(db,cid,match,source,entry,pos,read):
    """Recover an unbound native player from the actual fixture, subject to the shared collision gate."""
    from .historical_panel_review import read_panel
    from squad_pipeline.source_player_registration import register
    from hashlib import sha256
    import re
    mid=match['match_id']
    token=source['sha256']
    meta=dict(refs(db,mid,match))[token]
    check(db.in_transaction and source['provider']==meta['provider']=='FotMob' and
          not entry['id'] and source['match']==mid,'NATIVE_SOURCE')
    raw=read(token)
    check(sha256(raw).hexdigest()==token,'SHEET_CHANGED')
    panel=read_panel(raw,meta,match,cid)
    row=panel[pos]
    native=str(row.get('native'))
    check(row['role']=='bench' and row['name']==entry['name'] and row['status']=='UNUSED_SUBSTITUTE'
          and row['derived_minutes']==0 and re.fullmatch('[1-9][0-9]*',native)
          and sum(str(x.get('native'))==native for x in panel)==1,'UNBOUND_NATIVE_ENTRY')
    links={r[0] for r in db.execute("""SELECT player_id FROM verified_identity_links
              WHERE provider='FotMob' AND provider_player_id=?""",(native,))}
    if not links:
        pid=register(db,cid,dict(name=row['name'],provider_key='fotmob:'+native),meta)
        links={r[0] for r in db.execute("""SELECT player_id FROM verified_identity_links
                WHERE provider='FotMob' AND provider_player_id=?""",(native,))}
        check(links=={pid},'NATIVE_REGISTRATION')
    check(len(links)==1,'NATIVE_AMBIGUITY')
    return dict(entry,id=str(next(iter(links))),basis='VERIFIED_FOTMOB_UNUSED',witness=native)


def prepare_squads(db,matrix,units,source,aliases,read,previous):
    """Replay all requested units from their own inputs in the isolated audit transaction."""
    from .historical_integrity import review
    from .historical_grid import build
    from .historical_batch import local_path
    import sqlite3
    local_path(db.execute('PRAGMA database_list').fetchone()[2])
    check(db.in_transaction and db.execute('PRAGMA foreign_keys').fetchone()[0],'SCRATCH_ONLY')
    rows={str(r['club_id'])+':'+r['unit']:r for r in matrix['units'] if not r['data_accepted']}
    check(set(units)<=set(rows),'FROZEN_UNIT')
    version=validate_calendar(db,matrix,source,aliases)
    grid=build(db,{},active=set(units))
    archive=[]
    held=[]
    additions=[]
    for key in sorted(units):
        cid=rows[key]['club_id']
        for e in grid[key]['events']:
            if len(e['ids'])==1:
                continue
            matches=[(int(pid),mid,role,n) for pid,v in previous[key].items()
                     for field in ('included','unattributed','supplementary')
                     for day,domain,mid,n,role in v[field] if domain=='C' and mid in e['ids']]
            votes=Counter(x[1] for x in matches)
            order=sorted(e['ids'],key=lambda m:(-votes[m],m))
            db.execute('SAVEPOINT scope_pair')
            try:
                archive.append(project_pairs(db,cid,order,aliases,retained=matches))
            except (ValueError,sqlite3.IntegrityError) as exc:
                db.execute('ROLLBACK TO scope_pair')
                held.append([key,e['day'],'ALIAS',str(exc)])
            finally:
                db.execute('RELEASE scope_pair')
    first=review(db,units,read)
    for key in sorted(units):
        cid=rows[key]['club_id']
        for e in first[key]['events']:
            if e['tasks'] or len(e['ids'])!=1:
                continue
            mid,=e['ids']
            match=dict(db.execute('SELECT * FROM matches WHERE match_id=?',(mid,)).fetchone())
            present={str(x[0]) for x in db.execute('SELECT player_id FROM squad_observations WHERE club_id=? AND match_id=?',(cid,mid))}
            for s in e['sources']:
                if s['issues'] or s['partial']:
                    continue
                for j,item in enumerate(s['rows']):
                    if item['status']!='UNUSED_SUBSTITUTE' or item['id'] in present:
                        continue
                    if not item['id'] and s['provider']!='FotMob':
                        continue
                    db.execute('SAVEPOINT scope_bench')
                    try:
                        row=item
                        if not row['id']:
                            row=register_unused(db,cid,match,s,item,j,read)
                        panel=dict(s,rows=list(s['rows']))
                        panel['rows'][j]=row
                        add_unused(db,cid,match,panel,row,j)
                        additions.append([key,mid,row['id'],row['basis'],s['sha256']])
                        present.add(row['id'])
                    except (ValueError,sqlite3.IntegrityError) as exc:
                        db.execute('ROLLBACK TO scope_bench')
                        held.append([key,e['day'],'BENCH',str(exc)])
                    finally:
                        db.execute('RELEASE scope_bench')
    second=review(db,units,read)
    output={}
    for key in sorted(units):
        g=second[key]
        if g['reverse'] or g['outside'] or any(len(e['ids'])!=1 for e in g['events']):
            output[key]=dict(held=[['scope','REVERSE_GAP_OR_ALIAS']],freeze=None)
        else:
            output[key]=rebuild(db,rows[key],g['events'])
    return dict(freezes=output,archive=archive,additions=additions,second=second,held=held,calendar=version)
