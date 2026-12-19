"""Regression tests for retained calendar, sheet and checkpoint boundaries."""
import json
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from ops.cloud import historical_official as official, historical_uefa_sheet as sheet
from ops.cloud import historical_reviewed_sources as reviewed, historical_queue as queue


class CheckpointReplay(unittest.TestCase):
    def test_opponent_page_and_wrong_season_are_not_calendar_candidates(self):
        with sqlite3.connect(':memory:') as db:
            db.executescript("""CREATE TABLE canonical_fixture_sources(match_id,domain,provider,evidence_json);
                CREATE TABLE canonical_fixtures(match_id,home_key,away_key);
                INSERT INTO canonical_fixtures VALUES(1,'club:9847','club:8456');""")
            for provider, url, token in [
                ('PSG','https://www.psg.fr/en/mens-football/fixtures/season/2024-25','own'),
                ('Mancity','https://www.mancity.com/results/mens/season-2024-25','other'),
                ('PSG','https://www.psg.fr/en/mens-football/fixtures/season/2023-24','old'),
                ('PSG','https://www.psg.fr/other/2024-25','fake')]:
                db.execute('INSERT INTO canonical_fixture_sources VALUES(1,"CLUB",?,?)',
                           (provider,json.dumps(dict(url=url,sha256=token))))
            body = Mock(side_effect=lambda token: token)
            result = official.reference(db,9847,'2024-25',body)
            body.assert_called_once_with('own')
            self.assertEqual(result['sha256'],'own')
            db.execute("DELETE FROM canonical_fixture_sources WHERE provider='Mancity'")
            self.assertIsNone(official.reference(db,8456,'2024-25',body))

    def test_statistics_column_does_not_change_shirt(self):
        roster = {'10':dict(name='Example Player'), '19':dict(name='Long Display Name')}
        for x, token in [(146,'0'), (146,'2'), (142,'11')]:
            self.assertEqual(sheet.event_name([(x,574,token),(187,573,'10 Example Player')],
                                              573,True,roster),'10')
        self.assertEqual(sheet.event_name([(144,573,'19 Long Display Name')],573,True,roster),'19')

    def test_long_swap_label_next_to_right_aligned_statistics(self):
        roster = {'19':dict(name='Example Łongname')}
        for x in (155,159,164):
            cells = [(146,564,'4'),(141,574,'12'),(146,585,'0'),
                     (x,585,'19 Example'),(201,585,'Ł'),(205,585,'ongname')]
            self.assertEqual(sheet.event_name(cells,584.5,True,roster),'19')

    def test_close_swap_requires_column_evidence_and_unambiguous_identity(self):
        roster = {'7':dict(name='Other'), '19':dict(name='Long Name')}
        stats = [(141,564,'11'),(146,574,'2')]
        for cells in [
            [(146,585,'7'),(159,585,'19 Long Name')],
            [(146,585,'7'),(159,585,'19 Long Name'),(160,574,'4'),(154,564,'12')],
            stats+[(146,585,'7'),(150,585,'19 Long Name')],
            stats+[(146,585,'0'),(159,585,'7 Long Name')],
            stats+[(146,585,'0'),(159,585,'7'),(175,585,'19 Long Name')],
            stats+[(146,585,'7 Other'),(159,585,'19 Long Name')]]:
            with self.assertRaisesRegex(ValueError,'SWAP_IDENTITY'):
                sheet.event_name(cells,584.5,True,roster)

    def test_ambiguous_or_wrong_shirt_is_not_salvaged(self):
        for parts in [[(175,500,'7'),(190,500,'10 A')],[(145,500,'7 B'),(195,500,'10 A')],
                      [(146,500,'0'),(180,500,'7 A')],[(180,500,'10 7 A')]]:
            with self.assertRaisesRegex(ValueError,'SWAP_IDENTITY'):
                sheet.event_name(parts,500,True,{'7':dict(name='B'),'10':dict(name='A')})

    def test_old_failure_without_history_is_visible_and_not_retried(self):
        url = 'https://www.uefa.com/newsfiles/UNL/2025/123_FR.pdf'
        prior = dict(reviewed_sources={url:dict(status='TEMPORARILY_FAILED',url=url)})
        service = Mock()
        _, state = reviewed.collect(dict(role='DISCOVERY_ONLY',schema=1,discovery=[url]),
                                    service,None,prior,[],None)
        service.acquire.assert_not_called()
        self.assertEqual(state['by_url'][url]['retry_state'],'HISTORY_REQUIRED')
        self.assertNotIn('attempts',state['by_url'][url])

    def test_restore_attempts_with_complete_history_only(self):
        row = dict(status='TEMPORARILY_FAILED',
                   history=[dict(at=10,outcome='TEMPORARILY_FAILED'),dict(at=4000,outcome='TEMPORARILY_FAILED')])
        record = reviewed.retry_record(row)
        self.assertEqual((record['attempts'],record['retry_after']),(2,11200))
        self.assertFalse(reviewed.request_due(record,11199))
        self.assertTrue(reviewed.request_due(record,11200))
        self.assertFalse(reviewed.request_due(dict(record,attempts=3),12000))
        self.assertFalse(reviewed.request_due(dict(row,attempts=3),12000))
        self.assertFalse(reviewed.request_due(dict(status='FOUND'),12000))

    def test_retry_does_not_occupy_a_ready_child_slot(self):
        urls = [f'https://www.uefa.com/newsfiles/UNL/2025/{n}_FR.pdf' for n in range(4)]
        old = dict(url=urls[0],status='TEMPORARILY_FAILED',attempts=3,retry_after=0)
        prior = dict(reviewed_sources={urls[0]:old},calendar_children=[dict(url=u) for u in urls])
        service = Mock(client=SimpleNamespace(calls=0,budget=8),bytes=0,max_bytes=10000)
        service.acquire.return_value = SimpleNamespace(outcome='NOT_FOUND',reason='absent',artifact=None)
        _, result = reviewed.collect(dict(role='DISCOVERY_ONLY',schema=1),service,None,prior,[],None)
        self.assertEqual(list(result['by_url']),urls[1:])

    def test_shared_audit_source_survives_checkpoint_without_restarting_attempts(self):
        url = 'https://www.skysports.com/football/example-v-sample/teams/123456'
        item = dict(url=url,claims=['C'],worker='national',date='2025-03-20',fixtures=[('NATIONAL','m')])
        plans = {'A':dict(dependency='d1'),'B':dict(dependency='d2')}
        work = queue.audit_sources({'A':[item,item],'B':[dict(item,claims=['D'])]},plans)
        self.assertEqual(len(work),1)
        t, req = work[0]
        self.assertEqual((req.provider,req.expected_ids),('Sky',{'match':'123456'}))
        self.assertEqual(len(t['audit_links']),2)
        q = queue.Queue()
        q.run(lambda:[t],{'ACQUIRE_SOURCE':lambda _:queue.Result('RETRY',details=dict(target_requests=1))},lambda _:None)
        prior = json.loads(json.dumps(q.snapshot()))['tasks']
        restored, _ = queue.audit_sources({},plans,prior)[0]
        resumed = queue.resume(restored,{t['task_id']:prior[0]})
        self.assertEqual((resumed['status'],resumed['attempts']),('RETRY',1))
        self.assertEqual(resumed['retry_after'],prior[0]['retry_after'])
        self.assertFalse(queue.audit_sources({},dict(A=dict(dependency='new')),prior))
        self.assertFalse(queue.audit_sources({'A':[],'B':[]},plans,prior))
        with self.assertRaises(ValueError):
            queue.audit_sources({'A':[dict(item,url=url+'?other')]},plans)
