"""Independent examples for dated, identity-bound historical secondary evidence."""
from datetime import date
from hashlib import sha256
import json
import sqlite3
import unittest
from unittest.mock import patch

from ops.cloud import historical_secondary as sec
from ops.cloud.historical_membership import continuous_club
from ops.cloud.historical_national import local_pair


def payload(obj, url):
    raw = json.dumps(obj).encode()
    return dict(url=url, final=url, sha256=sha256(raw).hexdigest(), status=200), raw


def fixture(uid='1', day='2024-08-03', home='1', away='2'):
    clubs = [dict(homeAway=side, team=dict(id=n, displayName='Team '+n), score=str(score),
                  winner=bool(score)) for side,n,score in [('home',home,1),('away',away,0)]]
    stamp = day+'T16:00:00+00:00'
    comp = dict(id=uid, date=stamp, status={'type':{'completed':True}}, competitors=clubs)
    return dict(id=uid, date=stamp, season={'year':2024}, competitions=[comp])


def draw(events, slug='eng.charity', month='202408'):
    return payload(dict(leagues=[dict(slug=slug)], events=events),
                   sec.BASE+slug+'/scoreboard?dates='+month)


def athlete(native='1', name='Example Player', starter=False, enter=False, leave=False, times=()):
    return dict(athlete=dict(id=native, displayName=name), starter=starter, subbedIn=enter,
                subbedOut=leave, plays=[dict(substitution=True,clock=dict(displayValue=t)) for t in times])


class Tournament(unittest.TestCase):
    def test_wrong_edition_or_missing_final(self):
        ref,raw = draw([fixture()])
        self.assertEqual(len(sec.edition(247,2024,ref,raw)),1)
        with self.assertRaisesRegex(ValueError,'SEASON'):
            sec.edition(247,2025,ref,raw)
        with self.assertRaisesRegex(ValueError,'DRAW_SIZE'):
            sec.edition(247,2024,*draw([]))
        with self.assertRaisesRegex(ValueError,'PROVIDER'):
            sec.edition(74,2024,ref,raw)

    def test_changed_bytes_or_redirect(self):
        ref,raw = draw([fixture()])
        for bad,data in [(ref,raw+b' '),(dict(ref,final=ref['url']+'/'),raw)]:
            with self.assertRaisesRegex(ValueError,'CAPTURE'):
                sec.edition(247,2024,bad,data)

    def test_only_semifinal_winners_advance(self):
        games = [fixture('1','2025-01-05'),fixture('2','2025-01-06','3','4'),
                 fixture('3','2025-01-08','3','1')]
        def bracket():
            return sec.edition(139,2024,*draw(games,'esp.super_cup','202501'))
        self.assertEqual(len(bracket()),3)
        games[2] = fixture('3','2025-01-08','3','2')
        with self.assertRaisesRegex(ValueError,'BRACKET'):
            bracket()

    def test_clock_is_inclusive_and_ordered(self):
        game = sec.game(fixture()['competitions'][0])
        info = dict(home_team='Team 1',away_team='Team 2')
        match = dict(match_state='COMPLETED',kickoff='2024-08-03T16:30:00Z',
                     result='1:0',metadata_json=json.dumps(info))
        sec.bind(match,game)
        for bad in [dict(kickoff='2024-08-03T16:30:01Z'),dict(result='0:1'),
                    dict(metadata_json=json.dumps(dict(zip(info,reversed(list(info.values()))))))]:
            with self.assertRaises(ValueError):
                sec.bind({**match,**bad},game)

    def test_country_alias_preserves_side_and_date(self):
        game = ('2025-01-01','Türkiye','Example','1:2',None)
        self.assertTrue(local_pair(('2025-01-01','Turkey','Example','1-2'),game,None))
        self.assertFalse(local_pair(('2025-01-01','Example','Turkey','1-2'),game,None))
        self.assertFalse(local_pair(('2025-01-02','Turkey','Example','1-2'),game,None))


