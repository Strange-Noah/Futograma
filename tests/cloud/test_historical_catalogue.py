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
