import unittest
from squad_pipeline.workload import sources as s
from squad_pipeline.workload.resolve import decide


class ActorTest(unittest.TestCase):
    def test_partial(self):
        self.assertEqual(decide([s.actor("A", 3, "starters")]), ("STARTER", None, "unknown"))

    def test_no_unobserved_full_match(self):
        unmarked=s.actor("A",1,"starters")
        explicit=s.actor("B",2,"starters",minutes=88)
        s.times([unmarked,explicit],90)
        self.assertEqual(decide([unmarked]),("STARTER",None,"unknown"))
        self.assertEqual(decide([explicit]),("STARTER",88,"reported"))

    def test_conflict(self):
        a,b,c=[s.actor("A",1,"starters"),s.actor("B",2,"bench"),s.actor("C",3,"starters",minutes=90)]
        a["events"]=[("out",50)]
        b["events"]=[("in",51)]
        s.times([a,b,c],90)
        self.assertIsNone(decide([a])[1])
        self.assertIsNone(decide([b])[1])
        self.assertEqual(decide([c])[1],90)

from datetime import datetime, timezone
import sqlite3
from unittest.mock import patch
from squad_pipeline.workload.membership import intervals, managed
from squad_pipeline.workload.repository import group, apply
from squad_pipeline.workload.production import stages
from squad_pipeline.workload.delivery import totals
from squad_pipeline.workload.update import difference
from squad_pipeline.workload.resolve import Registry
from squad_pipeline.workload.evidence import download


