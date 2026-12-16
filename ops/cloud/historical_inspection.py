"""Read-only review of retained facts, including duplicate candidates and old exclusions."""
import json, sqlite3
from collections import Counter,defaultdict
from contextlib import closing
from ops.cloud.historical_batch import local_path,unit_window
from ops.cloud.historical_coverage import complete_sheet
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_store import digest


def review_accepted(snapshots,rows,store,work,tags):
    import gzip
    from ops.cloud.historical_delivery import download
    from ops.cloud.historical_static import project
    assets={}
    for tag in tags:
        release=store.api('GET',store.base+'/releases/tags/'+tag)
        for a in release['assets']:
            if a['name'].endswith('.json.gz'):
                assets[a['name']]=a
    from ops.cloud.historical_static import frozen_receipts
    receipts={k:json.loads(local_path(v['receipt']).read_bytes()) for k,v in snapshots.items()}
    frozen=frozen_receipts({r['frozen_union_sha256'] for r in receipts.values() if r.get('frozen_union_sha256')})
    result={}
    for k,s in snapshots.items():
        path=local_path(s['database'])
        if sha(path)!=s['sha256']:raise ValueError('HISTORICAL_REFERENCE_CHANGED')
        w=unit_window(rows[k])
        f=frozen.get(receipts[k].get('frozen_union_sha256'))
        static=assets.get(k.replace(':','-').replace('/','_')+'.json.gz')
        equivalent=False
        if static and static.get('digest','').startswith('sha256:'):
            target=work/('review-'+static['name'])
            download(store,dict(id=static['id'],size=static['size'],sha256=static['digest'][7:]),target)
            with gzip.open(target) as z:payload=json.load(z)
            recovered=payload['frozen_roster']
            fingerprint=digest({n:v for n,v in recovered.items() if n!='freeze_sha256'})
            if (fingerprint!=recovered['freeze_sha256'] or fingerprint!=receipts[k]['frozen_union_sha256']
                 or payload['unit_key']!=k or payload['original']['sha256']!=s['sha256']):
                raise ValueError('STATIC_ORIGIN_MISMATCH')
            f=recovered
            exported=project(path,w,f['player_ids'])
            equivalent=exported==payload['facts'] and digest(exported)==payload['facts_sha256']
        ids=set(f['player_ids']) if f else None
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
            data=db.execute("""SELECT a.player_id,a.evidence_scope,a.match_id FROM international_appearances a
                    JOIN international_matches m USING(match_id) WHERE m.madrid_date>=? AND m.madrid_date<?
                    AND a.participation_status='NOT_IN_MATCHDAY_SQUAD'""",(w['start'],w['end_exclusive'])).fetchall()
        selected=[r for r in data if ids is None or r[0] in ids]
        risk=[r for r in selected if not complete_sheet(r[1])]
        result[k]=dict(revision=2,static_equivalent=equivalent,snapshot=s['sha256'],scope='FROZEN' if ids else 'WHOLE_WINDOW_SUPERSET',
                       excluded=len(selected),review=len(risk),prior_substring_hits=sum('COMPLETE' in str(r[1]) for r in risk),
                       scopes=dict(Counter(str(r[1]) for r in risk)),references=sorted(map(digest,map(list,risk))))
    return result


def inspect_scope(db,diffs):
    result={}
    for key,d in diffs.items():
        rows=[]
        for mid,comp,day,_ in d['unmatched_canonical']:
            data=db.execute("""SELECT m.kickoff,m.result,f.home_key,f.away_key FROM matches m
                              JOIN canonical_fixtures f USING(match_id) WHERE m.match_id=?""",(mid,)).fetchone()
            if not data:continue
            names=[db.execute("SELECT name FROM canonical_entities WHERE kind='TEAM' AND entity_id=?",(k,)).fetchone() for k in data[2:]]
            rows.append([mid,comp,day,*data[:2],*[list(v) if v else None for v in names],
                        [list(x) for x in db.execute("SELECT provider,provider_match_id FROM canonical_fixture_sources WHERE match_id=? AND domain='CLUB'",(mid,))]])
        w=d['window']
        pages=Counter()
        for provider,e in db.execute("""SELECT s.provider,s.evidence_json FROM canonical_fixture_sources s JOIN matches m USING(match_id)
                 WHERE s.domain='CLUB' AND ? IN (m.home_id,m.away_id) AND m.local_date>=? AND m.local_date<?""",
                 (w['club_id'],w['start'],w['end_exclusive'])):
            v=json.loads(e)
            if v.get('sha256') and v.get('url'):pages[provider,v['url'],v['sha256']]+=1
        result[key]=dict(unmatched=rows,shared_sources=[[*p,n] for p,n in pages.items() if n>1])
    return result


def reconcile_queue(prior,live,ledger):
    by_url={r['request']['url']:r for r in ledger}
    tasks={t['task_id']:t for t in live}
    counts=Counter()
    for old in prior:
        if old['status']!='RETRY' or old['task_type'] not in ('DISCOVER_SOURCE','ACQUIRE_SOURCE'):continue
        t=tasks.get(old['task_id'])
        r=by_url.get(old['entity'])
        if not t:counts['not_reoffered']+=1
        elif r:
            counts['cache' if r['cached'] else 'requested']+=1
            counts['outcome_'+r['outcome']]+=1
            counts['result_'+t['status']]+=1
        else:counts['unsent_'+t['status']]+=1
    return dict(counts)
