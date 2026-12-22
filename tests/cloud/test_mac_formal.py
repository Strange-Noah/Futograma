import unittest
from datetime import timedelta
from pathlib import Path
from ops.cloud import mac_formal as m

class MacFormal(unittest.TestCase):
    def test_expired_authority(self):
        at=m.now()
        p=dict(task=m.ID,instruction=m.AUTH,origin='mac-formal',operator='Strange-Noah',application=[m.A,m.T],
               controller=m.BASE,created=at.isoformat(),expires=(at+timedelta(seconds=30)).isoformat(),
               clubs=[1],window=m.planned_window(at,[1]))
        p['id']=m.key(p)
        m.valid(p,at)
        with self.assertRaises(ValueError):m.valid(p,at+timedelta(minutes=2))
        p['controller']='old'
        with self.assertRaises(ValueError):m.valid(p,at)

    def test_only_delivery_and_active_writer(self):
        self.assertEqual(m.window_state({'completed':{'x':{}}},'x'),'deliver')
        with self.assertRaises(ValueError):m.window_state({'owner':{'id':'other'}},'x')

    def test_untrusted_recovery_paths(self):
        for name in ('../outside','/absolute','a/../../other'):
            with self.assertRaises(ValueError):m.safe(Path.cwd(),name)

    def test_lost_atomic_response(self):
        from squad_pipeline.cloud.storage import StaleWriter
        class Memory:
            generation=1
            state={}
            pointer={'current':{'version':'v','database':{'sha256':'a'}}}
            def read(self):return self.generation,self.pointer,self.state
            def swap(self,h,state,child):
                if h!=self.generation:raise StaleWriter()
                self.generation+=1
                self.state=state
                if not state['owner']:raise TimeoutError()
                return self.generation
        store=Memory()
        lock=m.Ledger(store,lambda b:b['origin']=='mac-formal')
        x={'origin':'mac-formal','parent':'a','window':'x'}
        with self.assertRaises(StaleWriter):lock.claim(0,store.pointer,x)
        token=lock.claim(1,store.pointer,x)
        with self.assertRaises(StaleWriter):lock.claim(2,store.pointer,x)
        self.assertEqual(lock.complete(token,store.pointer,proof='stored'),3)
        with self.assertRaises(StaleWriter):lock.complete(token,store.pointer,proof='duplicate')
