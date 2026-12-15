import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from ops.cloud import historical_batch as batch


class HistoricalReview(unittest.TestCase):
    def test_equal_counts_new_minutes_and_new_evidence(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(batch, 'ROOT', Path(tmp)):
            path = Path(tmp) / 'candidate.sqlite'
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE matches(match_id,competition_id,local_date,kickoff);
                CREATE TABLE player_match_minutes(match_id,club_id,player_id,minutes);
                CREATE TABLE international_matches(match_id,madrid_date);
                CREATE TABLE international_appearances(match_id,player_id,minutes);
                INSERT INTO matches VALUES(1,1,'2024-08-05','12'),(2,2,'2024-08-11','12');
                INSERT INTO player_match_minutes VALUES(1,1,5,90),(2,1,5,NULL);
            """)
            row = dict(unit='2024/25-H1', club_id=1, data_accepted=False)
            batch.recount(path, row)
            self.assertEqual((row['canonical_matches'],row['unknown_minutes'],row['club_minutes']), (2,1,90))
            self.assertEqual([c['numeric_minutes'] for c in row['club_competition_coverage']], [1,0])
            proof = Path(tmp) / 'proof'
            proof.write_text('a')
            def key():
                return batch.review_key(batch.sha(path), 'plan', [proof])
            original = key()
            self.assertEqual(key(), original)
            proof.write_text('b')
            new = key()
            self.assertNotEqual(new, original)
            db.execute('UPDATE player_match_minutes SET minutes=80 WHERE minutes=90')
            db.commit()
            db.close()
            self.assertNotEqual(key(), new)
            batch.recount(path, row)
            self.assertEqual((row['canonical_matches'],row['unknown_minutes'],row['club_minutes']), (2,1,80))
