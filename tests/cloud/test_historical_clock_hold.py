"""A reported local date, a played interval and a verified occurrence are distinct."""
import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ops.cloud import historical_national as nt
from ops.cloud.historical_workload import facts, adapters, adjudicate


class HeldClocks(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory=sqlite3.Row
        self.db.executescript("""
            CREATE TABLE football_teams(team_key,display_name,level,team_type);
            INSERT INTO football_teams VALUES ('a','Alpha','SENIOR','NATIONAL'),('b','Beta','SENIOR','NATIONAL');
            CREATE TABLE international_matches(match_id,home_team_key,away_team_key,
                madrid_date,kickoff_utc,score,duration_minutes,competition_key,match_state);
            CREATE TABLE international_match_provider_ids(match_id,provider,provider_match_id,evidence_id);
            CREATE TABLE persistent_source_evidence(evidence_id,source_url,body_sha256);
            CREATE TABLE verified_identity_links(provider,provider_player_id,player_id);
            CREATE TABLE national_affiliation_events(evidence_id,verification_status,effective_from,observed_on,end_exclusive);
            CREATE TABLE international_appearances(match_id,player_id,represented_team_key,participation_status,minutes);
        """)
        self.raw=b"""<h1>Alpha v Beta, 08 June 2025</h1>
            <tr><td>Score</td><td>1-1</td></tr>
            <tr><td>Competition</td><td>International Friendly</td></tr>
            <tr><td>Venue</td><td>Arena, City</td></tr>Kick-off: 8.00pm
            <h2>1 Alpha</h2><h3>Starting lineup</h3>
            <a href="/players/one-person-17/">One Person</a>
            <a href="/players/two-person-18/">Two Person</a>
            <h3>Substitutions</h3><tr>Four Person for One Person 64</tr>
            <tr>Two Person for Two Person 70</tr>
            <h3>On the bench</h3><a href="/players/four-person-20/">Four Person</a>
            <a href="/players/five-person-21/">Five Person</a>
            <h2>1 Beta</h2>"""
        self.item=dict(provider='11v11',day='2025-06-08',teams=['Alpha','Beta'],score='1-1',
                       url='https://www.11v11.com/matches/alpha-v-beta-123/')
        self.links=[dict(source='11v11',number='17',side='Alpha',player='1',proof=['prior'],
                         locator='players/one-person-17',match='other',method='CROSS_SOURCE')]
        self.registry=dict(names={'oneperson':{1},'twoperson':{2},'fiveperson':{5}},verified={})

    def load(self,raw):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.token=hashlib.sha256(raw).hexdigest()
        path=Path(folder.name)/self.token
        path.write_bytes(raw)
        self.fields=adapters.Fields({self.token:path},{})
        self.out=facts.replay(self.db,dict(directories=[dict(url='dir',match_links=[self.item])],club=[]),
            {self.item['url']:dict(sha256=self.token)},self.fields,{'City':'UTC'},{},
            links=self.links,permit=None,registry=self.registry)
        self.assertEqual(self.out['fixtures'][0]['status'],'DETAIL_CLOCK')

    def review(self,*removed):
        return facts.review_clocks(self.db,{self.token:dict(output=self.out)},self.fields,self.registry,
                                   self.links,{},None,set(removed))

    def test_replay_keeps_explicit_exit_and_never_infers_full_time(self):
        self.load(self.raw)
        report,=self.review()
        self.assertEqual((report['local_day'],report['kickoff']),('2025-06-08',None))
        one,two,five=report['players']
        self.assertEqual((one['player'],one['role'],one['minutes']),('1','STARTER',64))
        self.assertEqual((two['player'],two['role'],two['minutes']),(None,'STARTER',None))
        self.assertEqual((five['role'],five['minutes']),('LISTED',None))
        self.assertEqual(adjudicate.index(self.out['observations'],{}),{})
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM international_matches').fetchone()[0],0)
        self.assertEqual(self.review(),[report])
        self.assertIn('Kick-off',self.fields.read('11v11:head',self.token,nt.detail_fields)['text'])
        self.assertIsNone(self.review('prior')[0]['players'][0]['player'])
        self.assertEqual(self.review(self.token),[])

    def test_later_fixture_closes_once_and_reuses_accepted_minutes(self):
        self.load(self.raw)
        self.assertEqual(len(self.review()),1)
        self.db.executescript("""
            INSERT INTO international_matches VALUES ('m','a','b','2025-06-08',
                '2025-06-08T16:00:00Z','1-1',90,'OTHER','COMPLETED');
            INSERT INTO international_appearances VALUES ('m',1,'a','STARTER',63);
        """)
        self.assertEqual(len(self.review()),1)
        self.db.execute("UPDATE international_matches SET competition_key='INTERNATIONAL_FRIENDLY'")
        self.assertEqual(self.review(),[])
        self.assertEqual(self.out['fixtures'][0]['kickoff'],'2025-06-08T16:00:00Z')
        self.assertEqual(self.out['observations'][0]['outcome'],'RECONCILED')
        self.assertEqual(self.review(),[])
        self.assertEqual(self.db.execute('SELECT minutes FROM international_appearances').fetchall()[0][0],63)
        self.assertEqual(len(self.out['observations']),4)

    def test_abandoned_report_is_never_reopened_as_a_finished_match(self):
        self.load(self.raw+b' Match abandoned in the second half.')
        self.assertEqual(self.review(),[])
        self.assertEqual(self.out['fixtures'][0]['binding_issue'],'NOT_FINAL')
