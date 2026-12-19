import json
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ops.cloud import club_gap_review as gap, club_identity_review as identities
from squad_pipeline import club_calendar as audit


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
        create table matches(match_id,local_date);
        create table canonical_fixtures(match_id,home_key,away_key,domain);
        create table canonical_fixture_sources(provider_match_id,match_id,domain,provider);
        create table player_match_minutes(match_id,club_id,player_id,minutes,participation_status);
        create table live_sheets(match_id,club_id,payload_json);
        insert into canonical_fixtures values('m','club:9825','club:8456','CLUB');
        insert into canonical_fixture_sources values('1','m','CLUB','Sky');
        """)
        self.day='2026-11-01'
        self.pair=[audit.canon('Arsenal'),audit.canon('Manchester City')]
        self.season=dict(first='2026-07-01',as_of=self.day,requests=1,clubs={cid:dict(
            items=[['1',self.day,self.pair,'47','FT']],unverified_months=[]) for cid in ['9825','8456']})
        self.fixture=dict(fields=dict(match_status=dict(state='VERIFIED',value='COMPLETED'),
            kickoff=dict(value=self.day,state='VERIFIED')),competition_id='47',home_team='Arsenal',away_team='Manchester City')

    def result(self):
        with patch.object(audit,'metadata',return_value=self.fixture):
            return audit.compare(self.db,self.season)['by_club']

    def test_two_sides_without_queue(self):
        self.db.execute("insert into player_match_minutes values('m',9825,5,90,'STARTER')")
        results=self.result()
        self.assertEqual(results['9825']['counts'],{'UNVERIFIED_SHEET':1})
        self.assertEqual(results['8456']['counts'],{'ZERO':1})

    def test_partial_sheet_and_conflicting_clock(self):
        players=[dict(player_id=i,status='STARTER',derived_minutes=90) for i in range(11)]
        self.db.execute("insert into live_sheets values('m',9825,?)",(json.dumps(dict(players=players)),))
        self.db.executemany("insert into player_match_minutes values('m',9825,?,90,'STARTER')",[(i,) for i in range(10)])
        self.assertEqual(audit.roster(self.db,'m',9825),'PARTIAL')
        self.db.execute("insert into player_match_minutes values('m',9825,10,89,'STARTER')")
        self.assertEqual(audit.roster(self.db,'m',9825),'MINUTE_OR_STATUS_CONFLICT')

    def test_postponed_and_missing_month_are_not_missing_matches(self):
        self.fixture['fields']['match_status']['value']='POSTPONED'
        self.season['clubs']['8456']['items'][0][-1]='STATUS_PENDING'
        self.season['clubs']['9825']['unverified_months']=['2026-08']
        result=self.result()
        self.assertIsNone(result['9825']['denominator'])
        self.assertIsNone(result['8456']['denominator'])
        self.assertEqual(result['8456']['counts'],{'STATUS_PENDING':1})

    def test_unbound_not_a_confirmed_gap(self):
        self.db.execute('delete from canonical_fixture_sources')
        self.assertEqual(self.result()['9825']['counts'],{'UNBOUND':1})

    def test_missing_data_is_not_resolution(self):
        now=dict(by_club={'a':dict(unresolved={'x':'PARTIAL'},complete_keys=['y'])})
        audit.changes(now,dict(by_club={'a':dict(unresolved={'z':'ZERO','y':'PARTIAL'})}))
        row=now['by_club']['a']
        self.assertEqual((row['new_unresolved'],row['resolved'],row['no_longer_observed']),(['x'],['y'],['z']))

    def test_unverified_snapshot(self):
        self.assertEqual(audit.audit(None,{},self.season)['status'],'UNAVAILABLE')

    def test_replay_candidates_and_transfers(self):
        c=dict(kickoff=self.day,represented_team_provider_id='9825')
        scope={'1':[c],'2':[c],'3':[dict(c,represented_team_provider_id='8456')]}
        self.assertEqual(set(gap.shortlist(scope,9825,self.day)),{'1','2'})
        self.assertEqual(set(gap.shortlist(scope,8456,self.day)),{'3'})

    def test_digest_and_claim_conflicts(self):
        c=dict(player_provider_id='1',home={},away={},kickoff='',competition_key='1',url='u')
        second=dict(c,player_provider_id='2')
        with self.assertRaisesRegex(ValueError,'DISPUTED_HISTORY'):
            gap.verify([c,dict(second,home={'id':'3'})],1,{},None,None)
        with self.assertRaisesRegex(ValueError,'SOURCE_NOT_VERIFIED'):
            gap.verify([c,second],1,{},dict(status='SUCCESS',sha256='bad',url='u'),b'x')

    def test_same_name_needs_two_distinct_ids_and_birth_dates(self):
        def person(fid,dob):
            return SimpleNamespace(names=['Same Name'],birth_date=dob,provider_ids={'FotMob':fid})
        p=person('1','2000-05-06')
        self.assertFalse(identities.distinct(p,person('2',p.birth_date)))
        self.assertFalse(identities.distinct(p,person('1','2001-01-20')))
        self.assertTrue(identities.distinct(p,person('2','2001-01-20')))

    def test_exact_host_and_path(self):
        for url in ['https://www.uefa.com.invalid/uefachampionsleague/clubs/1--name/squad/',
                    'https://www.uefa.com/uefachampionsleague/clubs/1--name/squad/?next=elsewhere']:
            with self.assertRaises(ValueError):
                identities.directory_host(dict(adapter='uefa',namespace='UEFA',host='www.uefa.com',url=url))

    def test_cross_club_same_shirt_is_not_identity(self):
        sheet=dict(club_id=9825,players=[dict(shirt='1',role='GK')])
        with patch.object(identities,'lookup',return_value=1),patch.object(identities,'known',return_value=2):
            with self.assertRaisesRegex(ValueError,'EXISTING_PLAYER_LINK_REQUIRED'):
                identities.prepare(self.db,None,None,sheet,[dict(shirt='1',role='GK',provider_player_id='55')],self.day)

    def test_ambiguous_source_link(self):
        self.db.execute("insert into canonical_fixture_sources values('1','m2','CLUB','Sky')")
        self.assertEqual(self.result()['8456']['counts'],{'BINDING_CONFLICT':1})

    def test_cancelled_is_excluded_from_registered_finished(self):
        self.fixture['fields']['match_status']['value']='CANCELLED'
        self.season['clubs']['8456']['items']=[]
        self.assertFalse(self.result()['8456']['db_only_candidates'])

    def test_duplicate_slot_rejected(self):
        member=dict(shirt='7',role='MF',provider_player_id='1')
        c=dict(player_provider_id='1',home={},away={},kickoff='',competition_key='1',url='u',provider_match_id='8')
        src=dict(status='SUCCESS',sha256=__import__('hashlib').sha256(b'x').hexdigest(),url='u',response_timestamp='t')
        with patch.object(gap.cross,'parse_public_club_match',return_value={}),patch.object(
                gap.cross,'bind',return_value=[member,dict(member,provider_player_id='2')]):
            with self.assertRaisesRegex(ValueError,'AMBIGUOUS_SECONDARY_ROSTER'):
                gap.verify([c,dict(c,player_provider_id='2')],1,{},src,b'x')

    def test_real_snapshot_connection_supports_named_columns(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            path=Path(folder)/'copy.db'
            with sqlite3.connect(path) as out:
                self.db.backup(out)
            out.close()
            def meta(db,mid):
                row=db.execute('select * from canonical_fixtures where match_id=?',(mid,)).fetchone()
                self.assertEqual(dict(row)['match_id'],'m')
                return self.fixture
            with patch.object(audit,'metadata',side_effect=meta):
                result=audit.audit(path,{'status':'MEASURED'},self.season)
                self.assertEqual(result['by_club']['9825']['counts'],{'ZERO':1})

    def test_old_schedule_needs_status_verification(self):
        self.fixture['fields']['match_status']['value']='SCHEDULED'
        self.db.execute('delete from canonical_fixture_sources')
        result=self.result()['8456']
        self.assertEqual(result['counts'],{'UNBOUND':1})
        self.assertEqual(result['db_only_candidates'],{'m':'STATUS_PENDING'})
