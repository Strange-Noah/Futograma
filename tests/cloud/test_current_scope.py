import sqlite3
import unittest
from unittest.mock import patch
from collections import defaultdict
from types import SimpleNamespace
from squad_pipeline.workload import dump, gaps, membership, repository


class CurrentScope(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory=sqlite3.Row
        self.db.executescript(repository.DDL+gaps.DDL)
        self.db.execute("create table club_management_events(event_id,club_id,player_id,status,effective_from,end_exclusive,observed_on,verification_status,date_precision)")

    def test_external_term_does_not_create_a_departure(self):
        self.db.execute("insert into wl_external_service values(8,55,'2026-07-01','2026-08-01','{}')")
        self.assertEqual(membership.classify(self.db,8,'2026-07-01')[0],'outside')
        self.assertEqual(membership.classify(self.db,8,'2026-08-01')[0],'insufficient')
        self.assertFalse(self.db.execute("select 1 from club_management_events").fetchone())
        self.db.execute("insert into club_management_events values('id',1,8,'FIRST_TEAM','2026-07-30',NULL,'2026-08-01','VERIFIED','DAY')")
        self.assertEqual(membership.classify(self.db,8,'2026-07-31')[0],'date_conflict')
        self.assertEqual(membership.classify(self.db,8,'2026-08-01')[0],'resolved')

    def test_external_teammate_reconsidered_after_link(self):
        reg=SimpleNamespace(names=defaultdict(set),ids=defaultdict(set))
        self.db.execute("insert into wl_binding values('c','NATIONAL','g','FotMob','4')")
        data=dict(sides=[[dict(name='Example',shirt='7',native='14')],[]])
        self.db.execute("insert into wl_claim values('c','s','l',?)",(dump(data),))
        sub=['g','team','FotMob','Example','7']
        with patch('squad_pipeline.workload.resolve.Registry',return_value=reg):
            relevant=gaps.national_routes(self.db)
            self.assertFalse(relevant(sub))
            self.assertTrue(relevant(sub[:-1]+['8']))
            reg.ids['FotMob','14'].add(5)
            self.assertTrue(relevant(sub))
