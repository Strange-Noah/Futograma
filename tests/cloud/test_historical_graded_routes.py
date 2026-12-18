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
