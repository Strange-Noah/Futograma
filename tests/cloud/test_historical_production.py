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
        for level,ran,missing,conflict in [('SENIOR',False,False,False),('U19',False,False,False),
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

    def test_hub_children(self):
        html=b"""<a href="/uefanationsleague/match/1234567--alpha-vs-beta/">Alpha 2-1 Beta</a>
            <a href="https://www.uefa.com.invalid/uefanationsleague/match/9999999--alpha-vs-beta/">Alpha 2-1 Beta</a>
            <a href="/uefanationsleague/match/3333333--alpha-vs-beta/">Alpha 0-1 Beta</a>"""
        req=dict(url='https://www.uefa.com/uefanationsleague/news/0000-test/',year=2025,
                 rows=[['2025-03-20','Alpha','Beta','2-1']])
        self.assertEqual(n.children(req,html),[dict(day='2025-03-20',url='https://www.uefa.com/newsfiles/UNL/2025/1234567_FR.pdf')])
        req['rows'].append(['2025-06-08','Alpha','Beta','2-1'])
        self.assertEqual(n.children(req,html),[])

    def test_complete_year_does_not_hide_missing_matches(self):
        raw=b"Alpha international record: 2025 20 Mar 2025 Alpha v Bravo W 1-0 28 Jun 2025 C v Alpha D 1-1"
        self.assertEqual(len(n.annual(raw,'Alpha',2025)),2)
        with self.assertRaises(ValueError):n.annual(raw,'Alpha',2024)

    def test_manifest_coverage(self):
        self.assertFalse(n.confirmed_empty([],[]))
        self.assertFalse(n.confirmed_empty([1,2],[[1,'2025','2026','NOT_APPLICABLE','abc']]))

    def test_season_boundaries(self):
        raw=b"""<h1>Alpha national football team 'A' international record: 2025</h1>
            <table><tr><td>20 Nov 2024</td><td>Alpha v C</td><td>W</td><td>1-0</td></tr>
            <tr><td>20 Mar 2025</td><td>Alpha v D</td><td>W</td><td>1-0</td></tr>
            <tr><td>20 Jul 2025</td><td>Alpha v E</td><td>D</td><td>1-1</td></tr></table>"""
        dates=n.season_rows(raw,'Alpha',2025,'2025-01-01','2025-07-01')
        self.assertEqual(dates,[['2025-03-20','Alpha','D','1-0']])
        for bad in (raw.replace(b'2024',b'2025'),raw.replace(b'Jul',b'Jun')+b'<a rel="next">more</a>',
                    raw.replace(b'D</td><td>W',b'D</td><td>?')):
            with self.assertRaises(ValueError):n.season_rows(bad,'Alpha',2025,'2025-01-01','2025-07-01')

    def test_archive_disagreement(self):
        roster=[{'name':'Case One','status':'UNUSED_SUBSTITUTE','minutes':0}]
        self.assertEqual(n.exclusion_check('Case One',roster),'CONFLICT_LISTED')
        self.assertEqual(n.exclusion_check('Someone One',roster),'POSSIBLE_ALIAS')
        self.assertEqual(n.exclusion_check('Solo',roster),'NAME_PRECISION_REQUIRED')
        self.assertEqual(n.exclusion_check('Case Two',roster),'NO_NAME_HIT')

    def test_extract_identity(self):
        record=dict(method='PUBLIC_RENDERED_FACT_LINES_V1',title='Alex West Two',
                    identity=dict(name='L2: # Alex West',birth='L4: Apr 04, 2007',
                                  url='https://www.fotmob.com/players/555/alex-west'),
                    bio='L12: Date de naissance : 4 avril 2007')
        self.assertEqual(n.bridge(record,'Alex West','555'),'Alex West')
        for field,value in [('title','Alex East Two'),('bio','L12: Date de naissance : 5 avril 2007')]:
            with self.assertRaises(ValueError):n.bridge(dict(record,**{field:value}),'Alex West','555')
        with self.assertRaises(ValueError):n.bridge(record,'Alex West','556')

    def test_mononym_link(self):
        self.assertEqual(n.single_name('Luz',[(1,'Lúz')],[(1,'SUBSTITUTE_USED',45)],'SUBSTITUTE_USED',43),1)
        for rows in ([],[(1,'STARTER',43)],[(2,'SUBSTITUTE_USED',43)],[(1,'SUBSTITUTE_USED',54)]):
            with self.assertRaises(ValueError):n.single_name('Luz',[(1,'Lúz')],rows,'SUBSTITUTE_USED',43)

    def test_two_substitutions(self):
        self.assertEqual(n.playing_time('A',False,[('A','B',38),('C','A',85)]),('SUBSTITUTE_USED',47))
        self.assertEqual(n.playing_time('A',True,[]),('STARTER',90))
        with self.assertRaises(ValueError):n.playing_time('A',False,[])
        with self.assertRaises(ValueError):n.playing_time('A',False,[('A','B',85),('C','A',38)])

    def test_case_preserving_inventory(self):
        self.assertEqual(n.match_tuple('2025-04-01','North','WEST','2 - 0'),
                         n.match_tuple('2025-04-01','north','West','2-0'))
        self.assertNotEqual(n.match_tuple('2025-04-01','North','West','2-0'),
                            n.match_tuple('2025-04-01','West','North','2-0'))

    def test_profile_writer_and_replay(self):
        from squad_pipeline import canonical_fixture as registry,international_store as data
        from unittest.mock import patch
        import hashlib
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.executescript(data.DDL)
        registry.migrate(db)
        db.executescript("""
            CREATE TABLE matches(match_id);
            CREATE TABLE verified_identity_links(player_id,provider,provider_player_id);
            CREATE TABLE players(player_id,display_name);
            CREATE TABLE clubs(club_id,name);
            INSERT INTO clubs VALUES(1,'City FC');
            INSERT INTO players VALUES(1,'Case One'),(2,'Case Two');
            INSERT INTO verified_identity_links VALUES(1,'FotMob','11'),(2,'FotMob','22');
            INSERT INTO canonical_fixtures VALUES('test','CLUB','a','b','F',null,null);
        """)
        profiles=[]
        for pid,who,minutes,role in [(1,'Case One',17,'Entré en jeu'),(2,'Case Two',0,'Non entré en jeu')]:
            raw=(f'<h1>{who}</h1> City FC de 07/2020 à 08/2026 '
                 f"01/03/2025 France - Denmark 1-0 Amical U19 {minutes}' - - {role}").encode()
            profiles.append(dict(name=who,unit='x',player=pid,provider_id=str(pid*11),club='City FC',
                    start='2025-01-01',end_exclusive='2025-07-01',raw=raw,source=dict(
                    url=f'https://www.fff.fr/equipe-nationale/joueur/{pid}-test/fiche.html',sha256=hashlib.sha256(raw).hexdigest())))
        scope={'x':dict(unit=dict(club_id=1,start='2025-01-01',end_exclusive='2025-07-01'),player_ids=[1,2])}
        with patch.object(n,'latest',return_value={}),patch.object(n,'dated_roster_decision',return_value=dict(cohort='UNKNOWN')):
            report=n.produce(db,[],scope,profiles)
            self.assertEqual(report['held'],[])
            self.assertEqual(tuple(n.totals(db)),(1,2,17))
            self.assertEqual(n.produce(db,[],scope,profiles)['accepted'],[])
            self.assertEqual(tuple(n.totals(db)),(1,2,17))
            self.assertEqual(db.execute("SELECT count(*) FROM canonical_field_values WHERE field='kickoff'").fetchone()[0],0)
            profiles[0]['raw']+=b' edit'
            self.assertTrue(n.produce(db,[],scope,profiles)['held'])
