import json
import sqlite3
import unittest
from datetime import datetime,timezone,timedelta

from squad_pipeline.workload import sources as src, dump
from squad_pipeline.workload.scope import match_day, sides, status_at
from squad_pipeline.workload.gaps import migrate,claim_due,attempted,calendar,scan,proved
from squad_pipeline.workload.membership import ingest_events,intervals,managed
from squad_pipeline.workload.update import RunScope
from squad_pipeline.workload.repository import DDL
from squad_pipeline.workload.resolve import decide
from squad_pipeline.workload.delivery import totals
from squad_pipeline.managed_roster import DDL as MANAGEMENT
from ops.cloud.daily_outcome import obligations


class Repair(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory=sqlite3.Row
        self.db.executescript(DDL+MANAGEMENT)
        migrate(self.db)
        self.s=RunScope("daily","2026-07-01",datetime(2027,2,2,tzinfo=timezone.utc),"parent","run")

    def test_clock_and_bench(self):
        self.assertEqual((src.minute("46"),src.minute("46",halftime=True),src.minute("45+2")),(46,45,45))
        self.assertIsNone(src.minute("?"))
        r=src.actor("A",4,"bench",minutes=0)
        with self.assertRaises(ValueError):
            decide([r])
        p=src.actor("A",4,"unknown",state="APPEARED",minutes=23)
        self.assertEqual(decide([r,p])[:2],("SUBSTITUTE_USED",23))
        self.assertFalse(proved("UNKNOWN",0))
        self.assertFalse(proved("APPEARED",None))
        self.assertTrue(proved("UNUSED_SUBSTITUTE",0))

    def test_local_dates(self):
        k="2026-12-31T23:30:00Z"
        self.assertEqual(match_day(k,9825),"2026-12-31")
        self.assertEqual(match_day(k),"2027-01-01")
        self.assertEqual(match_day(k,9847),"2027-01-01")

    def test_opposite_side_and_status(self):
        self.db.executescript("""
        CREATE TABLE clubs(club_id); INSERT INTO clubs VALUES(9825),(9847);
        CREATE TABLE matches(match_id,home_id,away_id,kickoff,local_date,match_state);
        INSERT INTO matches VALUES('m',9825,NULL,'2026-12-31T23:30:00Z','2026-12-31','FINISHED');
        CREATE TABLE canonical_fixtures(match_id,home_key,away_key,domain);
        INSERT INTO canonical_fixtures VALUES('m','club:9825','club:9847','CLUB');
        CREATE TABLE canonical_field_values(match_id,field,value_json,state);
        INSERT INTO canonical_field_values VALUES('m','match_status','"FINISHED"','VERIFIED');
        CREATE TABLE player_match_minutes(match_id,club_id); INSERT INTO player_match_minutes VALUES('m',9825);
        """)
        rows=list(sides(self.db))
        self.assertEqual(sum(x["finished"] for x in rows),2)
        self.assertEqual(sum(x["rows"] for x in rows),1)
        self.assertEqual(len({x["day"] for x in rows}),2)

    def test_transfer_path(self):
        d={"id":8,"transfers":[dict(id=3,fromTeamId=9825,toTeamId=9847,transferType="Loan",date="2027-01-01")]}
        def post(day):
            ingest_events(self.db,8,d,{"id":day},day,{9825,9847})
        def spans(c):
            events=list(self.db.execute("SELECT * FROM club_management_events WHERE club_id=? AND verification_status='VERIFIED'",(c,)))
            return intervals(events,"2026-07-01","2027-07-01")
        post("2027-01-03")
        d["transfers"]=[]
        post("2027-01-05")
        self.assertTrue(managed(spans(9847),"2027-01-05"))
        d["transfers"]=[dict(id=4,fromTeamId=9847,toTeamId=9825,transferType="End of loan",date="2027-01-25")]
        post("2027-01-26")
        self.assertTrue(managed(spans(9825),"2027-01-25"))
        self.assertFalse(managed(spans(9847),"2027-01-25"))
        d["transfers"][0].update(date="2027-01-24",isCorrection=True)
        post("2027-01-27")
        post("2027-01-28")
        self.assertTrue(managed(spans(9825),"2027-01-24"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM wl_superseded").fetchone()[0],2)

    def test_calendar_retraction(self):
        for ok,state in [(True,"VERIFIED_EMPTY"),(False,"UNVERIFIED"),(True,"VERIFIED_EMPTY")]:
            scan(self.db,"national",3,self.s,"digest",[],ok)
            self.assertEqual(calendar(self.db,"national",3,self.s.start,self.s.end,self.s.stamp)[0],state)
        self.assertEqual(calendar(self.db,"national",8,self.s.start,self.s.end,self.s.stamp)[0],"UNKNOWN")
        self.assertFalse(totals([])["complete"])
        self.assertTrue(totals([],True)["complete"])
        phases=[dict(coverage=[dict(complete=True)])]
        self.assertEqual(obligations(dict(engine="workload",phases=phases,collection="COMPLETE"),{"clubs":[1]}),[])

    def test_due_survives_window_and_restart(self):
        db=self.db
        db.executescript("""
        CREATE TABLE match_retry_queue(canonical_match_id,url,state);
        CREATE TABLE international_acquisition_queue(match_id,url,state);
        CREATE TABLE canonical_fixture_sources(match_id,provider,provider_match_id);
        INSERT INTO match_retry_queue VALUES('m','https://www.skysports.com/football/a/teams/1','PENDING');
        INSERT INTO international_acquisition_queue VALUES('n','https://www.fotmob.com/matches/b#2','PENDING');
        """)
        for i,m in enumerate(["m","m","n"]):
            db.execute("INSERT INTO wl_gap VALUES(?,'field',?,'minutes','dep',?,?,'OPEN',0,'1')",
                (str(i),dump(["CLUB" if m=="m" else "NATIONAL",m,2,i+1,"minutes"]),"2026-11-01T00:00:00Z",self.s.stamp))
        mids,q=claim_due(db,self.s)
        self.assertEqual((mids,len(q)),({"m","n"},2))
        self.assertEqual(len(claim_due(db,self.s)[1]),2)
        for tasks in q.values():
            attempted(db,self.s,tasks)
        self.assertFalse(claim_due(db,self.s)[1])
        db.execute("UPDATE wl_gap SET dependency='changed' WHERE id='1'")
        self.assertEqual(len(claim_due(db,self.s)[1]),1)
