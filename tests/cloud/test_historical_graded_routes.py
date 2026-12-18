import unittest
from ops.cloud import historical_routes as rt
from ops.cloud import historical_match_report as mr


class MissingClocks(unittest.TestCase):
    def test_same_sheet_no_number(self):
        players=[dict(role='starters',shirt='8',name='Alpha One')]
        roster=[(1,'starters','Alpha One',None)]
        self.assertEqual(rt.bound_panel(players,roster)[0]['player_id'],1)
        for rows in [roster+roster,[(1,'starters','Alpha One','9')],[(1,'bench','Alpha One','8')],
                     [(1,'starters','Alpha Two',None)]]:
            with self.assertRaises(ValueError):rt.bound_panel(players,rows)

    def test_prior_minutes_are_never_replaced(self):
        record=dict(participation_status='SUBSTITUTE_USED',minutes=20,reported_minutes=20,derived_minutes=None)
        self.assertTrue(mr.compatible_clock(record,'SUBSTITUTE_USED',19))
        self.assertFalse(mr.compatible_clock(record,'SUBSTITUTE_USED',14))
        self.assertFalse(mr.compatible_clock(record,'UNUSED_SUBSTITUTE',0))
        self.assertFalse(mr.compatible_clock(dict(record,minutes=None),'SUBSTITUTE_USED',19))

    def test_official_short_and_long_club_labels(self):
        from ops.cloud.historical_official import documented_pair
        page='Club facts: Capital City Athletic Capital City Formed: 1900'
        self.assertTrue(documented_pair(page,'Athletic Capital','Capital City'))
        self.assertFalse(documented_pair(page,'Athletic Capital','Capital United'))
        self.assertFalse(documented_pair(page,'Athletic','Capital City'))
        self.assertFalse(documented_pair(page.replace('Formed:', 'Mention:'),'Athletic Capital','Capital City'))

    def test_isolated_old_working_copies(self):
        from ops.cloud.historical_layers import archived_trials
        prefix='.cloud/historical-continuation-20261122/'
        keys=[prefix+'batch-0073/ingestion-001/candidate.sqlite',
              prefix+'batch-0072/minutes-001/candidate.sqlite',prefix+'batch-0078/minutes-001/candidate.sqlite',
              prefix+'batch-0072/reference-001/reference.sqlite',prefix+'accepted/candidate.sqlite']
        manifest=dict(candidate=keys[2],files=[dict(path=k,sha256='b'*64) for k in keys])
        self.assertEqual(set(archived_trials(manifest)),set(keys[:2]))

    def test_typed_indexed_observation(self):
        from ops.cloud.historical_reviewed_sources import rendered
        item=dict(url='https://www.thefa.com/news/2025/mar/12/example',kind='result',lines=['FA Cup','Red 0-0 Blue (4-3 pens)'])
        self.assertIn('red 0-0 blue',rendered(item,item['url'],'result'))
        with self.assertRaises(ValueError):rendered(item,item['url'],'clock')
        with self.assertRaises(ValueError):rendered(item,item['url']+'2','result')

    def test_exact_same_player_resolution(self):
        from ops.cloud.historical_national import superseded
        observed={('A',4):('STARTER',89,'evidence')}
        issue=dict(match_id='A',player_id=4,reason='POSSIBLE_SHEET_PLAYER')
        self.assertEqual(superseded(issue,observed),'evidence')
        self.assertIsNone(superseded(dict(issue,player_id=5),observed))
        self.assertIsNone(superseded(dict(issue,reason='PHYSICAL_MATCH_CONFLICT'),observed))

    def test_same_external_matches_must_use_one_team_key(self):
        from ops.cloud.historical_national import evidenced_team
        self.assertEqual(evidenced_team(['a','b'],['b','b']), 'b')
        self.assertIsNone(evidenced_team(['a','b'],['a','b']))
        self.assertIsNone(evidenced_team(['a','b'],[]))
        self.assertIsNone(evidenced_team(['a','b'],['c']))

    def test_dated_history_does_not_turn_failed_search_into_absence(self):
        from ops.cloud.historical_national import reviewed_history
        records=[dict(teamId=10,participantId='41',appearances=3,startDate='2022-03-30',endDate='2023-06-17')]
        self.assertFalse(reviewed_history(None,'41','2025-01-01','2025-07-01'))
        self.assertTrue(reviewed_history(records,'41','2025-01-01','2025-07-01'))
        self.assertFalse(reviewed_history(records,'42','2025-01-01','2025-07-01'))
        self.assertFalse(reviewed_history(records,'41','2023-01-01','2023-07-01'))
        self.assertFalse(reviewed_history([dict(records[0],endDate=None)],'41','2025-01-01','2025-07-01'))

    def test_verified_name_variant_requires_exact_source_id_and_dob(self):
        from ops.cloud.historical_membership import career_alias
        pair=dict(person=dict(name='EXAMPLE Hana',birth='03 March 2001'),
                  identity=dict(url='https://www.fotmob.com/players/456/alias',name='Example Hana',birth='Mar 3, 2001'))
        self.assertTrue(career_alias(pair,'456','Example Hana','Hana Example'))
        self.assertFalse(career_alias(pair,'123','Example Hana','Hana Example'))
        self.assertFalse(career_alias(pair,'456','Example Hana','Hana Example II'))
        pair['identity'].update(name='Example')
        self.assertTrue(career_alias(pair,'456','Example','Hana Example'))
        pair['identity'].update(birth='Mar 4, 2001')
        self.assertFalse(career_alias(pair,'456','Example','Hana Example'))
