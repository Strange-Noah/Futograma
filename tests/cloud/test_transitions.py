import unittest
from types import SimpleNamespace
from squad_pipeline.workload.transition import released,association_day,parent_club


class Transitions(unittest.TestCase):
    def test_free_list(self):
        body='contracts expire on 30 June 2026 <h5>Club A</h5><h6>Free transfers</h6><p>Man, Stan<br />Guy, Lee</p><h5>Club B</h5>'
        self.assertTrue(released(body,'Club A','Lee Guy','2026-06-30'))
        self.assertFalse(released(body,'Club B','Lee Guy','2026-06-30'))
        self.assertFalse(released(body,'Club A','Lee Guy','2026-06-29'))
        self.assertFalse(released(body,'Club A','Li Guy','2026-06-30'))

    def test_cutover_uncertainty(self):
        flow=SimpleNamespace(clubs={1:{}},scope=SimpleNamespace(end='2026-11-30'),bodies={})
        url='https://www.psg.fr/joueurs/example'
        flow.bodies[url]=(dict(url=url,acquired_at='2026-08-09'),
            'Nom complet Dan Example Date de naissance 4 mars 2000 (26) Au club depuis le 6 août 2026 AS Test premier contrat professionnel')
        data=dict(name='Dan Example',birthDate=dict(utcTime='2000-03-04'))
        def check(day,stop='2026-08-06',transfer='2026-08-07'):
            return parent_club(flow,data,dict(team='Test'),dict(fromClubId=9,fromClub='Test',transferDate=transfer),day,stop)
        self.assertTrue(check('2026-07-10'))
        with self.assertRaises(ValueError):check('2026-08-06')
        with self.assertRaises(ValueError):check('2026-07-10',transfer='2026-08-08')
        with self.assertRaises(ValueError):check('2026-07-10',stop='2026-08-07')

    def test_association(self):
        class Anchor:
            def execute(self,*args):return [(1,'[{"authority":"OFFICIAL","names":["Finn A Test"]}]')]
        flow=SimpleNamespace(db=Anchor(),clubs={1:dict(name='Team A')},scope=SimpleNamespace(end='2026-11-30'),bodies={})
        url='https://datencenter.dfb.de/en/data-center/people/500/player'
        rec=dict(url=url,acquired_at='2026-09-30')
        body='Personal information Name: Finn A Test Date of birth: 2001-04-10 Nation: Nation Current club: Team A Club history for German teams Team A 5 2026-01-02 2027-06-30 Performance data'
        flow.bodies[url]=(rec,body)
        player=dict(participantId=15,teamGender='male',teamId=1,team='Team A',hasUncertainData=False)
        loan=dict(player,startDate='2026-01-02',endDate='2026-06-30',transferType=dict(localizationKey='on_loan'))
        moves=[dict(fromClubId=2,toClubId=1,onLoan=v,transferDate=d) for v,d in [(True,'2026-01-02'),(False,'2026-08-10')]]
        data=dict(id=15,birthDate=dict(utcTime='2001-04-10'),transfers=moves,careerHistory=dict(careerItems=dict(
            senior=dict(teamEntries=[loan,dict(player,startDate='2026-07-01')]))))
        def check(day='2026-07-01'):
            return association_day(flow,1,15,day,'Nation',(data,dict(acquired='2026-10-01')))
        self.assertTrue(check())
        with self.assertRaises(ValueError):check('2026-07-02')
        for k in ('2001-04-10','2026-01-02','Nation: Nation','Finn A Test'):
            flow.bodies[url]=(rec,body.replace(k,'invalid'))
            with self.assertRaises(ValueError):check()
        flow.bodies.clear()
        with self.assertRaises(ValueError):check()

    def test_unused_peer(self):
        from squad_pipeline.workload.peer import role
        row=dict(shirt='12',issues=[],events=[],role='bench')
        self.assertTrue(role(row,'UNUSED_SUBSTITUTE',0,'12'))
        self.assertFalse(role(row,'STARTER',90,'12'))
        self.assertFalse(role(row,'UNUSED_SUBSTITUTE',0,'22'))
        self.assertFalse(role(dict(row,events=[('in',90)]),'UNUSED_SUBSTITUTE',0,'12'))

    def test_starter_peer(self):
        from squad_pipeline.workload.peer import role
        row=dict(shirt='12',issues=[],events=[],role='starters')
        self.assertTrue(role(row,'STARTER',90,'12'))
        self.assertFalse(role(row,'STARTER',80,'12'))
        self.assertFalse(role(dict(row,events=[('red',90)]),'STARTER',90,'12'))

    def test_retained_native_profile(self):
        from squad_pipeline.workload.offers import profile_id
        root='https://www.fotmob.com/players/73'
        self.assertEqual(profile_id(root+'/example-player'),73)
        self.assertEqual(profile_id(root),73)
        for suffix in ('?player=42','/../99','@invalid.test','#other'):
            self.assertIsNone(profile_id(root+suffix))
        self.assertIsNone(profile_id(root.replace('www.fotmob.com','other.test')))