class WorkloadContract(unittest.TestCase):
    def test_incomplete_side_and_unknown(self):
        for others in ([],[s.actor("Youth",30,"bench")]):
            person=s.actor("A",3,"starters",minutes=57)
            s.times([person]+others,None)
            self.assertEqual(decide([person])[1],57)
        with self.assertRaises(ValueError):
            decide([s.actor("Youth",30,"bench")])

    def test_sixth_local_only(self):
        for authorized in (False, True):
            people=[]
            for t in range(55,61):
                a,b=s.actor("a",t,"starters"),s.actor("b",t+10,"bench")
                a["events"]=[("out",t)]
                b["events"]=[("in",t)]
                people.extend([a,b])
            s.times(people,90,authorized=authorized)
            self.assertEqual(decide([people[0]])[1],55)
            self.assertEqual(decide([people[-1]])[1],30 if authorized else None)
            people[-1]["reported"]=30
            self.assertEqual(decide([people[-1]])[1],30)

    def test_ambiguous(self):
        from collections import defaultdict
        r=object.__new__(Registry)
        r.sides=defaultdict(list)
        r.ids={}
        r.names={"alexgrey":{1,2}}
        r.members={(1,p):[dict(start="2026-01-01",end="2027-01-01")] for p in (1,2)}
        with self.assertRaises(ValueError):
            r.person("Sky",1,"m","2026-09-01",s.actor("Alex Grey",2,"starters"),[])

    def test_boundaries_and_late_national(self):
        def assertion(day,status,precision="DAY",end=None):
            return dict(effective_from=day,observed_on=day,status=status,
                        date_precision=precision,end_exclusive=end,event_id=day)
        rows=[assertion("2026-07-03","LOAN_IN"),assertion("2026-09-30","LOAN_OUT",end="2026-10-15"),
              assertion("2026-10-16","FIRST_TEAM","OBSERVED_SNAPSHOT"),
              assertion("2026-11-01","FIRST_TEAM","EXPLICIT_RETURN_DAY"),
              assertion("2026-12-01","TRANSFERRED_OUT")]
        spans=intervals(rows,"2026-07-01","2027-01-01")
        self.assertEqual(len(spans),2)
        self.assertTrue(managed(spans,"2026-07-03"))
        for d in ("2026-07-02","2026-09-30","2026-10-31","2026-12-01"):
            self.assertFalse(managed(spans,d))
        self.assertTrue(managed(spans,"2026-11-30"))
        d={"id":5,"careerHistory":{"careerItems":{"national team":{"teamEntries":[dict(teamId=1,participantId=5)]}}}}
        m=dict(teamId=1,opponentTeamId=2,isHomeTeam=True,id=4,teamName="A",opponentTeamName="B",
               playedInMatch=True,homeScore=1,awayScore=0,leagueId=7,leagueName="League",
               matchDate=dict(utcTime="2026-11-30T12:00:00Z"))
        f=s.personal(d,m)
        self.assertTrue(f["national"])
        self.assertEqual(decide(f["sides"][0])[:2],("APPEARED",None))

    def test_transaction_and_repeat(self):
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.executescript("""CREATE TABLE player_match_minutes(club_id,match_id,player_id,
            minutes,minutes_status,played,artifact_id,participation_status,reported_minutes,
            derived_minutes,method,evidence_json,revision,primary key(club_id,match_id,player_id));
            CREATE TABLE wl_support(d,m,t,p,c,r,primary key(d,m,t,p,c,r));
            CREATE TABLE validation_fact_revisions(id primary key,c,m,p,d,r,b,a);""")
        def insert(team,pid,n):
            return apply(db,"CLUB","m",team,pid,"STARTER",n,"reported",["x"],"day","time")
        with group(db):
            insert(1,2,None)
        with self.assertRaises(RuntimeError),group(db):
            insert(1,3,60)
            raise RuntimeError("loss")
        with group(db):
            self.assertEqual(insert(1,2,90),"revised")
            self.assertEqual(insert(1,2,90),"same")
            insert(2,4,77)
        with self.assertRaises(ValueError),group(db):
            insert(2,2,90)
        with self.assertRaises(ValueError),group(db):
            insert(1,2,89)
        self.assertEqual(db.execute("SELECT count(*) FROM validation_fact_revisions").fetchone()[0],1)
        self.assertEqual(db.execute("SELECT count(*) FROM player_match_minutes").fetchone()[0],2)
        self.assertEqual(db.execute("SELECT count(*) FROM wl_support").fetchone()[0],2)

    def test_archive_miss(self):
        from unittest.mock import Mock
        store=Mock(base="/")
        store.api.return_value={"assets":[]}
        with self.assertRaises(FileNotFoundError):
            download(store,"daily-evidence-1","a",None)
        store.download.assert_not_called()

    def test_update_not_blanket_backfill(self):
        plan=dict(id="manual",parent="p",application="a",event="workflow_dispatch",mode="update")
        self.assertEqual(stages(plan,"workflow_dispatch","a","p","2","1",intent="manual"),("backfill","daily"))
        for e,p in (("schedule","p"),("workflow_dispatch","q")):
            self.assertEqual(stages(plan,e,"a",p,"2","1"),("daily",))
        with self.assertRaises(RuntimeError):
            stages(plan,"workflow_dispatch","b","p","2","1",intent="manual")
        with self.assertRaises(RuntimeError):
            stages(plan,"workflow_dispatch","a","q","2","1",intent="manual")
        with self.assertRaises(RuntimeError):
            stages(None,"workflow_dispatch","a","p","2","1",intent="manual")

    def test_appearance_without_role(self):
        from squad_pipeline.cloud.pages_contract import workload
        r=dict(participation_status="APPEARED",minute_state="UNKNOWN",minutes=None,pending=False,record_kind="APPEARANCE_FACT")
        workload(r)
        workload(dict(r,minute_state="RECORDED_MINUTES",minutes=34))
        with self.assertRaises(ValueError):
            workload(dict(r,participation_status="UNUSED_SUBSTITUTE"))

    def test_zero_and_partial(self):
        r=dict(match_type="NATIONAL",match_id="n",minutes=None)
        self.assertEqual(totals([r])["unknown"],1)
        self.assertFalse(totals([r])["complete"])
        with self.assertRaises(ValueError):
            totals([r,r])
        self.assertEqual(difference({"x":1},{"x":1}),dict(added={},revised={},disappeared=[]))

    def test_namespace_and_stale_response(self):
        self.assertNotEqual(s.competition("141","Coppa Italia"),s.competition("134","Coupe de France"))
        with self.assertRaises(ValueError):
            s.fot('{"general":{"matchId":"1"},"content":{}}',"https://www.fotmob.com/matches/a#2")


