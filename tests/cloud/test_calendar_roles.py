"""Rule isolation, reserve fixture matching and replay safety."""
from datetime import date, timedelta
import sqlite3
import unittest
from unittest.mock import patch

from squad_pipeline.workload.calendar_roles import apply_roles, assess, nearby, sheet, validate
from squad_pipeline.workload.omissions import development_matches, expand


class Roles(unittest.TestCase):
    def setUp(self):
        self.base = dict(name='Reserve', player_key='p', club_id=1, start='2024-01-01',
                         end='2024-05-31', season='current', kind='KEEPER_DEPTH',
                         ahead=['a','b'], competitions=['league'], basis='Published hierarchy',
                         urls=['https://example.org/role'])
        self.target = dict(player_key='p', requires_scope_review=0, external_squad_status=None,
                           competition_code='league')
        self.available = ('AVAILABLE', 4, 'near')
        self.side = {'a':'STARTER','b':'UNUSED_SUBSTITUTE'}

    def decision(self, **change):
        args = dict(review=self.base, row=self.target, side=self.side, keepers={'a','b','p'},
                    left=self.available, right=self.available, starts=0)
        return assess(**dict(args, **change))

    def test_binding(self):
        validate(self.base)
        for patch_ in [dict(urls=[]), dict(urls=['http://wrong.test']), dict(ahead=['a','p']),
                       dict(ahead=['a','a']),dict(end='2023-01-01'),dict(competitions=[])]:
            with self.assertRaises(ValueError):
                validate(dict(self.base, **patch_))

    def test_depth_requires_exact_pair_and_anchors(self):
        self.assertEqual(self.decision(),'INFERRED')
        self.assertEqual(self.decision(side={'a':'STARTER','c':'UNUSED_SUBSTITUTE'}),'OTHER_PAIR')
        self.assertEqual(self.decision(side={'b':'STARTER','a':'SUBSTITUTE_USED'}),'INFERRED')
        self.assertEqual(self.decision(row=dict(self.target,competition_code='cup')),'COMPETITION')
        self.assertEqual(self.decision(left=('NONE',None,None)),'CONTEXT_ONLY')
        self.assertEqual(self.decision(right=('AVAILABLE',15,'m')),'CONTEXT_ONLY')
        self.assertEqual(self.decision(left=('HOLD',4,'m')),'NEARBY_CONFLICT')
        self.assertEqual(self.decision(row=dict(self.target,external_squad_status='not_at_club')),'SCOPE')

    def test_field_requires_full_bench_without_starts(self):
        r = dict(self.base, kind='DEVELOPMENT_ROLE', competition='league',capacity=20,ahead=[])
        validate(r)
        opts = dict(keepers=set(),review=r,side={i:'unused' for i in range(20)})
        self.assertEqual(self.decision(**opts),'INFERRED')
        self.assertEqual(self.decision(**opts, starts=1),'COMPETITION')
        self.assertEqual(self.decision(**opts, left=('NONE',None,None)),'NO_BRACKET')
        opts['side'].pop(0)
        self.assertEqual(self.decision(**opts),'COMPETITION')

    def test_sheet_rejects_duplicate_or_incomplete_selection(self):
        rows = [dict(player_key=str(i),in_matchday_squad=1,role_code='STARTER', match_day='d')
                for i in range(11)]
        proof = dict(proof='hash',day='d',count=11)
        self.assertEqual(len(sheet(rows,proof)),11)
        self.assertIsNone(sheet(rows[:-1],proof))
        self.assertIsNone(sheet(rows,dict(proof,day='new')))
        self.assertIsNone(sheet(rows[:-1]+rows[:1],proof))

    def test_mask_ignores_whole_absence_spell(self):
        def row(i):
            return dict(match_id=str(i), match_day=(date(2024,1,1)+timedelta(days=i)).isoformat(),
                        role_code='NOT_IN_MATCHDAY_SQUAD',status_code='INJURY',
                        in_matchday_squad=0,reason_status='DIRECT')
        line = [dict(row(0),role_code='STARTER',in_matchday_squad=1),row(1),row(2)]
        self.assertEqual(nearby(line,2,-1),('HOLD',1,'1'))
        self.assertEqual(nearby(line,2,-1,True),('AVAILABLE',2,'0'))
        self.assertEqual(nearby(line,2,1),('NONE',None,None))

    def test_frozen_identity_and_direct_override(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        def record(mid, signature, status=None):
            return (1,mid,'p'), self.base,'INFERRED',dict(sheet=signature),status
        with patch('squad_pipeline.workload.calendar_roles.evaluate') as run:
            run.return_value = [record('m','proof')]
            apply_roles(db, [self.base])
            run.return_value = [record('m','changed'), record('later','extra')]
            apply_roles(db)
            self.assertEqual(db.execute('select match_id,decision from en_role_assessments').fetchall(),
                             [('m','CHANGED_SHEET')])
            run.return_value = [record('m','proof','INJURY')]
            apply_roles(db)
            self.assertFalse(db.execute('select 1 from en_role_assessments').fetchall())

    def test_reserve_join_uses_local_day_and_verified_identity(self):
        target = dict(club_id=1,match_id='m',player_key='p',club_name='Club',player_name='Name',
                      role_code='NOT_IN_MATCHDAY_SQUAD',reason_basis='UNSPECIFIED',
                      match_day='2024-02-29',competition_code='league',kickoff='k',
                      home_team='Club',away_team='Senior opponent')
        event = dict(name='Name',club_name='Club',club_id=1,player_key='p',day='2024-02-29',
                     squad='Club U21',opponent='Different U21',selection='STARTER',
                     urls=['https://example.org/youth'],basis='Published XI')
        tasks = {(1,'m','p'):target}
        reports, leads = development_matches(tasks,[event])
        self.assertFalse(leads)
        req, = expand(tasks,reports)
        self.assertEqual(req['code'],'DEVELOPMENT_SQUAD')
        self.assertEqual(req['evidence_type'],'PARALLEL_SHEET')
        reports,leads = development_matches(tasks,[dict(event, day='2024-03-01')])
        self.assertFalse(reports)
        self.assertEqual(leads[0]['offset'],1)
        for patch_ in [dict(name='Other'),dict(club_id=2),dict(player_key='new')]:
            self.assertEqual(development_matches(tasks,[dict(event,**patch_)]),([],[]))
        with self.assertRaises(ValueError):
            development_matches(tasks,[event,event])
        with self.assertRaises(ValueError):
            development_matches(tasks,[dict(event,squad='Senior')])
        with self.assertRaises(ValueError):
            development_matches({**tasks,(1,'n','p'):dict(target,match_id='n')},[event])

    def test_grouped_leads_keep_list_offsets_and_do_not_auto_apply(self):
        from squad_pipeline.workload.omissions import grouped_mentions
        names = [dict(player_name='Alex First',player_key='a'),
                 dict(player_name='Sam Second',player_key='b')]
        story = 'Second mentioned earlier. Absents – First (repos), Second (choix).'
        hits = list(grouped_mentions(story, names))
        self.assertEqual([story[i:j] for _,(i,j) in hits],['First','Second'])
        self.assertGreater(hits[1][1][0],story.index('Absents'))
        self.assertFalse(list(grouped_mentions('First, Second', names)))

    def test_exact_final_cut_excludes_substitutions_and_list_changes(self):
        from squad_pipeline.workload.calendar_roles import verify_cut
        proof = dict(day='2024-04-01', proof='s', count=2)
        review = dict(day=proof['day'], sheet_proof='s', reviewed_squad=['a','b','p'],
                      final_squad=['a','b'],player_key='p')
        verify_cut(review,{'a','b'},proof)
        for roster in (['a','p'],['a','b','x'],['a','b','p','p']):
            with self.assertRaises(ValueError):
                verify_cut(dict(review,reviewed_squad=roster),{'a','b'},proof)
        with self.assertRaises(ValueError):
            verify_cut(review,{'a','p'},proof)
        with self.assertRaises(ValueError):
            verify_cut(review,{'a','b'},dict(proof,proof='new'))
