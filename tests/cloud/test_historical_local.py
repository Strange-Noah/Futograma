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

class LocalRestoreLayout(unittest.TestCase):
    """Real prepare, blob verification, install and retry. Fake only the network/stage."""
    def setUp(self):
        from types import SimpleNamespace
        from contextlib import ExitStack
        from squad_pipeline.international_store import digest
        self.stack=ExitStack()
        self.addCleanup(self.stack.close)
        self.root=Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.code=self.root/'code'
        self.code.mkdir()
        self.base=self.root/('inputs-'+'a'*40)
        self.base.mkdir()
        self.args=SimpleNamespace(parent='a'*40,code='b'*40,restore='b'*40,database='d'*64)
        self.store=cli.Transport('fixture',self.root)
        self.one='reports/historical/20261126/recovered-observed-freezes.json'
        self.two='historical-foundation-freezes.json'
        self.cal='reports/historical/20261126/fifa-calendar-retained.json'
        self.entry=self.base/'historical-handoff.json'
        self.cfg={'data_ref':cli.BRANCH,'code_commit':self.args.code,'database_sha256':self.args.database,
                  'database_version':'base','status':'HANDOFF_READY','historical_execution':{},
                  'checkpoint':'.cloud/batch/checkpoint.json','matrix':'.cloud/batch/matrix.json',
                  'runner_config':'.cloud/metadata/config.json','accepted_snapshots':{},
                  'latest_delivery':dict(files={}),
                  'workstream_checkpoint':dict(audit=dict(recovered_frozen_inputs=self.one,
                      calendar_input=self.cal,registration_source='reports/historical/20261216/register.json'),
                      foundation_freezes=self.two,autonomous={})}
        self.files={k:{} for k in ('historical-source-inputs.json','historical-reviewed-reports.json',
            'historical-workload-origin.json','reports/historical/20261216/register.json','historical-replay-inputs.json')}
        self.files.update({'historical-handoff.json':self.cfg,'HANDOFF_READY':dict(self.cfg),
            'historical-software.json':dict(versions={self.args.code:dict(sha=self.args.code,tree='tree',
            state='approved',conclusion='success',workflow='.github/workflows/ci.yml',run=1)})})
        for k in (self.one,self.two):
            item=dict(observed_population_accepted=True,unit=k)
            self.files[k]=dict(units={'unit':dict(item,freeze_sha256=digest(item))})
        self.files[self.cal]=dict(url='https://inside.fifa.com/tournament-organisation/international-match-calendars',
            body_base64='YWJj',observed_at='2026-12-21T18:00:00+00:00',sha256=hashlib.sha256(b'abc').hexdigest())
        self.calls=[]
        def api(method,url):
            import base64
            self.assertEqual(method,'GET')
            name=url.split('/contents/')[1].split('?')[0]
            self.calls.append(name)
            if name not in self.files:
                raise FileNotFoundError(name)
            buf=json.dumps(self.files[name]).encode()
            return dict(content=base64.b64encode(buf),encoding='base64',
                sha=hashlib.sha1(b'blob '+str(len(buf)).encode()+bytes([0])+buf).hexdigest())
        self.store.api=api
        self.store.head=lambda:(self.args.parent,dict(current=dict(database=dict(sha256=self.args.database))))
        self.store.download=unittest.mock.Mock(side_effect=AssertionError('NO_RELEASE_DOWNLOAD'))
        self.stack.enter_context(patch.object(cli,'ROOT',self.code))
        self.stack.enter_context(patch.object(cli.delivery,'ROOT',self.code))
        self.stack.enter_context(patch.object(cli,'checked_checkout',return_value='tree'))
        self.stack.enter_context(patch.object(cli,'git',return_value=cli.DEV))

    def test_file_layout_two_freezes_calendar_and_cached_retry(self):
        def stage(*args):
            folder=self.code/'.cloud/metadata'
            folder.mkdir(parents=True)
            (folder/'config.json').write_text('{}')
            return dict(data_commit=self.args.parent),False
        with patch.object(cli.delivery,'stage',side_effect=stage) as start, \
             patch.object(cli.engine,'snapshot',side_effect=RuntimeError('POST_INSTALL')):
            with self.assertRaisesRegex(RuntimeError,'POST_INSTALL'):
                cli.disaster_restore(self.args,self.store,self.root)
        self.assertEqual(start.call_count,1)
        self.assertEqual(len(list((self.code/'.cloud/recovered-observed-freezes').glob('*.json'))),2)
        self.assertEqual(next((self.code/'.cloud').glob('fifa-*.response')).read_bytes(),b'abc')
        config={}
        cli.delivery.install_retained_inputs(self.cfg,self.entry,{},config)
        self.assertEqual(config['calendar_observed_at'],self.files[self.cal]['observed_at'])
        self.assertEqual((self.code/config['calendar']).read_bytes(),b'abc')
        with self.assertRaisesRegex(ValueError,'HANDOFF_FILE_REQUIRED'):
            cli.delivery.install_retained_inputs(self.cfg,self.base,{},config)
        calls=len(self.calls)
        cli.prepare(self.store,self.base,self.args,'tree')
        self.assertEqual(len(self.calls),calls)

    def test_missing_input_no_stage_then_clean_retry(self):
        data=self.files.pop(self.two)
        with patch.object(cli.delivery,'stage',side_effect=RuntimeError('STAGE_REACHED')) as start:
            with self.assertRaises(FileNotFoundError):
                cli.disaster_restore(self.args,self.store,self.root)
            start.assert_not_called()
            self.store.download.assert_not_called()
            self.assertFalse((self.code/'.cloud').exists())
            self.files[self.two]=data
            with self.assertRaisesRegex(RuntimeError,'STAGE_REACHED'):
                cli.disaster_restore(self.args,self.store,self.root)
        self.assertEqual(self.calls.count(self.one),1)
        self.assertEqual(self.calls.count(self.two),2)

    def test_calendar_digest_before_stage(self):
        self.files[self.cal]['sha256']='b'*64
        with patch.object(cli.delivery,'stage') as start:
            with self.assertRaisesRegex(ValueError,'CALENDAR_FINGERPRINT'):
                cli.disaster_restore(self.args,self.store,self.root)
            start.assert_not_called()
            self.store.download.assert_not_called()
            self.assertFalse((self.code/'.cloud').exists())

    def test_freeze_digest_before_stage(self):
        self.files[self.one]['units']['unit']['freeze_sha256']='c'*64
        with patch.object(cli.delivery,'stage') as start:
            with self.assertRaisesRegex(ValueError,'FREEZE_FINGERPRINT'):
                cli.disaster_restore(self.args,self.store,self.root)
            start.assert_not_called()
            self.store.download.assert_not_called()

    def test_inputs_are_scoped_and_revalidate_cache(self):
        for name in ('../historical-handoff.json','/historical-handoff.json',
                     'reports/historical/../other.json','.cloud/candidate.sqlite','current.json'):
            with self.assertRaisesRegex(ValueError,'INPUT_PATH'):
                self.store.inputs(self.base,self.args.parent,name)
        cli.prepare(self.store,self.base,self.args,'tree')
        (self.base/self.cal).write_bytes(b'corrupt')
        before=len(self.calls)
        cli.prepare(self.store,self.base,self.args,'tree')
        self.assertEqual(self.calls[before:],[self.cal])
        (self.base/self.cal).unlink()
        (self.base/self.cal).symlink_to(self.entry)
        with self.assertRaisesRegex(ValueError,'PATH_ESCAPE'):
            cli.prepare(self.store,self.base,self.args,'tree')

