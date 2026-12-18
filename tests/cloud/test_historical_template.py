"""Run the compiler and the real batch subprocess on synthetic, private, isolated test data."""
from contextlib import closing
from pathlib import Path
import sqlite3,tempfile,unittest,json
from ops.cloud.historical_coverage import proof_rows,summary,stable_receipt,differences
from ops.cloud.historical_acceptance import policy,compile_acceptance_plan,independent
from ops.cloud.historical_batch import write
from squad_pipeline.cloud.quality import REQUIRED,sha
from squad_pipeline.core import ROOT
from squad_pipeline.international_store import digest


class WholeUnit(unittest.TestCase):
    def setUp(self):
        directory=ROOT/'.cloud'
        if not directory.exists():
            directory.mkdir()
            self.addCleanup(directory.rmdir)
        tmp=tempfile.TemporaryDirectory(dir=directory)
        self.addCleanup(tmp.cleanup)
        self.work=Path(tmp.name)
        self.source=self.work/'synthetic.sqlite'
        self.unit='1:2000/01-H1'
        with closing(sqlite3.connect(self.source))as db,db:
            db.executescript("""
            CREATE TABLE squad_observations(club_id,match_id,player_id,role);
            CREATE TABLE matches(match_id,local_date);
            CREATE TABLE player_match_minutes(club_id,match_id,player_id,participation_status,minutes);
            CREATE TABLE international_matches(match_id,madrid_date,home_team_key,away_team_key,match_state,competition_key,kickoff_utc);
            CREATE TABLE international_match_provider_ids(provider,provider_match_id,match_id,evidence_id);
            CREATE TABLE football_team_provider_ids(provider,provider_team_id,team_key,evidence_id);
            CREATE TABLE football_teams(team_key,team_type,level);
            CREATE TABLE national_affiliation_events(event_id,player_id,team_key,effective_from,end_exclusive,observed_on,date_precision,evidence_id);
            CREATE TABLE persistent_source_evidence(evidence_id,source_url,body_sha256);
            CREATE TABLE international_fact_evidence(match_id,player_id,evidence_id,claim_json,accepted);
            CREATE TABLE club_management_events(club_id,player_id,verification_status,effective_from,end_exclusive,observed_on,status,date_precision,source_json,reason);
            INSERT INTO international_matches VALUES('M','2000-09-02','A','B','FINISHED','Cup','2000-09-02T12:00:00Z');
            CREATE TABLE verified_identity_links(player_id,provider_player_id);
            INSERT INTO football_team_provider_ids VALUES('FotMob','4','B','source');
            INSERT INTO international_match_provider_ids VALUES('FotMob','100','M','source');
            INSERT INTO football_team_provider_ids VALUES('FotMob','3','A','source');
            INSERT INTO football_teams VALUES('A','NATIONAL','SENIOR');
            CREATE TABLE international_appearances(match_id,player_id,minutes,represented_team_key,participation_status,evidence_scope);
            INSERT INTO matches VALUES(1,'2000-08-05');
            """)
            for name in REQUIRED:
                db.execute('CREATE TABLE IF NOT EXISTS '+name+'(id)')
            for i in range(1,13):
                db.execute("INSERT INTO verified_identity_links VALUES(?,?)",(i,str(i)))
                db.execute("INSERT INTO international_appearances VALUES('M',?,0,'A','UNUSED_SUBSTITUTE','COMPLETE_SHEET')",(i,))
                db.execute("INSERT INTO national_affiliation_events VALUES(?,?,'A','2000-07-01','2001-01-01','2001-01-01','INTERVAL',?)",(i,i,i))
                db.execute("INSERT INTO persistent_source_evidence VALUES(?,'https://example.org/sheet',?)",(i,digest(['sheet',i])))
                db.execute("INSERT INTO international_fact_evidence VALUES('M',?,?,?,1)",(i,i,json.dumps(dict(minutes=0,participation_status='UNUSED_SUBSTITUTE',player_id=i,match_id='M'))))
                db.execute("INSERT INTO club_management_events VALUES(1,?,'VERIFIED','2000-07-01','2001-01-01','2001-01-01','FIRST_TEAM','DAY','[{}]','registration')",(i,))
                db.execute('INSERT INTO squad_observations VALUES(1,1,?,?)',(i,'starters' if i<12 else 'bench'))
                db.execute('INSERT INTO player_match_minutes VALUES(1,1,?,?,?)',(i,'STARTER' if i<12 else 'UNUSED_SUBSTITUTE',90 if i<12 else 0))
        self.freeze=dict(player_ids=list(range(1,13)),unit_key=self.unit,observed_population_accepted=True,
                  unit=dict(club_id=1,start='2000-07-01',end_exclusive='2001-01-01'),missing_squads=[],
                  unresolved_source_entities=[],players={str(i):dict(observed_dates=['2000-08-05'])for i in range(1,13)},
                  verified_full_squads=1,catalogue_fixtures=1,required_squads=1)
        self.freeze['freeze_sha256']=digest(self.freeze)
        path=self.work/'fixtures.html'
        fixtures=[dict(id='100',home=dict(id=3),away=dict(id=4),status=dict(utcTime=day+'T12:00:00Z',finished=True))
                  for day in ('2000-05-02','2000-09-02','2001-03-01')]
        page=dict(details=dict(id=3),fixtures=dict(allFixtures=dict(fixtures=fixtures,hasMore=False)))
        path.write_text('<script id="__NEXT_DATA__">'+json.dumps(dict(props=dict(pageProps=dict(data=page))))+'</script>')
        refs={'A':dict(url='https://www.fotmob.com/teams/3/fixtures',path=str(path),sha256=sha(path))}
        with closing(sqlite3.connect(self.source))as db:
            db.row_factory=sqlite3.Row
            evidence=proof_rows(db,self.freeze,refs,investigation=dict(holds=[]))
        national=dict(summary(evidence),sets=evidence['sets'],directories=refs,investigation=dict(holds=[]))
        self.record=dict(unit=self.unit,status='READY_TO_COMPILE',approval=policy(),national=national,
                   source_sha256=sha(self.source),code='a'*40,freeze=self.freeze['freeze_sha256'],missing=[],dependency='f'*64)

    def execute(self,conflicts=0):
        path=compile_acceptance_plan(self.record,self.source,self.freeze,self.work)
        audit=dict(stages=['R1','R2','R5','R3_R4','R6'],retained_calendar_supplied=True,official_window_count=1,
                   resolution_states={'RESOLVED':1},metrics=dict(conflicts=conflicts,source_work_required=0,unperformed_paths=0,
                   opportunities=12,r4_triggers=1,resolved=1,accepted_challenges=0,pending=0,human_pending=0,final_gap_count=0))
        write(path.parent/'review.json',dict(source_ready=True,unit=self.unit,audit=audit))
        from ops.cloud.historical_coverage import execution
        findings=[dict(domain='CLUB',canonical=1,player=str(i),team='1',state='STARTER' if i<12 else 'UNUSED_SUBSTITUTE') for i in range(1,13)]
        original=dict(audit,resolutions=[dict(state='RESOLVED')],opportunities=findings,final_opportunities=findings,final_gaps=[])
        from ops.cloud.historical_coverage import panel_receipt
        original['panels']=panel_receipt({1:{str(i):True for i in range(1,13)}},findings,findings,
                                          [['M',str(i),0] for i in range(1,13)])
        original['execution']=execution(original,range(1,13),[1],range(1,13),[1],1,self.freeze['freeze_sha256'],self.record['dependency'])
        write(path.parent/'audit-private.json',original)
        if not conflicts:
            original=json.loads((path.parent/'audit-private.json').read_bytes())
            write(path.parent/'stable.json',stable_receipt(original,self.record['dependency'],self.freeze['freeze_sha256']))
        row={}
        ok=independent(path,self.source,row)
        self.assertEqual(bool(row.get('data_accepted')),ok)
        return ok

    def test_compiler_executor_and_snapshot(self):
        self.assertTrue(self.execute(),[log.read_text()[-500:] for log in self.work.rglob('run.log')])

    def test_conflict_stays_open(self):
        self.assertFalse(self.execute(1))

    def test_stale_policy(self):
        self.record['approval']['rules']='0'*64
        self.assertRaises(ValueError,self.execute)

    def test_verified_flags_do_not_certify_scope(self):
        self.record['national']={'verified':True}
        self.assertRaises(ValueError,self.execute)

    def test_missing_callup(self):
        self.record['national']['sets']['callups'].pop()
        self.assertFalse(self.execute())

    def test_duplicated_witness_rejected(self):
        rows=self.record['national']['sets']['appearances']
        rows.append(rows[0])
        self.assertFalse(self.execute())

    def test_empty_roster(self):
        self.freeze['player_ids']=[]
        self.assertRaises(ValueError,self.execute)

    def test_missing_competition(self):
        self.assertEqual(differences(['league','cup'],['league'])['missing'],['cup'])
        self.record['national']['sets']['calendar']=[]
        self.assertRaises(ValueError,self.execute)

    def test_wrong_calendar_digest(self):
        self.record['national']['directories']['A']['sha256']='0'*64
        self.assertFalse(self.execute())
