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

    def test_edition_can_cross_july_without_a_previous_match(self):
        import json,sqlite3
        from ops.cloud.historical_workload.demand import calendars
        f=dict(id='99',home=dict(id='9847',name='Home'),away=dict(id='9',name='Away'),
               status=dict(utcTime='2025-07-09T19:10:00Z',finished=True,scoreStr='4 - 0'))
        page=dict(details=dict(id='78',name='Cup',gender='male',selectedSeason='2025'),fixtures={'allMatches':[f]})
        body=('<script id="__NEXT_DATA__" type="application/json">'+json.dumps({'props':{'pageProps':page}})+'</script>').encode()
        t=hashlib.sha256(body).hexdigest()
        inp=dict(matrix=dict(units=[dict(club_id=9847,unit=u,data_accepted=False) for u in ['2024/25-H2','2025/26-H1']]),
            inventory=dict(catalogues={'edition':dict(content_sha256=t,request=dict(expected_ids={'competition':'78'},
              context={'season':'2025'},url='https://www.fotmob.com/leagues/78/overview'))}))
        db=sqlite3.connect(':memory:')
        try:
            db.execute('create table matches(competition_id,home_id,away_id,local_date)')
            with tempfile.TemporaryDirectory() as tmp:
                p=Path(tmp)/'page';p.write_bytes(body)
                fields=Fields({t:p},{})
                z=calendars(db,inp,fields,set())
                self.assertEqual([x['unit'] for x in z['leads']['https://www.fotmob.com/match/99']],['9847:2025/26-H1'])
                self.assertFalse(calendars(db,inp,fields,{t})['leads'])
        finally:db.close()
