"""A dated development sheet can cover multiple scopes, without widening news review."""
import sqlite3
import unittest

from squad_pipeline.workload.calendar_review import development_queue, parallel_reviews, reviewed_targets
from squad_pipeline.workload.calendar_status import OUT
from squad_pipeline.workload.omissions import boundaries, expand


class ParallelRosters(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.player = dict(club_id=1, club_name='Example', match_id='g', match_day='2000-02-01',
                           kickoff='16:00', competition_code='L', home_team='Example',
                           away_team='Away', player_key='p', player_name='Alex Example',
                           scope='managed', first_team_scope='DEVELOPMENT', domain='C',
                           requires_scope_review=0, role_code=OUT, played=0, minutes=0,
                           in_matchday_squad=0, reason_status='UNSPECIFIED', reason_code='UNKNOWN',
                           reason_basis='UNSPECIFIED', injury_period='NONE',
                           issues='REASON_UNSPECIFIED', reason_candidates='[]')
        self.db.execute('CREATE TABLE en_club_calendar (' + ','.join(self.player) + ')')
        self.sheet = dict(day='2000-02-01', club_id=1, club_name='Example',
                          name='Alex Example', player_key='p', squad='Example II',
                          opponent='Other', selection='BENCH', basis='Dated substitutes list',
                          urls=['https://example.test/sheet'])

    def add(self, **values):
        row = dict(self.player, **values)
        self.db.execute('INSERT INTO en_club_calendar VALUES (' +
                        ','.join('?' for _ in row) + ')', tuple(row.values()))

    def test_only_open_development_omissions_are_added(self):
        self.add()
        cases = dict(domain='N', scope='pending', first_team_scope='FIRST_TEAM',
                     role_code='UNUSED_SUBSTITUTE', requires_scope_review=1, played=1,
                     minutes=None, in_matchday_squad=1, reason_status='KNOWN',
                     reason_code='INJURY', reason_basis='CONFLICT', injury_period='START',
                     issues='MULTIPLE', reason_candidates='["INJURY"]')
        for field, value in cases.items():
            self.add(player_key=field, **{field:value})
        self.assertEqual(list(development_queue(self.db)), [(1, 'g', 'p')])

    def test_review_binds_both_scopes_without_mutating_senior_queue(self):
        self.add()
        tasks = {(1, 'g', 's'):dict(self.player, player_key='s', player_name='Sam Example',
                                    first_team_scope='FIRST_TEAM')}
        sheets = [self.sheet, dict(self.sheet, player_key='s', name='Sam Example')]
        found = list(parallel_reviews(reviewed_targets(self.db, tasks), sheets))
        self.assertEqual([(r['player_key'], r['code'], r['evidence_type']) for r in found],
                         [(p, 'DEVELOPMENT_SQUAD', 'PARALLEL_SHEET') for p in ('p','s')])
        self.assertEqual(list(tasks), [(1, 'g', 's')])
        with self.assertRaisesRegex(ValueError, 'review_binding'):
            list(expand(tasks, [dict(self.player, players=[self.sheet], code='INJURY',
                                     urls=self.sheet['urls'], basis='Unrelated news')]))

    def test_date_identity_and_ambiguity_guards(self):
        self.add()
        for change in (dict(day='2000-02-02'), dict(name='Unknown'), dict(club_id=2),
                       dict(club_name='Elsewhere'), dict(player_key='s')):
            self.assertFalse(list(parallel_reviews(reviewed_targets(self.db, {}), [dict(self.sheet, **change)])))
        with self.assertRaisesRegex(ValueError, 'development_appearance'):
            list(parallel_reviews(reviewed_targets(self.db, {}), [dict(self.sheet, squad='Example')]))
        with self.assertRaisesRegex(ValueError, 'overlapping_development_task'):
            reviewed_targets(self.db, development_queue(self.db))
        self.add(match_id='other')
        with self.assertRaisesRegex(ValueError, 'ambiguous_development_day'):
            list(parallel_reviews(reviewed_targets(self.db, {}), [self.sheet]))

    def test_injury_anchor_requires_an_exact_open_target(self):
        self.add()
        targets = reviewed_targets(self.db, {})
        item = dict(self.player, name=self.player['player_name'], day='2000-01-31',
                    code='INJURY', kind='DATED_UPDATE', basis='Club injury notice',
                    urls=['https://example.test/medical'])
        event, = boundaries(targets, [item])
        self.assertEqual((event['anchor_day'], event['match_id']), ('2000-01-31', None))
        for change in [dict(name='Other'), dict(match_day='2000-01-30'),
                       dict(day='2000-02-02'), dict(code='REST')]:
            with self.assertRaises(ValueError):
                list(boundaries(targets, [dict(item, **change)]))
