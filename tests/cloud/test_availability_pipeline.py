import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from squad_pipeline.live_sources import access_challenge, Client
from squad_pipeline.workload.availability import extract, update
from squad_pipeline.workload.repository import DDL, record
from squad_pipeline.workload.calendar_status import OUT
from squad_pipeline.workload.session import fingerprints
from unittest.mock import patch


class ChallengeTests(unittest.TestCase):
    def test_soft_block_persists_as_failure_and_spares_other_hosts(self):
        interstitial = b'<meta name="robots" content="noindex">turnstile CHALLENGE'
        def serve(url, headers):
            if url.endswith('/robots.txt'):
                return 200, {}, b'User-agent: *\nAllow: /'
            return 200, {}, interstitial if 'one.example' in url else b'<title>Fixture</title>'
        with tempfile.TemporaryDirectory() as tmp:
            c = Client('receipt', transport=serve, sleeper=lambda _: None, storage_root=tmp,
                       allowed_hosts={'one.example','two.example'})
            item, _ = c.fetch('https://one.example/teams', 'catalog')
            self.assertEqual(item['error'], 'ACCESS_CHALLENGE')
            self.assertNotIn(item['url'], c.cache)
            path = Path(tmp) / item['path']
            self.assertEqual(path.read_bytes(), interstitial)
            self.assertEqual(json.loads(path.with_suffix('.metadata.json').read_bytes())['status'],'SOURCE_UNAVAILABLE')
            self.assertEqual(json.loads((c.output_dir/'http_requests.jsonl').read_text().splitlines()[-1])['error'],'ACCESS_CHALLENGE')
            calls = c.calls
            c.fetch('https://one.example/player', 'detail')
            self.assertEqual(c.calls,calls)
            self.assertEqual(c.fetch('https://two.example/teams','catalog')[0]['status'],'SUCCESS')

    def test_valid_payload_is_not_blocked_by_turnstile_library(self):
        self.assertFalse(access_challenge(b'challenge turnstile noindex __NEXT_DATA__'))
        self.assertFalse(access_challenge(b'<title>Football</title> turnstile.js'))


class AvailabilityTests(unittest.TestCase):
    def setUp(self):
        self.db = db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript(DDL+"""
        CREATE TABLE wl_binding(claim,domain,mid,source,native);
        CREATE TABLE wl_superseded(old,new,proof);
        CREATE TABLE en_players(player_id,player_key);
        CREATE TABLE verified_identity_links(provider,provider_player_id,player_id);
        """)
        self.rows = []
        for i in range(1,13):
            db.execute("insert into en_players values (?,?)",(i,str(i)))
            db.execute("insert into verified_identity_links values ('FotMob',?,?)",(str(i),i))
            self.rows.append(dict(domain="C",player_key=str(i),club_id=14,match_id="M",match_day="2025-01-01",
                                  role_code="STARTER" if i<=11 else OUT,reason_basis="UNSPECIFIED"))
        self.fixture = dict(kickoff="2025-01-01T12:30:00Z",match_day="2025-01-01",
                            home_team='East',away_team='West',score='1-0')
        lineup = dict(native="321",final=True,national=False,score="1 - 0",kickoff=self.fixture['kickoff'],
                      ids=['14','46'],sides=[[dict(native=str(i),role="starters") for i in range(1,12)],[]])
        db.execute("insert into wl_response values ('r','https://www.fotmob.com/matches/east-vs-west/m#321',?,'t','a','p')",
                   (hashlib.sha256(b'sheet').hexdigest(),))
        self.claim = record(db,{'id':'r'},'content.lineup',lineup)
        db.execute("insert into wl_binding values (?,'CLUB','M','FotMob','321')",(self.claim,))
        record(db,{'id':'r'},'unavailability/'+self.claim,dict(panel=[[['12','SUSPENSION','suspension','None']],[]]))
        self.events = []

    def apply(self):
        update(self.db,self.rows,{('C','M'):self.fixture},{14:'East'},{(14,'M'):{}},self.events)

    def test_vocabulary_and_no_assumption_for_unknown(self):
        raw = [dict(id=45,unavailability=dict(type='injury',injuryId=i)) for i in (76,103,92,137,91,99999)]
        self.assertEqual([x[1] for x in extract({'unavailable':raw})],
                         ['INJURY','INTERNATIONAL_DUTY','ILLNESS','FITNESS','PERSONAL'])
        self.assertEqual(extract({'unavailable':[None,{},dict(id=-1)]}),[])

    def test_exact_side_and_unique_appearance(self):
        self.apply()
        self.assertEqual([(r["code"],r["player_key"]) for r in self.events],[('SUSPENSION','12')])
        saved = self.events[:]
        self.apply()
        self.assertEqual(saved,self.events)
        self.rows[-1]['role_code']='UNUSED_SUBSTITUTE'
        self.apply()
        self.assertFalse(self.events)

    def test_conflicting_identity_and_wrong_score_block_import(self):
        self.fixture['score']='2-0'
        self.apply()
        self.assertFalse(self.events)
        self.fixture['score']='1-0'
        self.db.execute("insert into verified_identity_links values ('FotMob','12',2)")
        self.apply()
        self.assertFalse(self.events)

    @patch("squad_pipeline.workload.update.snapshot", return_value={})
    def test_reason_only_changes_trigger_delivery_but_repeats_do_not(self, _snapshot):
        db = self.db
        def signature():
            return fingerprints(db)["business"]
        active = signature()
        original = db.execute("select payload from wl_claim where id=?", (self.claim,)).fetchone()[0]
        db.execute("insert into wl_response values ('r2','url',?,'later','a','p')", ("a"*64,))
        second = record(db, {"id":"r2"}, "content.lineup", json.loads(original))
        db.execute("insert into wl_binding values (?,'CLUB','M','FotMob','321')", (second,))
        record(db, {"id":"r2"}, "unavailability/"+second,
               dict(panel=[[["12","SUSPENSION","suspension","None"]],[]]))
        self.assertEqual(signature(),active)
        db.execute("insert into wl_superseded values (?,?,'proof')", (self.claim,second))
        self.assertEqual(signature(),active)
        db.execute("insert into wl_superseded values (?,'revised','proof')", (second,))
        retired = signature()
        self.assertNotEqual(retired,active)
        db.execute("delete from wl_superseded")
        self.assertEqual(signature(),active)
        db.execute("insert into verified_identity_links values ('FotMob','12',2)")
        self.assertEqual(signature(),retired)

    def test_withdrawn_claim_retires_its_reason(self):
        self.apply()
        self.rows[-1].update(reason_basis='AVAILABILITY_PANEL',reason_code='SUSPENSION')
        self.db.execute("insert into wl_superseded values (?, 'new','evidence')",(self.claim,))
        self.apply()
        self.assertFalse(self.events)
        self.assertEqual(self.rows[-1]['reason_code'],'UNKNOWN')
