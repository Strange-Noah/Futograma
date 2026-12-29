import json
import sqlite3
import unittest

from squad_pipeline.international_store import digest
from ops.cloud.historical_event_review import before_join
from ops.cloud.historical_international_results import regulation_shootout


class ReviewedArrival(unittest.TestCase):
    def setUp(self):
        db=self.db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
          CREATE TABLE historical_workload_state(name PRIMARY KEY,checksum,value);
          CREATE TABLE players(player_id,display_name);
          INSERT INTO players VALUES(9,'Test Player');
          CREATE TABLE verified_identity_links(player_id,provider,provider_player_id);
          INSERT INTO verified_identity_links VALUES(9,'Federation','12');
          CREATE TABLE club_management_events(club_id,player_id,verification_status,effective_from,observed_on,end_exclusive);
          CREATE TABLE matches(match_id,local_date);
          CREATE TABLE player_match_minutes(player_id,club_id,match_id);
          CREATE TABLE international_matches(match_id,madrid_date);
          CREATE TABLE international_appearances(player_id,match_id,minutes,participation_status);
          INSERT INTO international_matches VALUES('fixture','2025-03-02');
          INSERT INTO international_appearances VALUES(9,'fixture',22,'SUBSTITUTE_USED');
        """)
        self.day='2025-03-02'
        unit='8:2024/25-H2'
        row=[self.day,'N','fixture',22,'SUBSTITUTE_USED']
        self.review=dict(player='9',name='Test Player',unit=unit,status='BEFORE_JOIN',
                     identity=['Federation','12'],sources=['https://example.org/signing'],
                     interval=['2025-03-01','2025-03-05'],joined='2025-03-05',matches={'fixture':digest(row)})
        self.save('event-reviews',dict(scope={unit:{'9':{self.day:dict(token=digest(self.review),
                        signals=[row],review=self.review)}}}))
        subject=dict(name='Test Player',player='9',included=[],unattributed=[],supplementary=[row],
                     management=[[8,'2025-03-06','2025-07-01','FIRST_TEAM','registration']],
                     periods=[['2025-01-01','2025-07-01']])
        self.save('views',{unit:{'9':subject}})

    def save(self,key,obj):
        self.db.execute('INSERT OR REPLACE INTO historical_workload_state VALUES(?,?,?)',(key,digest(obj),json.dumps(obj)))

    def check_day(self):
        return before_join(self.db,8,9,self.day)

    def test_only_named_day(self):
        self.assertEqual(self.check_day()['day'],self.day)
        self.assertIsNone(before_join(self.db,8,9,'2025-03-01'))
        self.assertIsNone(before_join(self.db,8,9,'2025-03-05'))

    def test_stale_observation_rejected(self):
        self.db.execute('UPDATE international_appearances SET minutes=25')
        with self.assertRaises(ValueError):
            self.check_day()

    def test_withdrawn_proof(self):
        for ref in ('registration',digest(self.review)):
            self.save('withdrawn-proofs',[ref])
            self.assertIsNone(self.check_day())

    def test_direct_club_evidence(self):
        self.db.execute("INSERT INTO club_management_events VALUES(8,9,'VERIFIED','2025-03-02',NULL,'2025-03-03')")
        self.assertIsNone(self.check_day())

    def test_new_appearance_reopens_the_day(self):
        self.db.execute("INSERT INTO international_matches VALUES('different','2025-03-02')")
        self.db.execute("INSERT INTO international_appearances VALUES(9,'different',60,'STARTER')")
        self.assertIsNone(self.check_day())


class LastWhistle(unittest.TestCase):
    def test_kicks_after_regulation(self):
        events=[dict(time=dict(displayValue=clock),text=text) for clock,text in
                [("90'+7'",'Second Half ends.'),("90'",'Penalty Shootout begins.')]]
        self.assertEqual(regulation_shootout(events),90)
        for bad in [events[::-1],events[1:],events+[dict(text='Extra Time begins')]]:
            with self.assertRaises(ValueError):
                regulation_shootout(bad)
