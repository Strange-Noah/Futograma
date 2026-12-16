import json
import sqlite3
import unittest
from datetime import datetime, timezone, timedelta

from squad_pipeline import pending_matches as queue
from squad_pipeline.live_parse import sky_competition, ParseError, COMP
from squad_pipeline.canonical_revalidation import revalidate


class CompetitionRecovery(unittest.TestCase):
    def test_label_scope(self):
        label = "Spanish Copa del Rey"
        self.assertEqual(COMP[sky_competition("A vs B. "+label+" Round of 32.", label)], 138)
        self.assertEqual(COMP[sky_competition("A vs B. Copa del Rey.", label)], 138)
        for other in ("Other Copa del Rey", "Spanish Copa del ReyX", "Spanish Copa del Rey Women", "Unknown"):
            self.assertIsNone(sky_competition("A vs B. "+other+"."))
        with self.assertRaises(ParseError):
            sky_competition("A vs B. "+label+".", "La Liga")
        with self.assertRaises(ParseError):
            sky_competition("A vs B. La Liga. "+label+".")

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        queue.migrate(self.db)
        self.at = datetime(2025, 1, 2, tzinfo=timezone.utc)
        c = dict(club_id=1, date="2025-01-01", url="https://example.org/7",
                 provider="Sky", catalog_provider_id="7", catalog_competition="Spanish Copa del Rey")
        x = dict(club_id=1, date=c["date"], url="https://example.org/8", provider="FotMob",
                 task_kind="CLUB_CROSSCHECK", provider_match_id="8", archive_tag="daily-evidence-1")
        for task in [c, x, dict(c, catalog_provider_id="9", catalog_competition="Unregistered")]:
            queue.observe(self.db, task, dict(status="VALIDATION_FAILED",
                          error="ParseError:UNSUPPORTED_COMPETITION:None"), "test", self.at)
        proof = dict(keys={t["provider"]:queue.key(t) for t in (c,x)}, label=c["catalog_competition"],
                     club=1, date=c["date"], competition="138", tag=x["archive_tag"], digest="a"*64)
        self.pairs = dict.fromkeys(proof["keys"].values(), proof)
        self.db.commit()

    def test_scoped_replay_survives_checkpoint(self):
        when = self.at+timedelta(hours=96)
        with self.db:
            self.assertEqual(len(revalidate(self.db,when,verified_pairs=self.pairs)),2)
        due = queue.due_candidates(self.db,when)
        self.assertEqual({t["retry_queue_key"] for t in due},set(self.pairs))
        self.assertTrue(all(t["durable_pending_retry"] and t["window_start_utc"] is None for t in due))
        self.db.execute("UPDATE match_retry_queue SET state='QUARANTINED', next_retry_at=NULL, failure_classification='UNSUPPORTED_OR_UNKNOWN_COMPETITION'")
        self.assertFalse(revalidate(self.db,when,verified_pairs=self.pairs))
        self.assertEqual(self.db.execute("SELECT count(*) FROM match_retry_history").fetchone()[0],3)

    def test_expiry(self):
        when = self.at+timedelta(hours=168)
        rows = revalidate(self.db,when,verified_pairs=self.pairs)
        self.assertEqual(len(rows),2)
        self.assertFalse(queue.due_candidates(self.db,when))
        self.assertEqual(self.db.execute("SELECT count(*) FROM match_retry_queue WHERE state='HUMAN_REVIEW'").fetchone()[0],2)

    def test_mismatched_proof_rolls_back(self):
        next(iter(self.pairs.values()))["competition"]="0"
        with self.assertRaises(ValueError), self.db:
            revalidate(self.db,self.at,verified_pairs=self.pairs)
        self.assertFalse(queue.due_candidates(self.db,self.at))
