import unittest
from ops.cloud.historical_queue import Queue,task,Result
from ops.cloud.historical_membership import close_exact
from ops.cloud.historical_acceptance import compile_acceptance_plan,policy
from ops.cloud.historical_controller import dimensions
import sqlite3

class Scheduler(unittest.TestCase):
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
