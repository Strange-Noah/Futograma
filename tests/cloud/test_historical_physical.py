"""Hand-labelled fixture and settlement cases, independent of production identifiers."""
from datetime import datetime,timedelta
from itertools import permutations
import unittest

from ops.cloud.historical_discovery import physical,resolve,clock_relation
from ops.cloud.historical_workload.physical import groups,locate,event
from ops.cloud.historical_workload.online import person_key


class FixtureTests(unittest.TestCase):
    base=dict(domain='N',teams=['Italy','France'],competition='INTERNATIONAL_FRIENDLY',
              score='1-1',level='SENIOR',kickoff='2025-06-30T21:55:00Z',day='2025-06-30')

    def shifted(self,seconds):
        t=datetime.fromisoformat(self.base['kickoff'])+timedelta(seconds=seconds)
        return dict(self.base,kickoff=t.isoformat())

    def test_bounds_both_orders_and_both_domains(self):
        for d,verdict in [(0,'ALIAS'),(300,'ALIAS'),(900,'ALIAS'),(1799,'ALIAS'),
                          (1800,'ALIAS'),(1800.000001,'CONFLICT'),(1801,'CONFLICT')]:
            for sign in (-1,1):
                for domain in ['C','N']:
                    a,b=dict(self.base,domain=domain),dict(self.shifted(sign*d),domain=domain)
                    self.assertEqual((physical(a,b),physical(b,a)),(verdict,verdict))

    def test_unknown_and_delay(self):
        for t in ('2025-06-30','2025-06-30T21:55',None):
            self.assertEqual(clock_relation(self.base,t),'UNKNOWN')
            self.assertIsNone(resolve(dict(self.base,kickoff=t),{}))
        self.assertEqual(physical(self.base,dict(self.shifted(2400),delay_minutes=40)),'ALIAS')
        self.assertEqual(physical(self.base,dict(self.shifted(2400),delay_minutes=39)),'CONFLICT')
        self.assertEqual(clock_relation(self.base,'2025-07-01T00:55:00+03:00'),'COMPATIBLE')

    def test_clique(self):
        for order in permutations([0,1200,2400]):
            games={}
            keys=[resolve(self.shifted(x),games) for x in order]
            self.assertIn(None,keys)
            self.assertEqual(len(games),1)
            ctx={('N',str(x)):dict(self.shifted(x),sides=self.base['teams']) for x in order}
            self.assertFalse(groups(ctx,'N'))

    def test_cross_half_and_distinct(self):
        known=resolve(self.base,games:={})
        self.assertEqual(resolve(dict(self.shifted(600),day='2025-07-01'),games),known)
        for change in (dict(score='2-0'),dict(teams=['France','Italy']),dict(duration=120)):
            self.assertNotEqual(physical(dict(self.base,duration=90),dict(self.base,**change)),'ALIAS')
        first=dict(self.base,fixture_number='1')
        second=dict(self.shifted(3600),fixture_number='2')
        self.assertNotEqual(resolve(first,games:={}),resolve(second,games))
        self.assertEqual(len(games),2)
        self.assertEqual(physical(first,dict(first,level='U21')),'DISTINCT')
        self.assertEqual(physical(dict(first,neutral=True),dict(first,neutral=False)),'CONFLICT')
        self.assertEqual(physical(dict(first,shootout='3-2'),dict(first,shootout='4-3')),'CONFLICT')

    def test_unnamed_club_and_collision(self):
        x=dict(self.base,sides=['42',''],names=['City','County'],competition='23')
        idx={'old':event('C',x)}
        f=dict(home=dict(id=42),away=dict(id=78,name='County'),score='1 - 1',
               competition_key='23',kickoff=self.shifted(1800)['kickoff'])
        self.assertEqual(locate(f,idx),({'old'},False))
        self.assertTrue(locate(dict(f,score='1-0'),idx)[1])
        self.assertTrue(locate(dict(f,away=dict(id=78,name='Town')),idx)[1])
        self.assertTrue(locate(f,dict(idx,other=idx['old']))[1])
        self.assertEqual(locate(dict(f,home=dict(id=777),away=dict(id=999)),idx),(set(),False))

    def test_unstable_fields_do_not_define_credit(self):
        x=dict(self.base,sides=self.base['teams'])
        y=dict(x,kickoff=self.shifted(-600)['kickoff'],score='1-0')
        self.assertEqual(person_key({('N','m'):x},7,'N','m'),person_key({('N','n'):y},7,'N','n'))

    def test_archived_source_income_survives_empty_successor(self):
        from ops.cloud.historical_workload.online import account
        past=dict(credited={'a':['unit','p','day','N','g',75,'STARTER']},
                  origin={'a':dict(sources=['t'])},yields={'eleven':dict(calls=3,minutes=0)},
                  runs={'old-get':{},'new-migration':{}})
        ledger=dict(books={'old':past},attempts={'x':dict(status='CAPTURED',sha256='t',route='eleven')},
                    yields={'eleven':dict(calls=3)})
        for run in ['new-one','new-two']:
            result=account(ledger,{},{},dict(records=[],wire=[],eligible=0,holds={},run=run))
            self.assertEqual(result['first'],0)
            self.assertEqual(past['yields']['eleven']['minutes'],75)
            self.assertEqual(ledger['yields']['eleven']['minutes'],75)
            self.assertEqual(list(past['runs']),['old-get'])
