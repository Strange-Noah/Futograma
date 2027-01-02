"""Local-only test harness. Fixture headers and independent directory, no invented roster."""
import hashlib,json,sqlite3,sys
from pathlib import Path
from datetime import datetime,timezone,timedelta
from contextlib import closing
from squad_pipeline.workload import dump,key,instant
from squad_pipeline.workload.session import RunContext,batch,verify_chain,incremental_boundary,restore_boundary,execute_phase
from squad_pipeline.workload.gaps import migrate,scan
from squad_pipeline.workload.scope import match_day,ZONES
from squad_pipeline.workload.repository import DDL
from squad_pipeline.managed_roster import DDL as MANAGEMENT
from squad_pipeline.workload.update import run,RunScope,snapshot
from squad_pipeline.workload.sources import competition
from squad_pipeline.workload.evidence import Evidence
from ops.cloud.replay_workload import RetainedClient
SCHEMA="""
CREATE TABLE clubs(club_id,name,club_key);
CREATE TABLE players(player_id,display_name,identity_status);
CREATE TABLE roster_cohort_current(club_id,player_id);
CREATE TABLE squad_observations(club_id,match_id,player_id,source_name,shirt_number);
CREATE TABLE verified_name_aliases(player_id,source_name);
CREATE TABLE verified_identity_links(provider,provider_player_id,player_id);
CREATE TABLE validation_player_aliases(provider_key,player_id);
CREATE TABLE canonical_entity_aliases(kind,alias,entity_id,provider);
CREATE TABLE canonical_fixtures(match_id,domain,home_key,away_key,competition_key,edition,stage);
CREATE TABLE canonical_field_values(match_id,field,value_json,state);
CREATE TABLE canonical_fixture_sources(domain,provider,provider_match_id,match_id,evidence_json,PRIMARY KEY(domain,provider,provider_match_id));
CREATE TABLE periods(period_id,start_date,end_exclusive);
CREATE TABLE matches(match_id,home_id,away_id,kickoff,local_date,match_state,competition_id,metadata_json,result);
CREATE TABLE player_match_minutes(club_id,match_id,player_id,minutes,minutes_status,x,y,
participation_status,reported_minutes,derived_minutes,method,evidence_json,revision,PRIMARY KEY(club_id,match_id,player_id));
CREATE TABLE international_matches(match_id,madrid_date,home_team_key,away_team_key);
CREATE TABLE international_appearances(match_id,player_id,represented_team_key,participation_status,minutes);
CREATE TABLE international_match_provider_ids(match_id,provider,provider_match_id);
CREATE TABLE football_team_provider_ids(team_key,provider,provider_team_id,valid_from,end_exclusive);
CREATE TABLE match_retry_queue(state,canonical_match_id,url);
CREATE TABLE international_acquisition_queue(state,match_id,url);
"""


