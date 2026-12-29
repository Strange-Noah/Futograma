from unittest import TestCase
from ops.cloud.historical_panel_review import reconcile,same_time,compare,recover_bench


class PanelReview(TestCase):
    def setUp(self):
        self.team=[dict(native=str(i),group='starters' if i<11 else 'subs',
                        state='EXACT_STAT' if i<12 else 'OBSERVED',
                        role='STARTER' if i<11 else 'SUBSTITUTE_USED' if i==11 else 'LISTED',
                        minutes=90 if i<10 else [60,30,None][i-10]) for i in range(13)]
        self.events=[{'in':'11','out':'10','minute':60}]

    def test_independent_totals(self):
        self.assertEqual(reconcile(self.team,self.events,[],90)['unused'],['12'])
        self.team[2]['minutes']=85
        with self.assertRaisesRegex(ValueError,'TOTAL_CONFLICT'):
            reconcile(self.team,self.events,[],90)
        self.assertEqual(reconcile(self.team,self.events,[dict(player='2',minute=85)],90)['total'],985)

    def test_list_alone_insufficient(self):
        with self.assertRaises(ValueError):
            reconcile(self.team,[],[],90)
        self.team[-1]['minutes']=1
        with self.assertRaises(ValueError):
            reconcile(self.team,self.events,[],90)

    def test_zero_minute_appearance(self):
        self.events[0]['minute']=90
        self.team[10]['minutes']=90
        self.team[11]['minutes']=0
        self.assertEqual(reconcile(self.team,self.events,[],90)['unused'],['12'])

    def test_boundary(self):
        a='2025-06-01T21:00+02:00'
        self.assertTrue(same_time(a,'2025-06-01T19:30Z'))
        self.assertFalse(same_time(a,'2025-06-01T19:31Z'))

    def test_no_residual_assignment(self):
        players=[dict(role='starters',name=str(i)) for i in range(11)]
        players.append(dict(name='Alex Foo-Bar',role='bench',shirt='30'))
        people={'9':dict(role='bench',display_name='Alexander Foo Bar',shirt_number=30,source_name=None)}
        self.assertEqual(compare(players,people,{'9':set()},{})[1],[])
        players[-1]['name']='Other Name'
        self.assertEqual(compare(players,people,{'9':set()},{})[1],['9'])

    def test_reverse_bench_requires_independent_anchor(self):
        raw=dict(name='A. Example',role='bench',shirt='44',native='99')
        def bind(matches=('M2',),roles=None,ids=None,aliases=None,repeat=1):
            rows=[dict(name=raw['name'],role='bench',shirt='44',id=None) for _ in range(repeat)]
            names={'7':{'aexample'},**(aliases or {})}
            recover_bench(rows,[raw]*repeat,roles or {},names,ids or {},
                          {('7','44'):set(matches)},['M1','M1-other'])
            return rows[0]
        row=bind()
        self.assertEqual((row['id'],row['witness']),('7','M2'))
        self.assertNotIn('minutes',row)
        self.assertNotIn('status',row)
        for opts in (dict(matches=['M1','M1-other']),dict(ids={'99':{'8'}}),
                     dict(roles={'7':{'role':'starters'}}),dict(repeat=2),
                     dict(aliases={'8':{'aexample'}})):
            with self.subTest(opts=opts):
                self.assertIsNone(bind(**opts)['id'])
