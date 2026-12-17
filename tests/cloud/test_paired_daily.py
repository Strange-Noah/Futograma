from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ops.cloud import paired_recovery as pairs
from squad_pipeline import pending_matches as queue
from squad_pipeline.canonical_revalidation import revalidate


class DailyPairs(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory=sqlite3.Row
        queue.migrate(self.db)
        self.at=datetime(2025,1,2,tzinfo=timezone.utc)
        self.sky=dict(club_id=1,date='2025-01-01',provider='Sky',catalog_provider_id='10',
                      url='https://example.org/10',catalog_competition='La Liga')
        self.other=dict(club_id=1,date='2025-01-01',provider='FotMob',task_kind='CLUB_CROSSCHECK',
                        provider_match_id='20',archive_tag='daily-evidence-2',url='https://example.org/20')
        for c in (self.sky,self.other):
            queue.observe(self.db,c,dict(status='VALIDATION_FAILED',
                          error='ParseError:UNSUPPORTED_COMPETITION:None'),'first',self.at)
        with self.db:
            revalidate(self.db,self.at,reserved=pairs.reserve(self.db,self.at))
        self.client=SimpleNamespace(calls=0,budget=5)

    def test_reservation_and_age(self):
        self.assertFalse(queue.due_candidates(self.db,self.at))
        self.assertEqual(len(pairs.reserve(self.db,self.at+timedelta(hours=96))),2)
        pairs.reserve(self.db,self.at+timedelta(hours=168))
        self.assertEqual(self.db.execute("SELECT count(*) FROM match_retry_queue WHERE state='HUMAN_REVIEW'").fetchone()[0],2)
        self.assertFalse(list(pairs.groups(self.db)))

    def test_unrelated_and_contradictory(self):
        for column,value in [('club_id',2),('match_date','2025-01-02'),('state','HUMAN_REVIEW'),
                             ('last_error','IdentityError:PLAYER_ON_BOTH_TEAMS'),
                             ('failure_classification','FIXTURE_IDENTITY_CONFLICT')]:
            with self.subTest(column=column):
                self.db.execute('UPDATE match_retry_queue SET '+column+'=? WHERE provider=?',(value,'Sky'))
                self.assertFalse(list(pairs.groups(self.db)))
                self.db.rollback()
        self.db.execute("""UPDATE match_retry_queue SET failure_classification='ROSTER_IDENTITY_CONFLICT',
            last_error='IdentityError:NEW_SOURCE_IDENTITY_UNRESOLVED:test' WHERE provider='Sky'""")
        self.assertEqual(len(list(pairs.groups(self.db))),1)

    def test_no_remaining_budget(self):
        self.client.calls=4
        report=dict(requests=0)
        pairs.after_daily(self.db,self.client,report,self.at,None,allow_archive=True)
        self.assertEqual(report['paired']['outcomes'],['DEFERRED'])
        self.assertEqual(self.client.calls,4)

    def test_bad_digest(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)
            (path/('retained-'+'a'*64+'.tar.gz')).write_bytes(b'tampered')
            with self.assertRaisesRegex(ValueError,'ARCHIVE_CHANGED'):
                pairs.retrieve(None,dict(digest='sha256:'+'a'*64,size=8),path)

    def test_cache_and_dependency_change(self):
        with patch.object(pairs.cross.release,'store'),patch.object(pairs,'metadata',return_value={
             'id':1,'digest':'sha256:'+'a'*64,'size':8}),patch.object(pairs,'retrieve'),patch.object(
             pairs,'recover',side_effect=ValueError('ORDERED_TEAM_MISMATCH')) as accept,patch.object(
             pairs,'fingerprint',side_effect=['same','same','changed']):
            for expected in [1,1,2]:
                self.client.calls=0
                report=dict(requests=0)
                pairs.after_daily(self.db,self.client,report,self.at,None,allow_archive=True)
                self.assertEqual(accept.call_count,expected)
                self.assertEqual(report['paired']['outcomes'],['PAIR_CONFLICT'])
        self.assertEqual(len(list(pairs.groups(self.db))),1)
