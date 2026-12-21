import sqlite3
import unittest
from ops.cloud.historical_workload.facts import bind, decision, played, atomic
from ops.cloud.historical_workload.view import active, person, rolling
from ops.cloud.historical_workload.engine import delta, samples, schedule


class Workload(unittest.TestCase):
    def test_identity(self):
        label = 'One Name'
        args = ({'one name':{7}}, {7}, set(), {'one name':1})
        self.assertEqual(bind(label,*args),7)
        self.assertIsNone(bind(label,{'one name':{7,8}},*args[1:]))
        self.assertIsNone(bind(label,args[0],set(),{7},args[-1]))
        self.assertIsNone(bind(label,*args[:-1],{'one name':2}))

    def test_loan_and_transfer(self):
        rows = [[1,'2024-07-01',None,'FIRST_TEAM','x'],
                [1,'2024-09-01','2025-01-01','LOAN_OUT','z'],
                [2,'2024-09-01','2025-01-01','LOAN_IN','y']]
        self.assertEqual(active(rows,'2024-09-01'),{1:'LOAN_OUT',2:'LOAN_IN'})
        self.assertEqual(active(rows,'2025-01-01')[1],'RETURN_UNVERIFIED')
        rows.append([1,'2025-01-02',None,'TRANSFERRED_OUT','t'])
        self.assertEqual(active(rows,'2025-01-02')[1],'TRANSFERRED_OUT')

    def test_partial(self):
        self.assertEqual(played(True,[],90),('STARTER',None))
        event = [['sub-off',{'base':61}]]
        self.assertEqual(played(True,event,90),('STARTER',61))
        self.assertEqual(played(False,[],90),('LISTED',None))
        self.assertEqual(played(False,[['sub-on',None]],90),('SUBSTITUTE_USED',None))

    def test_fill(self):
        self.assertEqual(decision(['x','STARTER',None],'x','STARTER',60),'FILL')
        self.assertEqual(decision(['x','STARTER',59],'x','STARTER',60),'CONFLICT')
        self.assertEqual(decision(['x','STARTER',60],'x','STARTER',60),'EXISTING')
        self.assertEqual(decision(['y','STARTER',60],'x','STARTER',60),'CONFLICT')

    def test_observation_does_not_extend(self):
        f = [['2024-07-02','C','1',45,'STARTER'],['2024-07-04','N','2',13,'SUBSTITUTE_USED']]
        row = person(1,2,'2024-07-01','2025-01-01',[[1,'2024-07-02','2024-07-03','FIRST_TEAM','r']],
                     [],[['2024-07-02','1']],f,[],[])
        self.assertEqual((row['Total'],len(row['unattributed'])),(45,1))
        self.assertIsNone(row['complete_minutes'])
        self.assertEqual(rolling(f,'2024-07-09')['7'],13)
        self.assertTrue(schedule({'x':{'2':row}}))

    def test_date_and_duplicate(self):
        m = ({'old'},{('old','2'):['A','STARTER',45]})
        self.assertEqual(delta(m,m)['minutes'],0)
        with self.assertRaises(ValueError):
            delta(m,({'moved'},m[1]))

    def test_calendar(self):
        a = dict(sky=[],missing=[['u',['INDEPENDENT_TEAM_CALENDAR','A']],
            ['v',['INDEPENDENT_TEAM_CALENDAR','B','SHORT']]],held=[])
        out = dict(panels=[],observations=[],fixtures=[],clubs=[])
        self.assertEqual(len(samples(a,out,None)['calendar']),2)

    def test_atomic(self):
        db = sqlite3.connect(':memory:')
        db.execute('CREATE TABLE t(n INTEGER PRIMARY KEY)')
        atomic(db,lambda:db.execute('INSERT INTO t VALUES(1)'))
        with self.assertRaises(sqlite3.IntegrityError):
            atomic(db,lambda:db.execute('INSERT INTO t VALUES(2),(1)'))
        self.assertEqual(db.execute('SELECT * FROM t').fetchall(),[(1,)])
        db.close()
