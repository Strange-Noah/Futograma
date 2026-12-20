"""Verify a registered, empty club side from real primary evidence and independent histories."""
from datetime import timedelta
from hashlib import sha256
import json
import os
import re
import sqlite3
from contextlib import nullcontext

from squad_pipeline.canonical_revalidation import replayable, revalidate
from squad_pipeline.live_ingest import task
from squad_pipeline.live_parse import canon, sky_detail, COMP
from squad_pipeline import pending_matches as retry
from .club_identity_review import require
from .club_bound_identity import prepare_bound
from .retained_scope import records
from . import club_reconciliation as cross


def primary(db,mid,club,f):
    links=list(db.execute("SELECT provider_match_id FROM canonical_fixture_sources "
                          "WHERE match_id=? AND provider='Sky' AND domain='CLUB'",(mid,)))
    require(len(links)==1,'AMBIGUOUS_PRIMARY_BINDING')
    native=links[0][0]
    rows=list(db.execute("SELECT * FROM match_retry_queue WHERE provider='Sky' AND provider_match_id=? AND club_id=?",
                         (native,club)))
    require(len(rows)==1,'NO_UNIQUE_ORIGINAL_TASK')
    row=dict(rows[0])
    candidate=json.loads(row['candidate_json'])
    require(row['canonical_match_id']==mid and row['match_date']==f['kickoff'][:10] and
            row['state'] in ('QUARANTINED','HUMAN_REVIEW') and replayable(row) and
            row['match_key']==retry.key(candidate) and candidate['club_id']==club and
            candidate['date']==row['match_date'] and row['url']==candidate['url'] and
            candidate.get('catalog_provider_id')==native and candidate.get('catalog_completed') and
            re.fullmatch('https://www[.]skysports[.]com/football/[a-zA-Z0-9-]+/teams/'+native,row['url']),
            'ORIGINAL_SCOPE_MISMATCH')
    return row,candidate


def inspect_sheet(db,mid,club,f,entry,record,body,*,refresh=False):
    row,candidate=entry
    source=json.loads(row['evidence_json'])['source']
    require(record['status']=='SUCCESS' and record['url']==source['url']==candidate['url']
            and sha256(body).hexdigest()==record['sha256'] and (source['sha256']==record['sha256'] or refresh),'ORIGINAL_CAPTURE_CHANGED')
    data=body.decode()
    context=retry.sky_context(data,candidate)
    require(context['confirmed_full_time'] and context['fixture_identity_agrees'],'UNVERIFIED_PRIMARY')
    fx,sheets=sky_detail(data,dict(record,catalog_candidate=candidate))
    [sheet]=[x for x in sheets if x['club_id']==club]
    require(all(fx[k]==f[k] for k in ('home_team','away_team','score')) and
            str(fx['competition_id'])==str(f['competition_id']) and
            str(COMP.get(candidate.get('catalog_competition')))==str(f['competition_id']) and
            cross.instant(fx['kickoff'])==cross.instant(f['kickoff']) and
            fx['match_date']==row['match_date'],'PRIMARY_CANONICAL_CONFLICT')
    from squad_pipeline.club_calendar import roster
    require(roster(db,mid,club)!='COMPLETE','SIDE_ALREADY_PRESENT')
    return fx,sheet


def apply_verified(db,mid,fx,sheet,secondary,source,day):
    require(db.in_transaction,'TRANSACTION_REQUIRED')
    out=cross.reconcile(db,fx,sheet,secondary,source,os.environ['GITHUB_RUN_ID'],day,
                        {},{},cross.official_fetcher(None,{},{}))
    require(out['match_id']==mid and not out['updated_rows'] and out['repeat']=='UNCHANGED','NOT_ADDITIVE')
    roster={cross.lookup(db,sheet['club_id'],person):person for person in sheet['players']}
    require(None not in roster and len(roster)==len(sheet['players']),'DUPLICATE_IDENTITY')
    actual=list(db.execute('SELECT player_id,minutes,participation_status FROM player_match_minutes '
                           'WHERE match_id=? AND club_id=?',(mid,sheet['club_id'])))
    for pid,minutes,status in actual:
        if pid in roster:
            player=roster.pop(pid)
            require((minutes,status)==(player['derived_minutes'],player['status']),'UNEXPECTED_FACT')
        else:
            require(status=='NOT_IN_MATCHDAY_SQUAD' and minutes==0,'UNEXPECTED_PLAYER')
    require(not roster,'INCOMPLETE_INSERT')
    return out


