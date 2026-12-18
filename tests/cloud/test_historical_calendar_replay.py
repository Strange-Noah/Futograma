"""Synthetic regression cases for the isolated historical controller."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ops.cloud import historical_national as nt
from squad_pipeline.cloud.quality import sha


class HistoricalCalendarReplay(unittest.TestCase):
    def setUp(self):
        self.item = dict(day='2025-06-08', teams=['Alpha', 'Beta'], score='1-1',
                         url='https://www.11v11.com/matches/alpha-v-beta-123/')
        self.raw = (b'<h1>Alpha v Beta, 08 June 2025</h1>'
                    b'<tr><td>Score</td><td>1-1</td></tr>'
                    b'<tr><td>Competition</td><td>International Friendly</td></tr>'
                    b'<tr><td>Venue</td><td>Arena, City</td></tr>Kick-off: 8.00pm local')

    def test_group_phase_and_unsupported_duration(self):
        cup = 'FIFA World Cup South America qualifying'
        raw = self.raw.replace(b'International Friendly', cup.encode())
        match = nt.historical_detail(raw, self.item, {'City': 'America/Lima'})
        self.assertEqual(match['competition'], 'FIFA_WORLD_CUP_QUALIFYING:' + cup)
        self.assertEqual(match['day'], '2025-06-09')
        for bad in (raw + b' extra time', raw.replace(cup.encode(), b'Unknown Cup')):
            with self.assertRaises(ValueError):
                nt.historical_detail(bad, self.item, {'City': 'America/Lima'})

    def test_venue_reuse_is_scoped_and_conflict_safe(self):
        anchors = [dict(team='Alpha', zones={'City':'Europe/Paris'}),
                   dict(team='Other', zones={'City':'America/Lima', 'Elsewhere':'UTC'})]
        zones = nt.fixture_zones(self.item, {}, anchors)
        self.assertEqual(zones, {'City':'Europe/Paris'})
        self.assertEqual(nt.historical_detail(self.raw, self.item, zones)['kickoff'],
                         '2025-06-08T18:00:00+00:00')
        self.assertNotIn('City', nt.fixture_zones(self.item, {'City':'UTC'}, anchors))
        anchors.append(dict(team='Beta', zones={'City':'Asia/Tokyo'}))
        self.assertNotIn('City', nt.fixture_zones(self.item, {}, anchors))

    def test_local_clock_requires_a_unique_instant(self):
        for day in ('2025-03-30', '2025-10-26'):
            from datetime import datetime
            label = datetime.fromisoformat(day).strftime('%d %B %Y').encode()
            raw = self.raw.replace(b'08 June 2025', label).replace(b'8.00pm', b'2.30am')
            with self.assertRaises(ValueError):
                nt.historical_detail(raw, dict(self.item, day=day), {'City':'Europe/Paris'})

    def test_retry_survives_json_and_obeys_attempt_cap(self):
        key = nt.match_tuple(self.item['day'], *self.item['teams'], self.item['score'])
        directory = dict(url='parent', match_links=[self.item], difference=dict(missing=[key]))
        calendar = json.loads(json.dumps([directory]))
        url = self.item['url']
        def pending(**record):
            return nt.calendar_children(calendar, {url:record} if record else {}, [])
        self.assertEqual(len(pending()), 1)
        self.assertEqual(len(pending(status='TEMPORARILY_FAILED', attempts=1)), 1)
        self.assertFalse(pending(status='TEMPORARILY_FAILED', attempts=3))
        self.assertFalse(pending(status='FOUND', sha256='a'*64))
        self.assertFalse(pending(status='ROBOTS_DISALLOWED'))

    def test_survey_only_retry_is_not_lost_or_restarted_early(self):
        previous = {'1':dict(status='RETRY', retry_after=10, attempts=2),
                    '2':dict(status='RETRY', retry_after=11, attempts=1),
                    '3':dict(status='RETRY', retry_after=9, attempts=3),
                    '4':dict(status='FOUND')}
        work = {str(i):[dict(unit='A')] for i in range(1,6)}
        self.assertEqual(set(nt.due_profiles(work, previous, 10)), {'1','5'})

    def test_disjoint_windows_do_not_request_intervening_match(self):
        raw = b"<h1>Alpha national football team 'A' international record: 2025</h1>"
        for day, native in [('1 Jan', 11), ('15 May', 12), ('03 Aug', 13)]:
            raw += (f'<tr><td>{day} 2025</td><td><a href="/matches/a-b-{native}/">'
                    'Alpha v Beta</a></td><td>D</td><td>1-1</td></tr>').encode()
        request = dict(label='Alpha', year=2025, kind='annual', start='2025-01-01',
                       end_exclusive='2025-02-01', windows=[['2025-01-01','2025-02-01'],
                                                            ['2025-08-01','2025-09-01']])
        with tempfile.TemporaryDirectory() as root, sqlite3.connect(':memory:') as db:
            db.executescript('CREATE TABLE football_teams(team_key,level,display_name);'
                             'CREATE TABLE international_matches(home_team_key,away_team_key,madrid_date,score);')
            path = Path(root) / 'source'
            path.write_bytes(raw)
            _, reports = nt.inspect_routes({'url':request}, {'url':dict(sha256=sha(path))},
                                           lambda token:path, db)
            for key in ('external','match_links'):
                self.assertEqual([row[0] if key=='external' else row['day'] for row in reports[0][key]],
                                 ['2025-01-01','2025-08-03'])