class ValidationScope(unittest.TestCase):
    def test_readonly_transport_and_modes(self):
        from ops.cloud.historical_validate import ReadOnly,boundary
        store=ReadOnly('test',Path('.'))
        for fn,args in ((store.upload,(1,'x')),(store.api,('POST','/releases')),
                        (store.publish,()),(store.prune,()),(store.api,('PATCH','/git/refs/'))):
            with self.assertRaises(PermissionError):
                fn(*args)
        for mode in ('batch','publish','continuous'):
            with self.assertRaises(PermissionError),boundary(mode):
                pass

    def test_offline_network_denied(self):
        from ops.cloud.historical_validate import boundary
        import socket
        from urllib.request import urlopen
        with boundary('replay'),self.assertRaises(PermissionError):
            socket.create_connection(('example.invalid',443))
        with boundary('history-sample'),self.assertRaises(PermissionError):
            urlopen('https://api.github.com/repos/example')

    def test_rebind_after_crash(self):
        from ops.cloud import historical_local_state as state
        with tempfile.TemporaryDirectory() as t:
            r=Path(t).resolve()
            db=r/'candidate.sqlite'
            with closing(sqlite3.connect(db)) as conn:
                conn.execute('CREATE TABLE proof(v)')
            old=dict(parent='before',database=sha(db),inputs='first',code='a',restore='r')
            new=dict(old,parent='after',inputs='second',code='b')
            frozen=r/'frozen.json'
            state.save(frozen,[])
            setup=r/'setup.json'
            state.save(setup,dict(binding=old,frozen=sha(frozen)))
            Journal(r,db,old,lambda:'before').recover()
            j=Journal(r,db,new,lambda:'after')
            proof=dict(parents=['before','after'],compatibility='same')
            with self.assertRaises(ValueError):
                j.rebind(setup,old,frozen,proof,None)
            with exclusive(r) as lock:
                state.save(frozen,[1])
                with self.assertRaises(ValueError):
                    j.rebind(setup,old,frozen,proof,lock)
                state.save(frozen,[])
                save=state.save
                def crash(path,obj):
                    if path==setup:
                        raise OSError
                    save(path,obj)
                with patch.object(state,'save',crash),self.assertRaises(OSError):
                    j.rebind(setup,old,frozen,proof,lock)
                j.rebind(setup,old,frozen,proof,lock)
                self.assertEqual(j.recover()['upgrades'][0]['before'],old)
                self.assertEqual(state.read(setup)['binding'],new)

    def test_changed_business_inputs(self):
        from ops.cloud.historical_local_state import save
        from squad_pipeline.international_store import digest
        with tempfile.TemporaryDirectory() as t:
            a,b=Path(t).resolve()/'a',Path(t).resolve()/'b'
            a.mkdir();b.mkdir()
            save(a/'historical-software.json',dict(versions={'u':{}}))
            save(b/'historical-software.json',dict(versions=dict(u={},v=dict(method='local',proof='proof',proof_sha256='p'))))
            save(b/'proof',{})
            save(a/'historical-handoff.json',dict(database='original'))
            save(b/'historical-handoff.json',dict(database='changed'))
            def binding(folder):
                return dict(code='v' if folder==b else 'u',inputs=digest({p.name:sha(p) for p in folder.iterdir()}),
                    database='same',restore='same',tree='same',parent=folder.name)
            with patch.object(cli,'registered'),self.assertRaisesRegex(ValueError,'BUSINESS_INPUT_DRIFT'):
                cli.compatible(binding(a),binding(b),a,b,[('historical-software.json','modified'),('proof','added')])


