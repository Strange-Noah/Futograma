"""An explicit verified club backfill may pass the retry clock, never a conflict."""
from datetime import datetime, timedelta, timezone
import json
import os
import sqlite3
import unittest
from unittest.mock import patch

from ops.cloud import club_side_review as side
from squad_pipeline import pending_matches as queue
from squad_pipeline.canonical_revalidation import revalidate


class ScopedBackfill(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        queue.migrate(self.db)
        self.db.execute("""CREATE TABLE live_tasks(url TEXT PRIMARY KEY,club_id,date,provider,
            status,attempts,next_retry,last_error,last_run,payload_json)""")
        start = datetime(2025, 1, 2, tzinfo=timezone.utc)
        self.at = start + timedelta(hours=168)
        self.primary = {'sha256': 'a'*64}
        self.secondary = {'sha256': 'b'*64}
        for native in ('8', '7'):
            self.candidate = dict(club_id=1, provider='Sky', date='2025-01-01',
                                  catalog_competition='Spanish Copa del Rey',
                                  catalog_provider_id=native, url='https://example.org/'+native)
            queue.observe(self.db, self.candidate, dict(status='VALIDATION_FAILED',
                          match_id='m'+native, source=self.primary,
                          error='IdentityError:NEW_SOURCE_IDENTITY_UNRESOLVED:test'), 'test', start)
        self.db.commit()
        self.key = queue.key(self.candidate)
        self.row = self.read()
        self.report = dict(capture='ORIGINAL', status='REVIEW_CANDIDATE', issues=[],
                           candidates=['22'], queue=[], fingerprint='f'*64,
                           primary_digest='a'*64, digest='b'*64)
        self.sheet = dict(club_id=1, source=self.primary)

    def test_original_key_savepoint_and_late_revalidation(self):
        from ops.cloud import season_recovery as sr
        import hashlib
        db=self.db
        db.executescript("""
            create table if not exists canonical_fixture_sources(domain,provider,provider_match_id,match_id,detail);
            create table if not exists canonical_revalidation_events(event_id primary key,queue,task_key,old,new,action,evidence_json);
            create table cloud_evidence_blobs(payload_sha256 primary key,payload_gzip);
            create trigger interrupt before update on match_retry_queue when new.state='RESOLVED'
            begin select raise(ignore); end;
        """)
        db.execute("update match_retry_queue set state='HUMAN_REVIEW',escalation_status='MAX_RETRY_AGE_REACHED'")
        rec=dict(url=self.candidate['url'],sha256=hashlib.sha256(b'real').hexdigest(),http_status=200,
                 transport_mode='REAL_HTTP',status='SUCCESS',response_timestamp='2025-01-02T00:00:00Z')
        sheet=dict(provider='Sky',source=rec,club_id=1)
        fixture=dict(match_state='COMPLETED',match_date='2025-01-01',source_team_names=dict(home='A',away='B'))
        def run():
            return sr.reconcile_sources(db,{},self.at+timedelta(hours=1),keys={self.key})
        with (patch.object(sr,'evidence',return_value=(rec,b'real')), patch.object(
                sr,'sky_detail',return_value=(fixture,[sheet])),patch.object(sr,'verified_fixture'),patch.object(
                sr.auto,'registered_on',return_value=['m7']),patch.object(sr.cf,'metadata',return_value=dict(home_team_id='A',away_team_id='B')),
                patch.object(sr.cf,'resolve_entity',return_value=None),patch.object(sr.cal,'roster',return_value='COMPLETE'),
                patch.object(sr,'check_workload',return_value=[[1,2]])):
            self.assertEqual(run()[0][2],'STALE')
            self.assertEqual(db.execute('select count(*) from canonical_revalidation_events').fetchone()[0],0)
            self.assertEqual(db.execute('select count(*) from cloud_evidence_blobs').fetchone()[0],0)
            db.execute('drop trigger interrupt')
            self.assertEqual(run()[0][1],'LINKED')
            self.assertEqual(run(),[])
            self.assertEqual(db.execute('select count(*) from canonical_revalidation_events').fetchone()[0],1)
            self.assertIsNone(self.read()['next_retry_at'])
            for error in ('SKY_NOT_FULL_TIME','NOT_CONFIRMED_FULL_TIME'):
                queue.observe(db,self.candidate,dict(status='PENDING',error=error),error,self.at)
                self.assertEqual(self.read()['state'],'RESOLVED')
            self.assertEqual(self.read()['evidence_json'],self.row['evidence_json'])
            self.assertEqual(db.execute("select count(*) from match_retry_queue where state='HUMAN_REVIEW'").fetchone()[0],1)

    def read(self):
        return dict(self.db.execute('SELECT * FROM match_retry_queue WHERE match_key=?',
                                    (self.key,)).fetchone())

    def apply(self, key=None, failure=None):
        with patch.dict(os.environ, GITHUB_RUN_ID='1'), patch.object(
                side, 'apply_verified', side_effect=failure, return_value=dict(
                    status='UPDATED_MATCH', match_id='m7', inserted_rows=1)):
            side.disposition(self.db, 'm7', {'competition_id': 138}, self.sheet, [],
                             self.secondary, (self.row, self.candidate), self.at, self.report,
                             club_backfill_key=key)

    def test_daily_still_stops_at_168(self):
        self.apply()
        self.assertEqual(self.report['review'], 'HUMAN_REVIEW')
        self.assertEqual(self.read(), self.row)

    def test_backfill_commits_only_addressed_side_and_preserves_history(self):
        self.apply(self.key)
        after = self.read()
        self.assertEqual(after['state'], 'RESOLVED')
        self.assertEqual(after['first_observed_at'], self.row['first_observed_at'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM match_retry_history').fetchone()[0], 3)
        self.assertEqual(self.db.execute('SELECT state FROM match_retry_queue WHERE match_key<>?',
                                        (self.key,)).fetchone()[0], 'QUARANTINED')
        evidence, = self.db.execute('SELECT evidence_json FROM canonical_revalidation_events').fetchone()
        self.assertTrue(json.loads(evidence)['age_exempted'])
        self.assertFalse(queue.due_candidates(self.db, self.at))

    def test_stale_or_wrong_key_never_writes(self):
        with self.assertRaisesRegex(ValueError, 'BACKFILL_NOT_VERIFIED'):
            self.apply('other')
        self.db.execute('UPDATE match_retry_queue SET attempt_count=19')
        self.db.commit()
        with self.assertRaisesRegex(ValueError, 'RETRY_ROW_CHANGED'):
            self.apply(self.key)
        self.assertEqual(self.read()['state'], 'QUARANTINED')

    def test_disputed_and_isolated_aliases_stay_held(self):
        self.report['issues'] = ['PLAYER_LINK_CONFLICT']
        with self.assertRaisesRegex(ValueError, 'BACKFILL_NOT_VERIFIED'):
            self.apply(self.key)
        self.report['issues'] = []
        self.primary['identity_bridges'] = [{'rule': 'ISOLATED_CROSS_MATCH_REVIEW'}]
        with self.assertRaisesRegex(ValueError, 'MANUAL_ALIAS_REVIEW'):
            self.apply(self.key)
        self.assertEqual(self.read(), self.row)

    def test_no_unscoped_or_bulk_exception(self):
        with self.assertRaisesRegex(ValueError, 'BACKFILL_SCOPE_REQUIRED'):
            revalidate(self.db, self.at, club_backfill_key=self.key)
        self.db.execute('BEGIN')
        with self.assertRaisesRegex(ValueError, 'BACKFILL_SCOPE_REQUIRED'):
            revalidate(self.db, self.at, verified_pairs={self.key: {}, 'other': {}},
                       club_backfill_key=self.key)

    def test_original_digest_is_mandatory(self):
        self.report['primary_digest'] = self.primary['sha256'] = 'c'*64
        with self.assertRaisesRegex(ValueError, 'BACKFILL_EVIDENCE_REQUIRED'):
            self.apply(self.key)
        self.assertEqual(self.read(), self.row)

    def test_manual_hold_survives(self):
        self.db.execute("UPDATE match_retry_queue SET state='HUMAN_REVIEW'")
        self.db.commit()
        self.row = self.read()
        self.apply(self.key)
        self.assertEqual(self.read(), self.row)
        self.assertEqual(self.report['review'], 'HUMAN_REVIEW')

    def test_failed_apply_rolls_back_retry_state(self):
        with self.assertRaisesRegex(ValueError, 'injected'):
            self.apply(self.key, ValueError('injected'))
        self.assertEqual(self.read(), self.row)
        self.assertEqual(self.db.execute('SELECT count(*) FROM match_retry_history').fetchone()[0], 2)

    def test_outer_rollback_restores_both_identity_and_closure(self):
        self.db.execute('CREATE TABLE binding (id INTEGER PRIMARY KEY)')
        self.db.execute('BEGIN IMMEDIATE')
        self.db.execute('INSERT INTO binding VALUES(1)')
        self.apply(self.key)
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.read()['state'], 'RESOLVED')
        self.db.rollback()
        self.assertEqual(self.read(), self.row)
        self.assertEqual(self.db.execute('SELECT * FROM binding').fetchall(), [])

    def test_daily_does_not_inherit_scoped_transaction(self):
        self.db.execute('BEGIN IMMEDIATE')
        self.apply()
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.read(), self.row)
        self.db.rollback()

    def test_second_attempt_with_original_record_is_stale(self):
        self.apply(self.key)
        with self.assertRaisesRegex(ValueError, 'RETRY_ROW_CHANGED'):
            self.apply(self.key)
        self.assertEqual(self.read()['state'], 'RESOLVED')
