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
