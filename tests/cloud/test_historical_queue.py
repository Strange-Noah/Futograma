import unittest
from ops.cloud.historical_queue import Queue,task,Result
from ops.cloud.historical_membership import close_exact
from ops.cloud.historical_acceptance import compile_acceptance_plan,policy
from ops.cloud.historical_controller import dimensions
import sqlite3

class Scheduler(unittest.TestCase):

    def test_two_unbound_profiles_cannot_hide_the_next_verified_player(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import Mock,patch
        from ops.cloud import historical_membership as membership
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
          CREATE TABLE verified_identity_links(player_id,provider,provider_player_id);
          INSERT INTO verified_identity_links VALUES (3,'FotMob','303'),(4,'Other','404');
        """)
        store=Mock(base="https://example.org")
        store.api.return_value=[]
        service=SimpleNamespace(client=SimpleNamespace(calls=0),bytes=0,max_bytes=1)
        def lookup(db,group,*args):
            if '3' not in group:return {}
            return {'3':dict(task=dict(player=3),status='EXHAUSTED')}
        with TemporaryDirectory() as tmp,patch.object(membership,'registered_profiles',side_effect=lookup):
            result,batches=membership.profile_batches(db,{str(i):[] for i in range(1,5)}, {},
                store,Path(tmp),service,dict(database_sha256='a'*64),1)
        self.assertEqual(set(result),{'3'})
        self.assertEqual(len(batches),1)

    def test_ambiguous_native_profiles_stay_out_of_the_acquisition_queue(self):
        from ops.cloud.historical_membership import linked_profiles
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
          CREATE TABLE verified_identity_links(player_id,provider,provider_player_id);
          INSERT INTO verified_identity_links VALUES (1,'FotMob','101'),(2,'FotMob','101'),
            (3,'FotMob','303'),(3,'FotMob','304'),(4,'FotMob','404'),(5,'Other','505');
        """)
        self.assertEqual(linked_profiles(db,{'1':[],'3':[],'4':[],'5':[]}),{'4':[]})

    def test_deferred_reports_can_continue_without_fabricating_queue_tasks(self):
        from ops.cloud import historical_controller as ctl
        reports={'done':dict(status='FOUND'), 'cooling':dict(status='TEMPORARILY_FAILED',attempts=1,retry_after=500),
                 'spent':dict(status='TEMPORARILY_FAILED',attempts=3,retry_after=0)}
        children=[dict(url=u) for u in ['next','done','cooling','spent']]
        state=ctl.finish_batch(Queue(),0,4,True,['next','annual','annual'],children,reports,[],False,100)
        self.assertEqual((state['phase'],state['pending']),('RESOURCE_CHECKPOINT',[]))
        self.assertEqual(state['pending_sources'],dict(reports=['annual','next'],profiles=[]))
        self.assertTrue(ctl.has_pending(state))
        self.assertTrue(ctl.has_pending(dict(pending=['legacy'])))
        self.assertFalse(ctl.has_pending(dict(pending=[])))
        for index,limit,progress in [(1,2,True),(3,4,True),(0,4,False)]:
            state=ctl.finish_batch(Queue(),index,limit,progress,['annual'],[],{},[],False,100)
            self.assertEqual(state['phase'],'BUDGET_DEFERRED')

    def test_pause_and_retry_history_cannot_create_a_continuation(self):
        from ops.cloud import historical_controller as ctl
        reports={'old':dict(status='TEMPORARILY_FAILED'),'later':dict(status='TEMPORARILY_FAILED',
                 attempts=1,retry_after=201)}
        for paused,urls,profiles in [(True,['new'],['1']),(False,['old','later'],[])]:
            state=ctl.finish_batch(Queue(),0,4,True,urls,[],reports,profiles,paused,200)
            self.assertFalse(ctl.has_pending(state))
            self.assertNotEqual(state['phase'],'RESOURCE_CHECKPOINT')
        state=ctl.finish_batch(Queue(),0,4,True,[],[],reports,['2'],False,200)
        self.assertEqual(state['phase'],'RESOURCE_CHECKPOINT')
        self.assertEqual(state['pending_sources']['profiles'],['2'])

    def drive(self,items,old=None,limit=240):
        q=Queue(old,limit)
        handlers={t['task_type']:lambda x:Result('BLOCKED' if x['entity']=='blocked' else 'DONE')for t in items}
        q.run(lambda:items,handlers,lambda x:None)
        return q

    def test_finished_or_zero_report_never_ends_queue(self):
        report=task('RESTORE_MINUTES','report',[1])
        other=[task(kind,kind,1) for kind in ('RESOLVE_MEMBERSHIP','VERIFY_NATIONAL_SCOPE')]
        old=self.drive([report]).snapshot()
        for items,prior,n in (([report]+other,old,2),([report]+other,None,3),(other,None,2)):
            q=self.drive(items,prior)
            self.assertEqual(len(q.results),n)
            self.assertEqual(q.results[-1]['type'],'VERIFY_NATIONAL_SCOPE')
            self.assertEqual(q.progress['data_progress'],0)

    def test_replan_on_working_increment(self):
        state=['parent']
        q=Queue()
        def run(t):
            state.append('child')
            return Result(facts=1)
        def read(t):
            self.assertEqual(t['dependency_fingerprint'],task('RESOLVE_MEMBERSHIP','subject','child')['dependency_fingerprint'])
            return Result()
        q.run(lambda:[task('RESTORE_MINUTES','sheet',state[0]),task('RESOLVE_MEMBERSHIP','subject',state[-1])],
              dict(RESTORE_MINUTES=run,RESOLVE_MEMBERSHIP=read),lambda x:None)
        self.assertEqual(state,['parent','child'])

    def test_static_and_source_without_write(self):
        q=self.drive([task('STATIC_DELIVERY','ready',1),task('DISCOVER_SOURCE','scope',1)])
        self.assertEqual(len(q.results),2)
        self.assertEqual(q.phase(),'COMPLETE')
        self.assertEqual(q.progress['data_progress'],0)
        self.assertEqual(self.drive([]).phase(),'COMPLETE')
        self.assertEqual(self.drive([task('VERIFY_FIXTURE_SCOPE','blocked',1)]).phase(),'WAITING_FOR_EVIDENCE')

    def test_audit_reuse(self):
        units=[task('RUN_AUDIT',i,[i],str(i))for i in range(9)]
        first=self.drive(units)
        self.assertEqual(first.progress['data_progress'],0)
        self.assertEqual(self.drive(units,first.snapshot()).results,[])
        units[0]=task('RUN_AUDIT',0,[0,1],'0')
        self.assertEqual(len(self.drive(units,first.snapshot()).results),1)

    def test_starvation_and_new_run(self):
        jobs=[task('RESTORE_MINUTES',i,1,priority=i)for i in range(40)]
        a=Queue(limit=32)
        a.run(lambda:jobs,dict(RESTORE_MINUTES=lambda t:Result('BLOCKED')),lambda s:None)
        b=self.drive(jobs,a.snapshot())
        self.assertEqual(len(b.results),8)
        self.assertEqual(b.phase(),'WAITING_FOR_EVIDENCE')
        self.assertEqual(self.drive(jobs,b.snapshot()).results,[])

    def test_interrupted_after_remote_receipt(self):
        jobs=[task('ACQUIRE_SOURCE','response','sha'),task('PARSE_EVIDENCE','parse','sha')]
        class Crash(Exception):pass
        saved={}
        def hook(q):
            saved.update(q.snapshot())
            if q.results:raise Crash
        with self.assertRaises(Crash):
            Queue().run(lambda:jobs,{'ACQUIRE_SOURCE':lambda t:Result(evidence=1)},hook)
        self.assertEqual([x['type'] for x in self.drive(jobs,saved).results],['PARSE_EVIDENCE'])

    def test_partial_interval(self):
        a=dict(player_id=1,club_id=2,obligation_type='loan',evidence_binding='proof',applicable_interval=['01','04'])
        b=dict(a,applicable_interval=['06','09'])
        c=dict(a,club_id=3)
        self.assertEqual(list(close_exact([a,b,c],a,'01','03')),[dict(a,applicable_interval=['03','04']),b,c])

    def test_template_untrusted(self):
        with self.assertRaises(ValueError):compile_acceptance_plan(dict(approval={}),None,None,None)
        self.assertIn('historical_coverage',policy()['scripts'])

    def test_deferred_attempts_and_last_job(self):
        for index,progress,phase in [(0,True,'RESOURCE_CHECKPOINT'),(1,False,'WAITING_FOR_RETRY'),(3,True,'WAITING_FOR_RETRY')]:
            q=Queue()
            q.run(lambda:[task('DISCOVER_SOURCE','future',1)],dict(DISCOVER_SOURCE=lambda t:Result('DEFERRED')),lambda _:None)
            q.finish_window(index,progress)
            state=q.snapshot()
            self.assertEqual(state['phase'],phase)
            self.assertEqual(state['tasks'][0]['attempts'],0)
            self.assertEqual(bool(state['pending']),phase=='RESOURCE_CHECKPOINT')

    def test_child_with_completed_parent_and_expiring_budget(self):
        from ops.cloud.historical_queue import resume,rehydrate_children
        from squad_pipeline.international_store import digest
        req=dict(provider='FotMob',url='https://www.fotmob.com/x',category='match',resource='test')
        targets=[dict(units=['u'])]
        child=task('ACQUIRE_SOURCE',req['url'],[targets,1])
        child.update(inputs=[req,targets],inputs_sha256=digest([req,targets]),status='RETRY',retry_after=101,
                     result=dict(details=dict(reason='PROVIDER_PAUSED_OR_BUDGET')))
        prior={child['task_id']:child}
        item,material=next(rehydrate_children(prior,1,{'u'}))
        self.assertEqual(material[1],targets)
        self.assertEqual(resume(item,prior,100)['status'],'RETRY')
        self.assertEqual(resume(item,prior,101)['status'],'READY')
        self.assertFalse(list(rehydrate_children(prior,1,set())))
        child['inputs'][0]['resource']='wrong'
        with self.assertRaises(ValueError):list(rehydrate_children(prior,1,{'u'}))