def disposition(db,mid,fx,sheet,secondary,src,entry,at,report,trial=False,*,club_backfill_key=None):
    row,candidate=entry
    age=at-retry.dt(row['match_completion_at'] or row['first_observed_at'])
    report['age_hours']=int(age.total_seconds()//3600)
    expired=age>=timedelta(hours=retry.policy()['escalate_after_hours'])
    report['clock']=row['match_completion_at'] or row['first_observed_at']
    if club_backfill_key is not None:
        require(not trial and club_backfill_key==row['match_key']==retry.key(candidate)
                and mid==row['canonical_match_id'] and report.get('capture')=='ORIGINAL'
                and report.get('status')=='REVIEW_CANDIDATE' and report.get('issues')==[]
                and report.get('queue')==[] and len(report.get('candidates',[]))==1
                and report.get('primary_digest')==sheet['source']['sha256']
                and report.get('digest')==src['sha256'],
                'BACKFILL_NOT_VERIFIED')
    if (expired and club_backfill_key is None) or row['state']=='HUMAN_REVIEW':
        report['review']='HUMAN_REVIEW'
        if not trial:return
    require(trial or (row['state']=='QUARANTINED' and age>=timedelta(0) and
                      row['failure_classification']=='ROSTER_IDENTITY_CONFLICT'),'REVIEW_REQUIRED')
    nested=club_backfill_key is not None and db.in_transaction
    require(db.in_transaction if trial else nested or not db.in_transaction,'CLEAN_TRANSACTION_REQUIRED')
    if trial:
        return apply_verified(db,mid,fx,sheet,secondary,src,at.date().isoformat())
    require(not any(b.get('rule')=='ISOLATED_CROSS_MATCH_REVIEW'
                    for b in sheet['source'].get('identity_bridges',[])),'MANUAL_ALIAS_REVIEW')
    proof=dict(keys={'Sky':row['match_key']},competition=str(fx['competition_id']),
               label=candidate['catalog_competition'],club=sheet['club_id'],date=row['match_date'],
               primary=sheet['source']['sha256'],secondary=src['sha256'],independent=report['candidates'][0],
               inputs=report['fingerprint'])
    if club_backfill_key is not None:
        proof['match_id']=mid
    with nullcontext(db) if nested else db:
        if not nested:db.execute('BEGIN IMMEDIATE')
        fresh=db.execute('SELECT * FROM match_retry_queue WHERE match_key=?',(row['match_key'],)).fetchone()
        require(dict(fresh)==row,'RETRY_ROW_CHANGED')
        changed=revalidate(db,at,verified_pairs={row['match_key']:proof},
                           club_backfill_key=club_backfill_key)
        require(len(changed)==1 and changed[0]['action']=='PENDING_RETRY','NOT_REVALIDATED')
        out=apply_verified(db,mid,fx,sheet,secondary,src,at.date().isoformat())
        task(db,candidate,dict(out),os.environ['GITHUB_RUN_ID'],commit=False,at=at)
        status=db.execute('SELECT state,canonical_match_id,next_retry_at FROM match_retry_queue '
                          'WHERE match_key=?',(row['match_key'],)).fetchone()
        require(tuple(status)==('RESOLVED',mid,None),'SOURCE_CLOSURE_FAILED')
    report.update(review='RESOLVED',inserted=out['inserted_rows'])
    if club_backfill_key is not None:return out


def examiner(db,client,captures,archive,at,read=None):
    index={}
    def evaluate(report,mid,club,f,claims,src,players):
        if report['status']!='REVIEW_CANDIDATE' or report['queue']:
            report['review']='PAIR_OR_TEAM_REVIEW'
            return
        try:
            entry=primary(db,mid,club,f)
            row,candidate=entry
            report['requires_age_review']=(at-retry.dt(row['match_completion_at'] or row['first_observed_at'])>=timedelta(hours=retry.policy()['escalate_after_hours']))
            url=row['url']
            if not index:
                for bundle in ([captures,archive] if archive else [captures]):
                    for rec,raw in records(bundle):
                        if rec['url'].startswith('https://www.skysports.com/football/'):
                            index[(rec['url'],rec['sha256'])]=(rec,raw.encode())
                index[None]=True
            digest=json.loads(row['evidence_json'])['source']['sha256']
            saved=index.get((url,digest))
            if not saved and read:
                retained=read(row)
                if retained:
                    for rec,raw in records(retained):
                        if rec['url'].startswith('https://www.skysports.com/football/'):
                            index[(rec['url'],rec['sha256'])]=(rec,raw.encode())
                    saved=index.get((url,digest))
            if not saved and client.calls>=client.budget:
                report.update(review='PRIMARY_DEFERRED',retry_evidence=True,status='DEFERRED')
                return
            record,body=saved or client.fetch(url,'match_detail',conditional=False)
            if record.get('status')!='SUCCESS':
                report.update(review='NO_PRIMARY_CAPTURE',status='UNAVAILABLE',retry_evidence=True)
                return
            refreshed=digest!=record['sha256']
            fx,sheet=inspect_sheet(db,mid,club,f,entry,record,body,refresh=refreshed)
            report.update(original_sha=digest,primary_digest=record['sha256'],capture='REFRESHED' if refreshed else 'ORIGINAL')
            if refreshed:
                # A newly acquired display may be reviewed but cannot unlock the old failure.
                report['review']='REFRESHED_REVIEW_ONLY'
            proof,blockers=prepare_bound(db,club,fx['match_date'],sheet['players'],players,claims)
            report.update(proof_count=len(proof),issues=blockers,proofs=proof)
            if blockers:
                report['review']='IDENTITY_OR_MINUTE_REVIEW'
                return
            if refreshed:return
            sheet['source']['identity_bridges']=proof
            disposition(db,mid,fx,sheet,players,src,entry,at,report)
        except (ValueError,KeyError,TypeError,StopIteration,IndexError,cross.Conflict,cross.IdentityError) as exc:
            report.update(review='HOLD',reason=str(exc).split(':')[0][:85])
    return evaluate


def isolated_scope(db,mid,club,fx,sheet,players,claims):
    """Reconcile a fixture-specific spelling only. No global team aliases, no release authority."""
    home=claims[0]['home']
    away=claims[0]['away']
    own='home' if str(home['id'])==str(club) else 'away'
    other='away' if own=='home' else 'home'
    require(str(claims[0][own]['id'])==str(club) and
            canon(claims[0][own]['name'])==fx[own+'_team'] and
            fx[own+'_id']==club and str(claims[0][other]['id']).isdigit() and
            str(claims[0][other]['id'])!=str(club),'ORDERED_NATIVE_TEAM_CONFLICT')
    same_day=registered_on(db,club,fx['match_date'])
    require(mid in same_day,'AMBIGUOUS_CLUB_FIXTURE')
    require(len({str(c['player_provider_id']) for c in claims
                 if str(c['represented_team_provider_id'])==str(club)})>=2,
            'INSUFFICIENT_PERSONAL_HISTORY')
    # Neither the kit number nor the order of a published lineup supplies the identity.
    starters={cross.lookup(db,club,p) for p in sheet['players'] if p['status']=='STARTER'}
    native={m['provider_player_id'] for m in players if m['participation_status']=='STARTER'}
    matches={r[0] for i in native for r in db.execute("SELECT player_id FROM verified_identity_links "
        "WHERE provider='FotMob' AND provider_player_id=?",(i,))}
    require(len(starters)==11 and None not in starters and starters==matches,'STARTER_SET_CONFLICT')
    return dict(scope='REVIEW_ONLY',other_id=str(claims[0][other]['id']),label=claims[0][other]['name'],
                registered=fx[other+'_team'],starters=len(starters))


def require_distinct(db,club,fx):
    """Never create a sibling solely on an offset to the same scheduled fixture."""
    from squad_pipeline import canonical_fixture as cf
    for mid in registered_on(db,club,fx['match_date']):
        time,state=cf.value(db,mid,'kickoff')
        meta=cf.metadata(db,mid)
        require(state=='VERIFIED' and time and time!=cf.instant(fx['kickoff']) and
                all(meta[k+'_team'] for k in ('home','away')) and
                any(canon(meta[k+'_team'])!=fx[k+'_team'] for k in ('home','away')),
                'POSSIBLE_SAME_FIXTURE')


def registered_on(db,club,day):
    """Include registered fixtures with no materialized match yet. Keep disputed dates blocking."""
    team='club:'+str(club)
    return {mid for mid,local,raw in db.execute("""
        SELECT cf.match_id,m.local_date,v.value_json
        FROM canonical_fixtures cf
        LEFT JOIN matches m USING(match_id)
        LEFT JOIN canonical_field_values v ON v.match_id=cf.match_id AND v.field='kickoff'
        WHERE cf.domain='CLUB' AND ? IN (cf.home_key,cf.away_key)
        """,(team,)) if local==day or (raw and (json.loads(raw) or '')[:10]==day)}
