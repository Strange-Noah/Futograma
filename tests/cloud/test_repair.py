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

    def test_clock_needs_two_independent_fields(self):
        sky=dict(src.actor("P",2,"starters"),events=[("out",45)],derived=45,provider="Sky")
        tor=dict(sky,events=[("out",46)],derived=46,reported=46,provider="Torlytics")
        report=dict(src.actor("P",2,"unknown",minutes=45,state="APPEARED"),provider="FotMob")
        self.assertEqual(decide([report,tor])[1],None)
        self.assertEqual(decide([report,tor,sky])[1],45)
        self.assertIsNone(decide([report,dict(tor,events=[("out",47)]),sky])[1])

    def test_match_local_profile_without_shirt(self):
        from squad_pipeline.workload.resolve import Registry
        from collections import defaultdict
        reg=Registry.__new__(Registry)
        reg.db=self.db
        reg.sides=defaultdict(list)
        reg.names={src.norm("One Player"):{17}}
        reg.members={}
        reg.ids={}
        self.db.executescript("""
          CREATE TABLE verified_name_aliases(player_id,source_name);
          INSERT INTO verified_name_aliases VALUES(17,'One Player');
        """)
        name=src.norm("One Player")
        def attempt(peers):
            return reg.person("Sky",2,"same","2026-12-12",src.actor("One Player",12,"starters"),peers)
        self.assertEqual(attempt([(17,name,"")]),17)
        for peers in ([],[(17,name,""),(18,name,"")],[(17,name,""),(21,"other","12")]):
            with self.assertRaises(ValueError):
                attempt(peers)

    def test_completion_requires_consistent_final_evidence(self):
        from squad_pipeline.workload.resolve import complete_schedule
        db=self.db
        db.executescript("""
        CREATE TABLE matches(match_id,match_state,result,kickoff);
        INSERT INTO matches VALUES('m','SCHEDULED',NULL,'2026-10-29T12:00:00Z');
        CREATE TABLE canonical_field_values(match_id,field,value_json,state,decision_json,PRIMARY KEY(match_id,field));
        INSERT INTO canonical_field_values VALUES('m','kickoff','"2026-10-29T12:00:00Z"','VERIFIED','{}');
        INSERT INTO canonical_field_values VALUES('m','match_status','"SCHEDULED"','VERIFIED','{}');
        """)
        def side(provider,score):
            return dict(provider=provider,claim=provider,score=score,kickoff="2026-10-29T12:00:00Z",final=True),[]
        a=side("Sky","2-1")
        complete_schedule(db,"m",[a,a])
        complete_schedule(db,"m",[a,side("FotMob","2-0")])
        self.assertEqual(db.execute("SELECT match_state FROM matches").fetchone()[0],"SCHEDULED")
        complete_schedule(db,"m",[a,side("FotMob","2-1")])
        self.assertEqual(tuple(db.execute("SELECT match_state,result FROM matches").fetchone()),("COMPLETED","2-1"))
        self.assertIn("SCHEDULED",db.execute("SELECT proof FROM wl_completion").fetchone()[0])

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
        CREATE TABLE verified_identity_links(player_id,provider,provider_player_id);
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


    def test_bench_detail_not_masked_by_sheet(self):
        self.test_due_survives_window_and_restart()
        self.db.executescript("""
            INSERT INTO verified_identity_links VALUES(7,'FotMob','8');
            INSERT INTO wl_gap VALUES('bench','player','["m",2,7]','unconfirmed_bench','dep',
                '2026-11-01T00:00:00Z','2026-11-01T00:00:00Z','OPEN',0,'review');
        """)
        url="https://www.fotmob.com/players/8"
        self.assertEqual(claim_due(self.db,self.s)[1][url][0][0],"bench")
        self.db.execute("INSERT INTO verified_identity_links VALUES(7,'FotMob','9')")
        self.assertNotIn(url,claim_due(self.db,self.s)[1])

    def test_registered_without_projection_checks_both_teams_and_score(self):
        from squad_pipeline.workload.resolve import Registry
        self.db.executescript("""
          CREATE TABLE canonical_fixtures(match_id,domain,home_key,away_key,competition_key);
          INSERT INTO canonical_fixtures VALUES('m','CLUB','club:2','other','47');
          CREATE TABLE canonical_provider_entities(kind,provider,provider_id,entity_id);
          INSERT INTO canonical_provider_entities VALUES('TEAM','Sky','13','other');
          CREATE TABLE canonical_field_values(match_id,field,value_json,state);
          INSERT INTO canonical_field_values VALUES('m','kickoff','"2027-02-02T00:00:00Z"','VERIFIED');
          INSERT INTO canonical_field_values VALUES('m','home_score','1','VERIFIED');
          INSERT INTO canonical_field_values VALUES('m','match_status','"COMPLETED"','VERIFIED');
        """)
        reg=Registry.__new__(Registry)
        reg.db=self.db
        valid=lambda away,score:reg.missing_fixture("m","Sky",["12",away],[2,None],"47",self.s.until,score)
        self.assertTrue(valid("13","1-1"))
        self.assertFalse(valid("13","2-1"))
        self.assertFalse(valid("14","1-1"))

    def test_old_side_late_profile_and_same_day_retry(self):
        import hashlib
        from squad_pipeline.workload.update import run
        db=self.db
        db.executescript("""
        CREATE TABLE clubs(club_id,name,club_key);
        INSERT INTO clubs VALUES(9825,'Arsenal','arsenal');
        CREATE TABLE players(player_id,display_name,identity_status);
        INSERT INTO players VALUES(8,'Test Player','SOURCE_NATIVE_ONLY');
        CREATE TABLE roster_cohort_current(club_id,player_id);
        CREATE TABLE squad_observations(club_id,match_id,player_id,source_name,shirt_number);
        CREATE TABLE verified_name_aliases(player_id,source_name);
        CREATE TABLE verified_identity_links(provider,provider_player_id,player_id);
        INSERT INTO verified_identity_links VALUES('FotMob','8',8);
        CREATE TABLE validation_player_aliases(provider_key,player_id);
        CREATE TABLE canonical_entity_aliases(kind,alias,entity_id,provider);
        CREATE TABLE canonical_fixtures(match_id,domain,home_key,away_key,competition_key,edition,stage);
        INSERT INTO canonical_fixtures VALUES('m','CLUB','club:9825','other','47',NULL,NULL);
        CREATE TABLE canonical_field_values(match_id,field,value_json,state);
        CREATE TABLE canonical_fixture_sources(domain,provider,provider_match_id,match_id,evidence_json,PRIMARY KEY(domain,provider,provider_match_id));
        INSERT INTO canonical_fixture_sources VALUES('CLUB','FotMob','12','m','{}');
        CREATE TABLE periods(period_id,start_date,end_exclusive);
        INSERT INTO periods VALUES('h','2026-07-01','2027-01-01');
        CREATE TABLE matches(match_id,home_id,away_id,kickoff,local_date,match_state,competition_id,metadata_json,result);
        INSERT INTO matches VALUES('m',9825,NULL,'2026-10-01T14:00:00Z','2026-10-01','COMPLETED','47','{"away_team":"Other"}','2-1');
        CREATE TABLE player_match_minutes(club_id,match_id,player_id,minutes,minutes_status,x,y,
             participation_status,reported_minutes,derived_minutes,method,evidence_json,revision,PRIMARY KEY(club_id,match_id,player_id));
        INSERT INTO player_match_minutes VALUES(9825,'m',7,60,'RESOLVED',1,NULL,'STARTER',60,NULL,'reported','{}',1);
        CREATE TABLE international_matches(match_id,madrid_date,home_team_key,away_team_key);
        CREATE TABLE international_appearances(match_id,player_id,represented_team_key,participation_status,minutes);
        CREATE TABLE international_match_provider_ids(match_id,provider,provider_match_id);
        CREATE TABLE football_team_provider_ids(team_key,provider,provider_team_id);
        CREATE TABLE match_retry_queue(state,canonical_match_id,url);
        CREATE TABLE international_acquisition_queue(state,match_id,url);
        INSERT INTO club_management_events VALUES('e',9825,8,'FIRST_TEAM','2026-08-01',NULL,'2026-08-01','VERIFIED','DAY','[]','test');
        """)
        clock=lambda:self.s.until
        run(self.s,db,[],clock)
        gid=db.execute("SELECT id FROM wl_gap WHERE reason='participation'").fetchone()[0]
        url="https://www.fotmob.com/players/8"
        self.assertIn(url,claim_due(db,self.s)[1])
        match=dict(teamId=9825,opponentTeamId=2,isHomeTeam=True,playedInMatch=True,minutesPlayed=23,
            started=False,teamName="Arsenal",opponentTeamName="Other",homeScore=2,awayScore=1,id=12,
            leagueId=47,leagueName="Premier League",matchDate=dict(utcTime="2026-10-01T14:00:00Z"))
        player=dict(id=8,name="Test Player",recentMatches=[match],transfers=[
             dict(id=1,fromTeamId=9825,toTeamId=9,transferType="Loan",date="2027-01-01")])
        raw=('<script id="__NEXT_DATA__">'+dump(dict(props=dict(pageProps=player)))+'</script>').encode()
        self.s.until+=timedelta(days=1)
        stream=[(dict(url=url,sha256=hashlib.sha256(raw).hexdigest(),acquired_at=self.s.stamp),raw)]
        self.s.run="next"
        from ops.cloud.replay_workload import RetainedClient
        from squad_pipeline.workload.evidence import Evidence
        stream[0][0]["http_status"]=200
        client=RetainedClient(stream+[(dict(stream[0][0],url=url+"9"),raw)])
        fetch=Evidence(db,self.s,client,"retained")
        result=run(self.s,db,fetch.targeted(),clock)
        self.assertEqual(client.requests,[url])
        self.assertIn(gid,fetch.served[url][0])
        self.assertEqual(list(result["delta"]["added"].values()),[["SUBSTITUTE_USED",23]],result["failures"])
        self.assertIn(gid,result["gaps"]["closed"])
        self.assertEqual(result["changes"]["membership"],1)
        self.assertEqual(run(self.s,db,[],clock),result)
        self.s.run="again"
        repeated=run(self.s,db,stream,clock)
        self.assertEqual(repeated["delta"],dict(added={},revised={},disappeared=[]))
        self.assertEqual(db.execute("SELECT count(*) FROM player_match_minutes").fetchone()[0],2)
        from squad_pipeline.workload.audit import coverage
        from squad_pipeline.workload.membership import classify
        from squad_pipeline.workload.delivery import project
        self.assertEqual(classify(db,8,"2027-01-02")[0],"outside")
        db.execute("INSERT INTO club_management_events VALUES('e2',9825,7,'FIRST_TEAM','2026-08-01',NULL,'2026-08-01','VERIFIED','DAY','[]','test')")
        db.execute("INSERT INTO players VALUES(7,'Other Player','SOURCE_NATIVE_ONLY')")
        def profile(pid,history):
            d=dict(id=pid,careerHistory=dict(careerItems={"national team":history}))
            raw=('<script id="__NEXT_DATA__">'+dump(dict(props=dict(pageProps=d)))+'</script>').encode()
            self.s.run="profile-"+str(pid)+str(len(history))
            run(self.s,db,[(dict(url="https://www.fotmob.com/players/"+str(pid),sha256=hashlib.sha256(raw).hexdigest(),acquired_at=self.s.stamp),raw)],clock)
        profile(7,{})
        self.assertEqual(coverage(db,self.s)[0]["national_windows"]["7"]["state"],"INSUFFICIENT")
        profile(7,dict(coverage=dict(verified=True,noApplicableWindow=True,allLevels=True,participantId=7,
                      **{"from":"2026-07-01","through":"2026-12-31"})))
        profile(8,dict(teamEntries=[dict(participantId=8,teamId=8,startDate="2026-08-01")]))
        scan(db,"national",8,self.s,"no_games",[],True)
        nt=coverage(db,self.s)[0]["national_windows"]
        self.assertEqual([nt["7"]["state"],nt["8"]["state"]],["NOT_APPLICABLE","EMPTY"])
        obj=dict(clubs=[dict(club_id="9825",players=[dict(player_id=str(p)) for p in (7,8)])],
                 records={str(p):[dict(match_type="CLUB",match_id="m",club_id="9825",minutes=n,
                      date="2026-10-01",competition="test")] for p,n in ((7,60),(8,23))})
        for verified in (True,False,True):
            scan(db,"club",9825,self.s,"source",[dict(native="12",date="2026-10-01")],verified)
            result=coverage(db,self.s)
            self.assertIs(result[0]["complete"],verified,result[0]["reasons"])
            project(db,obj,"2026-12-31")
            h=obj["workload"][0]
            self.assertEqual(h["bridge"]["managed"],83)
            self.assertEqual(h["players"]["8"]["known"]["total"],23)
            self.assertIs(h["players"]["8"]["known"]["complete"],verified)
            self.assertEqual(bool(obligations(dict(engine="workload",collection="COMPLETE",phases=[dict(coverage=result)]),{"clubs":[1]})),not verified)


        profile(7,dict(teamEntries=[dict(participantId=7,teamId=7,startDate="2026-09-01")],other=True))
        self.assertEqual(coverage(db,self.s)[0]["national_windows"]["7"]["state"],"CONFLICT")

    def test_explicit_revision_and_independent_dispute(self):
        from squad_pipeline.workload.update import select_actor_versions
        from squad_pipeline.workload.repository import apply
        db=self.db
        db.executescript("""
        CREATE TABLE player_match_minutes(club_id,match_id,player_id,minutes,minutes_status,x,y,
             participation_status,reported_minutes,derived_minutes,method,evidence_json,revision,PRIMARY KEY(club_id,match_id,player_id));
        CREATE TABLE validation_fact_revisions(id primary key,c,m,p,d,r,b,a);
        """)
        def item(i,n,old=None):
            return (9825,dict(provider="FotMob",native="1",ids=["9825","3"],kickoff="k",claim=str(i),
                revision=i,replaces_revision=old,source=dict(url="u",sha256=str(i),acquired_at=f"2026-10-0{i}T01:00:00Z")),
                src.actor("Test",1,"starters",minutes=n),0)
        before=item(1,69)
        later=item(2,70)
        self.assertEqual(decide(select_actor_versions(db,[before,later]))[2],"disputed")
        def post(n,proof):
            return apply(db,"CLUB","m",9825,7,"STARTER",n,"reported",[proof],"2026-10-01",self.s.stamp)
        self.assertEqual(post(69,"1"),"added")
        with self.assertRaisesRegex(ValueError,"prior_minutes"):
            post(70,"2")
        corrected=item(3,70,1)
        self.assertEqual(decide(select_actor_versions(db,[before,corrected]))[1],70)
        self.assertEqual(post(70,"3"),"revised")
        self.assertEqual(db.execute("SELECT count(*) FROM validation_fact_revisions").fetchone()[0],1)

    def test_replay_does_not_net_extra_or_role(self):
        from ops.cloud.replay_workload import compare
        def connect(label,state,player):
            db=sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            db.executescript("""
            CREATE TABLE player_match_minutes(club_id,player_id,match_id,participation_status,minutes);
            CREATE TABLE matches(match_id,kickoff,metadata_json,competition_id,home_id,away_id);
            CREATE TABLE canonical_fixture_sources(match_id,provider,provider_match_id,domain);
            INSERT INTO canonical_fixture_sources VALUES('m','FotMob','7','CLUB');
            CREATE TABLE wl_support(mid,pid,claim,rule);
            CREATE TABLE wl_claim(id,response,locator);
            CREATE TABLE wl_response(id,digest);
            """)
            if player:
                db.execute("INSERT INTO matches VALUES('m','2026-11-01T14:00:00Z',?,'47',9825,NULL)",(dump(dict(away_team=label)),))
                db.executemany("INSERT INTO player_match_minutes VALUES(9825,?,'m',?,20)",[(1,'STARTER'),(2,state),(player,'SUBSTITUTE_USED')])
            return db
        result=compare(connect('',None,None),connect("Other","APPEARED",3),connect("Opponent","STARTER",4))
        self.assertEqual(result["counts"],dict(alias=1,role=1,missing=1))
        self.assertEqual(len(result["extra"]),1)