class ControllerBindings(unittest.TestCase):
    def test_recovery_adapter_survives_processing_fixture_dependencies(self):
        import ast,inspect
        from ops.cloud.historical_controller import apply
        code=ast.parse(inspect.getsource(apply))
        adapter=next(n.asname or n.name for n in ast.walk(code)
                     if isinstance(n,ast.alias) and n.name=='historical_inputs')
        self.assertFalse(any(isinstance(n,ast.Name) and n.id==adapter and isinstance(n.ctx,ast.Store)
                             for n in ast.walk(code)))

class SquadContinuation(unittest.TestCase):
    def test_zero_unknown_is_not_a_squad_certificate(self):
        from ops.cloud.historical_queue import recover_unfinished,child_scope,rehydrate_children,resume
        from squad_pipeline.international_store import digest
        unit='1:2000/01-H1'
        row=dict(club_id=1,unit='2000/01-H1',source_ready=False,data_accepted=False,unknown_minutes=0)
        url='https://www.fotmob.com/match/42'
        req=dict(url=url,provider='FotMob',category='match',resource='fixture')
        hints=[dict(match='m',url=url,units=[unit])]
        original=task('ACQUIRE_SOURCE',url,[hints,1])
        original.update(status='RETRY',retry_after=101,inputs=[req,hints],inputs_sha256=digest([req,hints]))
        before=dict(code='a',workflow='b',source_sha256='c',tasks=[original])
        current=dict(before,tasks=[])
        active={('m',unit)}
        child,=recover_unfinished(before,current,active)
        self.assertEqual(child,original)
        self.assertFalse(list(recover_unfinished(before,before,active)))
        self.assertFalse(list(recover_unfinished(before,current,set())))
        with self.assertRaises(ValueError):list(recover_unfinished(before,dict(current,source_sha256='d'),active))
        children={child['task_id']:child}
        (item,_),=rehydrate_children(children,1,child_scope([row]),active)
        self.assertEqual(resume(item,children,99)['retry_after'],101)
        self.assertFalse(list(rehydrate_children(children,1,child_scope([dict(row,source_ready=True)]),active)))
        self.assertFalse(list(rehydrate_children(children,1,child_scope([row]),set())))

    def test_squad_identity_difference_never_completes(self):
        from ops.cloud.historical_queue import roster_comparison
        from unittest.mock import patch
        from types import SimpleNamespace
        from contextlib import closing
        people=[dict(provider_player_id=i,role='starters' if i<11 else 'bench') for i in range(12)]
        source=SimpleNamespace(content_sha256='sha')
        sheet=dict(provider_team_id=1,side='home',complete_squad=True,players=people)
        with closing(sqlite3.connect(':memory:'))as db,patch('squad_pipeline.source_parsing.parse',
            return_value=SimpleNamespace(outcome='INCOMPLETE',native=dict(sheets=[sheet]))):
            db.executescript('CREATE TABLE squad_observations(player_id,role,match_id,club_id);'
                            'CREATE TABLE verified_identity_links(provider,provider_player_id TEXT,player_id);')
            for person in people:
                pid=person['provider_player_id']
                db.execute("insert into verified_identity_links values('FotMob',?,?)",(pid,pid))
                db.execute('insert into squad_observations values(?,?,2,1)',(pid,person['role']))
            def run():return roster_comparison(db,2,1,source,b'','home').status
            self.assertEqual(run(),'DONE')
            db.execute('delete from squad_observations where player_id=11')
            self.assertEqual(run(),'CONFLICT')
            db.execute('delete from verified_identity_links where player_id=11')
            self.assertEqual(run(),'BLOCKED')