class DatedReview(unittest.TestCase):
    def test_no_name_only_tie_break(self):
        rows = [athlete(),athlete('2')]
        with self.assertRaises(ValueError):
            sec.counterpart(rows,['Example Player'])
        with self.assertRaises(ValueError):
            sec.counterpart(rows,['Example Other Player'])

    def test_zero_is_not_an_unused_player(self):
        late = athlete(enter=True,times=["90'+3'"])
        self.assertEqual(sec.verified_minutes(late,90),0)
        self.assertEqual(sec.role(late),'SUBSTITUTE_USED')
        self.assertEqual(sec.role(athlete()),'UNUSED_SUBSTITUTE')

    def test_substituted_substitute(self):
        row = athlete(enter=True,leave=True,times=["25'","71'"])
        self.assertEqual(sec.verified_minutes(row,90),46)
        row['plays'].reverse()
        with self.assertRaisesRegex(ValueError,'TIMELINE'):
            sec.verified_minutes(row,90)
        with self.assertRaisesRegex(ValueError,'TIMELINE'):
            sec.verified_minutes(athlete(enter=True),90)

    def test_only_same_club_adjacent_periods(self):
        start = date(2025,7,1)
        current = dict(teamId=20,participantId=3)
        old = dict(current,appearances=4,active=False,hasUncertainData=False)
        def follows(prev,end=date(2025,6,30)):
            return continuous_club([(date(2024,8,1),end,prev),(start,None,current)],current,start)
        self.assertTrue(follows(old))
        self.assertFalse(follows(dict(old,teamId=10)))
        self.assertFalse(follows(old,date(2025,6,29)))
        self.assertFalse(follows(dict(old,hasUncertainData=True)))

    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE players(player_id,display_name);
            INSERT INTO players VALUES(7,'Example Player');
            CREATE TABLE international_matches(match_id,madrid_date);
            INSERT INTO international_matches VALUES('a','2025-01-01'),('b','2025-01-02');
            CREATE TABLE international_appearances(player_id,match_id,represented_team_key,participation_status);
            INSERT INTO international_appearances VALUES(7,'a','team','STARTER');
        """)
        self.key = (7,'team','b','2025-01-02')

    def review(self,rows,withdrawn=()):
        refs = {m:dict(path=m,sha256=sha256(m.encode()).hexdigest()) for m in 'ab'}
        with patch('ops.cloud.historical_batch.local_path') as loc, patch.object(sec,'national_panels') as panels:
            loc.return_value.read_bytes.side_effect = [k.encode() for k,r in refs.items() if r['sha256'] not in withdrawn]
            panels.side_effect = lambda db,m,*_: ({'team':[athlete(starter=True)] if m=='a' else rows},90)
            return sec.NationalReview(self.db,refs,withdrawn)

    def test_full_date_and_no_negative_write(self):
        review = self.review([athlete('3','Different Name')])
        self.assertEqual(review.investigate(self.key,[])[1],'VERIFIED_SHEET_NOT_LISTED')
        self.assertIsNone(review.investigate((*self.key[:3],'2025-01-03'),[]))
        self.assertEqual(self.db.execute('select count(*) from international_appearances').fetchone()[0],1)

    def test_do_not_clear_candidate_or_disagreement(self):
        review = self.review([athlete()])
        self.assertEqual(review.investigate(self.key,[])[1],'VERIFIED_LISTING_AND_SUBSTITUTIONS')
        self.assertIsNone(review.investigate(self.key,[dict(player=7,role='STARTER')]))
        self.assertIsNone(review.investigate(self.key,[dict(candidates=['7'],role='LISTED')]))
        self.assertIsNone(self.review([athlete(enter=True)]).investigate(self.key,[]))
        self.assertIsNone(self.review([athlete('3')]).investigate(self.key,[]))

    def test_withdrawn_foreign_or_same_day_anchor(self):
        self.assertIsNone(self.review([], {sha256(b'a').hexdigest()}).investigate(self.key,[]))
        review = self.review([athlete()])
        review.owners['1'].add(9)
        self.assertIsNone(review.investigate(self.key,[]))
        self.db.execute("UPDATE international_matches SET madrid_date='2025-01-02'")
        self.assertIsNone(self.review([athlete()]).investigate(self.key,[]))
