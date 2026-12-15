import unittest
from ops.cloud.historical_dfb import transitions,profile
from squad_pipeline.live_parse import Tree


class FederationLedger(unittest.TestCase):
    def test_native_id(self):
        for host in ['datencenter.dfb.de','datencenter.dfb.de.invalid']:
            page=Tree(f'<a href="https://{host}/profil/42?view=match">Test Player</a>').root
            actor=page.all(tag='a')[0]
            if host.endswith('.invalid'):
                with self.assertRaisesRegex(ValueError,'PROFILE_CONFLICT'):
                    profile(actor)
            else:
                self.assertEqual(profile(actor),('/profil/42','testplayer'))

    def test_paired_changes(self):
        def parse(clock,second=True):
            links=[f'<a href="https://datencenter.dfb.de/profil/{n}">Person {n}</a>' for n in range(2)]
            row=f'<div class="m-MatchDetails-history-item"><b class="m-MatchDetails-history-minute">{clock}</b>'
            row+=f'<div class="m-MatchDetails-history-event--home">{links[0]} für {links[1] if second else ""}</div></div>'
            return transitions(Tree(row).root)
        self.assertEqual(parse("70'")[0][0],70)
        with self.assertRaisesRegex(ValueError,'UNPAIRED_CHANGE'):
            parse("70'",False)
        with self.assertRaisesRegex(ValueError,'UNSUPPORTED_CLOCK'):
            parse("110'")
