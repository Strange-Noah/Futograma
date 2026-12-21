import unittest
from ops.cloud.club_reconciliation import bind,counterpart,exact_support


class RetainedScope(unittest.TestCase):
    def test_player_scope(self):
        x=dict(name='Éric Test',role='bench',shirt=8)
        other=dict(x,name='Eric Test',shirt='8')
        self.assertEqual(counterpart(x,[other]),other)
        for rows in ([other,other],[dict(other,shirt=7)],[dict(other,name='E Test')],[dict(other,role='starters')]):
            with self.assertRaises(ValueError):
                counterpart(x,rows)

    def test_no_cross_fixture(self):
        f=dict(home_id=1,away_id=2,competition_id=7,score='2-1',kickoff='2026-02-01T20:00:00Z')
        c=dict(home=dict(id='1'),away=dict(id='2'),provider_match_id='3')
        m=dict(competition_key='7',score='2 - 1',provider_match_id='3',kickoff_utc=f['kickoff'],
               sheets=[dict(side='home',provider_team_id='1',complete_squad=True,players=[])])
        self.assertEqual(bind(f,dict(club_id=1),c,m),[])
        for changes in [dict(score='1-2'),dict(competition_key='8'),dict(provider_match_id='8'),dict(kickoff_utc='2026-02-01T21:00:00Z')]:
            with self.assertRaises(ValueError):
                bind(f,dict(club_id=1),c,dict(m,**changes))

    def test_no_ambiguous_provider_bridge(self):
        p=dict(name='Eric Test',shirt='23',role='bench',status='UNUSED')
        one=(dict(p,shirt=''),42,'digest')
        self.assertEqual(exact_support(p,{'url':one}),one)
        self.assertIsNone(exact_support(dict(p,name='Eric'),{'url':one}))
        for links in ({'a':one,'b':one},{'a':(dict(p,shirt='24'),42,'digest')}):
            with self.assertRaises(ValueError):
                exact_support(p,links)

    def test_visible_slots(self):
        from ops.cloud.production_report import schedule_check
        r=dict(id=2,head_branch='main',event='schedule',created_at='2026-12-03T08:31:00Z')
        self.assertEqual(schedule_check(r,[r])['state'],'NO_COMPARABLE_SLOT')
        old=dict(r,id=1,created_at='2026-12-01T09:00:00Z',conclusion='failure')
        self.assertEqual(schedule_check(r,[r,old])['missing_visible_slots'],1)
        old.update(created_at='2026-12-02T08:00:00Z')
        self.assertEqual(schedule_check(r,[r,old])['state'],'OBSERVED')

    def test_short_label_requires_two_stable_ids(self):
        from ops.cloud.club_reconciliation import prior_support
        p=dict(name='Eric Doe',role='bench',shirt='22',status='UNUSED')
        q=dict(p,name='Eric')
        cert=(q,12,'digest')
        for pid,expected in [(12,cert),(13,None)]:
            self.assertEqual(prior_support(None,1,p,q,(pid,),{'url':cert},None),expected)
        self.assertIsNone(prior_support(None,1,dict(p,shirt='23'),q,(12,),{'url':cert},None))

    def test_short_display_needs_independent_official_proof(self):
        import sqlite3
        from ops.cloud.club_reconciliation import official_slot
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('''CREATE TABLE squad_observations(club_id,player_id,shirt_number,source_name);
          INSERT INTO squad_observations VALUES(1,2,'8','Eric Test');
          CREATE TABLE verified_identity_links(player_id,provider,evidence_json);''')
        self.assertIsNone(official_slot(db,1,dict(name='Test',shirt='8'),dict(name='Eric Test'),(2,)))

    def test_candidate_discovery_is_not_proof(self):
        from ops.cloud.club_reconciliation import official_candidates
        from squad_pipeline.identity_pipeline import Record, Candidate, resolve
        club=Record('https://official.example/roster','a'*64,'row','Official',['Eric Example'],authority='OFFICIAL',official_clubs=['10'],birth_date='2000-01-01')
        other=Record('https://provider.example/player','b'*64,'profile','FotMob',['Eric Example'],official_clubs=['12'],raw_fields={'career_clubs':['10']},birth_date='2000-01-02')
        self.assertEqual(official_candidates([club],'Eric Example'),[club])
        target=Candidate(7,club.names,[club])
        self.assertNotEqual(resolve(other,[target])['identity_status'],'VERIFIED')
        other.birth_date=club.birth_date
        self.assertEqual(resolve(other,[target])['identity_proof'][0]['method'],'INDEPENDENT_DOB_NAME_DOCUMENTED_CAREER_ASSOCIATION')
        other.raw_fields['career_clubs']=[]
        self.assertNotEqual(resolve(other,[target])['identity_status'],'VERIFIED')

    def test_biography_binds_only_identity_to_exact_prior_player(self):
        from ops.cloud.club_reconciliation import biography
        from squad_pipeline.identity_pipeline import Record
        from unittest.mock import Mock, patch
        db=Mock()
        db.execute.return_value=[(7,)]
        record=Record('https://official.example/player','a'*64,'row','UEFA',['Eric Example'],authority='OFFICIAL',official_clubs=['10'],birth_date='2000-01-01',raw_fields={'profile_url':'https://official.example/player'},provider_ids={'UEFA':'43'})
        fm=Record('https://provider.example/player','b'*64,'profile','FotMob',['Eric Example'],official_clubs=['12'],raw_fields={'career_clubs':['10']},birth_date='2000-01-01',provider_ids={'FotMob':'45'})
        player=dict(name='Eric Example',shirt=8,role='bench')
        def fetch(kind,key,parser):
            return [fm if kind=='fotmob' else record]
        with patch('squad_pipeline.identity_pipeline.persist_verified_alias') as apply:
            biography(db,10,player,dict(player,provider_player_id='45'),fetch,'2026-12-15')
            apply.assert_called_once()
            self.assertEqual(int(apply.call_args.args[2]['player_id']),7)
            fm.raw_fields['career_clubs']=[]
            with self.assertRaises(ValueError):
                biography(db,10,player,dict(player,provider_player_id='45'),fetch,'2026-12-15')

    def test_bounded_source_timeout(self):
        from squad_pipeline.live_sources import Client
        self.assertEqual(Client('test').timeout,18)
        self.assertEqual(Client('test',timeout=45).timeout,45)
        for n in (0,46,None,False):
            with self.assertRaises(ValueError):
                Client('test',timeout=n)

    def test_missing_prior_shirt_requires_affiliation_and_uniqueness(self):
        import sqlite3,json
        from ops.cloud.club_reconciliation import academy_anchor
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('''CREATE TABLE players(player_id,display_name);
          CREATE TABLE squad_observations(player_id,club_id,shirt_number,role);
          CREATE TABLE roster_verification_dossiers(player_id,club_id,payload_json);
          CREATE TABLE verified_identity_links(player_id);
          INSERT INTO players VALUES(1,'Eric Test');
          INSERT INTO squad_observations VALUES(1,2,NULL,'bench');''')
        p=dict(name='Eric Test',role='bench',shirt='8')
        self.assertIsNone(academy_anchor(db,2,p))
        dossier=dict(player_id='1',club_id=2,name=p['name'],academy_affiliation_status='VERIFIED_LEGACY_ACADEMY_ASSOCIATION',
                     academy_legacy_sources=[[dict(url='https://official.example/academy',sha256='a'*64,status='SUCCESS')]])
        db.execute('INSERT INTO roster_verification_dossiers VALUES(1,2,?)',(json.dumps(dossier),))
        self.assertEqual(academy_anchor(db,2,p),(1,'a'*64))
        self.assertIsNone(academy_anchor(db,3,p))
        db.execute("UPDATE squad_observations SET shirt_number='9'")
        self.assertIsNone(academy_anchor(db,2,p))
        db.execute("UPDATE squad_observations SET shirt_number=NULL")
        db.execute("INSERT INTO players VALUES(3,'Eric Test')")
        self.assertIsNone(academy_anchor(db,2,p))


