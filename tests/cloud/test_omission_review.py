"""Exercise the independent calendar path and the daily national registry."""
from collections import defaultdict
from datetime import datetime, timezone
import sqlite3
from types import SimpleNamespace
import unittest

from squad_pipeline.workload.calendar_review import signature
from squad_pipeline.workload.calendar_status import OUT
from squad_pipeline.workload.evidence import profile_limit, detail_limit
from squad_pipeline.workload.omissions import expand, review_leads
from squad_pipeline.workload.paths import omission_offers
from squad_pipeline.workload.gaps import national_fixture, national_fact, windows, DDL


class OmissionReview(unittest.TestCase):
    def setUp(self):
        self.game = dict(club_id=1,match_id='game',match_day='2000-01-01',home_team='Example',
                         away_team='Visiting United',competition_code='C',kickoff='18:00')
        self.players = [dict(player_key=str(n),name='Player '+name,selection='STARTER')
                        for n,name in enumerate(('One','Two'))]
        self.tasks = {(1,'game',p['player_key']): dict(self.game,player_key=p['player_key'],
                      player_name=p['name'],role_code=OUT,reason_basis='UNSPECIFIED',
                      club_name='Example',reports=[]) for p in self.players}
        self.url = 'https://www.mancity.com/news/eds-academy/visiting-united-u19'
        self.report = dict(self.game,players=self.players,source_day='2000-01-01',squad='Example U19',
                           urls=[self.url],code='DEVELOPMENT_SQUAD',basis='Named starting eleven')

    def test_dated_historical_calendar_and_canonical_address(self):
        from squad_pipeline.workload.offers import links
        for row in self.tasks.values():
            row.update(season_starts=0,run_games=2,known_goalkeeper=False,evidence_ids='[]')
        scope = SimpleNamespace(start='2002-07-01',end='2003-01-01',clubs=(1,))
        base = 'https://www.psg.fr/'
        url = base+'content/point-medical-visiting-1999-2000'
        current = url.replace('1999-2000','2002-2003')
        other = base+'content/le-groupe-elsewhere'
        sitemap = base+'sitemap.xml'
        raw = ''.join('<url><loc>'+u+'</loc><lastmod>'+day+'</lastmod></url>'
                      for u,day in [(url+'/', '1999-12-31'), (other,'1999-12-30'),
                                    (url+'?bad','2000-01-01'), ('https://other.test/a','2000-01-01')])
        self.assertEqual(list(links(sitemap,raw)),[url,other])
        flow = SimpleNamespace(scope=scope,clubs={1:dict(canonical_slug='parissaintgermain',club_id=1)},
                               bodies={sitemap:(dict(sha256='abc'),raw)},provider_ids=defaultdict(set),
                               retained=set(),found={url:'source',current:'source'},
                               live=SimpleNamespace(omissions=self.tasks))
        offers = list(omission_offers(flow,{}))
        self.assertEqual([(u,len(ids)) for u,cap,_,ids in offers if cap=='calendar_index'],[(url,2)])
        self.assertEqual([u for u,cap,_,_ in offers if cap=='availability'],[url])

    def test_preference_within_host_and_fairness(self):
        from squad_pipeline.workload.paths import calendar_order
        def job(url,cap):
            return ('https://'+url,dict(bindings={cap:{'n'}}),[(cap,'dep')])
        a = job('a.test/first','fixture_news')
        b = job('b.test/second','parallel_sheet')
        c = job('a.test/medical','calendar_index')
        self.assertEqual(calendar_order([a,b,c],{'n':dict(field='omission')}),[c,b,a])

    def test_short_names_and_travel_roster_are_only_review_leads(self):
        row = self.tasks[1,'game','0']
        row['player_name'] = 'First Álvarez'
        scope = SimpleNamespace(end='2001-02-01',clubs=(),until=datetime(2001,2,1,tzinfo=timezone.utc))
        rec = dict(acquired_at='2001-01-01T00:00:00Z',sha256='digest')
        routes = SimpleNamespace(held=set(),wrong=set())
        flow = SimpleNamespace(scope=scope,clubs={1:dict(canonical_slug='manchestercity')},
                               live=SimpleNamespace(omissions=self.tasks,routes=routes))
        def find(line):
            raw = ('<link rel="canonical" href="'+self.url+'">'
                   '<script>{"datePublished":"2000-01-01"}</script><p>'+line+'</p>')
            flow.bodies = {self.url:(rec,raw)}
            return review_leads(flow)['leads']
        lead, = find("Visiting United away. Alvarez rested.")
        self.assertEqual(lead['kind'],'CONTEXT_REVIEW')
        self.assertEqual(find("Visiting United. Alvarezson rested."),[])
        self.assertEqual(find("Other team. Alvarez rested."),[])
        lead, = find("Le groupe pour Visiting United. 13 - Alvarez")
        self.assertEqual(lead['kind'],'SQUAD_LIST_REVIEW')
        self.tasks[1,'game','1']['player_name'] = 'Second Alvarez'
        self.assertEqual(find("Visiting United. Alvarez rested."),[])
        self.assertEqual(row['reason_basis'],'UNSPECIFIED')


    def test_medical_and_parallel_reports_require_manual_review(self):
        self.tasks[1,'game','0']['player_name'] = 'First Player'
        scope = SimpleNamespace(end='2001-02-01',clubs=(),until=datetime(2001,2,1,tzinfo=timezone.utc))
        routes = SimpleNamespace(held=set(),wrong=set())
        flow = SimpleNamespace(scope=scope,clubs={1:dict(canonical_slug='parissaintgermain')},
                               live=SimpleNamespace(omissions=self.tasks,routes=routes),bodies={})
        def add(slug, day, body):
            url = 'https://www.psg.fr/content/'+slug
            rec = dict(acquired_at='2001-01-01T00:00:00Z',sha256='digest')
            flow.bodies[url] = rec, ('<link rel="canonical" href="'+url+'">'
                '<script>{"datePublished":"'+day+'"}</script><p>'+body+'</p>')
        add('point-medical','1999-12-31','Visiting United. Après un choc, First Player reste en salle.')
        add('u19-compte-rendu','2000-01-02','U19 vs Another Club. ONZE DE DÉPART Player.')
        add('u19-match-report','2000-01-04','U19 vs Another Club. First Player.')
        self.assertEqual([x['kind'] for x in review_leads(flow)['leads']],
                         ['CONTEXT_REVIEW','PARALLEL_ROSTER_REVIEW'])
        self.assertTrue(all(x['reason_basis']=='UNSPECIFIED' for x in self.tasks.values()))

    def test_real_affinity_on_rebuilt_unused_substitute(self):
        row = dict(self.game,player_name='Name',player_key='p',role_code='UNUSED_SUBSTITUTE',minutes=0)
        self.assertEqual(signature([row]),signature([dict(row,minutes=0.0)]))
        for value in (1, None, '0', .25):
            self.assertNotEqual(signature([row]),signature([dict(row,minutes=value)]))

    def test_one_sheet_multiple_omissions(self):
        rows = list(expand(self.tasks,[self.report]))
        self.assertEqual([r['player_key'] for r in rows],['0','1'])
        self.assertEqual({r['evidence_type'] for r in rows},{'PARALLEL_SHEET'})
        self.assertEqual(len(list(expand(self.tasks,[dict(self.report,players=self.players[:1])]))),1)

    def test_wrong_event_or_identity_rejected(self):
        for change in (dict(away_team='Elsewhere'),dict(source_day='1999-12-31'),
                       dict(players=[]),dict(squad=''),dict(match_id='other'),
                       dict(players=[dict(self.players[0],name='Player Two')]),
                       dict(players=[dict(self.players[1],selection='UNKNOWN')])):
            with self.assertRaises(ValueError):
                list(expand(self.tasks,[dict(self.report,**change)]))
        for change in (dict(role_code='STARTER'),dict(reason_basis='CONFLICT')):
            with self.assertRaises(ValueError):
                list(expand({k:dict(v,**change) for k,v in self.tasks.items()},[self.report]))

    def test_original_club_catalogue_routes_academy_links(self):
        for row in self.tasks.values():
            row.update(season_starts=0,run_games=2,known_goalkeeper=False,evidence_ids='[]')
        scope = SimpleNamespace(start='2001-07-01',end='2002-01-01',clubs=(1,))
        url = self.url+'-1999-2000'
        flow = SimpleNamespace(scope=scope,clubs={1:dict(canonical_slug='manchestercity',club_id=1)},
                               provider_ids=defaultdict(set),retained=set(),found={url:'source'},
                               live=SimpleNamespace(omissions=self.tasks))
        offers = list(omission_offers(flow,{}))
        self.assertTrue(any(cap=='catalog' and addr.endswith('/news/eds-academy')
                            for addr,cap,_,_ in offers))
        self.assertTrue(any(cap=='parallel_sheet' and len(ids)==2 and addr==url
                            for addr,cap,_,ids in offers))

    def test_historical_article_finds_calendar_players_without_raw_tasks(self):
        scope = SimpleNamespace(start='2001-01-01',end='2001-02-01',clubs=(1,),
                                until=datetime(2001,2,1,tzinfo=timezone.utc))
        rec = dict(acquired_at='2001-01-01T00:00:00Z',sha256='digest')
        body = ('<link rel="canonical" href="'+self.url+'">'
                '<script>{"datePublished":"2000-01-01"}</script>'
                '<p>Example U19 v Visiting United. Player One, Player Two.</p>')
        routes = SimpleNamespace(held=set(),wrong=set())
        live = SimpleNamespace(omissions=self.tasks,routes=routes)
        flow = SimpleNamespace(scope=scope,clubs={1:dict(canonical_slug='manchestercity')},
                               live=live,bodies={self.url:(rec,body)})
        found = review_leads(flow)
        self.assertEqual((found['fixtures'],len(found['leads'])),(1,2))
        self.assertEqual({r['kind'] for r in found['leads']},{'DEVELOPMENT_SHEET_REVIEW'})
        self.assertTrue(all(r['role_code']==OUT for r in self.tasks.values()))
        for bad in (body.replace('2000-01-01','2000-01-02'),body.replace(self.url,self.url+'-wrong'),
                    body.replace('Player One','Player Ones').replace('Player Two','Player Twos')):
            flow.bodies[self.url] = rec,bad
            self.assertEqual(review_leads(flow)['leads'],[])
        flow.bodies[self.url] = rec,body
        routes.held.add(self.url)
        self.assertEqual(review_leads(flow)['leads'],[])


