"""Offline regression checks for the browser module and both delivery formats."""
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class RotationTests(unittest.TestCase):
    def test_module(self):
        subprocess.run(['node', '--test', 'tests/cloud/rotation.test.mjs'],
                       check=True, cwd=ROOT)

    def test_offline_command(self):
        # Only the optional historical adapter requires node:sqlite.
        supported = subprocess.run(['node', '-e', "require('node:sqlite')"],
                                   capture_output=True, cwd=ROOT)
        if supported.returncode:
            self.skipTest('node:sqlite unavailable for historical delivery')
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            path = Path(tmp)
            dbfile = path / 'history.sqlite'
            db = sqlite3.connect(dbfile)
            db.executescript("""
                PRAGMA user_version=1;
                CREATE TABLE units(unit,club_id);
                CREATE TABLE periods(unit,player_id,start_day,end_exclusive,cohort);
                CREATE TABLE fixtures(domain,match_id,match_day,competition,kickoff,
                    home,away,home_level,away_level);
                CREATE TABLE appearances(unit,player_id,domain,match_id,role,minutes,allocation);
                INSERT INTO units VALUES ('x',1), ('y',2);
                INSERT INTO periods VALUES ('x',9,'2025-12-01','2026-01-01','FIRST_TEAM');
                INSERT INTO fixtures VALUES
                    ('C','m','2025-12-29','La Liga',NULL,NULL,NULL,NULL,NULL),
                    ('N','n','2025-12-26','Nations','2025-12-26T18:00Z','A','B','S','S'),
                    ('N','copy','2025-12-26','Nations','2025-12-26T18:00Z','A','B','S','S');
                INSERT INTO appearances VALUES
                    ('x',9,'C','m','STARTER',80,'included'),
                    ('x',9,'N','n','STARTER',55,'included'),
                    ('y',9,'N','copy','STARTER',55,'supplementary');
            """)
            db.close()
            original = dbfile.read_bytes()
            start = '2026-01-01'
            end = '2026-01-02'
            version = dict(data_commit='a'*40, code_commit='b'*40,
                           sqlite_sha256='c'*64, data_version='sample')
            common = dict(version=version, as_of=start, schema_version=3,
                          acceptance_dataset=True)
            period = dict(club_id='1', start=start, through=start, players={
                '9': dict(intervals=[dict(status='FIRST_TEAM', start=start, end=end)])})
            row = dict(match_id='cup', date=start, match_type='CLUB', club_id='1',
                       competition='UEFA Super Cup', minutes=0, minute_state='CONFIRMED_ZERO',
                       workload_scope={'1':'managed'})
            data = dict(**common, generated_at=start, records={'9':[row]}, workload=[period])
            raw = json.dumps(data).encode()
            manifest = dict(**common, endpoint='browser.json', exported_at=start,
                            browser_sha256=hashlib.sha256(raw).hexdigest())
            (path / 'browser.json').write_bytes(raw)
            (path / 'manifest.json').write_text(json.dumps(manifest))
            cmd = ['node', 'analysis/run.mjs', '--data', tmp, '--history', str(dbfile),
                   '--from', start, '--details']
            result = json.loads(subprocess.check_output(cmd, cwd=ROOT))
            row, = result['clubs'][0]['rows']
            self.assertEqual(row['minutes'], 0)
            self.assertEqual(row['prior']['7']['total'], 135)
            self.assertEqual(row['prior']['7']['N'], 55)
            self.assertEqual(result['sources'][0]['supplementaryCopies'], 1)
            self.assertEqual(dbfile.read_bytes(), original)
            (path / 'browser.json').write_bytes(raw + b' ')
            failed = subprocess.run(cmd, cwd=ROOT, capture_output=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn(b'digest mismatch', failed.stderr)
