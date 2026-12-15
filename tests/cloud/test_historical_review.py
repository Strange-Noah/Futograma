import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from ops.cloud import historical_batch as batch


class HistoricalReview(unittest.TestCase):
    def test_equal_counts_new_minutes_and_new_evidence(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(batch, 'ROOT', Path(tmp)):
            path = Path(tmp) / 'candidate.sqlite'
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE matches(match_id,competition_id,local_date,kickoff);
                CREATE TABLE player_match_minutes(match_id,club_id,player_id,minutes);
                CREATE TABLE international_matches(match_id,madrid_date);
                CREATE TABLE international_appearances(match_id,player_id,minutes);
                INSERT INTO matches VALUES(1,1,'2024-08-05','12'),(2,2,'2024-08-11','12');
                INSERT INTO player_match_minutes VALUES(1,1,5,90),(2,1,5,NULL);
            """)
            row = dict(unit='2024/25-H1', club_id=1, data_accepted=False)
            batch.recount(path, row)
            self.assertEqual((row['canonical_matches'],row['unknown_minutes'],row['club_minutes']), (2,1,90))
            self.assertEqual([c['numeric_minutes'] for c in row['club_competition_coverage']], [1,0])
            proof = Path(tmp) / 'proof'
            proof.write_text('a')
            def key():
                return batch.review_key(batch.sha(path), 'plan', [proof])
            original = key()
            self.assertEqual(key(), original)
            proof.write_text('b')
            new = key()
            self.assertNotEqual(new, original)
            db.execute('UPDATE player_match_minutes SET minutes=80 WHERE minutes=90')
            db.commit()
            db.close()
            self.assertNotEqual(key(), new)
            batch.recount(path, row)
            self.assertEqual((row['canonical_matches'],row['unknown_minutes'],row['club_minutes']), (2,1,80))

    def test_large_frozen_index(self):
        from ops.cloud.historical_delivery import HistoricalStore
        from unittest.mock import Mock
        store = Mock(base='/repos/test')
        store.api.return_value = dict(sha='a',encoding='base64',content='e30=')
        self.assertEqual(HistoricalStore.read_content(store, dict(sha='a',encoding='none',content='')), b'{}')
        store.api.assert_called_once_with('GET','/repos/test/git/blobs/a')
        with self.assertRaises(ValueError):
            HistoricalStore.read_content(store, dict(sha='b',encoding='none',content=''))

    def test_ref_visibility_only_retries_unchanged_parent(self):
        from ops.cloud.historical_delivery import HistoricalStore, GitHubStore, StaleWriter
        store = HistoricalStore('private/repo','unused','codex/historical-example')
        def ref(commit):
            return dict(object=dict(sha=commit))
        args = ('PATCH',store.base + '/git/refs/heads/' + store.ref,dict(sha='next',force=False))
        with patch('time.sleep'), patch.object(GitHubStore,'api') as api:
            api.side_effect = [ref('next'),dict(parents=[dict(sha='base')]),ref('base'),ref('next')]
            self.assertEqual(store.api(*args),ref('next'))
            api.side_effect = [ref('next'),dict(parents=[dict(sha='base')]),ref('third')]
            with self.assertRaises(StaleWriter):
                store.api(*args)

    def test_roster_requires_exact_days_and_original_fingerprint(self):
        from ops.cloud.historical_frozen_scope import verify_scope,digest
        from contextlib import closing
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE matches(match_id,local_date);
                CREATE TABLE squad_observations(club_id,match_id,player_id,role);
                CREATE TABLE player_match_minutes(club_id,match_id,player_id,participation_status,minutes);
                INSERT INTO matches VALUES(1,'2024-08-05');
            """)
            for pid in range(11):
                db.execute("INSERT INTO squad_observations VALUES(1,1,?,'starters')",(pid,))
                db.execute("INSERT INTO player_match_minutes VALUES(1,1,?,'STARTER',90)",(pid,))
            unit = dict(club_id=1,start='2024-07-01',end_exclusive='2025-01-01')
            freeze = dict(player_ids=list(range(11)),observed_population_accepted=True,unit=unit,
                players={str(i):dict(observed_dates=['2024-08-05']) for i in range(11)},
                verified_full_squads=1,required_squads=1,catalogue_fixtures=1,
                missing_squads=[],unresolved_source_entities=[])
            freeze['freeze_sha256'] = digest(freeze)
            self.assertEqual(len(verify_scope(db,freeze,unit)),1)
            db.execute("UPDATE matches SET local_date='2024-08-06'")
            with self.assertRaisesRegex(ValueError,'OBSERVATION_SCOPE_CONFLICT'):
                verify_scope(db,freeze,unit)
            freeze['players']['3']['observed_dates'] = ['2024-08-06']
            with self.assertRaisesRegex(ValueError,'SCOPE_UNVERIFIED'):
                verify_scope(db,freeze,unit)

    def test_bounded_followup(self):
        from ops.cloud.historical_delivery import next_review
        request = dict(next_review_units=['b','c'])
        metrics = dict(conflicts=0,source_work_required=2)
        report = dict(audits={'a':dict(audit=dict(metrics=metrics),audit_sha256='ok')},database='db',code='v')
        def check():
            return next_review(request,report,{'a':3},{'a','b','c'},{'b':dict(database_sha256='db',code='v')})
        self.assertEqual(check(),['c'])
        metrics['source_work_required'] = 3
        self.assertEqual(check(),[])
        metrics.update(source_work_required=1,conflicts=1)
        self.assertEqual(check(),[])
        metrics['conflicts'] = 0
        request['continuation_of'] = 'parent'
        self.assertEqual(check(),[])

    def test_blocked_html_is_not_a_match_response(self):
        from squad_pipeline.live_sources import challenge_only
        self.assertTrue(challenge_only(b'<html><title>Provider</title>Cloudflare Turnstile'))
        self.assertFalse(challenge_only(b'<html>Match report'))

    def test_unverified_registration_rejected(self):
        from ops.cloud.historical_frozen_scope import verified_registrations
        with self.assertRaisesRegex(ValueError,'REGISTRATION_EVIDENCE_CONFLICT'):
            verified_registrations(None,{}, {},dict(body='e30=',sha256='bad'))

    def test_new_match_requires_bound_registration_and_digest(self):
        from ops.cloud.historical_national_fixture import apply_fixture
        with self.assertRaisesRegex(ValueError,'KNOCKOUT_REQUIRES_VERIFIED_REGISTRATION'):
            apply_fixture(None,dict(kind='VERIFIED_KNOCKOUT'),None,{})
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/'bodies').mkdir()
            (root/'bodies'/('a'*64+'.response')).write_bytes(b'not the expected source')
            with self.assertRaisesRegex(ValueError,'NATIONAL_SOURCE_DIGEST_MISMATCH'):
                apply_fixture(None,dict(official=dict(content_sha256='a'*64)),root,{})