class CheckpointTest(unittest.TestCase):
    def test_bound_checkpoint_and_tampered_download(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from squad_pipeline.workload.resume import Checkpoint
        from squad_pipeline.workload import dump
        from squad_pipeline.cloud.quality import sha
        with TemporaryDirectory() as tmp:
            work=Path(tmp)
            parent=work/"restored.sqlite"
            parent.write_bytes(b"parent")
            store=Mock(base="/test")
            store.head.return_value=("base",{"current":{"database":{"sha256":sha(parent)}}})
            stage=Checkpoint(store,work,"app","base",sha(parent),{"ticket":"test"})
            store.api.return_value=None
            target=work/"working.sqlite"
            target.write_bytes(parent.read_bytes())
            self.assertFalse(stage.restore(target,"1"))
            store.api.return_value=dict(tag_name=stage.tag,draft=False,body=dump(dict(
                binding=stage.binding,run="1",**{"stage.sqlite.gz":"wrong"})),
                assets=[dict(name="stage.sqlite.gz",id=1,digest="wrong")])
            with self.assertRaisesRegex(RuntimeError,"resume_original"):
                stage.restore(target,"2")
            store.download.side_effect=lambda _,path:path.write_bytes(b"invalid")
            with self.assertRaisesRegex(RuntimeError,"stage_integrity"):
                stage.restore(target,"1")
            self.assertEqual(target.read_bytes(),parent.read_bytes())
            store.head.return_value=("new",{})
            with self.assertRaisesRegex(RuntimeError,"parent_changed"):
                stage.restore(target,"1")

    def test_final_before_unfinished(self):
        from squad_pipeline.workload.update import RunScope
        scope=RunScope("daily","2026-07-01",datetime(2026,9,12,tzinfo=timezone.utc),"p","r")
        reg=object.__new__(Registry)
        reg.db=None
        self.assertIsNone(reg.bind(dict(provider="Sky",native="42",
                                     kickoff="2026-09-11T13:00:00Z",final=False),scope))

    def test_digest_is_a_release_blocker(self):
        from squad_pipeline.workload.evidence import retained
        import gzip
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE match_retry_queue(url,evidence_json,state);
                            CREATE TABLE cloud_evidence_blobs(payload_sha256,payload_gzip);""")
        db.execute("INSERT INTO match_retry_queue VALUES(?,?,'PENDING')",
                   ("link",'{"source":{"sha256":"a"}}'))
        db.execute("INSERT INTO cloud_evidence_blobs VALUES(?,?)",("a",gzip.compress(b"changed")))
        with self.assertRaisesRegex(RuntimeError,"retained_digest"):
            list(retained(db))

    def test_squad_and_verified_profile_tie(self):
        from squad_pipeline.workload.evidence import profile_order
        rows={"z":("",0,0,None),"a":("",0,0,337),"x":("",-2,-180,18)}
        for items in (rows,dict(reversed(list(rows.items())))):
            self.assertEqual(profile_order(items),["x","a","z"])

    def test_late_team_row(self):
        import json
        from collections import Counter
        from squad_pipeline.workload.discovery import directories
        valid=dict(status=dict(finished=True,utcTime="2026-10-14T21:00:00Z"),
                   home=dict(id=1),away=dict(id=2),pageUrl="/matches/test#10",id=10)
        page=dict(details=dict(id=1),fixtures=dict(allFixtures=[{},valid]))
        raw='<script id="__NEXT_DATA__">'+json.dumps(dict(props=dict(pageProps=page)))+'</script>'
        errors=Counter()
        self.assertEqual(list(directories(raw,"FotMob",1,"2026-10-15",errors))[0]["native"],"10")
        self.assertEqual(errors["team_directory_row"],1)

class CupIdentity(unittest.TestCase):
    def test_context_required(self):
        from squad_pipeline.competition_identity import italian_supercup
        self.assertIsNone(s.competition(222,"Super Cup"))
        for country in (None,"ESP","FRA"):
            self.assertFalse(italian_supercup(222,"Super Cup",country=country))
        self.assertFalse(italian_supercup(222,"Super Cup",country="ITA",parent=999))
        for label in ("Super Cup","Supercoppa","Supercoppa Italiana"):
            self.assertTrue(italian_supercup(222,label,country="ITA",parent=222))
        self.assertEqual(s.COMP[s.sky_competition("Home vs Away. Italian Super Cup.")],222)
        self.assertNotEqual(s.COMP.get(s.sky_competition("Home vs Away. Super Cup.")),222)
