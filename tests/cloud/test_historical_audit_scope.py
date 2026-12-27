import sqlite3
from tempfile import TemporaryDirectory
import unittest

from ops.cloud.historical_audit_scope import HistoricalScope
from squad_pipeline.reconstruction.retained_adapter import RetainedAdapter
from squad_pipeline.source_interface import EvidenceStore, SourceService


class PeriodScopeTests(unittest.TestCase):
    def setUp(self):
        self.a, self.b, self.c, self.end = ['2025-01-0'+str(i) for i in range(1, 5)]
        self.record = dict(player='10', management=[
            [1,self.b,self.c,'LOAN_IN','a'], [1,'2026-01-01',None,'FIRST_TEAM','b']],
            periods=[[self.a,self.b,'UNKNOWN','UNKNOWN'],
                     [self.b,self.c,'FIRST_TEAM','LOAN_IN'],
                     [self.c,self.end,'UNKNOWN','RETURN_UNVERIFIED']],
            included=[[self.b,'C','m',87,'STARTER'], [self.b,'N','n',12,'SUBSTITUTE_USED']])

    def scope(self):
        return HistoricalScope(1,self.a,self.c,{'10': self.record})

    def test_later_dossier_and_unassigned_appearance_cannot_extend_loan(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.executescript("""
            CREATE TABLE club_management_events(club_id,player_id);
            INSERT INTO club_management_events VALUES(1,99);
            CREATE TABLE matches(match_id,home_id,away_id,local_date,competition_id,metadata_json);
            INSERT INTO matches VALUES('m',1,2,'2025-01-02',5,'{}');
            INSERT INTO matches VALUES('x',1,2,'2025-01-03',5,'{}');
            CREATE TABLE player_match_minutes(match_id,club_id,player_id,minutes,participation_status);
            INSERT INTO player_match_minutes VALUES('m',1,10,87,'STARTER');
            INSERT INTO player_match_minutes VALUES('x',1,20,60,'STARTER');
            CREATE TABLE validation_match_sheets(club_id,match_id,payload_json);
        """)
        with TemporaryDirectory() as folder:
            service=SourceService(EvidenceStore(folder),'offline',set(),max_calls=0)
            adapter=RetainedAdapter(db,folder,1,source_service=service,historical_scope=self.scope())
            members,_,statuses,_=adapter.discover(self.a,self.c,'INCREMENTAL')
            self.assertEqual([(m.player,m.start,m.end) for m in members],[('10',self.b,self.c)])
            self.assertEqual({(s.player,s.minutes) for s in statuses},{('10',87),('20',60)})
            self.assertEqual(adapter.coverage['other_club_positives'],1)
            self.assertEqual(adapter.coverage['unmatched_club_positives'],0)
            self.assertEqual(service.client.calls,0)
            for minutes, count in [(82,0),(81,1),(88,0),(0,1)]:
                db.execute("UPDATE player_match_minutes SET minutes=? WHERE match_id='m'",(minutes,))
                adapter.discover(self.a,self.c,'INCREMENTAL')
                self.assertEqual(adapter.coverage['unmatched_club_positives'],count)
            db.execute("UPDATE player_match_minutes SET minutes=NULL WHERE match_id='m'")
            adapter.discover(self.a,self.c,'INCREMENTAL')
            self.assertEqual(adapter.coverage['unmatched_club_positives'],1)
            with self.assertRaisesRegex(ValueError,'SCOPE_BINDING'):
                adapter.discover(self.a,self.b,'INCREMENTAL')

    def test_time_boundary_and_international_identity(self):
        self.assertEqual(self.scope().national,{('10',self.b,'n')})
        self.record['included'][1][0]=self.c
        with self.assertRaisesRegex(ValueError,'OUTSIDE_PERIOD'):
            self.scope()

    def test_conflicting_host_and_missing_day(self):
        self.record['management'].append([2,self.b,self.c,'LOAN_IN','other'])
        with self.assertRaisesRegex(ValueError,'MANAGEMENT_EVIDENCE'):
            self.scope()
        self.record['periods'].pop(0)
        with self.assertRaisesRegex(ValueError,'PARTITION'):
            self.scope()

    def test_discontinuous_days_do_not_join(self):
        self.record['management']=[[1,self.a,self.b,'FIRST_TEAM','first'],
                                    [1,self.c,self.end,'FIRST_TEAM','last']]
        self.record['periods']=[[self.a,self.b,'FIRST_TEAM','FIRST_TEAM'],
                                [self.b,self.c,'UNKNOWN','UNKNOWN'],
                                [self.c,self.end,'FIRST_TEAM','FIRST_TEAM']]
        self.record['included']=[]
        self.assertEqual([(x[1],x[2]) for x in self.scope().spans],
                         [(self.a,self.b),(self.c,self.end)])

    def test_verified_kickoff_wins_at_window_boundary(self):
        scope = self.scope()
        self.assertEqual(scope.national_day('2024-12-31','2024-12-31T23:30:00Z'),self.a)
        self.assertIsNone(scope.national_day(self.c,'2025-01-03T23:30:00Z'))
        self.assertEqual(scope.national_day(self.b,None),self.b)
