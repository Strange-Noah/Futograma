"""Hand-labelled contracts. No replacement of acquisition, decisions or routing."""
from pathlib import Path
import tempfile
import hashlib
import unittest
from ops.cloud.historical_workload.demand import dated_targets
from ops.cloud.historical_workload.adapters import Fields
from ops.cloud.historical_workload.plan import dispatch


def decode(data,expected):
    if data.decode()!=expected:raise ValueError('identity')
    return dict(name=expected)


class Scope(unittest.TestCase):
    def test_all_kinds_same_boundary_and_conflict(self):
        spans=[['2025-01-01','2025-01-10']]
        external={'1':[[31,'2025-01-02','2025-01-08','LOAN_IN','verified']]}
        low=[]
        trim=dated_targets({},external,[[7,'1','2025-01-05','2025-01-06','p','FIRST_TEAM']],[],low)
        tasks={kind:[['unit','1',1,10,spans,'claim']] for kind in ('calendar','lineup','history','minutes','management')}
        trim(tasks)
        self.assertEqual(len(tasks),5)
        for items in tasks.values():
            self.assertEqual(items[0][4],[['2025-01-01','2025-01-03'],['2025-01-05','2025-01-07'],['2025-01-08','2025-01-10']])
        self.assertEqual(low[0]['windows'],[['2025-01-03','2025-01-05'],['2025-01-07','2025-01-08']])

    def test_cache_has_arguments_and_negative_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'body';p.write_bytes(b'name')
            t=hashlib.sha256(p.read_bytes()).hexdigest()
            f=Fields({t:p},{})
            with self.assertRaises(ValueError):f.read('demo',t,decode,'other')
            self.assertEqual(f.read('demo',t,decode,'name'),{'name':'name'})
            p.unlink()
            self.assertEqual(f.read('demo',t,decode,'name'),{'name':'name'})
            with self.assertRaises(ValueError):f.read('demo',t,decode,'other')
            self.assertEqual([x[-1] for x in f.trace],['READ','READ','REUSE','REUSE'])

    def test_changed_dependency_opens_only_one(self):
        jobs=[[1,1,['minutes',m],[['u','p',0,1,[['2024-08-01','2024-08-02']],'q']]] for m in 'ab']
        deps=dict(by_task={'minutes:a':'old','minutes:b':'no_body'})
        stamps={}
        dispatch(jobs,{},stamps,deps,True)
        old=dict(tasks={n:dict(processed=v) for n,v in stamps.items()})
        deps['by_task']['minutes:b']='body'
        self.assertEqual(dispatch(jobs,old,{},deps,True)[0],[jobs[1]])
