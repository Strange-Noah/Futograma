"""Boundary cases for the match-by-match senior investigation."""
import hashlib
import json
import sqlite3
import unittest
from unittest.mock import patch

from ops.cloud import historical_national_window as window
from ops.cloud.historical_membership import internal_spell
from ops.cloud.historical_workload.facts import repair_revision_flags


class SearchTests(unittest.TestCase):
    def test_ambiguous_names_are_not_negative_evidence(self):
        names=['André Test']
        for label in ('Test','A Test','Andre Test','Test Andre','Andre M Test',''):
            self.assertTrue(window.possible_person(names,label),label)
        self.assertFalse(window.possible_person(names,'Andre Else'))
        self.assertFalse(window.possible_person(names,'Mike Test'))

    def test_loan_return_does_not_extend_active_loan(self):
        row=dict(teamId=3,teamGender='male',participantId=2,hasUncertainData=False,
                 transferType=dict(localizationKey='transfer_type_back_from_loan',text='Back from loan'))
        self.assertTrue(internal_spell(row,row,3))
        for extra in (dict(onLoan=True),dict(transferType='on_loan'),dict(participantId=4),
                      dict(hasUncertainData=True)):
            self.assertFalse(internal_spell(row,dict(row,**extra),3))

    def test_incomplete_calendar_fails_closed(self):
        with patch('ops.cloud.historical_workload.engine.resume',return_value=[]):
            review=window.WindowReview(None,{'calendars':{}},'2024-07-01','2025-01-01')
            self.assertIsInstance(review.panels('missing'),str)

    def test_source_withdrawal_or_changed_bytes(self):
        token=hashlib.sha256(b'abc').hexdigest()
        with patch.object(window,'local_path') as target:
            target.return_value.read_bytes.return_value=b'abc'
            ref=dict(sha256=token,path='fixture')
            self.assertEqual(window.content(ref,[]),b'abc')
            with self.assertRaises(ValueError):window.content(ref,[token])
            target.return_value.read_bytes.return_value=b'def'
            with self.assertRaises(ValueError):window.content(ref,[])

    def test_opposite_order_without_third_source_and_clock_edges(self):
        # Local evening on the preceding day, compared against an explicit UTC instant.
        fixture=('2025-06-11','United States','Switzerland','0-4','2025-06-11T00:00:00+00:00','114')
        sheet=dict(url='item',teams=fixture[1:3],score='0-4',day='2025-06-10')
        evidence=dict(reports={'item':dict(url='item')})
        with (patch.object(window,'content',return_value=b''),patch.object(window.nt,'fixture_zones',return_value={}),
              patch.object(window.nt,'detail_fields',return_value={'labels':{}}),
              patch.object(window.nt,'historical_detail') as event):
            def check(clock,row=sheet):
                event.return_value=dict(kickoff='2025-06-10T'+clock+'-05:00',competition='114')
                return window.clock_match('match',fixture,row,evidence,[])
            self.assertTrue(check('19:30:00'))
            self.assertFalse(check('19:30:01'))
            self.assertFalse(check('19:00:00',dict(sheet,score='1-4')))
            self.assertFalse(check('19:00:00',dict(sheet,teams=fixture[1:3][::-1],score='4-0')))


class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.db=db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
        CREATE TABLE international_fact_evidence(match_id,player_id,evidence_id,field_name,claim_json,
              accepted,decision_reason);
        CREATE TABLE persistent_source_evidence(evidence_id,source_url,body_sha256);
        CREATE TABLE international_appearances(match_id,player_id,represented_team_key,participation_status,
              minutes,revision,metadata_json);
        """)
        self.token=hashlib.sha256(b'ledger').hexdigest()
        url='https://example.org/match'
        old=dict(match_id='m',player_id=4,represented_team_key='t',participation_status='STARTER',
                 minutes=None,revision=1)
        meta=json.dumps(dict(previous=old,source=dict(url=url,sha256=self.token)))
        reason='VERIFIED_PROVIDER_RECORD'
        claim=dict(old,revision=2,minutes=83,metadata_json=meta,verification_status=reason)
        db.execute("INSERT INTO persistent_source_evidence VALUES('x',?,?)",(url,self.token))
        db.execute("INSERT INTO international_appearances VALUES('m',4,'t','STARTER',83,2,?)",(meta,))
        db.execute("INSERT INTO international_fact_evidence VALUES('m',4,'x','lineup_and_minutes',?,2,?)",
                   (json.dumps(claim),reason))

    def test_repair_preserves_fact_and_is_idempotent(self):
        db=self.db
        before=db.execute('SELECT * FROM international_appearances').fetchall()
        self.assertEqual(len(repair_revision_flags(db,lambda _:b'ledger',[])[0]),1)
        self.assertEqual(db.execute('SELECT accepted FROM international_fact_evidence').fetchone(),(1,))
        self.assertEqual(before,db.execute('SELECT * FROM international_appearances').fetchall())
        self.assertEqual(repair_revision_flags(db,lambda _:b'ledger',[]),([],[]))

    def test_stale_withdrawn_changed_or_rejected(self):
        db=self.db
        self.assertFalse(repair_revision_flags(db,lambda _:b'ledger',[self.token])[0])
        self.assertFalse(repair_revision_flags(db,lambda _:b'different',[])[0])
        db.execute('UPDATE international_appearances SET minutes=82')
        self.assertFalse(repair_revision_flags(db,lambda _:b'ledger',[])[0])
        db.execute('UPDATE international_appearances SET minutes=83')
        db.execute('UPDATE international_fact_evidence SET accepted=0')
        self.assertEqual(repair_revision_flags(db,lambda _:b'ledger',[]),([],[]))
