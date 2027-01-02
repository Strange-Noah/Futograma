import sqlite3
import unittest

from squad_pipeline.workload.calendar_articles import review_text
from squad_pipeline.workload.calendar_investigation import investigate
from squad_pipeline.workload.calendar_review import first_team_targets
from squad_pipeline.workload.paths import calendar_order


class BodyTests(unittest.TestCase):
    url = 'https://www.premierleague.com/en/news/1/example'

    def test_empty_body_excludes_surrounding_news(self):
        raw = ('<h1>Alex Lane injured</h1><div data-flatplan-body>'
               '<script>injured</script><nav>Lane</nav>&nbsp;<div><img></div></div>'
               '<footer>Alex Lane</footer>')
        self.assertEqual(review_text(self.url, raw), ('', 'EMPTY_BODY'))
        self.assertEqual(review_text(self.url, raw * 2), ('', 'UNVERIFIED_TEMPLATE'))
        self.assertEqual(review_text(self.url, '<p>Headline</p>'), ('', 'UNVERIFIED_TEMPLATE'))

    def test_rendered_text_and_alternate_host(self):
        raw = ('<div class="main js-article__content"><div><p>Alex &amp; Lee</p></div>'
               '<p>rested.</p></div><p>Other news</p>')
        self.assertEqual(review_text(self.url, raw), ('Alex & Lee rested.', 'ARTICLE_BODY'))
        self.assertEqual(review_text(self.url, raw.split('rested')[0])[0], '')
        self.assertEqual(review_text('https://example.org/news', raw)[1], 'PAGE')

    def test_league_news_still_available_after_alternatives(self):
        def job(url):
            return url, dict(bindings={'calendar_index': {'n'}}), [('calendar_index', 'd')]
        jobs = [job(self.url), job('https://example.org/a'), job('https://example.org/b')]
        self.assertEqual(calendar_order(jobs, {'n': dict(field='omission')}), jobs[1:] + jobs[:1])


class Investigation(unittest.TestCase):
    def setUp(self):
        db = self.db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE en_calendar_evidence(club_id,match_id,player_key,evidence_type,source_url);
            CREATE TABLE en_player_calendar(club_id,match_id,player_key,player_name,domain);
        """)
        row = dict(player_key='p', player_name='Alex North-East', reports=[], match_day='2000-01-01',
                   dataset='history', season_starts=5, run_games=3, home_team='A', away_team='B',
                   competition_code='Cup', management_code='FIRST_TEAM')
        self.tasks = {(1, 'a', 'p'): row, (1, 'b', 'p'): dict(row, dataset='current'),
                      (1, 'c', 'p'): dict(row, management_code='CLUB_MANAGED_DEVELOPMENT'),
                      (1, 'd', 'p'): dict(row, management_code='UNKNOWN')}
        self.doc = dict(url='https://example.org/news', text='Alex North East rested.',
                        fixtures=[dict(club_id=1, match_id='a', match_day=row['match_day'])])

    def test_binding_does_not_promote_a_name_to_a_reason(self):
        self.assertEqual(len(first_team_targets(self.tasks)), 2)
        out = investigate(self.db, self.tasks, [self.doc])
        self.assertEqual(out['states'], {'NAME_REVIEW': 1, 'NO_SHARED_REPORT': 1})
        self.assertEqual([g['match_id'] for g in out['fixtures']], ['b', 'a'])
        self.assertEqual(out['deferred'], {'UNKNOWN': 1, 'CLUB_MANAGED_DEVELOPMENT': 1})
        self.assertNotIn(self.doc['text'], str(out))
        self.assertEqual(self.tasks[1, 'a', 'p']['reports'], [])
        self.assertEqual(self.db.total_changes, 0)

    def test_reject_unbound_ambiguous_or_stale_documents(self):
        fixture, = self.doc['fixtures']
        for change in [dict(match_day='2000-01-02'), dict(club_id=2), dict(match_id='c')]:
            with self.assertRaises(ValueError):
                investigate(self.db, self.tasks, [dict(self.doc, fixtures=[dict(fixture, **change)])])
        for docs in [[self.doc] * 2, [dict(url=self.doc['url'], text='')], [dict(self.doc, fixtures=[])]]:
            with self.assertRaises(ValueError):
                investigate(self.db, self.tasks, docs)

    def test_shared_url_deduplication_and_interleaving(self):
        row = self.tasks[1, 'a', 'p']
        self.tasks[1, 'e', 'p'] = dict(row, season_starts=12, reports=[self.doc['url']])
        out = investigate(self.db, self.tasks, [self.doc])
        self.assertEqual((out['inherited'], out['additional']), (1, 0))
        self.assertEqual(out['audit']['sources'], 1)
        self.assertEqual([g['match_id'] for g in out['fixtures']], ['b', 'e', 'a'])
        self.assertEqual(out['states']['NAME_REVIEW'], 2)
