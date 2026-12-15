import unittest
from squad_pipeline.live_parse import Tree
from ops.cloud.historical_friendly import named_minutes


def squad(count=11, pair='Reserve for Starter 1'):
    def player(name, value):
        return f'<div class="player"><a href="/players/test-{value}/">{name}</a></div>'
    starters=''.join(player(f'Starter {i}',i) for i in range(count))
    reserve=player('Reserve',50)+player('Standby',51)
    table=f'<table><tr><td>{pair}</td><td>68</td></tr></table>'
    return Tree(2*(''.join(f'<div class="home">{kind}: {data}</div>' for kind,data in
                           [('Starting lineup',starters),('Substitutions',table),('On the bench',reserve),('Cards','')]))).root


class NamedSquads(unittest.TestCase):
    def test_explicit_changes(self):
        self.assertEqual(named_minutes(squad(),'Starter 1')[1:],('STARTER',68))
        self.assertEqual(named_minutes(squad(),'Reserve')[1:],('SUBSTITUTE_USED',22))
        self.assertEqual(named_minutes(squad(),'Standby')[1:],('UNUSED_SUBSTITUTE',0))

    def test_missing_is_not_zero(self):
        with self.assertRaisesRegex(ValueError,'PLAYER_NOT_LISTED'):
            named_minutes(squad(),'Missing')
        with self.assertRaisesRegex(ValueError,'INVALID_SQUAD'):
            named_minutes(squad(10),'Standby')
        with self.assertRaisesRegex(ValueError,'UNPAIRED_SUBSTITUTION'):
            named_minutes(squad(pair='Unlisted for Starter 1'),'Standby')
