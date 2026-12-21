from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from ops.cloud import historical_local as cli
from ops.cloud.historical_checkpoint_delta import pack_delta
from ops.cloud.historical_layers import bundle
from ops.cloud.historical_local_state import Journal, exclusive, safe
from ops.cloud.historical_target_audit import audit
from squad_pipeline.cloud.quality import sha
from squad_pipeline.cloud.storage import StaleWriter


class LocalHistory(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.r=Path(t.name).resolve()
        self.db=self.r/'candidate.sqlite'
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('create table sample(id integer primary key)')
        self.head='v1'
        self.binding=dict(parent='v1',database=sha(self.db),code='code',inputs='proof')
        self.j=Journal(self.r,self.db,self.binding,lambda:self.head)

    def step(self,state):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('insert into sample default values')
        return dict(input_sha256=state['database'],output_sha256=sha(self.db),
                    replay='PASS',resume='PASS',counts={},dispatch={},net=0),{}

    def test_three_batches_resume_no_duplicate(self):
        for i in range(3):
            self.j.batch(str(i),self.step)
        self.assertEqual(self.j.recover()['position'],3)
        with self.assertRaisesRegex(ValueError,'ALREADY_COMMITTED'):
            self.j.batch('1',self.step)
        self.assertFalse(self.j.undo.exists())
        self.assertEqual(len(list(self.r.glob('batch-*'))),1)

    def test_kill_after_database_commit_before_journal(self):
        self.j.batch('a',self.step)
        initial=sha(self.db)
        script="""import json,os,sqlite3,sys
from pathlib import Path
from ops.cloud.historical_local_state import Journal
p=Path(sys.argv[1])
db=p/'candidate.sqlite'
def die(state):
 with sqlite3.connect(db) as conn:
  conn.execute('insert into sample default values')
 os._exit(71)
Journal(p,db,json.loads(sys.argv[2]),lambda:'v1').batch('b',die)
"""
        p=subprocess.run([sys.executable,'-B','-c',script,str(self.r),json.dumps(self.binding)])
        self.assertEqual(p.returncode,71)
        self.assertNotEqual(sha(self.db),initial)
        self.assertEqual(self.j.recover()['position'],1)
        self.assertEqual(sha(self.db),initial)
        self.j.batch('b',self.step)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('select count(*) from sample').fetchone()[0],2)

    def test_stale_before_and_during_commit(self):
        def drift(s):
            self.head='other'
            return self.step(s)
        with self.assertRaises(StaleWriter):
            self.j.batch('a',drift)
        with self.assertRaises(StaleWriter):
            self.j.recover()
        self.head='v1'
        self.assertEqual(self.j.recover()['position'],0)

    def test_single_writer(self):
        with exclusive(self.r),self.assertRaises(BlockingIOError),exclusive(self.r):
            pass

    def test_path_and_owner(self):
        (self.r/'alias').symlink_to(self.db)
        for p in (self.r,self.r/'alias',self.r/'..'/'escape'):
            with self.assertRaises(ValueError):
                safe(self.r,p)

    def test_changed_proof_rejected(self):
        self.j.recover()
        self.binding['inputs']='wrong'
        with self.assertRaisesRegex(ValueError,'RESUME_BINDING'):
            self.j.recover()

    def test_delta_excludes_duplicates(self):
        batch=self.r/'batch'
        batch.mkdir()
        for name in ['first','second','stored','ignore.download.gz']:
            (batch/name).write_text('old' if name=='stored' else 'new')
        target=self.r/'delta.tar.gz'
        aliases=pack_delta(batch,Path('.cloud/batch'),target,
                           [dict(path='.cloud/old',sha256=sha(batch/'stored'))])
        with tarfile.open(target) as t:
            self.assertEqual(t.getnames(),['.cloud/batch/first'])
        self.assertEqual([x['source'] for x in aliases],['.cloud/batch/first','.cloud/old'])

    def test_omitted_layers_and_aliases_survive(self):
        folder=self.r/'.cloud'
        folder.mkdir()
        assets=[dict(name='old-0001.gz')]
        old=dict(path='.cloud/hidden',sha256=sha(self.db),layer=0,size=self.db.stat().st_size,member='orig')
        archive=dict(size=2,sha256='token',parts=assets)
        manifest=dict(files=[old],evidence_archive=archive)
        writer=type('Writer',(),dict(size=0))()
        records,spec=bundle(self.r,self.db,manifest,assets,writer,inherit=True)
        self.assertEqual(records,[old])
        self.assertEqual(spec['parts'],assets)
        self.assertEqual(spec['added_bytes'],0)

    def test_no_change_no_release(self):
        store=unittest.mock.Mock()
        store.head.return_value=('v1',{})
        cli.publish(store,'v1','c',{},self.db,dict(database_sha256=sha(self.db)),{},self.r,self.binding)
        store.publish.assert_not_called()

    def test_reuse_only_verified_remote_digest(self):
        store=cli.Transport('fixture',self.r)
        record=dict(name=self.db.name,size=self.db.stat().st_size,state='uploaded',digest='sha256:'+sha(self.db))
        with patch.object(store,'api',return_value=dict(draft=True,assets=[record])):
            self.assertEqual(store.upload(1,self.db),record)
            record['digest']='sha256:bad'
            with self.assertRaises(ValueError):
                store.upload(1,self.db)

    def test_alias_unresolved_is_not_appearance(self):
        queue=[[1,1,('lineup','new'),[['unit','42',0]]]]
        tasks={'lineup:old':dict(parsed=[['new','PARSED','h']])}
        result=audit(queue,tasks,[dict(match='new',player=None,candidates=[42],outcome='PENDING')])['new']
        self.assertFalse(result['direct'])
        self.assertEqual(result['prior'],['lineup:old'])
        self.assertEqual(result['confirmed_ids'],[])
        self.assertEqual(result['state'],'IDENTITY_REVIEW')

    def test_local_and_existing_registration(self):
        r=dict(sha='c',tree='t',state='approved',conclusion='success',run=1,workflow='.github/workflows/ci.yml')
        cli.registered(r,'c','t',None)
        proof=json.dumps(dict(code='c',tree='t',python=sys.version.split()[0],tests=934,exit=0,
            requirements=sha(cli.ROOT/'requirements-cloud.txt'),log_sha256='a'*64,
            coverage=['unittest','tracked','browser','frontend','expressions'])).encode()
        r.update(method='local',proof_sha256=hashlib.sha256(proof).hexdigest())
        cli.registered(r,'c','t',proof)
        with self.assertRaisesRegex(ValueError,'SOFTWARE_PROOF'):
            cli.registered(r,'c','t',proof+b' ')