class CrosscheckLifetime(unittest.TestCase):
    def test_rebuild_verified_bridge_without_promoting_the_name(self):
        import json,sqlite3
        from squad_pipeline import managed_roster as mr
        from squad_pipeline.identity_registry import resolve_club_player
        db=sqlite3.connect(':memory:')
        db.row_factory=sqlite3.Row
        self.addCleanup(db.close)
        mr.migrate(db)
        db.executescript("""
            create table matches(match_id,local_date);
            insert into matches values('m','2026-10-02');
            create table live_sheets(club_id,match_id,provider,version_sha,payload_json);
            create table verified_identity_links(provider,provider_player_id,player_id);
            insert into verified_identity_links values('FotMob','20',2);
            create table verified_name_aliases(player_id,source_name,evidence_json);
        """)
        mr.add_event(db,1,2,'FIRST_TEAM',None,'2026-10-01',['verified'],'test')
        db.commit()
        person=dict(name='Other Spelling',provider_key='sky-name:1:otherspelling',role='bench',shirt='7')
        bound=dict(person,original_provider_key=person['provider_key'],player_id=2,provider_key='fotmob:20')
        def save(scope):
            b=dict(original=person['provider_key'],verified='fotmob:20',player_id=2,role='bench',shirt='7',
                   support_sha256='a'*64,locator='slot',scope=scope)
            src=dict(provider='Sky',url='https://www.skysports.com/teams/1',sha256='b'*64,
                     match_crosscheck=dict(bindings=[b],source=dict(provider='FotMob',sha256='c'*64)))
            payload=dict(club_id=1,provider='Sky',match_id='m',players=[bound],source=src)
            db.execute("insert into live_sheets values(1,'m','Sky',?,?)",('b'*64,json.dumps(payload)))
        def hit(mid,provider='Sky',shirt='7'):
            return resolve_club_player(db,1,'2026-10-03',provider,dict(person,shirt=shirt),match_id=mid)[0]
        save('MATCH_ONLY')
        self.assertEqual(hit('m'),2)
        self.assertIsNone(hit('n'))
        self.assertIsNone(hit('m',shirt='9'))
        db.rollback()
        self.assertIsNone(hit('m'))
        save('DATED_TENURE')
        db.commit()
        self.assertEqual(hit('n',shirt='9'),2)
        self.assertIsNone(hit('n','Torlytics'))
        mr.add_event(db,1,2,'TRANSFERRED_OUT','2026-10-03','2026-10-03',['verified'],'test')
        self.assertIsNone(hit('n'))
        self.assertEqual(db.execute('select count(*) from verified_name_aliases').fetchone()[0],0)

    def test_corroboration_also_uses_successful_provider_without_retry(self):
        import sqlite3,json
        from unittest.mock import patch
        from ops.cloud import club_reconciliation as cr
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.executescript("""
           create table matches(match_id,local_date);
           insert into matches values('m','2026-10-02');
           create table live_sheets(club_id,match_id,provider,version_sha,payload_json);
           create table verified_identity_links(provider,provider_player_id,player_id);
           insert into verified_identity_links values('Torlytics','https://torlytics.de/spieler/person',20);
        """)
        fixture=dict(match_date='2026-10-02',kickoff='2026-10-02T17:00:00Z',score='1-0',competition_id=2,
                     home_id=1,away_id=2)
        digest='d'*64
        person=dict(name='Test Player',provider_key='https://torlytics.de/spieler/person',
                    role='starters',status='STARTER',shirt='6',derived_minutes=90)
        src=dict(url='https://torlytics.de/spiel/one',sha256=digest,provider='Torlytics')
        side=dict(club_id=1,provider='Torlytics',match_id='m',source=src,complete_squad=True,complete_events=True,
                  players=[person])
        db.execute("insert into live_sheets values(1,'m','Torlytics',?,?)",(digest,json.dumps(side)))
        with patch.object(cr,'torly_detail',return_value=(fixture,[side])):
            links=cr.corroboration(db,[],{digest:(src,'body')},[],fixture,1)
            self.assertEqual(links[person['provider_key']][1:],(20,digest))
            self.assertEqual(cr.corroboration(db,[],{digest:(src,'body')},[],dict(fixture,score='1-1'),1),{})

    def test_legacy_detail_requires_existing_fact_and_dated_membership(self):
        import sqlite3,json
        from ops.cloud.season_recovery import retained_actor
        from squad_pipeline import managed_roster as mr
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        mr.migrate(db)
        db.executescript("""
            create table matches(match_id,local_date);
            insert into matches values('other','2026-10-18');
            create table live_sheets(club_id,match_id,provider,version_sha,payload_json);
            create table verified_identity_links(provider,provider_player_id,player_id);
            insert into verified_identity_links values('FotMob','20',2);
        """)
        mr.add_event(db,1,2,'FIRST_TEAM',None,'2026-10-01',['verified'],'test')
        p=dict(name='First Second',provider_key='sky-name:1:firstsecond')
        old=dict(p,player_id=2,provider_key='fotmob:20',original_provider_key=p['provider_key'])
        s=dict(club_id=1,provider='Sky',source=dict(sha256='1'*64),complete_squad=True,
               complete_events=True,players=[old])
        db.execute("insert into live_sheets values(1,'other','Sky',?,?)",('1'*64,json.dumps(s)))
        def candidate(facts):
            return retained_actor(db,1,'target',p,'2026-10-11',facts)
        self.assertEqual(candidate({2:('STARTER',90)}),(2,'1'*64))
        self.assertIsNone(candidate({}))
        mr.add_event(db,1,2,'LOAN_OUT','2026-10-15','2026-10-15',['verified'],'test')
        self.assertIsNone(candidate({2:('STARTER',90)}))
