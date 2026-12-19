import json
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch
from ops.cloud import automatic_club_backfill as tool


class ClubBackfillTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)

    def test_bad_download_is_deferred(self):
        with patch.object(tool,'download',side_effect=ValueError('SOURCE_DIGEST_MISMATCH')):
            result=tool.replay(self.db,Path('.'),{},'2026-01-01')
        self.assertEqual(result['state'],'DEFERRED')
        self.assertEqual(self.db.execute('select count(*) from club_source_checks').fetchone()[0],0)

    def test_only_exact_purpose_and_address(self):
        data=tool.Replay('a')
        data.responses['url','sheet']=({'status':'SUCCESS'},b'bytes')
        self.assertEqual(data.fetch('url','sheet')[1],b'bytes')
        for pair in [('url','card'),('other','sheet')]:
            with self.assertRaisesRegex(ValueError,'NO_REVIEWED_RESPONSE'):data.fetch(*pair)

    def test_corrupted_checkpoint_aborts(self):
        with patch.object(tool,'download',side_effect=OSError()):
            tool.replay(self.db,None,{},'2026-01-01')
        key=tool.digest([{},tool.RULE])
        self.db.execute('insert into club_source_checks values(?,?,?,?,?,?)',(key,'_scope','SCOPE','wrong','[1]','r'))
        self.db.commit()
        with self.assertRaisesRegex(RuntimeError,'CHECKPOINT_CORRUPT'):
            tool.replay(self.db,None,{},'2026-01-01')

    def test_caller_transaction_never_committed(self):
        self.db.execute('begin')
        with self.assertRaisesRegex(RuntimeError,'UNSAFE_REPLAY_STATE'):
            tool.replay(self.db,None,{},'2026-01-01')
        self.assertTrue(self.db.in_transaction)

    def test_scope_change_reopens_and_unchanged_hold_skips(self):
        item={'id':1,'club':2,'day':'2026-01-01'}
        with patch.object(tool,'download',side_effect=OSError()) as fetch, patch.object(tool,'facts',return_value=[]), patch.object(tool,'dependency',return_value='fp'):
            tool.replay(self.db,None,{},item['day'])
            key=tool.digest([{},tool.RULE])
            self.db.executemany('insert into club_source_checks values(?,?,?,?,?,?)',[
                (key,'_scope','SCOPE',tool.digest([item]),json.dumps([item]),'r'),
                (key,'1','HELD','fp','{}','r')])
            self.db.commit()
            fetch.reset_mock()
            self.assertEqual(tool.replay(self.db,None,{},item['day'])['results'][0]['state'],'UNCHANGED_HOLD')
            fetch.assert_not_called()
            tool.replay(self.db,None,{'revision':'next'},item['day'])
            fetch.assert_called_once()
