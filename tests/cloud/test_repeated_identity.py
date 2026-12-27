"""Exercise independent, repeatable identity evidence with no winning report dependency."""
import hashlib
import sqlite3
import unittest
from unittest.mock import Mock
from ops.cloud.historical_workload import identity, facts


class RepeatedIdentity(unittest.TestCase):
    def setUp(self):
        self.db=db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE verified_identity_links(provider,provider_player_id,player_id INTEGER);
            INSERT INTO verified_identity_links VALUES('FotMob','83',3);
            CREATE TABLE international_matches(match_id,madrid_date);
            INSERT INTO international_matches VALUES('a','2025-01-01'),('b','2025-02-01');
            CREATE TABLE international_appearances(match_id,player_id INTEGER,represented_team_key,
                participation_status,minutes);
            INSERT INTO international_appearances VALUES('a',3,'x','STARTER',65),('b',3,'x','SUBSTITUTE_USED',25);
            CREATE TABLE international_fact_evidence(match_id,player_id INTEGER,evidence_id);
            INSERT INTO international_fact_evidence VALUES('a',3,1),('b',3,2);
            CREATE TABLE persistent_source_evidence(evidence_id,body_sha256);
            INSERT INTO persistent_source_evidence VALUES(1,'other1'),(2,'other2');
        """)
        self.paths={}
        self.rows=[]
        for m,d,role,mins in db.execute('SELECT match_id,madrid_date,participation_status,minutes '
                                        'FROM international_matches JOIN international_appearances USING(match_id)'):
            shared=dict(day=d,role=role,match=m,team='x',candidates=['3'],player='3',outcome='EXISTING')
            self.rows.extend([
                dict(shared,source='11v11',native='a-name-42',side='Example',location='players/a-name-42',
                     name='A Name',unambiguous=True,minutes=mins-5,sha256=self.body(m+'sheet')),
                dict(shared,source='FotMob',native='83',name='A. Name',minutes=mins,sha256=self.body(m+'panel'),
                     source_match=m+'-report')])

    def body(self,value):
        token=hashlib.sha256(value.encode()).hexdigest()
        self.paths[token]=Mock()
        self.paths[token].read_bytes.return_value=value.encode()
        return token

    def links(self,rows=None,aliases=None):
        return identity.discover(self.db,rows or self.rows,[],self.paths,{},aliases or {})

    def test_independent_of_winning_hash_and_order(self):
        self.assertFalse(facts.independent_numbers(self.db,self.rows))
        link,=self.links()
        self.assertEqual(self.links(self.rows[::-1]),[link])
        self.assertEqual(link['player'],'3')
        self.assertEqual(set(link['proof']),set(self.paths)|{'FotMob'})
        self.assertTrue(identity.independent_target(link,dict(day='2024-05-01',match='target')))
        for r in self.rows:
            self.assertFalse(identity.independent_target(link,r))
            self.assertTrue(identity.invalidated([link],{r['sha256']}))
        self.assertFalse(identity.independent_target(link,dict(day='2024-05-01',match='other'),'b'))
        self.assertFalse(identity.independent_target(link,dict(day='2024-05-01',match='other',team='wrong')))

    def test_missing_ambiguous_or_circular_basis(self):
        self.assertFalse(self.links(self.rows[:2]*2))
        self.assertFalse(self.links(aliases={'b':'a'}))
        self.assertFalse(self.links(self.rows+[dict(self.rows[0],player='4')]))
        for i,change in [(0,dict(minutes=59)),(0,dict(identity_anchor='old')),(0,dict(anchors=[{}])),
                         (0,dict(candidates=['3','7'])),(0,dict(unambiguous=False)),(1,dict(native='32')),
                         (1,dict(role='SUBSTITUTE_USED')),(1,dict(outcome='CONFLICT')),(1,dict(minutes=None)),
                         (1,dict(day='2025-02-01')),(1,dict(sha256=self.rows[-1]['sha256']))]:
            altered=self.rows.copy()
            altered[i]=dict(altered[i],**change)
            with self.subTest(change=change):
                self.assertFalse(self.links(altered))
        self.db.execute("INSERT INTO verified_identity_links VALUES('11v11','42',9)")
        self.assertFalse(self.links())

    def test_single_name_requires_bound_game_and_retained_body(self):
        r=self.rows[0]
        r['name']='Name'
        self.assertFalse(self.links())
        token=self.body('history')
        r['career']=dict(source=token,identity='83',specific_game=dict(
            provider_match_id='a-report',page_sha256=token))
        link,=self.links()
        self.assertTrue(identity.invalidated([link],{token}))
        self.paths[token].read_bytes.return_value=b'different'
        self.assertFalse(self.links())


class StartingLineupExclusion(unittest.TestCase):
    def setUp(self):
        harness=RepeatedIdentity()
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        self.harness=harness
        self.rows=[]
        harness.db.execute("UPDATE international_appearances SET participation_status='STARTER'")
        for r in harness.rows:
            left=r['source']=='11v11'
            starter=dict(r,role='STARTER',name='A Name' if left else 'A Variant')
            if left:
                starter.update(outcome='NO_NAME_MATCH',closed_side=True,candidates=[],player=None)
            self.rows.append(starter)
            for i in range(10):
                self.rows.append(dict(starter,player=None,candidates=[],native=str(100+i),
                    name='Téammate '+str(i) if left else 'Teammate '+str(i),outcome='OBSERVED'))

    def test_exclusion_succeeds_without_mutating_or_assuming_player_id(self):
        link,=self.harness.links(self.rows)
        self.assertEqual(self.rows[0]['candidates'],[])
        self.assertTrue(link['lineup_residual'])
        self.assertEqual([w['teammate_count'] for w in link['report_witnesses']],[10,10])
        person=dict(self.rows[0],day='2025-04-15',match='third',sha256='other')
        self.assertTrue(identity.independent_target(link,person))
        self.assertFalse(identity.independent_target(link,dict(person,candidates=['5'])))
        self.assertFalse(identity.independent_target(link,self.rows[0]))
        self.assertTrue(identity.invalidated([link],{self.rows[0]['sha256']}))
        self.assertFalse(self.harness.links(self.rows,aliases={'b':'a'}))
        self.harness.paths[self.rows[0]['sha256']].read_bytes.return_value=b'unrelated'
        self.assertFalse(self.harness.links(self.rows))

    def test_two_unmatched_or_duplicate_or_unverified(self):
        for i,kw in [(1,dict(name='Second mismatch')),(1,dict(name='Teammate 2')),
                     (0,dict(closed_side=False)),(0,dict(candidates=['7'])),
                     (11,dict(outcome='CONFLICT')),(11,dict(minutes=40)),
                     (11,dict(native='99')),(2,dict(native='100'))]:
            with self.subTest(index=i,change=kw):
                rows=self.rows.copy()
                rows[i]=dict(rows[i],**kw)
                self.assertFalse(self.harness.links(rows))
        self.assertFalse(self.harness.links(self.rows[1:]))

    def test_another_complete_xi_can_contradict_either_number(self):
        for i in [0,11]:
            rows=[dict(r,match='c',day='2025-03-01',sha256='other'+r['source']) for r in self.rows[:22]]
            rows[i]['native']='929'
            rows[0]['name']=rows[11]['name']
            self.assertFalse(self.harness.links(self.rows+rows))


class SameGameClock(unittest.TestCase):
    def test_compatible_kickoff_includes_boundary(self):
        fixture=dict(home='Alpha',away='Beta',kickoff_utc='2025-03-01T17:00:00Z',score='1-0')
        panel=dict(teams=['Alpha','Beta'],start='2025-03-01T17:30:00Z',score='1-0',people=[],status='0')
        facts.sky_rows(None,panel,fixture,'','',{}, {}, [])
        with self.assertRaisesRegex(ValueError,'MOVED'):
            facts.sky_rows(None,dict(panel,start='2025-03-01T17:30:01Z'),fixture,'','',{}, {}, [])

    def test_same_side_same_role_and_unambiguous_only(self):
        anchor=dict(method='DUAL_REPORT',proof=['a','b','FotMob'])
        opening=dict(source='11v11',name='A Name',match='m',day='2025-03-01',team='A',
                     role='STARTER',native='a-name-2',location='players/a-name-2',player='5',
                     minutes=None,outcome='ADD',unambiguous=True,anchors=[anchor],sha256='opening')
        line=dict(opening,source='Sky',native='sky',sha256='sheet',player=None,candidates=[],
                  outcome='NO_NAME_MATCH',minutes=90,anchors=[])
        panel=dict(match='m',url='https://www.skysports.com/football/alpha-vs-beta/teams/123456',
                   sha256='sheet',status='PARSED')
        class NoRead:
            @property
            def paths(self):
                raise AssertionError('disqualified evidence was opened')
        for rows in ([opening,line,line],[opening,dict(line,role='SUBSTITUTE_USED')],
                     [opening,dict(line,team='B')],[dict(opening,unambiguous=False),line],
                     [opening,dict(line,match='n')],[dict(opening,anchors=[]),line],
                     [opening,dict(line,candidates=['9'])],[dict(opening,minutes=60),line]):
            self.assertFalse(facts.paired_clocks(None,rows,[panel],NoRead(),None))
        self.assertFalse(facts.paired_clocks(None,[opening,line],[panel],NoRead(),{'6'}))

    def test_withdrawing_identity_reopens_secondary_clock(self):
        row=dict(source='Sky',player='2',match='g',day='2025-07-09',outcome='FILL',
                 anchors=[dict(method='DUAL_REPORT',proof=['hash','other','appearance'])])
        material={'sheet':dict(output=dict(observations=[row]))}
        identity.withdraw_observations(material,{'appearance'})
        self.assertIsNone(row['player'])
        self.assertEqual(row['outcome'],'NO_NAME_MATCH')
