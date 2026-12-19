import hashlib
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from squad_pipeline.registered_sides import registered_sides, snapshot_audit


class RegisteredSides(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "snapshot with space.sqlite"
        self.config = Path(tmp.name) / "clubs.json"
        self.config.write_text('[{"club_id":1,"enabled":true},{"club_id":2,"enabled":false}]')
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        # No retry queue or legacy matches table. Both teams may be tracked.
        self.db.executescript("""
            CREATE TABLE canonical_fixtures(match_id TEXT, domain TEXT, home_key TEXT, away_key TEXT);
            CREATE TABLE canonical_field_values(match_id TEXT, field TEXT, value_json TEXT, state TEXT);
            CREATE TABLE player_match_minutes(match_id INTEGER, club_id INTEGER, player_id INTEGER);
            INSERT INTO canonical_fixtures VALUES
                ('17','CLUB','club:1','club:2'),('b','CLUB','other','club:1'),
                ('c','NATIONAL','club:1','club:2'),('d','CLUB','club:3','other');
            INSERT INTO canonical_field_values VALUES
                ('17','match_status','"COMPLETED"','VERIFIED'),
                ('17','other','0','VERIFIED'),('b','match_status','"FINISHED"','VERIFIED'),
                ('c','match_status','"COMPLETED"','VERIFIED'),('d','match_status','"FINISHED"','VERIFIED');
            INSERT INTO player_match_minutes VALUES (17,1,10),(17,1,11),('b',2,12);
        """)

    def test_fixture_first_and_side_specific(self):
        self.db.execute("PRAGMA query_only=ON")
        result = registered_sides(self.db, [1, 2])
        self.assertEqual(result["finished_sides"], 3)
        self.assertEqual(result["with_rows"], 1)
        self.assertEqual(result["zero_rows"], [{"match_id": "17", "club_id": 2},
                                               {"match_id": "b", "club_id": 1}])
        self.assertEqual(result, registered_sides(self.db, [2, 1]))

    def test_disputed_absent_and_future_status(self):
        self.db.executescript("""
            UPDATE canonical_field_values SET state='SOURCE_CONFLICT' WHERE match_id='17';
            DELETE FROM canonical_field_values WHERE match_id='b';
            INSERT INTO canonical_fixtures VALUES ('e','CLUB','club:1','other');
            INSERT INTO canonical_field_values VALUES ('e','match_status','"SCHEDULED"','VERIFIED');
        """)
        result = registered_sides(self.db, [1])
        self.assertEqual(result["zero_rows"], [])
        self.assertEqual(result["not_finished"], 1)
        self.assertEqual([r["match_id"] for r in result["status_unverified"]], ["17", "b"])

    def test_published_digest_and_enabled_scope(self):
        digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        result = snapshot_audit(self.path, digest, self.config)
        self.assertEqual(result["status"], "MEASURED")
        self.assertEqual(result["zero_rows"], [{"match_id": "b", "club_id": 1}])
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), digest)
        self.assertEqual(snapshot_audit(self.path, "wrong", self.config)["reason"], "SNAPSHOT_MISMATCH")

    def test_incomplete_schema_is_unavailable(self):
        self.db.execute("DROP TABLE canonical_fixtures")
        digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.assertEqual(snapshot_audit(self.path, digest, self.config)["status"], "UNAVAILABLE")
