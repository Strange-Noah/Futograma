"""Official catalogues and offline third-party locators have separate trust boundaries."""
from collections import defaultdict
from types import SimpleNamespace as NS
import unittest

from squad_pipeline.workload.calendar_sources import audit
from squad_pipeline.workload.paths import omission_offers
from squad_pipeline.workload.omissions import mentions


class Sources(unittest.TestCase):
    def test_offline_coverage(self):
        url = 'https://example.org/report'
        tasks = {(1, 'a', '1'): dict(player_name='M. Nørgård', player_key='1',
                                    reports=[url, url, 'empty', 'unseen']),
                 (1, 'b', '2'): dict(player_name='Pablo Sol', player_key='2',
                                    reports=[url, 'miss'])}
        text = 'Norgard – NØRGÅRD. M. Norgard. Sun-Sol Sol-Bright.'
        out = audit(tasks, [dict(url=url, text=text), dict(url='empty', text=''),
                            dict(url='miss', text='Solomon')])
        self.assertEqual(out['states'], dict(LOCATED=1, EMPTY=1, UNPROVIDED=1, NO_LOCATOR=1))
        self.assertNotIn(text, str(out))
        record, = (r for r in out['records'] if r['url'] == url)
        match, = record['matches']
        self.assertEqual(match['match_id'], 'a')
        self.assertEqual([text[slice(*v['span'])] for v in match['locations']],
                         ['Norgard', 'NØRGÅRD', 'M. Norgard'])
        self.assertEqual([v['short'] for v in match['locations']], [True, True, False])

    def test_compound_surname_in_official_text(self):
        tasks = [dict(player_name='M. Nørgård', player_key='1')]
        text = 'Norgard‐West rested. South-Norgard injured. Norgard selected.'
        _, hit, short = next(mentions(text, tasks))
        self.assertTrue(short)
        self.assertEqual(hit.start(), text.rindex('Norgard'))

    def test_ambiguous_and_mononym(self):
        tasks = {(1, 'a', p): dict(player_name=n, player_key=p, reports=['report'])
                 for p, n in [('1','M. Ross'),('2','B. Ross'),('3','Alan')]}
        doc = dict(url='report', text='Ross, Alan and B. Ross')
        item, = audit(tasks, [doc])['records']
        self.assertEqual([(h['player_key'], h['short']) for h in item['matches'][0]['locations']],
                         [('2', False), ('3', True)])
        for docs in [[doc,doc], [dict(doc,url='unknown')], [dict(doc,text=None)]]:
            with self.assertRaises(ValueError):
                audit(tasks, docs)

    def setUp(self):
        self.host = 'https://www.mancity.com'
        self.results = self.host + '/results/eds'
        self.centre = self.host + '/matchday/fixtures/mens/2000/cup/example-v-away-2-jan-2001'
        tasks = {(1,m,'p'): dict(player_name='Example Player', match_day=day, season_starts=1,
                                  club_name='Example', home_team='Example', away_team='Away',
                                  run_games=1, known_goalkeeper=False, evidence_ids='[]', reports=[])
                 for m,day in [('a','2001-01-02'),('b','2001-01-03'),('c','2000-01-02')]}
        self.flow = NS(scope=NS(start='2003-07-01',clubs=()),
                       clubs={1:dict(canonical_slug='manchestercity',club_id=1)},
                       bodies={}, provider_ids=defaultdict(set), retained=set(), found={},
                       live=NS(omissions=tasks, routes=NS(wrong=set(),held=set())))

    def offers(self):
        needs = {}
        return {(url, cap): sorted(needs[i]['first_seen'] for i in ids)
                for url,cap,_,ids in omission_offers(self.flow, needs)}

    def test_historic_match_centre(self):
        report = self.host + '/news/mens/example-match-report-123'
        preview = report.replace('report','preview')
        other = self.centre.replace('jan','may')
        self.flow.found = {self.centre:'index',other:'index'}
        self.flow.bodies[self.centre] = (dict(sha256='abc'),
            '{"url":"' + report + '"} {&quot;url&quot;:&quot;' + preview + '&quot;}'
            '{"url":"https://other.test/news/mens/example-match-report-1"}'
            '{"url":"' + report + '?query"} {"url":"https://["}')
        offers = self.offers()
        self.assertEqual(offers[self.centre,'fixture_news'], ['2001-01-02'])
        self.assertNotIn((other,'fixture_news'), offers)
        self.assertEqual(offers[report,'calendar_index'], ['2001-01-02'])
        self.assertEqual(offers[preview,'calendar_index'], ['2001-01-02'])
        self.assertFalse(any('other.test' in u or '?' in u for u,_ in offers))
        self.flow.live.routes.held.add(self.centre)
        self.assertNotIn((report,'calendar_index'), self.offers())

    def test_away_academy_opponent_and_nearby_only(self):
        report = self.host + '/news/eds-academy/unrelated-v-youth-match-report'
        html = ('<time datetime="2001-01-02T14:00:00Z"></time><a href="' + report + '">'
                '<time datetime="bad"></time><a href="' + report + '-bad">'
                '<time datetime="2001-01-05"></time><a href="' + report + '-far">')
        self.flow.bodies[self.results] = dict(sha256='abc'), html
        offers = self.offers()
        self.assertIn((self.results,'calendar_index'), offers)
        self.assertEqual(offers[report,'parallel_sheet'], ['2001-01-02','2001-01-03'])
        self.assertNotIn((report+'-bad','parallel_sheet'), offers)
        self.assertNotIn((report+'-far','parallel_sheet'), offers)
        self.flow.live.routes.wrong.add(report)
        self.assertNotIn((report,'parallel_sheet'), self.offers())
        self.flow.live.omissions = {}
        self.assertFalse(self.offers())
