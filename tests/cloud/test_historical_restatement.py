"""Regression checks for historical management and calendar routing."""
import sqlite3
import unittest
from ops.cloud.historical_workload.collect import periods, restate_returns
from ops.cloud.historical_workload.physical import calendar_locate, event
from ops.cloud.historical_official import reciprocal
from squad_pipeline.international_store import digest


class HistoricalRestatement(unittest.TestCase):
    def setUp(self):
        self.parent = dict(teamId=8634, team='Barcelona', teamGender='male',
                           participantId=7, startDate='2024-07-01', endDate='2025-06-01',
                           hasUncertainData=False, transferType='BACK_FROM_LOAN')
        self.reserve = dict(self.parent, teamId=55, team='Barcelona B',
                            transferType='', startDate='2024-08-01')
        self.anchor = ('2024-07-20', 8634, 313)

    def known(self, *rows, anchors=None):
        data = dict(id=7, gender='male', careerHistory=dict(
            careerItems=dict(senior=dict(teamEntries=[self.parent, *rows]))))
        return periods(data, '7', '2025-08-01', {8634},
                       anchors=[self.anchor] if anchors is None else anchors)

    def test_return_and_reserve_keep_dates(self):
        self.assertEqual(self.known(self.reserve),
                         [[8634, '2024-07-02', '2025-06-01', 'FIRST_TEAM']])

    def test_non_internal_or_unconfirmed_overlap(self):
        for change in [dict(team='Other B'),dict(participantId=3),dict(isLoan=True),
                       dict(hasUncertainData=True)]:
            with self.subTest(change=change):
                self.assertEqual(self.known(dict(self.reserve, **change))[0][2], '2024-08-01')
        for anchors in [[], [self.anchor, ('2024-09-01', 42, 17)]]:
            self.assertEqual(self.known(self.reserve, anchors=anchors)[0][2], '2024-08-01')

    def test_return_with_loan_flag_unresolved(self):
        self.parent['isLoan'] = True
        self.assertEqual(self.known(), [])

    def test_restate_only_exact_prior_origin(self):
        third = dict(self.reserve, teamId=22, team='Third', isLoan=True,
                     startDate='2024-10-11', endDate='2025-01-01')
        known = self.known(self.reserve, third)
        self.assertEqual(known, [[8634, '2024-07-02', '2024-10-11', 'FIRST_TEAM']])
        old = [8634, '2024-07-02', '2025-06-01', 'LOAN_IN', 'v1']
        other = old[:-1]+['v2']
        data = dict(spells=[[8634, 77, *old[1:3], 'v1', 'LOAN_IN']],
                    management={'77':[old, other]}, external={'77':[old]})
        def revise(native):
            return restate_returns(data, '77', 'v1', [self.parent], known, native=native)
        self.assertFalse(revise('77'))
        self.assertEqual(revise('7'), [['77',old,known[0]+['v1']]])
        self.assertEqual(data['management']['77'], [other,known[0]+['v1']])
        self.assertEqual(data['external']['77'], [known[0]+['v1']])
        self.assertEqual(data['spells'], [[8634,77,'2024-07-02','2024-10-11','v1','FIRST_TEAM']])
        self.assertFalse(revise('7'))


    def test_active_return_requires_capture_and_confirmed_primary(self):
        self.parent.update(active=True,endDate=None)
        data=dict(id=7,gender='male',primaryTeam={'id':8634},careerHistory=dict(
            careerItems=dict(senior=dict(teamEntries=[self.parent]))))
        old=[8634,'2024-07-02','2025-08-01','LOAN_IN','a']
        state=dict(management={'7':[old]})
        def replay(observed):
            known=periods(data,'7','2025-08-01',{8634})
            return restate_returns(state,'7','a',[self.parent],known,native='7',observed=observed)
        self.assertFalse(replay(None))
        self.assertFalse(replay('2025-08-02'))
        data['primaryTeam']['id']=44
        self.assertFalse(replay('2025-08-01'))
        data['primaryTeam']['id']=8634
        self.assertTrue(replay('2025-08-01T05:00:00Z'))
        self.assertEqual(state['management']['7'],[[*old[:3],'FIRST_TEAM','a']])
        self.assertFalse(replay('2025-08-01'))


class CalendarRoute(unittest.TestCase):
    def setUp(self):
        self.f = dict(home=dict(id='8634',name='Barcelona'),away=dict(id='44',name='Visitor'),
                      score='2-1',kickoff='2025-02-12T18:00:00Z',competition_key='87',
                      url='https://www.fotmob.com/match/11',provider_match_id='11')

    def test_binding_scoped_to_observation_and_unique_hit(self):
        f = self.f
        g = event('C',dict(kickoff=f['kickoff'],sides=['8634',''],names=['Barcelona','Long'],
                           score=f['score'],competition='87'))
        key = {f['url']:dict(match=20,fixture='11',observation=digest(f))}
        self.assertEqual(calendar_locate(f,{20:g},{}), ({20},True))
        self.assertEqual(calendar_locate(f,{20:g},key), ({20},False))
        self.assertTrue(calendar_locate(dict(f,score='1-1'),{20:g},key)[1])
        self.assertTrue(calendar_locate(f,{20:g,21:g},key)[1])

    def test_two_leg_routing_does_not_enable_fact_join(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
        CREATE TABLE canonical_provider_entities(kind,provider,entity_id,provider_id);
        CREATE TABLE canonical_fixture_sources(provider,provider_match_id,match_id,domain,evidence_json);
        INSERT INTO canonical_fixture_sources VALUES ('LALIGA','a',9,'CLUB','[1]');
        """)
        f = self.f
        rev = dict(f, home=f['away'], away=f['home'], provider_match_id='12',
                   kickoff='2025-03-13T18:00:00Z')
        partner = dict(competition_id=87,local_date='2025-03-13',match_id=9,home_id=None,
                       home_key='legacy',away_key='club:8634',match_state='COMPLETED',
                       result='2-1',kickoff=rev['kickoff'])
        def pair(routing):
            return reciprocal(db,dict(competition_id=87, home_key='club:8634'),f,'away',
                              'legacy','Alternate',[f,rev],[partner],[['LALIGA','b','c']],
                              routing=routing)
        self.assertIsNone(pair(False))
        self.assertEqual(pair(True)['match'],9)
        partner['result']='1-1'
        self.assertIsNone(pair(True))
        partner.update(result='2-1',home_id=55)
        self.assertIsNone(pair(True))


class ReviewBoundary(unittest.TestCase):
    def test_refuse_unbound_or_online_projection(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from ops.cloud.historical_closeout import audit_units, sha
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            original, target = root/'original', root/'shadow'
            original.write_bytes(b'base')
            target.write_bytes(b'after')
            path = root/'input.json'
            path.write_bytes(b'{}')
            (root/'progress.json').write_text(json.dumps(dict(
                database=sha(original),binding=dict(input=sha(path)))))
            report = dict(input_sha256=sha(original),output_sha256=sha(target),
                          source_requests=0,resume='PASS',replay='PASS')
            for changes in [dict(source_requests=1),dict(input_sha256='wrong'),
                            dict(output_sha256='wrong'),dict(replay='FAIL')]:
                with self.assertRaisesRegex(ValueError,'PROJECTION_MISMATCH'):
                    audit_units(original,sha(original),None,[],None,
                                projection=(target,dict(report,**changes)))
