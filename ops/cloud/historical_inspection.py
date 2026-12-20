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
            claims=defaultdict(list)
            for mid,pid,team,status,minutes,url,token,claim in db.execute("""
                SELECT a.match_id,a.player_id,a.represented_team_key,a.participation_status,a.minutes,
                       p.source_url,p.body_sha256,e.claim_json FROM international_appearances a
                JOIN international_matches m USING(match_id)
                JOIN international_fact_evidence e ON e.player_id=a.player_id AND e.match_id=a.match_id
                JOIN persistent_source_evidence p ON p.evidence_id=e.evidence_id
                WHERE m.madrid_date>=? AND m.madrid_date<? AND a.participation_status='NOT_IN_MATCHDAY_SQUAD'
                AND e.accepted=1""",(w['start'],w['end_exclusive'])):
                obj=json.loads(claim)
                claims[mid,pid].append(dict(url=url,sha256=token,claim=obj,team=team,minutes=minutes))
        selected=[r for r in data if ids is None or r[0] in ids]
        risk=[r for r in selected if not complete_sheet(r[1])]
        items=[]
        for pid,scope,mid in risk:
            refs=claims[mid,pid]
            differences=[]
            for ref in refs:
                obj=ref['claim']
                if not isinstance(obj,dict):continue
                expected=dict(match_id=mid,player_id=pid,represented_team_key=ref['team'],
                    participation_status='NOT_IN_MATCHDAY_SQUAD',minutes=ref['minutes'])
                differences.extend(field for field,value in expected.items() if field in obj and str(obj[field])!=str(value))
            items.append(dict(reference=digest([pid,scope,mid]),match=mid,player=pid,scope=scope,
                classification='CLAIM_CONFLICT_REVIEW' if differences else 'REPLAY_REQUIRED' if refs else 'SUPPLEMENT_REQUIRED',
                differences=differences,evidence=refs))
        result[k]=dict(revision=3,items=items,static_equivalent=equivalent,snapshot=s['sha256'],scope='FROZEN' if ids else 'WHOLE_WINDOW_SUPERSET',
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
        duplicates=[]
        for issue in d['conflicts']:
            if len(issue['candidates'])<2:continue
            summaries=[]
            for match in issue['candidates']:
                lines=[]
                for pid,role,status,minutes,token in db.execute("""SELECT o.player_id,o.role,
                       p.participation_status,p.minutes,a.sha256 FROM squad_observations o
                       LEFT JOIN player_match_minutes p USING(club_id,match_id,player_id)
                       LEFT JOIN raw_artifacts a ON a.artifact_id=o.artifact_id
                       WHERE o.club_id=? AND o.match_id=? ORDER BY o.player_id""",(w['club_id'],match)):
                    links=[list(x) for x in db.execute("""SELECT provider,provider_player_id FROM verified_identity_links
                          WHERE player_id=? AND provider_player_id IS NOT NULL ORDER BY 1,2""",(pid,))]
                    lines.append([str(pid),role,status,minutes,links,token])
                summaries.append(dict(match=match,players=lines))
            baseline=Counter(digest(row[:5]) for row in summaries[0]['players'])
            duplicates.append(dict(fixture=issue['fixture']['provider_match_id'],observations=summaries,
               equal_nonempty=bool(baseline) and all(Counter(digest(r[:5]) for r in s['players'])==baseline
                                                      for s in summaries[1:]),decision='HOLD_BOTH_SOURCES'))
        result[key]=dict(unmatched=rows,duplicates=duplicates,shared_sources=[[*p,n] for p,n in pages.items() if n>1])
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


def audit_exclusion(item):
    """Classify the claim; the original frozen snapshot remains immutable."""
    import re
    def valid(token):
        return isinstance(token,str) and bool(re.fullmatch('[0-9a-f]{64}',token))
    if item.get('differences'):return 'CLAIM_CONFLICT_REVIEW'
    if not item.get('evidence'):return 'SUPPLEMENT_REQUIRED'
    mapping=[]
    for entry in item['evidence']:
        c=entry['claim']
        if not isinstance(c,dict) or not valid(entry.get('sha256')):return 'SUPPLEMENT_REQUIRED'
        if (c.get('match_id')!=item['match'] or c.get('player_id')!=item['player'] or
            c.get('represented_team_key')!=entry['team'] or c.get('evidence_scope')!=item['scope'] or
            c.get('participation_status')!='NOT_IN_MATCHDAY_SQUAD' or entry['minutes']!=0 or c.get('minutes')!=0):
            return 'CLAIM_CONFLICT_REVIEW'
        try:context=json.loads(c.get('metadata_json') or '{}')
        except (ValueError,TypeError):return 'SUPPLEMENT_REQUIRED'
        if not isinstance(context,dict):return 'SUPPLEMENT_REQUIRED'
        ref=context.get('source') or {}
        if not isinstance(ref,dict):return 'SUPPLEMENT_REQUIRED'
        if ref.get('sha256')!=entry['sha256'] or ref.get('url')!=entry['url']:return 'REPLAY_REQUIRED'
        if ref.get('matchday_disagreement'):return 'DOCUMENTED_SOURCE_DISAGREEMENT'
        claims=[r for r in context.get('affiliation',[]) if isinstance(r,dict) and r.get('player_id')==item['player']
                and r.get('scope')=='DATED_PUBLISHED_CLUB_CALLUP_AT_EXACT_NATIONAL_FIXTURE'
                and r.get('official_documented_selection') is True and r.get('exact_matchday_exclusion') is True
                and [item['match'],r.get('date')] in r.get('matches',[]) and valid(r.get('sha256'))
                and r.get('source','').startswith('https://') and r.get('exclusion_source','').startswith('https://')
                and r.get('possible_display_names')]
        mapping.append(len(claims)==1 and ref.get('accepted_reference_match')==item['match']
                and valid(ref.get('reference_database_sha256')) and ref.get('status')=='SUCCESS'
                and ref.get('http_status')==200 and ref.get('provider')=='Sky'
                and ref.get('source_locator')=='Existing international_parse.parse_sky: full XI, bench, typed events')
    return 'MAPPABLE_DOCUMENTED_MATCHDAY_EXCLUSION' if all(mapping) else 'REPLAY_REQUIRED'

def minute_routes(db, rows, tasks, discovery):
    """Count remaining player rows, not jobs. Discovery alone proves no minute."""
    states=defaultdict(Counter)
    held=defaultdict(list)
    for job in tasks:
        if job['task_type'] not in ('RESTORE_MINUTES','PARSE_EVIDENCE'):continue
        mid,club,_=job['entity']
        key=job['unit'],mid,club
        states[key][job['task_type']+'/'+job['status']]+=1
        detail=(job.get('result') or {}).get('details') or {}
        if isinstance(detail,dict) and detail.get('reason'):
            held[key].append(dict(task=job['task_type'],status=job['status'],proof=job['entity'][2],
                                  reason=str(detail['reason'])[:160]))
    result={}
    for key,row in rows.items():
        if row['data_accepted'] or row['source_ready']:continue
        w=unit_window(row)
        groups=defaultdict(Counter)
        for mid,status,n in db.execute("""SELECT p.match_id,p.participation_status,count(*)
                FROM player_match_minutes p JOIN matches m USING(match_id)
                WHERE p.club_id=? AND m.local_date>=? AND m.local_date<? AND p.minutes IS NULL
                GROUP BY p.match_id,p.participation_status ORDER BY p.match_id,p.participation_status""",
                (w['club_id'],w['start'],w['end_exclusive'])):
            groups[mid][status or 'UNKNOWN']+=n
        counts=Counter()
        matches=[]
        for mid,roles in groups.items():
            work=states[key,mid,w['club_id']]
            route='REPLAY_TASK' if work else 'DISCOVERY_ONLY' if (mid,key) in discovery else 'NO_MINUTE_ROUTE'
            counts[route]+=sum(roles.values())
            matches.append(dict(match=mid,roles=dict(roles),tasks=dict(work),route=route))
            if held[key,mid,w['club_id']]:matches[-1]['holds']=held[key,mid,w['club_id']]
        result[key]=dict(sql_unknown=sum(counts.values()),matrix_unknown=row['unknown_minutes'],
                         by_route=dict(counts),matches=matches)
    return result