class WindowSafety(unittest.TestCase):
    def test_blind_offline(self):
        from ops.cloud.historical_validate import boundary
        import socket
        for mode in ('blind-run','blind-prepare','real-delta','repeat-check'):
            with boundary(mode),self.assertRaises(PermissionError):
                socket.create_connection(('example.invalid',443))

    def test_scope_noninterchangeable(self):
        from ops.cloud.historical_dependencies import verify_scope,save,digest
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            path=root/'scope.json'
            save(path,dict(scope={'parent':'old'},signature=digest({'parent':'old'})))
            with self.assertRaises(ValueError):
                verify_scope(root,{'parent':'new'},path)

    def test_no_external_sample(self):
        from ops.cloud.historical_validate import boundary
        from urllib.request import urlopen
        with boundary('real-sample'),self.assertRaises(PermissionError):
            urlopen('https://example.invalid/players/1')

class SamePath(unittest.TestCase):
    def test_refuse_production_and_auto(self):
        from types import SimpleNamespace
        args=dict(repository=cli.DATA,branch=cli.BRANCH,validation_only=True,scope=Path('scope'),count=1,action='batch',batch='id')
        cli.authorize(SimpleNamespace(**args))
        for change in (dict(validation_only=False),dict(action='publish'),dict(count=2),dict(scope=None),dict(branch='main')):
            with self.assertRaises(ValueError):
                cli.authorize(SimpleNamespace(**(args|change)))

    def test_no_experimental_dispatch(self):
        import inspect
        from ops.cloud.historical_workload import engine,collect,facts,history,view
        for module in (engine,collect,facts,history,view):
            source=inspect.getsource(module)
            self.assertNotIn('@windowed',source)
            self.assertNotIn('discovery=',source)
            self.assertNotIn('historical_experiment',source)
        self.assertIn('verify_participation(',inspect.getsource(facts.promote))
        self.assertIn('Journal(',inspect.getsource(cli.execute))
        for entry in (cli.execute,cli.offline_worker):
            self.assertIn('run_batch(',inspect.getsource(entry))
            self.assertNotIn('engine.apply(',inspect.getsource(entry))
        self.assertEqual(inspect.getsource(cli.run_batch).count('engine.apply('),1)
        self.assertIn('journal.batch(',inspect.getsource(cli.run_batch))


