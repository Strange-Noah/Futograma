"""Synthetic counterexamples for historical national production."""
import unittest
import sqlite3
from ops.cloud import historical_national as n
from ops.cloud.historical_reviewed_sources import approved_url
from ops.cloud.historical_queue import Queue,task
from ops.cloud.historical_layers import retained_files

class Production(unittest.TestCase):
    def test_database_counts(self):
        db=sqlite3.connect(':memory:')
        db.executescript('CREATE TABLE international_matches(id); CREATE TABLE international_appearances(minutes);')
        before=n.totals(db)
        db.executescript('INSERT INTO international_matches VALUES(1); INSERT INTO international_appearances VALUES(20),(0);')
        self.assertEqual(n.increment(db,before),[1,2,20])
        self.assertEqual(n.increment(db,n.totals(db)),[0,0,0])

    def test_roles(self):
        for role,m in [('STARTER',90),('SUBSTITUTE_USED',32),('PLAYED_ROLE_UNKNOWN',21),
                       ('UNUSED_SUBSTITUTE',0),('NOT_IN_MATCHDAY_SQUAD',0)]:
            self.assertEqual(n.participation(role,m,True),role)
        for role,m in [('STARTER',None),('SUBSTITUTE_USED',0),('NOT_IN_MATCHDAY_SQUAD',0),('UNUSED_SUBSTITUTE',3)]:
            with self.assertRaises(ValueError):n.participation(role,m,False)

    def test_same_day(self):
        def check(item):
            if item['teams']!=['A','B'] or item['level']!='SENIOR':raise ValueError('OTHER_GAME')
        a=dict(teams=['A','B'],level='SENIOR',score=[2,0])
        b=dict(a,teams=['A','C'])
        self.assertEqual(n.resolve([b,dict(a,level='U19'),a,a],check),[a])
        with self.assertRaises(ValueError):n.resolve([b],check)
        with self.assertRaises(ValueError):n.resolve([a,dict(a,score=[0,1])],check)

    def test_cold_start(self):
        roster=[(1,'Luz'),(2,'Lu Luz'),(3,'Ma Luz')]
        self.assertEqual(n.identity('Luz',roster,1),1)
        self.assertEqual(n.identity('Ma Luz',roster,None),3)
        for label,link in [('Luz',None),('Ma Luz',2),('Lu',None)]:
            with self.assertRaises(ValueError):n.identity(label,roster,link)

    def test_calendar(self):
        self.assertEqual(n.compare(['a','b'],['b','c']),dict(missing=['a'],unexpected=['c']))
        self.assertEqual(n.madrid('2025-03-20T23:30:00Z'),'2025-03-21')
        with self.assertRaises(ValueError):n.madrid('2025-03-20T23:30:00')
        self.assertNotEqual(n.cache_key('A','SENIOR','2025','2026','x','p'),n.cache_key('A','U17','2025','2026','x','p'))

    def test_half_open(self):
        self.assertFalse(n.overlaps('2024','2025','2025','2026'))
        self.assertEqual(n.uncovered('2025-01-01','2025-02-01',[('2025-01-01','2025-01-02')]),
                         [['2025-01-02','2025-02-01']])

    def test_graded(self):
        self.assertEqual(n.classify('U19',True,False,1,False,False),'VERIFIED_FACTS_PARTIAL_COVERAGE')
        self.assertEqual(n.classify('U17',True,False,0,False,False),'NO_RECORD_FOUND')
        self.assertEqual(n.classify('SENIOR',True,True,0,False,False),'COMPLETE')
        for level,ran,missing,conflict in [('SENIOR',True,False,False),('U19',False,False,False),
                                           ('U20',True,True,False),('U20',True,False,True)]:
            self.assertNotIn(n.classify(level,ran,False,1,missing,conflict),n.CLOSED)

    def test_routes(self):
        self.assertEqual(approved_url('https://www.uefa.com/newsfiles/EURO/2026/123_FR.pdf'),'www.uefa.com')
        for bad in ['https://www.uefa.com@invalid.com/newsfiles/EURO/2026/123_FR.pdf',
                    'https://www.fff.fr/equipe-nationale/joueur/1-a/fiche.html?next=evil']:
            with self.assertRaises(ValueError):approved_url(bad)
        self.assertEqual(n.routes('Korea Republic',2025),['https://www.11v11.com/teams/korea-republic/tab/matches/season/2025/'])

    def test_deferral(self):
        q=Queue()
        item=task('DISCOVER_SOURCE','url',['same'])
        q.offer(item)
        q.finish_window(3,False)
        self.assertEqual(q.snapshot()['retry_after'],0)

    def test_preserve_streamed(self):
        entry=dict(path='.cloud/s.sqlite',sha256='abc',size=8,layer=1,member='.cloud/x')
        self.assertEqual(retained_files([entry],{entry['path']:'abc'},[]),[entry])
        with self.assertRaises(ValueError):retained_files([entry],{entry['path']:'bad'},[])
        with self.assertRaises(ValueError):retained_files([entry],{entry['path']:'abc'},[entry])
