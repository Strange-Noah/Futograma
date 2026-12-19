import sqlite3
import json
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from ops.cloud import club_history_supply as supply, club_bound_identity as identity
from squad_pipeline import club_calendar as calendar


class EvidenceChecks(unittest.TestCase):
    def test_only_real_profile_routes(self):
        test=supply.history_link
        self.assertTrue(test({'url':'https://www.fotmob.com/players/17'}))
        self.assertFalse(test({'url':'https://www.fotmob.com/matches/17'}))
        self.assertFalse(test({'url':'https://www.fotmob.com.invalid/players/17'}))

    def test_history_union_keeps_independent_conflict(self):
        row=dict(provider_match_id='3',player_provider_id='8',home={'id':'5'})
        self.assertEqual(supply.combine({'3':[row]},{'3':[row]}),{'3':[row]})
        self.assertEqual(len(supply.combine({'3':[row]},{'3':[dict(row,home={'id':'6'})]})['3']),2)

    def test_verified_only_when_kickoff_and_order_are_unique(self):
        scope=['2026-08-23','47',['home','away']]
        reg={'a':['COMPLETE',*scope]}
        dates={'a':'2026-08-23T14:00:00+00:00'}
        check=calendar.verified_calendar_match
        self.assertEqual(check(reg,*scope,'15:00',dates),'a')
        self.assertIsNone(check(reg,*scope,'14:00',dates))
        self.assertIsNone(check(reg,*scope[:2],list(reversed(scope[2])),'15:00',dates))
        reg['b']=reg['a']
        self.assertIsNone(check(reg,*scope,'15:00',dict(dates,b=dates['a'])))

    def test_same_kit_different_native_person(self):
        player=dict(name='Some Name',role='starters',shirt='1',status='STARTER',derived_minutes=90)
        other=dict(name='Some Name',role='starters',shirt='1',participation_status='STARTER',minutes=90,provider_player_id='7')
        with patch.object(identity,'known',return_value=7),patch.object(identity,'lookup',return_value=8):
            proof,issues=identity.prepare_bound(None,1,'2026-11-01',[player],[other],[])
        self.assertFalse(proof)
        self.assertEqual(issues[0][1],'PLAYER_LINK_CONFLICT')

    def test_unrelated_alias_refused(self):
        with patch.object(identity,'roster_identity',return_value=[]):
            with self.assertRaisesRegex(ValueError,'INDEPENDENT_DOB'):
                identity.certified_alias(None,1,1,'1',dict(name='Same Name'),dict(name='Different'), '2026-08-01',[])

    def test_transferred_player_refused(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE verified_identity_links(player_id,provider,provider_player_id,evidence_json);
            CREATE TABLE player_affiliations(player_id,club_id,start_date,end_date,verification_status);
            INSERT INTO player_affiliations VALUES(1,2,'2026-08-01',null,'VERIFIED');""")
        cert=dict(identity_status='VERIFIED',identity_proof=[{}],source_record=dict(
            provider_ids={'FotMob':'100'},source_sha256='f'*64,official_clubs=['1']))
        db.execute('insert into verified_identity_links values(?,?,?,?)',(1,'FotMob','100',json.dumps(cert)))
        with self.assertRaisesRegex(ValueError,'TRANSFER'):
            identity.roster_identity(db,1,1,'100','2026-08-23')

    def test_digest_named_archive_requires_full_two_suffixes(self):
        from pathlib import Path
        from hashlib import sha256
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            work=Path(folder)
            item=work/('retained-'+sha256(b'x').hexdigest()+'.tar.gz')
            item.write_bytes(b'x')
            source=dict(paired=dict(requests=3))
            self.assertEqual(supply.retained(None,None,work,[],source),(item,'PAIRED_ARCHIVE'))
            item.write_bytes(b'y')
            self.assertIsNone(supply.retained(None,None,work,[],source)[0])

    def test_signatures_need_unique_bidirectional_clocks(self):
        def sample(i,mins):
            players=[dict(name='Name '+chr(65+k),status='STARTER',derived_minutes=mins if k==0 else 90) for k in range(11)]
            right=[dict(provider_player_id=str(k+1),participation_status='STARTER',minutes=p['derived_minutes']) for k,p in enumerate(players)]
            return identity.observations(1,'2026-11-0'+str(i),players,right,[
                dict(player_provider_id='1',represented_team_provider_id='1')],str(i),'b'+str(i))
        def check(items):
            return identity.independent_pattern(1,dict(name='Name A'),'1','2026-11-01',items)
        items=[sample(1,90),sample(2,30),sample(3,45)]
        self.assertTrue(check(items))
        self.assertFalse(check(items[:2]))
        self.assertFalse(check(items+[dict(items[-1],primary='different')]))
        self.assertFalse(check([sample(i,90) for i in range(1,4)]))
        items[1]['right'][0][2]=31
        self.assertFalse(check(items))

    def test_original_reader_never_spends_other_archive_budget(self):
        client=SimpleNamespace(calls=0,budget=65)
        self.assertIsNone(supply.original_reader(client,None,False)({}))
        client.calls=62
        self.assertIsNone(supply.original_reader(client,None,True)({}))
        self.assertEqual(client.calls,62)

    def test_no_binding_on_ambiguous_fixture_or_missing_task(self):
        from ops.cloud import club_side_review as side
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""create table canonical_fixture_sources(provider,match_id,domain,provider_match_id);
            create table match_retry_queue(provider,provider_match_id,club_id);
            insert into canonical_fixture_sources values('Sky','m','CLUB','1');""")
        with self.assertRaisesRegex(ValueError,'NO_UNIQUE_ORIGINAL_TASK'):
            side.primary(db,'m',1,{})
        db.execute("insert into canonical_fixture_sources values('Sky','m','CLUB','2')")
        with self.assertRaisesRegex(ValueError,'AMBIGUOUS_PRIMARY'):
            side.primary(db,'m',1,{})

    def test_directory_spelling_requires_unique_ordered_utc_instant(self):
        day='2026-08-16'
        row=['ZERO',day,'207',['lens','other']]
        dates={'x':day+'T18:45:00+00:00','y':day+'T18:45:00+00:00'}
        def match(t='19:45',pair=('rclens','other'),reg=None):
            return calendar.verified_calendar_match(reg or {'x':row},day,'207',list(pair),t,dates)
        self.assertEqual(match(),'x')
        self.assertIsNone(match('18:45'))
        self.assertIsNone(match(pair=('other','rclens')))
        self.assertIsNone(match(pair=('lensb','other')))
        self.assertIsNone(match(reg={'x':row,'y':row}))

    def test_registered_day_before_materialization(self):
        from ops.cloud.club_side_review import registered_on
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""create table matches(match_id,local_date);
            create table canonical_fixtures(match_id,domain,home_key,away_key);
            create table canonical_field_values(match_id,field,value_json);
            insert into canonical_fixtures values('a','CLUB','opponent','club:42'),
                ('b','CLUB','club:42','opponent'),('c','CLUB','club:421','opponent');
            insert into matches values('b','2026-09-14'),('c','2026-09-13');""")
        db.execute("insert into canonical_field_values values(?,?,?)",
                   ('a','kickoff',json.dumps('2026-09-13T13:00:00+00:00')))
        self.assertEqual(registered_on(db,42,'2026-09-13'),{'a'})
        db.execute("update matches set local_date='2026-09-13' where match_id='b'")
        self.assertEqual(registered_on(db,42,'2026-09-13'),{'a','b'})
        self.assertFalse(registered_on(db,42,'2026-09-14'))

    def test_calendar_confirmation_requires_exact_header_and_provider_scope(self):
        from hashlib import sha256
        url='https://www.skysports.com/football/alpha-vs-beta/teams/123'
        item=dict(url=url,catalog_provider_id='123',catalog_home='alpha',catalog_away='beta',
                  catalog_competition='French Ligue 1',date='2026-10-17')
        def verify(status='4',label='French Ligue 1',day='17',team='Beta',loc=url):
            raw=f"""<div class="sdc-site-match-header" data-status="{status}">
              <span class="sdc-site-match-header__detail-fixture">Alpha vs Beta. {label}.</span>
              <span class="sdc-site-match-header__detail-time">4:00pm, Saturday {day} October 2026</span>
              <span class="sdc-site-match-header__team-name-block-target">Alpha</span>
              <span class="sdc-site-match-header__team-name-block-target">{team}</span>
              <span class="sdc-site-match-header__team-score-block">1</span>
              <span class="sdc-site-match-header__team-score-block">0</span></div>""".encode()
            rec=dict(url=loc,status='SUCCESS',sha256=sha256(raw).hexdigest())
            return calendar.checked_result(item,rec,raw)
        self.assertEqual(verify()['status'],'FT')
        self.assertEqual(verify(day='18')['status'],'DISPUTED')
        for kw in (dict(status='1'),dict(label='French Ligue 2'),dict(team='Different'),dict(loc=url+'4')):
            with self.assertRaises(ValueError):verify(**kw)

    def test_calendar_rotates_failures_after_catalogs_and_keeps_daily_cap(self):
        from datetime import date
        client=SimpleNamespace(calls=63,budget=65)
        calls=[]
        def fetch(url,*args,**kwargs):
            calls.append(url[-1])
            client.calls+=1
            raise OSError()
        client.fetch=fetch
        rows=[[str(i),'2026-10-10',['a','b'],'53','STATUS_PENDING'] for i in range(1,7)]
        entries={v[0]:dict(url='https://www.skysports.com/football/a-b/teams/'+v[0],
                           catalog_competition='Ligue 1') for v in rows}
        def run(prior):
            clubs={'a':dict(requests=0,times={},items=rows)}
            calendar.confirm_pending(client,clubs,{'a':entries},date(2026,10,11),prior)
            return clubs
        prev=run({})
        self.assertEqual(calls,['1','2'])
        client.calls=0
        run(prev)
        self.assertEqual(calls,list('123456'))
        self.assertTrue(all(v[-1]=='STATUS_PENDING' for v in rows))

    def test_calendar_reuses_verified_entries_only_while_inputs_agree(self):
        from datetime import date
        client=SimpleNamespace(calls=0,budget=5,fetch=lambda *a,**k:({},b''))
        def run(prior,clock):
            clubs={'a':dict(requests=0,times={'9':clock},items=[['9','2026-10-10',['a','b'],'53','STATUS_PENDING']])}
            entries={'9':dict(url='https://www.skysports.com/football/a-b/teams/9',catalog_competition='Ligue 1')}
            calendar.confirm_pending(client,clubs,{'a':entries},date(2026,10,11),prior)
            return clubs
        result=dict(status='FT',sha256='f'*64,kickoff='2026-10-10T14:00:00+00:00')
        with patch.object(calendar,'checked_result',return_value=result) as check:
            prior=run({},'15:00')
            self.assertEqual(run(prior,'15:00')['a']['items'][0][-1],'FT')
            run(prior,'16:00')
            self.assertEqual(check.call_count,2)

    def test_calendar_preserves_disputed_day_when_other_rows_rotate(self):
        from datetime import date
        client=SimpleNamespace(calls=0,budget=2,fetch=lambda *a,**k:({},b''))
        entries={'9':dict(url='https://www.skysports.com/football/a-b/teams/9',catalog_competition='Ligue 1')}
        def run(prior,day):
            clubs={'a':dict(requests=0,times={'9':'15:00'},items=[['9',day,['a','b'],'53','STATUS_PENDING']])}
            calendar.confirm_pending(client,clubs,{'a':entries},date(2026,10,12),prior)
            return clubs
        result=dict(status='DISPUTED',sha256='a'*64,kickoff='2026-10-11T14:00:00+00:00')
        with patch.object(calendar,'checked_result',return_value=result) as check:
            prior=run({},'2026-10-10')
            client.budget=0
            self.assertEqual(run(prior,'2026-10-10')['a']['items'][0][-1],'DISPUTED')
            self.assertEqual(run(prior,'2026-10-11')['a']['items'][0][-1],'STATUS_PENDING')
            self.assertEqual(check.call_count,1)
