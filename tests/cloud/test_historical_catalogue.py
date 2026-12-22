from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sqlite3
import unittest
from contextlib import closing
from squad_pipeline.cloud.quality import sha
from ops.cloud.historical_catalogue import club_scope,requests,compare
from ops.cloud.historical_coverage import stable_receipt


class DirectoryTests(unittest.TestCase):
    def test_cup_omitted_from_candidate_remains_in_required_sources(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""CREATE TABLE matches(match_id,competition_id,home_id,away_id,local_date);
                CREATE TABLE canonical_fixtures(match_id,home_key,away_key,domain);
                INSERT INTO matches VALUES(7,47,1,2,'2001-01-01');
                INSERT INTO canonical_fixtures VALUES(7,'club:1','club:2','CLUB');""")
            db.row_factory=sqlite3.Row
            row=dict(unit='2000/01-H2',club_id=1,source_ready=False,data_accepted=False,unknown_minutes=0)
            keys={req.expected_ids['competition'] for req,_ in requests(db,[row])}
            self.assertTrue({'132','133','247','42','74','47'}<=keys)
            report=compare(db,row,{})
            self.assertIn(['132','2000-2001','DIRECTORY_UNAVAILABLE'],report['unverified'])
            self.assertEqual(len(report['unmatched_canonical']),1)

    def test_team_directory_catches_missing_entire_competition(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'scope.html'
            rows=[dict(id=i,home=dict(id=1),away=dict(id=2),status=dict(utcTime=d+'T12:00:00Z',scoreStr='1 - 0',finished=True))
                  for i,d in enumerate(['2000-12-23','2001-01-06','2001-02-06','2001-08-25'])]
            data=dict(details=dict(id=1),fixtures=dict(allFixtures=dict(fixtures=rows,hasMore=False)))
            path.write_text('<script id="__NEXT_DATA__">'+json.dumps(dict(props=dict(pageProps=dict(data=data))))+'</script>')
            ref=dict(url='https://www.fotmob.com/teams/1/fixtures',path=str(path),sha256=sha(path))
            scope=dict(window=dict(start='2001-01-01',end_exclusive='2001-07-01',club_id=1),directories=[dict(competition='47')],
                       bound=[dict(fixture=dict(provider_match_id='1',home=rows[1]['home'],away=rows[1]['away'],
                                  kickoff=rows[1]['status']['utcTime'],score='1 - 0'))])
            with self.assertRaisesRegex(ValueError,'CLUB_SEASON_DIFFERENCE'):club_scope(ref,scope)

    def test_stability_requires_closed_audit(self):
        with self.assertRaises(ValueError):
            stable_receipt(dict(stages=['R1','R2','R5','R3_R4','R6'],resolutions=[dict(state='PENDING')]),'dep','freeze')

    def test_missing_sides_share_one_detail_without_promoting_provider_rows(self):
        from ops.cloud.historical_catalogue import gap_routes,gap_result,dependency_view
        f=dict(provider_match_id='900',domain='CLUB',url='https://www.fotmob.com/match/900',
               home=dict(id=1),away=dict(id=2),competition_key='42',kickoff='2001-01-05T18:00:00Z',score='1 - 0')
        diff={str(i):dict(window=dict(club_id=i,start='2001-01-01',end_exclusive='2001-07-01'),
                   missing_from_candidate=[dict(fixture=f,source=dict(sha256='a'*64))]) for i in (1,2)}
        (req,targets),=gap_routes(diff)
        self.assertEqual(req.context['home_id'],'1')
        self.assertEqual(len(targets),2)
        detail=dict(provider_match_id='900',competition_key=42,kickoff_utc=f['kickoff'],score=f['score'],
                 sheets=[dict(side=k,provider_team_id=i,complete_squad=True,players=[
                    dict(role='starters' if j<11 else 'bench',minutes=90 if j<11 else 0,
                    participation_status='STARTER' if j<11 else 'UNUSED_SUBSTITUTE') for j in range(12)])
                    for i,k in enumerate(('home','away'),1)])
        self.assertEqual(gap_result(req,targets,detail)[1]['reason'],'OFFICIAL_RESULT_AND_CANONICAL_ROSTER_REQUIRED')
        self.assertEqual(gap_result(req,targets,dict(detail,score='2 - 0'))[0],'CONFLICT')
        detail['sheets'][0]['players'][-1]['minutes']=None
        self.assertEqual(gap_result(req,targets,detail)[1]['reason'],'OPEN_LINEUP_IDENTITY_OR_MINUTES')
        f['url']='https://invalid.example/match/900'
        self.assertFalse(list(gap_routes(diff)))
        def view(path,token):
            return dependency_view(dict(club_calendar=dict(url='u',path=path,sha256=token)))
        self.assertEqual(view('a','1'),view('b','1'))
        self.assertNotEqual(view('a','1'),view('a','2'))

    def test_shootout_requires_explicit_regulation_and_no_extra_period(self):
        from ops.cloud.historical_catalogue import regulation_to_shootout
        halves=dict(firstExtraHalfStarted='',secondExtraHalfStarted='',secondHalfEnded='end',gameEnded='end')
        status=dict(finished=True,reason=dict(longKey='afterpenalties'),halfs=halves)
        events=[dict(type='Half',time=45),dict(type='Half',time=90,halfStrShort='FT'),
                dict(type='PenaltyShootout',time=121)]
        self.assertEqual(regulation_to_shootout(status,events),90)
        for bad in (events[:-1],events[:1]+events[2:],events[:1]+[dict(type='Goal',time=97)]+events[1:]):
            with self.assertRaises(ValueError):regulation_to_shootout(status,bad)
        for other in (dict(halves,firstExtraHalfStarted='extra'),{},dict(halves,gameEnded='')):
            with self.assertRaises(ValueError):regulation_to_shootout(dict(status,halfs=other),events)

    def test_no_official_identity_cannot_admit_provider_match(self):
        from ops.cloud.historical_catalogue import official_packet
        from unittest.mock import MagicMock
        db=MagicMock()
        db.execute.return_value=[]
        entry=dict(fixture=dict(competition_key=42,kickoff='2001-01-10T18:00:00Z'))
        with self.assertRaisesRegex(ValueError,'UNIQUE_SUPPORTED_OFFICIAL_DIRECTORY_REQUIRED'):
            official_packet(db,dict(club_id=1,unit='2000/01-H2'),entry,{},None)

class SeasonBoundary(unittest.TestCase):
    def test_zero_directory_gap_still_held(self):
        from ops.cloud.historical_catalogue import gap_routes
        blocked={}
        self.assertFalse(list(gap_routes({'unit':dict(missing_from_candidate=[],
            unverified=[['247','2024','WRONG_DATES']])},unresolved=blocked)))
        self.assertEqual(blocked['unit']['held'][0][-1],'WRONG_DATES')