class PlanAndDispatch(unittest.TestCase):
    def setUp(self):
        from squad_pipeline.workload.plans import INSTRUCTION,REPO,WORKFLOW,TASK
        from squad_pipeline.workload import key
        self.at=datetime.now(timezone.utc)
        self.parent=dict(version="v",database=dict(sha256="b"*64))
        self.plan=dict(schema=1,ticket=TASK,instruction=INSTRUCTION,application="a"*40,tree="f"*40,
             event="workflow_dispatch",mode="update",repo=REPO,ref="main",workflow=WORKFLOW,
             version="v",parent="b"*64,clubs=[1],created=self.at.isoformat(),
             expires=(self.at+timedelta(hours=2)).isoformat(),actor="operator",
             assets=[dict(tag="daily-evidence-1",sha256="c"*64)])
        from squad_pipeline.workload.authority import planned_window
        self.plan["window"]=planned_window(self.at,[1])
        self.plan["id"]=key(self.plan)
        self.log=[]
        self.releases={}
        self.runs=[]

    def api(self,method,path,body=None):
        import base64
        from squad_pipeline.workload.plans import REPO,PLAN
        self.log.append((method,path))
        if path=="/user":
            return dict(login="operator")
        if "/git/ref/" in path:
            return dict(object=dict(sha="d"*40 if REPO in path else getattr(self,"public","a"*40)))
        if "/commits/" in path and "/git/" not in path:
            return dict(sha=self.public,parents=[dict(sha="a"*40)],
                        files=[dict(filename=getattr(self,"changed",".github/workflows/pages.yml"),status="modified")])
        if "/actions/runs?head_sha=" in path:
            return dict(total_count=1,workflow_runs=[dict(head_sha="a"*40,head_repository=dict(full_name="Strange-Noah/Futograma"),
                        path=".github/workflows/ci.yml",head_branch="main",event="push",run_number=1,id=9,
                        status="completed",conclusion=getattr(self,"ci","success"),head_commit=dict(tree_id="f"*40))])
        if "/git/commits/" in path:
            return dict(tree=dict(sha="f"*40))
        if "/contents/" in path:
            data=self.plan if PLAN in path else dict(current=self.parent) if "current.json" in path else [dict(enabled=True,club_id=1)]
            if "reports/production/latest.json" in path:
                data=dict(run_id="6",run_attempt=1,recovery_or_retry_actions=[])
            if ".github/workflows" in path:
                data={"on":{"workflow_dispatch":{"inputs":{"plan_id":{}}}},
                    "env":{"EXPECTED_CODE_SHA":"a"*40,"REVIEWED_SOFTWARE":dump(dict(
                       sha="a"*40,tree="f"*40,state="approved",conclusion="success",run=9,python="3.14",workflow=".github/workflows/ci.yml"))},
                    "concurrency":{"queue":"max","cancel-in-progress":False,"group":"futograma-data-authority-and-recovery"}}
            if "pages.yml" in path:
                data=dict(env=dict(APPROVED_PAGES_SHA=getattr(self,"frontend","a"*40)))
            if "workload/windows.json" in path:
                if not hasattr(self,"ledger"):
                    return None
                data=self.ledger
            return dict(content=base64.b64encode(dump(data).encode()).decode())
        if "/branches?" in path:
            return getattr(self,"branches",[dict(name="codex/current-clock-pages")])
        if "/actions/runs?" in path:
            return dict(total_count=0)
        if "/runs?" in path:
            return dict(workflow_runs=self.runs)
        if "/releases/tags/" in path:
            return self.releases.get(path.split("/")[-1])
        if method=="POST" and path.endswith("/releases"):
            self.releases[body["tag_name"]]=dict(body,id=2)
            return self.releases[body["tag_name"]]
        if method=="PATCH" and path.endswith("/releases/2"):
            ticket=json.loads(body["body"])
            item=self.releases["workload-request-"+ticket["id"]]
            item.update(body)
            return item
        if path.endswith("/dispatches"):
            raise RuntimeError("response lost")
        if path.endswith("data-platform.yml"):
            return dict(state="active")
        raise AssertionError(path)

    def test_pages_only_tip_and_unrelated_changes(self):
        from ops.cloud.dispatch_workload import dispatch
        self.public="e"*40
        self.assertEqual(dispatch(self.api,self.plan["id"],self.at)["app"],"a"*40)
        self.changed="web/app.js"
        with self.assertRaisesRegex(RuntimeError,"unreviewed_public_head"):
            dispatch(self.api,self.plan["id"],self.at,submit=True)
        self.assertTrue(all(m=="GET" for m,_ in self.log))

    def test_refuse_wrong_pin_failed_ci_or_reserved_window(self):
        from ops.cloud.dispatch_workload import dispatch
        self.frontend="c"*40
        with self.assertRaisesRegex(RuntimeError,"frontend_pin"):
            dispatch(self.api,self.plan["id"],self.at,submit=True)
        self.frontend="a"*40
        self.ci="failure"
        with self.assertRaisesRegex(ValueError,"CI_NOT_SUCCESSFUL"):
            dispatch(self.api,self.plan["id"],self.at,submit=True)
        self.ci="success"
        for self.ledger in (dict(owner={"run":"1"}),dict(completed={self.plan["window"]: {}})):
            with self.assertRaisesRegex(RuntimeError,"occupied_window"):
                dispatch(self.api,self.plan["id"],self.at,submit=True)
        self.assertTrue(all(m=="GET" for m,_ in self.log))

    def test_writer_lock_retained_clock_is_not_a_lock(self):
        from ops.cloud.dispatch_workload import dispatch
        self.branches=[dict(name="codex/current-clock"),dict(name="locks/production")]
        with self.assertRaisesRegex(RuntimeError,"check_locks"):
            dispatch(self.api,self.plan["id"],self.at,submit=True)
        self.assertTrue(all(method=="GET" for method,path in self.log))

    def test_lost_response_no_duplicate(self):
        from ops.cloud.dispatch_workload import dispatch
        intent=self.plan["id"]
        self.assertEqual(dispatch(self.api,intent,self.at)["state"],"DRY_RUN")
        self.assertTrue(all(x[0]=="GET" for x in self.log))
        self.assertEqual(dispatch(self.api,intent,self.at,submit=True)["state"],"UNCONFIRMED_NO_REDISPATCH")
        with self.assertRaises(RuntimeError):
            dispatch(self.api,intent,self.at,submit=True)
        self.assertEqual(sum(p.endswith("/dispatches") for _,p in self.log),1)
        self.assertEqual(dispatch(self.api,intent,self.at,recover=True)["state"],"UNCONFIRMED_NO_REDISPATCH")

    def test_promotion_survives_report_failure(self):
        from ops.cloud.dispatch_workload import dispatch
        intent=self.plan["id"]
        dispatch(self.api,intent,self.at,submit=True)
        self.runs.append(dict(id=7,event="workflow_dispatch",head_sha="d"*40,actor=dict(login="operator"),
                          status="completed",display_title="Workload "+intent,run_attempt=1,conclusion="failure"))
        self.releases["workload-intent-"+intent]=dict(body=dump(dict(id=intent,state="CONSUMED",run="7",
            version="new",sha256="e"*64)))
        self.parent.update(version="new",database={"sha256":"e"*64})
        self.assertEqual(dispatch(self.api,intent,self.at,recover=True)["state"],"CHECK_DELIVERY_ONLY")
        self.assertEqual(sum(path.endswith("/dispatches") for _,path in self.log),1)

    def test_stale_and_expired(self):
        from ops.cloud.dispatch_workload import dispatch
        with self.assertRaisesRegex(ValueError,"expired"):
            dispatch(self.api,self.plan["id"],self.at+timedelta(hours=3),submit=True)
        self.parent["version"]="v2"
        with self.assertRaisesRegex(ValueError,"version"):
            dispatch(self.api,self.plan["id"],self.at,submit=True)
        self.assertTrue(all(x[0]=="GET" for x in self.log))

    def test_claim_exclusion(self):
        from unittest.mock import Mock
        from squad_pipeline.workload.plans import claim,advance
        store=Mock(base="/test")
        store.head.return_value=("base",{})
        def request(method,path,body=None,**kw):
            if method=="PATCH":
                self.releases["workload-intent-"+self.plan["id"]].update(body)
                return
            if "/actions/runs/" in path:
                return {"status":"in_progress"}
            return self.api(method,path,body)
        store.api.side_effect=request
        claim(store,self.plan,"base","1","1")
        with self.assertRaisesRegex(RuntimeError,"duplicate"):
            claim(store,self.plan,"base","1","1")
        with self.assertRaisesRegex(RuntimeError,"resume"):
            claim(store,self.plan,"base","2","1")
        advance(store,self.plan["id"],"1","CONSUMED")
        with self.assertRaisesRegex(RuntimeError,"consumed"):
            claim(store,self.plan,"base","1","2")