def exercise(directory,path):
    rows=json.loads(directory.read_text())
    bodies=[]
    scope=RunScope("daily",min(x["status"]["utcTime"][:10] for x in rows),
          max(instant(x["status"]["utcTime"]) for x in rows)+timedelta(days=7),"sample","directory")
    with closing(sqlite3.connect(path)) as db:
        db.row_factory=sqlite3.Row
        db.executescript(SCHEMA+DDL+MANAGEMENT)
        migrate(db)
        db.execute("INSERT INTO periods VALUES('sample',?,?)",(scope.start,(scope.until+timedelta(days=2)).date().isoformat()))
        clubs={}
        catalogs={}
        for x in rows:
            native=str(int(x["id"]))
            url="https://www.fotmob.com"+x["pageUrl"]
            body=(directory.parent/("match_"+native+".json")).read_bytes()
            g=json.loads(body)["general"]
            assert native==str(g["matchId"])==url.split("#")[-1]
            assert x["status"]["finished"] and instant(g["matchTimeUTCDate"])==instant(x["status"]["utcTime"])
            comp=competition(g.get("parentLeagueId") or g.get("leagueId"),g.get("leagueName"))
            sides=[]
            for k in ("home","away"):
                cid=int(x[k]["id"])
                assert int(g[k+"Team"]["id"])==cid
                sides.append(cid if cid in ZONES else None)
                if cid in ZONES:
                    clubs[cid]=x[k]["name"]
            mid="sample-"+native
            kick=x["status"]["utcTime"]
            day=match_day(kick,next(c for c in sides if c))
            meta=dump({k+"_team":x[k]["name"] for k in ("home","away")})
            db.execute("INSERT INTO matches VALUES(?,?,?,?,?,?,?,?,?)",(mid,*sides,kick,day,"COMPLETED",comp,meta,x["status"]["scoreStr"]))
            db.execute("INSERT INTO canonical_fixtures VALUES(?,?,?,?,?,NULL,NULL)",(mid,"CLUB",*["club:"+str(x[k]["id"]) for k in ("home","away")],comp))
            db.execute("INSERT INTO canonical_fixture_sources VALUES(?,?,?,?,?)",("CLUB","FotMob",native,mid,dump(x)))
            for c in filter(None,sides):
                catalogs.setdefault(c,[]).append(dict(native=native,date=match_day(kick,c),url=url))
            bodies.append((dict(url=url,sha256=hashlib.sha256(body).hexdigest(),http_status=200),body))
        db.executemany("INSERT INTO clubs VALUES(?,?,?)",[(cid,n,n) for cid,n in clubs.items()])
        for c,entries in catalogs.items():
            scan(db,"club",c,scope,hashlib.sha256(directory.read_bytes()).hexdigest(),entries,True)
        initial=run(scope,db,[],lambda:scope.until)
        wanted=dict(db.execute("SELECT id,subject FROM wl_gap WHERE reason='sheet'"))
        assert wanted and not snapshot(db)
        first=scope.until
        ctx=RunContext("mac-copy",None,"sample","sample","local","fixture","sample","sample",
            key(rows),"retained",scope.run,1,path.parent,lambda:scope.until,None,None)
        baseline=dict(binding=ctx.binding(),seq=0,blocks=[])
        blocks={}
        image=db.serialize()
        for off in range(0,len(image),4096):
            data=image[off:off+4096]
            h=hashlib.sha256(data).hexdigest()
            blocks[h]=data
            baseline["blocks"].append(h)
    scope.until=first+timedelta(days=1)
    client=RetainedClient(bodies)
    witnesses=[]
    receipts=[]
    diffs=[]
    for i in range(3):
        with closing(sqlite3.connect(path)) as db:
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if i==2:
                assert verify_chain(db,ctx)[0]==2
            scope.run="requested-"+str(i)
            client.budget=client.calls+(len(bodies)+2-i)//3
            live=Evidence(db,scope,client,"local-sample")
            def step():
                rec=execute_phase(db,scope,live,live.targeted(),ctx.clock,1,atomic=True)
                return dict(result=rec,served=live.served)
            receipt=batch(db,ctx,scope.run,[r["sha256"] for r,b in bodies],step)
            receipts.append(receipt)
            if not i:
                boundary=incremental_boundary(db,ctx,baseline,blocks.setdefault)
                with closing(sqlite3.connect(":memory:")) as verifier:
                    assert restore_boundary(verifier,ctx,baseline,boundary,blocks.get)==1
            result=receipt["result"]["result"]
            diffs.append(len(result["delta"]["added"]))
            facts=snapshot(db)
            for url,(tasks,digest) in live.served.items():
                for uid in set(tasks)&wanted.keys()&set(result["gaps"]["closed"]):
                    _,mid,c,_,_=json.loads(wanted[uid])
                    n=db.execute("""SELECT count(DISTINCT s.pid) FROM wl_support s JOIN wl_claim a ON a.id=s.claim
                          JOIN wl_response r ON a.response=r.id WHERE r.digest=? AND s.mid=? AND s.team=?""",(digest,mid,str(c))).fetchone()[0]
                    if n:
                        witnesses.append([uid,mid,c,url,digest,n])
    assert len(witnesses)==len(wanted) and facts, (len(witnesses),diffs)
    calls=client.calls
    client.budget+=len(bodies)
    with closing(sqlite3.connect(path)) as db:
        scope.run="restart"
        repeat=run(scope,db,Evidence(db,scope,client,"local-sample").targeted(),lambda:scope.until)
        assert snapshot(db)==facts and not any(repeat["delta"].values())
    return dict(summary=dict(fixtures=len(rows),requests=calls,batches=diffs,local_seq=3,simulated_remote_seq=boundary["seq"],sides=len(wanted),closed=len(witnesses),
                 facts=len(facts),minutes=sum(x[1] or 0 for x in facts.values()),unknown=sum(x[1] is None for x in facts.values()),
                 repeat_added=len(repeat["delta"]["added"])),witnesses=witnesses,failures=[x["result"]["result"]["failures"] for x in receipts])
