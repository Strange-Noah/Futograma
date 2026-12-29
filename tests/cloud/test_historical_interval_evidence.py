import unittest
from ops.cloud.historical_interrupted import halftime
from ops.cloud.historical_workload.view import person


class CompletedIntervals(unittest.TestCase):
    def setUp(self):
        event=dict(clock=dict(displayValue="45'"),substitution=True,redCard=False)
        first=dict(id='17',displayName='Pat Two')
        sub=dict(id='34',displayName='Jo Three')
        self.off=dict(athlete=first,starter=True,subbedOut=True,subbedIn=False,
                      plays=[event],subbedOutFor=dict(athlete=sub))
        self.on=dict(athlete=sub,starter=False,subbedIn=True,subbedOut=False,
                     plays=[event],subbedInFor=dict(athlete=first))
        self.wire=[dict(text='First Half ends, A 0, B 0.'),
                   dict(text='Substitution, A. Jo Three replaces Pat Two.',time=event['clock']),
                   dict(text='Second Half begins A 0, B 0.')]

    def observe(self,ends=(61,72)):
        return halftime(self.off,[self.off,self.on],self.wire,'Pat Two','A',ends)

    def test_independent_endpoints(self):
        for pair in ((48,88),(73,57),(79,79)):
            self.assertEqual(self.observe(pair),('Jo Three',45))

    def test_must_be_closed_under_each_observed_end(self):
        for pair in ((49,43),(45,72),(68,)):
            with self.assertRaises(ValueError):
                self.observe(pair)

    def test_unfinished_player_is_not_projected(self):
        self.off['subbedOut']=False
        with self.assertRaises(ValueError):
            self.observe()

    def test_order_beats_ambiguous_clock_text(self):
        self.wire.reverse()
        with self.assertRaises(ValueError):
            self.observe()

    def test_distinct_person_cannot_supply_clock(self):
        self.on['subbedInFor']=dict(athlete=dict(id='2'))
        with self.assertRaises(ValueError):
            self.observe()


class ReserveAllocation(unittest.TestCase):
    def view(self,token='p',signal=12):
        day='2025-08-12'
        events=[[11,'2025-08-02','2025-10-02','FIRST_TEAM',token]]
        record=[day,'N','a',12,'SUBSTITUTE_USED']
        other=['2025-08-13','C','b',78,'STARTER']
        review=dict(status='YOUTH',bulletin='b',profile='p',day=day)
        annotations={day:dict(signals=[[day,'N','a',signal,'SUBSTITUTE_USED']],review=review)}
        return person(11,13,'2025-08-01','2025-10-10',events,[],[],[record,other],[],[],annotations)

    def test_calendar_day_changes_without_losing_observation(self):
        view=self.view()
        self.assertEqual((view['Total'],view['National'],view['knownNational']),(78,0,12))
        self.assertEqual([x[2] for x in view['supplementary']],['a'])

    def test_independent_management_is_not_overwritten(self):
        self.assertEqual(self.view(token='different')['National'],12)

    def test_observation_change_invalidates_review(self):
        self.assertEqual(self.view(signal=14)['National'],12)
