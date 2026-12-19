"""Tournament scope and exclusion identity guardrails. Synthetic inputs only."""
import json
import sqlite3
import unittest
from ops.cloud import historical_national as nt, historical_national_sheet as sheets
from ops.cloud import historical_uefa_sheet as uefa


class TournamentScope(unittest.TestCase):
    def report(self,year,date,stage):
        from datetime import date as iso
        heading=stage+iso.fromisoformat(date).strftime(' - %A %d %B %Y')
        return dict(source=dict(url=f'https://www.uefa.com/newsfiles/EURO/{year}/1_FR.pdf'),
                    date=date,report_heading=heading,
                    selection=dict(time='20:00',duration=90,teams=['Alpha','Beta'],score=[1,0]))

    def test_finals_are_not_qualifiers(self):
        record=self.report(2024,'2024-07-09','Semi- ﬁ nals')
        self.assertEqual(nt.itinerary(record)['competition'],'OFFICIAL_COMPETITION:UEFA_EURO')
        qualifier=self.report(2026,'2025-03-24','Qualifying round')
        self.assertEqual(nt.itinerary(qualifier)['competition'],'OFFICIAL_COMPETITION:FIFA_WCQ_UEFA')
        for bad in (dict(record,report_heading=''),dict(record,date='2024-07-08'),
                    dict(record,source=qualifier['source']),self.report(2024,'2024-07-09','Qualifying round'),
                    self.report(2024,'2024-03-22','Final'),self.report(2024,'2024-07-01','Unknown')):
            with self.subTest(report=bad),self.assertRaises(ValueError):nt.itinerary(bad)

    def test_clock_and_heading_replay(self):
        cells=[(24,126,'Full Time Report'),(24,141,'Quarter-finals'),(130,141,'-'),
               (145,141,'Friday 5 July 2024'),(258,200,'18.00CET'),(528,745,'21:47:16CET')]
        self.assertEqual(uefa.report_heading(cells),'Quarter-finals - Friday 5 July 2024')
        self.assertEqual(uefa.report_time(cells),'18:00')
        with self.assertRaises(ValueError):uefa.report_time(cells+[(258,200,'19:00CET')])
        with self.assertRaises(ValueError):uefa.report_time([(258,200,'25.20CET')])

    def test_lettered_group_must_match_league(self):
        item=dict(day='2024-09-04',teams=['Alpha','Beta'],score='1-1',
                  url='https://www.11v11.com/matches/alpha-v-beta-123/')
        def parse(group):
            raw=('<h1>Alpha v Beta, 04 September 2024</h1><tr><td>Score</td><td>1-1</td></tr>'
                 '<tr><td>Competition</td><td>UEFA Nations League '+group+'</td></tr>'
                 '<tr><td>Venue</td><td>Arena, City</td></tr>Kick-off: 8.00pm local')
            return nt.historical_detail(raw.encode(),item,{'City':'Europe/Paris'})
        for group in ('League A Group A3','League B Group B1','A group 1'):
            self.assertEqual(parse(group)['competition'],nt.CUPS['UNL'])
        for bad in ('League A Group B1','League A Group A0','League D Group D1 extra time'):
            with self.assertRaises(ValueError):parse(bad)


class SingleName(unittest.TestCase):
    def setUp(self):
        self.db=db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE players(player_id,display_name);
            CREATE TABLE verified_identity_links(provider,provider_player_id,player_id);
            CREATE TABLE verified_name_aliases(player_id,source_name,evidence_json);
            CREATE TABLE international_appearances(player_id,match_id,represented_team_key,participation_status,minutes);
            CREATE TABLE international_fact_evidence(match_id,player_id,accepted);
            INSERT INTO players VALUES (1,'Luz'),(2,'Known One'),(3,'Known Two');
            INSERT INTO verified_identity_links VALUES ('FotMob','111',1);
            INSERT INTO international_appearances VALUES (1,'other','home','STARTER',80),
                   (2,'m','home','STARTER',90),(3,'m','home','STARTER',90);
            INSERT INTO international_fact_evidence VALUES ('other',1,1);
        """)
        self.source=dict(authority='OFFICIAL',source_url='https://example.org/roster',source_sha256='d'*64,
                         provider_ids={'FotMob':'111'},retrieved=True,source_status='SUCCESS',
                         names=['Luz','Luz Example'],birth_date='1998-01-01',
                         effective_from='2025-03-01',end_exclusive='2025-06-01')
        self.certificate=dict(identity_status='VERIFIED',player_id=1,source_record=self.source,
                              identity_proof=[dict(method='SHARED_STABLE_PROVIDER_ID',ids={'FotMob':'111'})])
        def squad(prefix):
            return {str(i):dict(role='starters' if i<=11 else 'bench',name=prefix+chr(65+i),
                                status='STARTER' if i<=11 else 'UNUSED_SUBSTITUTE',minutes=90 if i<=11 else 0)
                    for i in range(1,24)}
        self.roster=squad('Local ')
        self.other=squad('Visitor ')
        self.roster['1']['name']='Known One'
        self.roster['2']['name']='Known Two'

    def bind(self,day='2025-04-01'):
        self.db.execute('DELETE FROM verified_name_aliases')
        self.db.execute("INSERT INTO verified_name_aliases VALUES(1,'Luz',?)",(json.dumps(self.certificate),))
        return sheets.bind(self.db,'home','m',1,self.roster,'Alpha',day,[],opponent=self.other)

    def test_active_alias_is_evidence_only_with_independent_checks(self):
        native,peers,proof=self.bind()
        self.assertEqual((native,len(peers)),('111',2))
        self.assertEqual(proof[0]['alias_sha256'],'d'*64)
        with self.assertRaises(ValueError):self.bind('2025-06-01')
        self.db.execute("INSERT INTO verified_identity_links VALUES ('FotMob','111',4)")
        with self.assertRaises(ValueError):self.bind()

    def test_alias_hits_incomplete_sheets_and_weak_evidence_stay_open(self):
        for roster in (self.roster,self.other):
            name=roster['4']['name']
            for alias in ('Luz','Luz Example','L. Example'):
                roster['4']['name']=alias
                with self.assertRaises(ValueError):self.bind()
            roster['4']['name']=name
        self.source['source_sha256']='bad'
        with self.assertRaises(ValueError):self.bind()
        self.source['source_sha256']='d'*64
        del self.roster['23']
        with self.assertRaises(ValueError):self.bind()

    def test_peer_and_team_proof_still_required(self):
        self.db.execute("UPDATE international_appearances SET minutes=0 WHERE player_id=2")
        with self.assertRaises(ValueError):self.bind()
        self.db.execute("UPDATE international_appearances SET minutes=90 WHERE player_id=2")
        self.db.execute('DELETE FROM international_fact_evidence')
        with self.assertRaises(ValueError):self.bind()