class NationalRegistry(unittest.TestCase):
    def setUp(self):
        d = self.db = sqlite3.connect(':memory:')
        self.addCleanup(d.close)
        d.executescript(DDL+"""
          CREATE TABLE international_match_provider_ids(match_id,provider,provider_match_id);
          CREATE TABLE canonical_fixture_sources(domain,provider,provider_match_id,match_id);
          CREATE TABLE wl_fixture(source,native,mid,domain,evidence);
          CREATE TABLE international_matches(match_id,madrid_date,home_team_key,away_team_key);
          CREATE TABLE international_appearances(match_id,player_id,represented_team_key,participation_status,minutes);
          CREATE TABLE football_team_provider_ids(provider,provider_team_id,team_key,valid_from,end_exclusive);
          INSERT INTO wl_fixture VALUES('FotMob','9','match','NATIONAL','claim');
          INSERT INTO wl_binding VALUES('claim','NATIONAL','match','FotMob','9');
          INSERT INTO football_team_provider_ids VALUES('FotMob','7','team',NULL,NULL);
          INSERT INTO international_matches VALUES('match','2000-01-01','team','other');
          INSERT INTO international_appearances VALUES('match',3,'team','STARTER',64);
          INSERT INTO wl_national VALUES(3,'7','1999-12-01','2000-02-01','id');
          INSERT INTO wl_scan VALUES('national','7','tick','1999-12-01','2000-01-02','sheet',
              '[{"native":"9","date":"2000-01-01"}]',1);
        """)

    def test_writer_binding_with_matching_day_and_side(self):
        self.assertEqual(national_fact(self.db,'9','2000-01-01','7',3),('STARTER',64))
        for args in (('9','2000-01-02','7',3),('9','2000-01-01','8',3),('9','2000-01-01','7',4)):
            self.assertIsNone(national_fact(self.db,*args))
        self.db.execute("UPDATE football_team_provider_ids SET end_exclusive='2000-01-01'")
        self.assertIsNone(national_fact(self.db,'9','2000-01-01','7',3))

    def test_no_union_on_conflict_or_unverified_binding(self):
        self.db.execute("INSERT INTO canonical_fixture_sources VALUES('NATIONAL','FotMob','9','other')")
        self.assertIsNone(national_fixture(self.db,'9'))
        self.db.execute("DELETE FROM canonical_fixture_sources")
        self.db.execute("INSERT INTO wl_superseded VALUES('claim','new','proof')")
        self.assertIsNone(national_fixture(self.db,'9'))
        self.db.execute("INSERT INTO international_match_provider_ids VALUES('match','FotMob','9')")
        self.assertEqual(national_fixture(self.db,'9'),'match')
        self.db.execute("UPDATE international_match_provider_ids SET match_id='wrong'")
        self.assertIsNone(national_fixture(self.db,'9'))

    def test_require_current_scan_and_proven_minutes(self):
        def check(stamp):
            return windows(self.db,3,[dict(start='2000-01-01',end='2000-01-03')],
                           '2000-01-01','2000-01-02',stamp)[0]
        self.assertTrue(check('tick')['complete'])
        self.assertFalse(check('later')['complete'])
        self.db.execute('UPDATE international_appearances SET minutes=NULL')
        self.assertEqual(check('tick')['pending'],['9'])
        self.db.execute("UPDATE international_appearances SET participation_status='UNUSED_SUBSTITUTE',minutes=0")
        self.assertTrue(check('tick')['complete'])

    def test_allow_redirects_without_consuming_profile_share(self):
        self.assertEqual(profile_limit(750,0),630)
        self.assertEqual(profile_limit(750,44)+2*44,675)
        self.assertGreaterEqual(profile_limit(750,44)-detail_limit(750,44),142)
        self.assertGreaterEqual(detail_limit(750,200),375)
