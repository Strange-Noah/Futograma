import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from ops.cloud.historical_workload import online
from ops.cloud.historical_feed import redirect,collect
from ops.cloud.historical_gateway import LIMITS


class FeedTests(unittest.TestCase):
    def test_public_scope(self):
        url='https://pub.fotmob.com/prod/db/api/player/123/matches?before=1750000000&teamId=&leagueId='
        self.assertEqual(online.resource(url),'cursor')
        for bad in (url+'&a=b',url.replace('pub.', 'pub.x.'),url.replace('175','135'),
                    'http://www.fotmob.com/match/8','https://www.fotmob.com/match/3?next=a',
                    'https://www.fotmob.com@x.io/players/232'):
            self.assertIsNone(online.resource(bad))

    def test_exact_canonical_redirect(self):
        url=online.FM+'match/12'
        self.assertEqual(redirect(url,'/matches/a-vs-b/x#12'),online.FM+'matches/a-vs-b/x#12')
        for other in ('//different.example/matches/a-vs-b/x#12','/matches/a-vs-b/x#23','/api/match/12'):
            self.assertIsNone(redirect(url,other))

    def test_first_credit_fills_and_retractions(self):
        def row(n):return ['u','p','d','N','m',n,'STARTER']
        ledger={}
        def change(b,a):
            return online.account(ledger,b,a,dict(run=str(len(ledger.get('runs',{}))),
                   plan=[],wire=[],eligible=0,records=[],holds={}))
        s={'a':row(77),'b':row(None),'c':row(0)}
        t={'a':row(78),'b':row(53),'c':row(10),'d':row(45)}
        r=change(s,t)
        self.assertEqual((r['first'],r['net']),(98,109))
        self.assertEqual(change(t,{})['total'],0)
        self.assertEqual(change({},s)['first'],0)

    def test_alias_and_attempt(self):
        self.assertEqual(online.key('https://www.skysports.com/football/a-vs-b/teams/123'),
                         online.key('https://www.skysports.com/football/c-vs-d/teams/123'))
        self.assertEqual(online.choose([dict(route='a'),dict(route='b')],2),[dict(route='a')])

    def test_empty_reopen_binding(self):
        with TemporaryDirectory() as w:
            cap=dict(mode='GET',limits=LIMITS,run_id='test')
            first=collect(Path(w),[],cap,{})
            self.assertEqual(first,collect(Path(w),[],cap,{}))
            self.assertRaises(ValueError,collect,Path(w),[],dict(cap,plan='change'),{})

    def test_unbound_cannot_read(self):
        with TemporaryDirectory() as w:
            self.assertRaises(ValueError,collect,Path(w),[dict(url=online.FM+'match/1',questions=[])],
                              dict(run_id='test',mode='GET'),{})

    def test_event_overrides_only_inferred_sky_extreme(self):
        from ops.cloud.historical_workload.adjudicate import event_clock
        sub=dict(provider='FotMob',status='SUBSTITUTE_USED',minutes=31,
                 events=dict(stat=31,role='SUBSTITUTE_USED',swap=dict(minute=59)))
        prior=dict(provider='SKY_DERIVED',status='UNUSED_SUBSTITUTE',minutes=0)
        self.assertEqual(event_clock([1],[prior,sub]),sub)
        for change in [dict(provider='RETAINED_ACCEPTED'),dict(minutes=13)]:
            self.assertIsNone(event_clock([1],[dict(prior,**change),sub]))
        self.assertIsNone(event_clock([1],[prior,dict(sub,events=None)]))
        self.assertIsNone(event_clock([1],[prior,sub,dict(sub,minutes=50)]))

    def test_correction_is_not_gain(self):
        g=online.account({}, {},{'k':['u','p','d','N','m',31,'SUBSTITUTE_USED']},
            dict(run='a',plan=[],wire=[],eligible=0,records=[],holds={}),
            {'u':{'p':dict(clock_review=[dict(match='m',reason='SKY_DERIVATION_REPLACED')])}})
        self.assertEqual((g['first'],g['net']),(0,31))
