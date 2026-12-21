import unittest
from datetime import datetime
from ops.cloud.production_entry import roster_day
class RosterReferenceClock(unittest.TestCase):
 def test_current_owner_date_not_previous_utc_day(self):
  self.assertEqual(roster_day(datetime.fromisoformat('2026-10-30T20:00:00+00:00')),'2026-10-31')
 def test_daily_update_slot_date(self):
  self.assertEqual(roster_day(datetime.fromisoformat('2026-10-31T08:00:00+00:00')),'2026-10-31')


class ClubDateTests(unittest.TestCase):
    def setUp(self):
        import sqlite3
        from squad_pipeline import managed_roster as mr
        db=self.db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        mr.migrate(db)
        db.executescript("""
            create table verified_identity_links(provider,provider_player_id,player_id);
            create table verified_name_aliases(player_id,source_name,evidence_json);
            create table players(player_id,display_name);
            insert into players values(1,'First Last'),(2,'First Last'),(3,'Young Player');
            insert into verified_identity_links values('FotMob','10',1),('FotMob','20',2),('FotMob','30',3);
        """)
        self.event(1,1,'FIRST_TEAM_INJURED','2026-01-01')
        self.event(2,2,'FIRST_TEAM','2026-01-01')
        self.context={}

    def event(self,club,pid,status,day):
        from squad_pipeline import managed_roster as mr
        mr.add_event(self.db,club,pid,status,day,day,['source'],'test',precision='EXPLICIT_RETURN_DAY')

    def resolve(self,day,name='First Last',key='sky-name:1:firstlast'):
        from squad_pipeline.identity_registry import resolve_club_player
        return resolve_club_player(self.db,1,day,'Sky',dict(name=name,provider_key=key),context=self.context)[0]

    def test_match_day_not_refresh_day(self):
        self.event(1,1,'LOAN_OUT','2026-02-01')
        self.event(1,1,'FIRST_TEAM','2026-03-01')
        self.assertEqual(self.resolve('2026-01-15'),1)
        self.assertIsNone(self.resolve('2026-02-10'))
        self.assertEqual(self.resolve('2026-03-10'),1)
        self.assertIsNone(self.resolve('2026-03-10','Last'))
        self.assertEqual(self.resolve('2026-03-10','Young Player','fotmob:30'),3)
        with self.assertRaisesRegex(ValueError,'CONFLICT'):
            self.resolve('2026-03-10',key='fotmob:20')
        self.event(1,2,'FIRST_TEAM','2026-03-02')
        with self.assertRaisesRegex(ValueError,'AMBIGUOUS'):
            self.resolve('2026-03-10')
        self.assertEqual(self.db.execute('select count(*) from players').fetchone()[0],3)
