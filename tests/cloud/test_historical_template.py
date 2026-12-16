"""Run the compiler and the real batch subprocess on synthetic, private, isolated test data."""
from contextlib import closing
from pathlib import Path
import sqlite3,tempfile,unittest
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
            CREATE TABLE international_matches(match_id,madrid_date);
            CREATE TABLE international_appearances(match_id,player_id,minutes);
            INSERT INTO matches VALUES(1,'2000-08-05');
            """)
            for name in REQUIRED:
                db.execute('CREATE TABLE IF NOT EXISTS '+name+'(id)')
            for i in range(1,13):
                db.execute('INSERT INTO squad_observations VALUES(1,1,?,?)',(i,'starters' if i<12 else 'bench'))
                db.execute('INSERT INTO player_match_minutes VALUES(1,1,?,?,?)',(i,'STARTER' if i<12 else 'UNUSED_SUBSTITUTE',90 if i<12 else 0))
        self.freeze=dict(player_ids=list(range(1,13)),unit_key=self.unit,observed_population_accepted=True,
                  unit=dict(club_id=1,start='2000-07-01',end_exclusive='2001-01-01'),missing_squads=[],
                  unresolved_source_entities=[],players={str(i):dict(observed_dates=['2000-08-05'])for i in range(1,13)},
                  verified_full_squads=1,catalogue_fixtures=1,required_squads=1)
        self.freeze['freeze_sha256']=digest(self.freeze)
        national={}
        for k in ('membership','calendar','callups','appearances','stable'):
            path=self.work/(k+'.json')
            write(path,dict(unit=self.unit,verified=True,kind=k,sqlite_sha256=sha(self.source),code='a'*40,
                        freeze_sha256=self.freeze['freeze_sha256']))
            national[k]=dict(path=str(path),sha256=sha(path))
        self.record=dict(unit=self.unit,status='READY_TO_COMPILE',approval=policy(),national=national,
                   source_sha256=sha(self.source),code='a'*40,freeze=self.freeze['freeze_sha256'],missing=[],dependency='f'*64)

    def execute(self,conflicts=0):
        path=compile_acceptance_plan(self.record,self.source,self.freeze,self.work)
        audit=dict(stages=['R1','R2','R5','R3_R4','R6'],retained_calendar_supplied=True,official_window_count=1,
                   resolution_states={'RESOLVED':1},metrics=dict(conflicts=conflicts,source_work_required=0,unperformed_paths=0))
        write(path.parent/'review.json',dict(source_ready=True,unit=self.unit,audit=audit))
        write(path.parent/'audit-private.json',dict(audit,resolutions=[dict(state='RESOLVED')]))
        row={}
        ok=independent(path,self.source,row)
        self.assertEqual(bool(row.get('data_accepted')),ok)
        return ok

    def test_compiler_executor_and_snapshot(self):
        self.assertTrue(self.execute())

    def test_conflict_stays_open(self):
        self.assertFalse(self.execute(1))

    def test_stale_policy(self):
        self.record['approval']['rules']='0'*64
        self.assertRaises(ValueError,self.execute)

    def test_reject_corrupted_independent_scope(self):
        write(self.work/'stable.json',dict(verified=False))
        self.assertFalse(self.execute())
