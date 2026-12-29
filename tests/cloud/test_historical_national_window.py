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


class HistoricalReviewTests(unittest.TestCase):
    def test_legacy_and_structured_queue(self):
        from ops.cloud.historical_batch import pending_national_scope
        row=dict(remaining=0,missing=[],scope='a'*64)
        self.assertFalse(pending_national_scope(row))
        self.assertFalse(pending_national_scope('PASS / VERIFIED'))
        for value in ('PARTIAL: pending','NOT CHECKED',None,{},dict(row,remaining=1),
                      dict(row,remaining=False),dict(row,missing=['CALENDAR']),
                      dict(row,conflicts=['TEAM']),dict(row,scope='old')):
            self.assertTrue(pending_national_scope(value))

    def test_senior_qualifier_is_not_cup_final(self):
        match=dict(url='https://www.11v11.com/matches/alpha-v-beta-101/',
                   day='2024-12-22',teams=['Alpha','Beta'],score='2-0')
        fields=dict(headings=['Alpha v Beta, 22 December 2024'],
                    labels=dict(Competition=['African Nations Championship Zone West B – 2nd round 1st leg'],
                                Score=['2-0 to Alpha']))
        self.assertEqual(window.nt.detail_context(fields,match)[2],'OFFICIAL_COMPETITION:CAF_CHAN_QUALIFYING')
        fields['labels']['Competition']=['African Nations Championship Under 17']
        with self.assertRaises(ValueError):window.nt.detail_context(fields,match)

    def test_split_party_requires_proof_on_both_keys(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
          CREATE TABLE football_teams(team_key,display_name,team_type,level);
          INSERT INTO football_teams VALUES('a','South Korea','NATIONAL','SENIOR'),('b','Korea Republic','NATIONAL','SENIOR');
          CREATE TABLE international_matches(match_id,home_team_key,away_team_key,madrid_date);
          INSERT INTO international_matches VALUES('m','a','x','2025-10-01'),('n','x','b','2025-10-05');
          CREATE TABLE international_match_provider_ids(match_id,provider,provider_match_id,evidence_id);
          INSERT INTO international_match_provider_ids VALUES('m','11v11','1','e'),('n','11v11','2','f');
          CREATE TABLE international_appearances(match_id,represented_team_key,player_id,minutes);
          INSERT INTO international_appearances VALUES('m','a',7,65),('n','b',7,40);
          CREATE TABLE international_fact_evidence(match_id,player_id,accepted);
          INSERT INTO international_fact_evidence VALUES('m',7,1),('n',7,1);
        """)
        rows=[dict(day='2025-10-01',teams=['Korea Republic','X'],url='item-1/'),
              dict(day='2025-10-05',teams=['X','Korea Republic'],url='item-2/')]
        def check():
            return window.nt.calendar_keys(db,'Korea Republic',rows,'2025-07-01','2026-01-01')
        self.assertEqual(check(),{'a','b'})
        db.execute("UPDATE international_fact_evidence SET accepted=0 WHERE match_id='m'")
        self.assertFalse(check())
        db.execute('UPDATE international_fact_evidence SET accepted=1')
        db.execute("DELETE FROM international_match_provider_ids WHERE provider_match_id='1'")
        self.assertFalse(check())

    def test_matching_positive_blocks_listing_search(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        class Books:
            owners={'one-12':{'7'}}
            links={('7','a'):{('one-12','m','t'),('one-12','n','s')}}
        db.executescript("""
          CREATE TABLE football_teams(team_key,display_name,team_type,level);
          INSERT INTO football_teams VALUES('a','Alpha','NATIONAL','SENIOR'),('b','Beta','NATIONAL','SENIOR');
          CREATE TABLE international_matches(match_id,home_team_key,away_team_key,madrid_date,score,kickoff_utc,competition_key);
        """)
        with patch('ops.cloud.historical_workload.engine.resume',return_value=[]):
            review=window.WindowReview(db,{},'2025-01-01','2025-07-01',Books())
        sheet=[('one-12','Test One','LISTED')]
        review.cache['alpha']=(['proof'],[(dict(day='2025-03-02'),'u',sheet)])
        self.assertTrue(review.search(7,['Test One'],'alpha')['listings'])
        for role in ('SUBSTITUTE_USED','STARTER','UNRESOLVED_SUBSTITUTIONS'):
            sheet[0]=('one-12','Test One',role)
            self.assertIsNone(review.search(7,['Test One'],'alpha'))
        sheet[0]=('one-12','Test One','LISTED')
        review.withdrawn.add('s')
        self.assertIsNone(review.search(7,['Test One'],'alpha'))

    def test_date_repair_rejects_overlap(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
          CREATE TABLE football_teams(team_key,display_name,level);
          INSERT INTO football_teams VALUES('a','Alpha','SENIOR'),('b','Beta','SENIOR');
          CREATE TABLE international_matches(match_id,home_team_key,away_team_key,madrid_date,score,kickoff_utc,competition_key,match_state,metadata_json);
          INSERT INTO international_matches VALUES('nt_sky_header:1','a','b','2025-06-03','0-0','2025-06-03T22:00:00+00:00','cup','FINISHED','{}');
          INSERT INTO international_matches VALUES('dup','a','b','2025-06-04','0-0','2025-06-03T22:00:00+00:00','cup','FINISHED','{}');
          CREATE TABLE international_match_provider_ids(match_id,provider,provider_match_id);
        """)
        ev=dict(provider='11v11',native='3',level='SENIOR',day='2025-06-04',
                kickoff='2025-06-03T22:00:00+00:00',teams=['Alpha','Beta'],score='0-0',
                competition='cup',source=dict(url='https://www.11v11.com/matches/alpha-beta-3/',sha256='a'*64))
        repair=window.nt.repair_match_date
        with self.assertRaisesRegex(ValueError,'DATE_COLLISION'):repair(db,'nt_sky_header:1',ev)
        db.execute("DELETE FROM international_matches WHERE match_id='dup'")
        with self.assertRaisesRegex(ValueError,'DATE_PAIR'):repair(db,'nt_sky_header:1',dict(ev,teams=ev['teams'][::-1]))
        with patch.object(window.nt,'evidence',return_value='raw'):
            repair(db,'nt_sky_header:1',ev)
        self.assertEqual(db.execute('SELECT madrid_date FROM international_matches').fetchone()[0],'2025-06-04')

    def test_country_code_scoped_to_national_fixture(self):
        from ops.cloud.historical_secondary import senior_label
        self.assertTrue(senior_label('chinapr',dict(displayName='China',abbreviation='CHN')))
        self.assertFalse(senior_label('chinapr',dict(displayName='China')))
        self.assertFalse(senior_label('chinapr',dict(displayName='Taiwan',abbreviation='CHN')))
        self.assertFalse(senior_label('chinapr',dict(displayName='China',abbreviation='TPE')))

    def test_alias_proof_survives_independent_json_replay(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
          CREATE TABLE football_teams(team_key,display_name,team_type,level);
          INSERT INTO football_teams VALUES('a','Alpha','NATIONAL','SENIOR');
        """)
        class Books:
            owners={'one-12':{'7'}}
            links={('7','a'):{('one-12','match-2','second'),('one-12','match-1','first')}}
        with patch('ops.cloud.historical_workload.engine.resume',return_value=[]):
            review=window.WindowReview(db,{},'2025-01-01','2025-07-01',Books())
        stored=json.loads(json.dumps(review.anchor('one-12','alpha')))
        self.assertEqual(stored,['7',[['match-1','first'],['match-2','second']]])
        self.assertEqual(review.anchor('one-12','alpha'),stored)
        self.assertIsNone(review.anchor('one-12','alpha','match-1'))
