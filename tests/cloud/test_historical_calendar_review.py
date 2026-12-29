"""Independent calendar checks, using small counterexamples without provider data."""
import json
import sqlite3
import unittest

from ops.cloud.historical_calendar_review import (
    advancement, directory_diff, edition_count, intervals, active_windows, capture,
)


class CalendarTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE matches(match_id,home_id,away_id,local_date,result,metadata_json,'
                        'competition_id,match_state)')
        self.u='42:2024/25-H2'
        self.windows={self.u:('2025-01-01','2025-07-01')}
        self.gap=dict(unit=self.u,day='2025-03-12',side=1,teams=['A','B'],labels=[],score='1-3')

    def add(self,day,stage='Semi-final',score='1-3',cid=5):
        self.db.execute("INSERT INTO matches VALUES(?,?,?,?,?,?,?,'COMPLETED')",
                        (day,1,42,day,score,json.dumps(dict(home_team='A',away_team='B',stage=stage)),cid))

    def test_misdated(self):
        self.assertEqual(edition_count('2024-2025',['2025-07-01','2026-01-01']),0)
        self.assertEqual(edition_count('2025',['2025-12-31','2026-01-01']),1)
        self.assertEqual(edition_count('2025-2026',[]),0)

    def test_advancement_without_directory(self):
        self.add('2025-03-12')
        self.add('2025-03-17','Final',cid=6)
        self.assertEqual([x['reason'] for x in advancement(self.db,self.windows)],['CHECK_NEXT_ROUND'])
        self.add('2025-05-01','Final')
        self.assertEqual(advancement(self.db,self.windows),[])

    def test_loss(self):
        self.add('2025-03-12',score='3-2')
        self.assertEqual(advancement(self.db,self.windows),[])

    def test_membership_and_side(self):
        def problems(row):
            return [x['reason'] for x in directory_diff(self.db,[row],self.windows)]
        self.assertEqual(problems(self.gap),['MISSING_FIXTURE'])
        self.add(self.gap['day'])
        self.assertEqual(problems(self.gap),[])
        self.assertEqual(problems(dict(self.gap,side=0)),['CHECK_TEAMS'])
        self.assertEqual(problems(dict(self.gap,score='1-1')),['CHECK_RESULT'])
        self.assertEqual(directory_diff(self.db,[],self.windows)[0]['reason'],'OUTSIDE_DIRECTORY')

    def test_frozen(self):
        self.assertFalse(active_windows(dict(matrix=dict(units=[dict(data_accepted=True)]))))
        self.assertEqual(directory_diff(self.db,[self.gap],{}),[])

    def test_early_exit_and_red(self):
        xi=list('abcdefghijk')
        rows=intervals(xi,['l','m','n'],[(30,'a','l'),(45,'l','m'),(58,'c',None)],120)
        self.assertIsNone(rows['n'])
        self.assertEqual(sum(b-a for a,b in filter(None,rows.values())),58*11+62*10)
        self.assertEqual(rows['l'],(30,45))

    def test_no_reentry(self):
        with self.assertRaisesRegex(ValueError,'ENTRY'):
            intervals(list('abcdefghijk'),['l'],[(5,'a','l'),(70,'l','l')],90)

    def test_damaged_capture(self):
        with self.assertRaisesRegex(ValueError,'CAPTURE'):
            capture(None,dict(bodies={'0'*64:'H4sIAAAAAAACAwMAAAAAAAAAAAA='}))