class SingleExecutionPath(unittest.TestCase):
    def test_production_default_denied_same_execute(self):
        from ops.cloud import historical_local as local
        args=['batch','--repository',local.DATA,'--branch',local.BRANCH,'--batch','one']
        for name in ('parent','database','restore','code','workspace'):
            args+=['--'+name,'test']
        prod=local.parser().parse_args(args)
        isolated=local.parser().parse_args(args+['--scope','s','--validation-only'])
        with self.assertRaises(ValueError):
            local.authorize(prod)
        local.authorize(isolated)
        self.assertEqual((prod.action,prod.count),(isolated.action,isolated.count))
        self.assertIs(local.main.__globals__['execute'],local.execute)
        self.assertIs(local.execute.__globals__['engine'].apply,local.engine.apply)

    def test_no_implicit_cold_fallback(self):
        from ops.cloud.historical_dependencies import load_catalog
        self.assertEqual(load_catalog({},None,[],self.fail),[])
        with self.assertRaisesRegex(ValueError,'MATERIAL_HASH'):
            load_catalog(dict(context=dict(git='g',sha256='bad')),None,[['t','a','b']],lambda t:b'corrupt')


class BoundedSource(unittest.TestCase):
    def test_deny_and_ledger_reentry(self):
        from ops.cloud.historical_gateway import Budget,allowed,LIMITS
        url='https://www.11v11.com/teams/france/tab/matches/season/2025/'
        windows=[[url,'2024-09-01','2024-10-01']]
        self.assertTrue(allowed(url,windows))
        for u in ('https://github.com/',url+'?x=1',url.replace('france','spain'),
                  'https://www.11v11.com/matches/france-v-spain-12-october-2024-123/'):
            self.assertFalse(allowed(u,windows))
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'ledger'
            cap=dict(windows=windows,mode='GET')
            b=Budget(path,cap)
            b.state['spent']=LIMITS['bytes']
            with self.assertRaises(RuntimeError):
                b.debit(url)
            b.state['spent']=0
            b.debit(url)
            with self.assertRaises(ValueError):
                Budget(path,cap)

    def test_dead_entry(self):
        from ops.cloud.historical_delivery import run_delivery
        from ops.cloud.historical_local_state import save
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'in.json'
            save(p,dict(workload='player-v1'))
            with self.assertRaisesRegex(ValueError,'USE_BOUND'):
                run_delivery(p,p,None)


class ColdRequest(unittest.TestCase):
    def test_policy_then_body_then_reuse(self):
        from ops.cloud.historical_collection import HistoricalService
        from squad_pipeline.source_interface import EvidenceStore,SourceRequest
        seen=[]
        def fetch(url,headers):
            seen.append(url)
            return 200,{},b'User-agent: *' if url.endswith('robots.txt') else b'<html>schedule</html>'
        with tempfile.TemporaryDirectory() as d:
            s=HistoricalService(EvidenceStore(Path(d)),'ordinary',{'www.11v11.com'},transport=fetch,sleeper=lambda n:None)
            s.configure({},'test',float('inf'))
            req=SourceRequest('Official','historical_report','https://www.11v11.com/teams/england/tab/matches/season/2025/','football',policy='LIVE_ALLOWED')
            r=s.acquire(req)
            self.assertEqual(r.outcome,'FOUND')
            self.assertEqual(s.acquire(req,r.artifact).outcome,'FOUND')
            self.assertEqual(len(seen),2)


class MaskedInput(unittest.TestCase):
    def test_clock_keeps_identity(self):
        from ops.cloud.historical_holdout import clock
        row=dict(player_id=-9007199254740993,minutes=90,reported_minutes=90,metadata_json='secret')
        x=clock(row)
        self.assertEqual(row['player_id'],x['player_id'])
        self.assertIsNone(x['reported_minutes'])
        self.assertEqual(x['metadata_json'],'{}')
        self.assertEqual(row['minutes'],90)

class StockAuthority(unittest.TestCase):
    def test_explicit_full_scope_only(self):
        from ops.cloud import historical_local as cli
        from types import SimpleNamespace
        x=dict(repository=cli.DATA,branch=cli.BRANCH,count=1,validation_only=False,scope=None,
               action='publish',worker_fd=None,batch=None,archive='reports/historical/20260101/HIST-20260101-001/locator.json.gz')
        cli.authorize(SimpleNamespace(**x))
        for bad in [dict(validation_only=True),dict(scope='window'),dict(archive=None),
                    dict(worker_fd=3),dict(branch='main')]:
            with self.assertRaises(ValueError):cli.authorize(SimpleNamespace(**(x|bad)))

    def test_projected_facts_cannot_replace_accepted_sql(self):
        from ops.cloud.historical_stock import restore_frozen
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as tmp:
            cache=Path(tmp).resolve()
            token='1'*64
            (cache/token).write_bytes(b'projection')
            h=dict(accepted_snapshots={'unit':dict(sha256=token)},
                   latest_delivery=dict(snapshot_check={'unit':dict(database=token)}))
            with self.assertRaisesRegex(ValueError,'FROZEN_ORIGINAL'):
                restore_frozen(dict(snapshots={'unit':{}}),h,cache)
