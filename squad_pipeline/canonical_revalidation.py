"""Versioned cause-specific revalidation; never clears identity conflicts wholesale."""
import json
import re
from datetime import timedelta
from . import canonical_fixture as c
from .pending_matches import policy, clock, dt, iso
from .competition_identity import COMP


def replayable(row):
    error = row['last_error'] or ''
    kind = row['failure_classification']
    if kind == 'UNSUPPORTED_OR_UNKNOWN_COMPETITION':
        return error.startswith(('ParseError:UNSUPPORTED_COMPETITION', 'UNSUPPORTED_COMPETITION'))
    if kind == 'ROSTER_IDENTITY_CONFLICT':
        if error=='ValueError:POSSIBLE_EXISTING_CANONICAL_IDENTITY;VERIFY_PROVIDER_BRIDGE_BEFORE_CREATE' and row['provider']=='FotMob':
            return True
        return error.startswith(('IdentityError:NEW_SOURCE_IDENTITY_UNRESOLVED:',
                                 'IdentityError:VERIFIED_REGISTRY_IDENTITY_REQUIRED:'))
    if kind == 'PARSER_OR_SCHEMA_REGRESSION':
        return error.startswith(('ParseError:', 'ValueError:NO_VERIFIED_PRIMARY_SHEET',
                                 'ValueError:UNBOUND_PLAYER:')) and not any(
            word in error for word in ('MISMATCH','CONFLICT','AMBIGUOUS','CONTRADICT','DUPLICATE'))
    return False


def _check_club_backfill(db, key, pairs):
    """Check one pre-verified Sky side in the caller's atomic apply transaction."""
    if not db.in_transaction or not isinstance(key, str) or not pairs or set(pairs) != {key}:
        raise ValueError('BACKFILL_SCOPE_REQUIRED')
    proof = pairs[key]
    row = db.execute("SELECT * FROM match_retry_queue WHERE match_key=?", (key,)).fetchone()
    if (not row or row['provider'] != 'Sky' or row['state'] != 'QUARANTINED'
            or row['failure_classification'] != 'ROSTER_IDENTITY_CONFLICT'
            or not replayable(row) or not row['canonical_match_id']
            or row['canonical_match_id'] != proof.get('match_id')
            or proof.get('keys') != {'Sky': key}):
        raise ValueError('BACKFILL_ROW_MISMATCH')
    original = json.loads(row['evidence_json']).get('source') or {}
    if (not all(re.fullmatch('[0-9a-f]{64}', proof.get(k) or '')
                for k in ('primary', 'secondary', 'inputs'))
            or original.get('sha256') != proof['primary']
            or proof['primary'] == proof['secondary']
            or not str(proof.get('independent') or '').isdigit()):
        raise ValueError('BACKFILL_EVIDENCE_REQUIRED')


