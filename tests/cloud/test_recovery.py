import base64
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from ops.cloud import season_recovery as sr
from squad_pipeline import club_calendar, pending_matches


class RecoveryTests(unittest.TestCase):
    def test_new_archive_does_not_replace_the_failed_source(self):
        db=sqlite3.connect(':memory:')
        db.execute('create table cloud_evidence_blobs(payload_sha256 text primary key,payload_gzip blob)')
        t={'url':'https://example.org/report','evidence_json':json.dumps({'source':{'sha256':'old'}})}
        source=dict(url=t['url'],sha256=hashlib.sha256(b'new').hexdigest())
        found=sr.evidence(db,t,{t['url']:(source,b'new')})
        sr.retain(db,*found)
        self.assertEqual(json.loads(t['evidence_json'])['source']['sha256'],'old')
        self.assertEqual(gzip.decompress(db.execute('select payload_gzip from cloud_evidence_blobs').fetchone()[0]),b'new')
        with self.assertRaises(ValueError):
            sr.retain(db,source,b'edited')
        db.close()

    def test_archive_validation(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'pack.gz'
            rec=dict(url='https://example.org/test',status='SUCCESS',transport_mode='REAL_HTTP',
                     http_status=200,response_timestamp='2026-01-01',sha256=hashlib.sha256(b'body').hexdigest())
            def make(body,n=1):
                with gzip.open(path,'wt') as stream:
                    print(json.dumps(dict(schema=1)),file=stream)
                    for _ in range(n):
                        print(json.dumps(['source',rec,base64.b64encode(body).decode()]),file=stream)
            make(b'body')
            self.assertEqual(sr.bundle(path)[0][rec['url']][1],b'body')
            make(b'wrong')
            with self.assertRaisesRegex(ValueError,'BODY_DIGEST'):sr.bundle(path)
            make(b'body',2)
            with self.assertRaisesRegex(ValueError,'DUPLICATE_CAPTURE'):sr.bundle(path)

    def test_partial_is_not_complete(self):
        db=sqlite3.connect(':memory:')
        db.execute('create table player_match_minutes(match_id text,club_id integer,player_id integer,minutes integer,participation_status text)')
        db.execute('create table live_sheets(match_id text,club_id integer,payload_json text)')
        db.execute('create table club_source_checks(scope text,unit text)')
        db.execute("insert into player_match_minutes values('m',1,12,60,'STARTER')")
        db.execute("insert into club_source_checks values('club-partial-v1','1/m')")
        self.assertEqual(club_calendar.roster(db,'m',1),'PARTIAL')
        self.assertEqual(club_calendar.roster(db,'m',2),'ZERO')
        db.close()

    def test_no_approximate_team_equivalence(self):
        self.assertTrue(sr.same('fsvmainz05','mainz'))
        self.assertFalse(sr.same('mainz','mainzII'))
        self.assertFalse(sr.same('paris','parissaintgermain'))

    def test_new_conflict_never_ignored(self):
        self.assertIsNone(pending_matches.unchanged_verified_side(
            None,{'provider':'Sky'},{},{},{'complete_squad':True,'complete_events':True,'issues':['OVERLAP']}))
