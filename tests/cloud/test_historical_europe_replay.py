"""Synthetic evidence for European qualifiers and image-backed UEFA sheets."""
import hashlib
import json
import unittest

from ops.cloud import historical_national as nt, historical_uefa_sheet as uefa


class EuropeanReplay(unittest.TestCase):
    key = 'OFFICIAL_COMPETITION:FIFA_WCQ_UEFA'
    url = 'https://www.11v11.com/matches/alpha-v-beta-123/'

    def test_dated_report_and_child_share_canonical_key(self):
        self.assertEqual(nt.euro_competition(2026, '2025-09-09',
            'Qualifying round - Tuesday 09 September 2025'), self.key)
        self.assertNotEqual(nt.euro_competition(2024, '2023-09-09',
            'Qualifying round - Saturday 9 September 2023'), self.key)

    def test_child_scope(self):
        def child(cup, date='2025-09-09', suffix=''):
            from datetime import date as iso
            item = dict(day=date, teams=['Alpha','Beta'], score='1-1', url=self.url)
            header = iso.fromisoformat(date).strftime('%d %B %Y')
            body = f'<h1>Alpha v Beta, {header}</h1>'
            for k,v in [('Competition',cup),('Score','1-1'),('Venue','Arena, City')]:
                body += f'<tr><td>{k}</td><td>{v}</td></tr>'
            return nt.historical_detail((body+'Kick-off: 8.00pm local'+suffix).encode(),
                                        item, {'City':'Europe/Paris'})
        name='FIFA World Cup Europe group '
        for group in 'ADGL':
            self.assertEqual(child(name+group)['competition'],self.key)
        for group in ('M','a','DD','D play-off','D1',''):
            with self.assertRaises(ValueError):child(name+group)
        for date in ('2024-09-09','2025-07-01','2026-06-17'):
            with self.assertRaises(ValueError):child(name+'D',date)
        with self.assertRaises(ValueError):child(name+'D',suffix=' abandoned')
        self.assertNotEqual(child('FIFA World Cup Asia 3rd round group A')['competition'],self.key)

    def test_career_evidence_uses_same_binding(self):
        lines=['# Alpha v Beta, 09 September 2025','Score 1-1','Venue City',
               'Kick-off: 8.00pm local','Competition FIFA World Cup Europe group D']
        for side in range(2):
            lines+=['#### Starting lineup:', '†Alex Test】' if not side else '†Other Player】']
            lines+=['†Player '+str(i)+'】' for i in range(10)]
            lines+=['#### On the bench:', '†Another Player】','#### Substitutions:', '#### Cards:']
        record=dict(schema='STRUCTURED_MATCH_OBSERVATIONS_V2',
            person=dict(name='Alex Test',birth='01 May 2000',url='https://www.11v11.com/players/alex-test-5/'),
            identity=dict(name='Alex Test',birth='May 01, 2000',url='https://www.fotmob.com/players/4/alex-test'),
            index=nt.routes('Alpha',2025)[0],calendar=[dict(day='2025-09-09',teams=['Alpha','Beta'],
                url=self.url,provider='11v11',score='1-1')],
            matches=[dict(url=self.url,lines={str(i):s for i,s in enumerate(lines)})])
        raw=json.dumps(record).encode()
        events,held=nt.career(dict(name='Alex Test',team='Alpha',provider_id=4,raw=raw,
            extract=hashlib.sha256(raw).hexdigest(),zones={'City':'Europe/Paris'},source={},asset='proof'))
        self.assertEqual(held,[])
        self.assertEqual(events[0]['competition'],self.key)

    def panel(self,league=False):
        cy,ty,sy,sx,ax,start=(483,188,243,35,534,257) if league else (506,172,230,41,529,249)
        cells=[(44,cy,'Coach:'),(447,cy,'Coach:'),(133,ty,'Alpha'),(369,ty,'Beta'),
               (sx,sy,'1'),(ax,sy,'0'),(268,210,'20.45CET'),(29,120,'Full Time Report')]
        for x in (45,447):
            for i in range(23):
                y=start+9*i+(5 if i>=11 else 0)
                cells.extend([(x+4*(i<9),y,str(i+1)),(x+18,y-1,'Sample Player')])
        return dict(text=cells,marks=[(164,712 if league else 742,266,'/Panel'),
                                      (164,465 if league else 478,266,'/Events')])

    def test_roster_only_does_not_prove_participation(self):
        for league in (False,True):
            info=uefa.parse([self.panel(league)])
            self.assertEqual(info['status'],'ROSTER_ONLY_IMAGE_EVENTS')
            self.assertEqual(info['teams'],['Alpha','Beta'])
            self.assertEqual(info['score'],[1,0])
            self.assertIsNone(info['duration'])
            for side in info['sides'].values():
                self.assertEqual(len(side),23)
                self.assertEqual(side['11']['role'],'starters')
                self.assertEqual(side['12']['role'],'bench')
                self.assertFalse(any('minutes' in x or 'status' in x for x in side.values()))

    def test_ambiguous_panels_remain_held(self):
        for i in (0,2,4,8,9,28,35,98):
            p=self.panel()
            del p['text'][i]
            with self.assertRaises(ValueError):uefa.parse([p])
        p=self.panel()
        p['text'].append((49,249,'1'))
        with self.assertRaises(ValueError):uefa.parse([p])
        p=self.panel()
        p['marks']=[]
        with self.assertRaises(ValueError):uefa.parse([p])
