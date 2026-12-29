"""Adversarial controls for day boundaries, personnel and interrupted play."""
from datetime import datetime
import json
import unittest

from ops.cloud.historical_interrupted import playing_stop
from ops.cloud.historical_national_checks import foreign_registration, independent_clock
from ops.cloud.historical_workload.identity import national_label


class NationalChecks(unittest.TestCase):
    def timeline(self):
        def event(value,minute,text):
            return dict(time=dict(value=value,displayValue=str(minute)+"'"),text=text)
        return [event(3500,59,'Corner'),event(3684,62,'Delay in match because of an injury to a player.'),
                event(4523,76,'Delay over. Officials return.'),event(4524,76,'Second Half ends, 0-0'),
                event(0,0,'Match abandoned by the referee')]

    def test_end_is_not_playing_time(self):
        # The active interval ends at 61:24. The referee reports the end at 75:24.
        self.assertEqual(playing_stop(self.timeline(),[76,61]),62)

    def test_resumption_invalidates_stop(self):
        seq=self.timeline()
        seq[-2]['time']['value']+=8
        with self.assertRaises(ValueError):playing_stop(seq,[76,61])
        seq.insert(-2,dict(text='Kick off'))
        with self.assertRaises(ValueError):playing_stop(seq,[76,61])

    def test_competing_clock(self):
        with self.assertRaises(ValueError):playing_stop(self.timeline(),[76,54])
        with self.assertRaises(ValueError):playing_stop(self.timeline(),[78,62])

    def roster(self,*others):
        row=dict(startDate='2024-12-01',endDate='2025-08-31',teamId=15,
                 appearances='8',hasUncertainData=False)
        return dict(careerHistory=dict(careerItems=dict(senior=dict(teamEntries=[row,*others]))))

    def test_not_a_contract_boundary(self):
        for d in ('2024-12-01','2025-08-31','2025-09-01'):
            self.assertFalse(foreign_registration(self.roster(),15,d))
        self.assertTrue(foreign_registration(self.roster(),15,'2025-08-30'))

    def test_return_or_loan_dispute(self):
        loan=dict(startDate='2025-03-01',endDate=None,teamId=20,appearances=2,hasUncertainData=False)
        self.assertFalse(foreign_registration(self.roster(loan),15,'2025-03-12'))
        self.assertFalse(foreign_registration(self.roster(dict(loan,startDate=None)),15,'2025-03-12'))

    def test_ireland_is_not_northern_ireland(self):
        self.assertEqual(national_label('Ireland U19','U19'),('U19','republicofireland'))
        self.assertEqual(national_label('Northern Ireland U19','U19'),('U19','northernireland'))

    def check_time(self,utc,opponent='Team B',zone='Asia/Dubai'):
        notice=dict(source='https://al-ain.platinumlist.net/event-tickets/1',
                    method='PUBLIC_RENDERED_FACT_LINES_V1',observed='2026-01-01',
                    excerpt='Team B vs Team A\nAl Ain International Cup 2025\nSun 16 Nov\nStart:20:00')
        return independent_clock(json.dumps(notice).encode(),dict(teams=['Team A',opponent],day='2025-11-16'),
            datetime.fromisoformat('2025-11-16T'+utc+'+00:00'),
            dict(local_zone=zone,competition='OFFICIAL_COMPETITION:AL_AIN_INTERNATIONAL_CUP'))

    def test_wall_time_limit_inclusive(self):
        self.assertTrue(self.check_time('15:30:00'))
        self.assertFalse(self.check_time('15:29:59'))

    def test_same_score_different_match(self):
        self.assertFalse(self.check_time('16:00:00','Team C'))
        self.assertFalse(self.check_time('16:00:00',zone='Asia/Tokyo'))