def revalidate(db, at=None, *, verified_pairs=None, reserved=(), club_backfill_key=None):
    """Optional replay scope maps previously paired keys to archive-bound proof."""
    if club_backfill_key is not None:
        _check_club_backfill(db, club_backfill_key, verified_pairs)
    if verified_pairs is not None and not verified_pairs:
        return []
    c.migrate(db);at=at or clock();out=[];p=policy()
    tables=[('match_retry_queue','match_key'),('international_acquisition_queue','task_key')]
    for table,keycol in tables:
        if verified_pairs is not None and table!='match_retry_queue':continue
        if not c.exists(db,table):continue
        sql = "SELECT * FROM "+table+" WHERE state='QUARANTINED'"
        args = ()
        if club_backfill_key is not None:
            sql += " AND match_key=?"
            args = (club_backfill_key,)
        for raw in db.execute(sql, args).fetchall():
            r=dict(raw);task=r[keycol];error=r.get('last_error') or '';candidate=json.loads(r.get('candidate_json') or r.get('payload_json') or '{}')
            if task in reserved or (verified_pairs is not None and task not in verified_pairs):continue
            if table=='international_acquisition_queue':
                history=db.execute('SELECT result_json FROM international_acquisition_history WHERE task_key=? ORDER BY observed_at DESC,event_id DESC LIMIT 1',(task,)).fetchone()
                error=(json.loads(history[0]).get('error') or '') if history else ''
            # Correct diagnostic scope while retaining quarantine and every task.
            wrong_source=any(x in error for x in ('RETURNED_MATCH_ID_MISMATCH','LINEUP_MATCH_ID_MISMATCH'))
            fixture_conflict=any(x in error for x in ('PHYSICAL_MATCH_IDENTITY_CONFLICT','ORDERED_TEAM_ID_MISMATCH','MATCH_KICKOFF_MISMATCH','MATCH_COMPETITION_ID_MISMATCH'))
            if wrong_source or fixture_conflict:
                classification='SOURCE_MATCH_ID_MISMATCH' if wrong_source else 'FIXTURE_IDENTITY_CONFLICT'
                if r['failure_classification']!=classification:
                    evidence=dict(rule=c.VERSION,original_error=error,reason='DIAGNOSTIC_SCOPE_ONLY;NO_RESOLUTION_OR_RETRY')
                    event=c.digest([table,task,classification,'CLASSIFY_ONLY'])
                    db.execute('INSERT OR IGNORE INTO canonical_revalidation_events VALUES(?,?,?,?,?,?,?)',(event,table,task,r['failure_classification'],classification,'CLASSIFY_ONLY',c.encoded(evidence)))
                    db.execute('UPDATE '+table+' SET failure_classification=? WHERE '+keycol+'=?',(classification,task))
                    out.append(dict(queue=table,task_key=task,action='CLASSIFY_ONLY',classification=classification))
                continue
            reason=None
            proof=verified_pairs.get(task) if verified_pairs is not None else None
            if proof is not None:
                label=proof['label']
                if (not replayable(r)
                    or label not in COMP or str(COMP[label])!=proof['competition']
                    or proof['keys'].get(r['provider'])!=task or r['club_id']!=proof['club']
                    or r['match_date']!=proof['date']):
                    raise ValueError('REPLAY_PROOF_MISMATCH')
                if r['provider']=='FotMob':
                    if (candidate.get('task_kind')!='CLUB_CROSSCHECK' or
                            candidate.get('archive_tag')!=proof['tag'] or
                            candidate.get('archive_digest',proof['digest'])!=proof['digest']):
                        raise ValueError('REPLAY_ARCHIVE_MISMATCH')
                    candidate['archive_digest']=proof['digest']
                    db.execute('UPDATE match_retry_queue SET candidate_json=? WHERE match_key=?',
                               (c.encoded(candidate),task))
                elif r['provider']!='Sky' or candidate.get('catalog_competition')!=label:
                    raise ValueError('REPLAY_LABEL_MISMATCH')
                reason='VERIFIED_PAIRED_EVIDENCE';classification='TEMPORARY_SOURCE_INCOMPLETE'
            elif error.startswith('ParseError:UNSUPPORTED_COMPETITION') and candidate.get('catalog_competition') in COMP:
                reason='VERIFIED_COMPETITION_ALIAS_ADAPTER_AVAILABLE';classification='TEMPORARY_SOURCE_INCOMPLETE'
            elif r.get('entity_type')=='NATIONAL_TEAM_FIXTURES' and any(x in error for x in ('HTTP_429','HTTP_500','HTTP_502','HTTP_503','HTTP_504')):
                reason='TRANSIENT_TEAM_DIRECTORY_RESPONSE';classification='TEMPORARY_SOURCE_UNAVAILABLE'
            if not reason:continue
            expired = at-dt(r.get('match_completion_at') or r.get('completion_at') or r['first_observed_at']) >= timedelta(hours=p['escalate_after_hours'])
            if expired and club_backfill_key is None:
                action='REQUIRES_REVIEW_RETRY_AGE_EXHAUSTED'
                state='HUMAN_REVIEW';next_at=None
            else:action='PENDING_RETRY';state='PENDING';next_at=iso(at)
            evidence=dict(rule=c.VERSION,reason=reason,original_error=error,original_state=r['state'],first_observed_at=r['first_observed_at'],window_policy=p)
            if club_backfill_key is not None:
                evidence['mode']='VERIFIED_CLUB_BACKFILL'
                evidence['age_exempted']=expired
            if proof is not None:evidence['competition_pair']=proof
            event=c.digest([table,task,classification,action]+([proof] if proof is not None else []))
            if db.execute('SELECT 1 FROM canonical_revalidation_events WHERE event_id=?',(event,)).fetchone():continue
            db.execute('INSERT INTO canonical_revalidation_events VALUES(?,?,?,?,?,?,?)',(event,table,task,r['failure_classification'],classification,action,c.encoded(evidence)))
            db.execute('UPDATE '+table+' SET state=?,failure_classification=?,next_retry_at=? WHERE '+keycol+'=?',(state,classification,next_at,task))
            if table=='match_retry_queue':db.execute('UPDATE match_retry_queue SET escalation_status=? WHERE match_key=?',('NONE' if state=='PENDING' else 'MAX_RETRY_AGE_REACHED',task))
            out.append(dict(queue=table,task_key=task,action=action,reason=reason))
    return out
