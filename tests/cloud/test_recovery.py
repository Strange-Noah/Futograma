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
        original=dict(url='https://example.org/report',sha256=hashlib.sha256(b'old').hexdigest(),
                      response_timestamp='2026-11-01T00:00:00Z')
        t=dict(provider='Sky',url=original['url'],candidate_json='{}',evidence_json=json.dumps(dict(source=original)))
        source=dict(url=t['url'],sha256=hashlib.sha256(b'new').hexdigest(),http_status=200,status='SUCCESS',
                    transport_mode='REAL_HTTP',response_timestamp='2026-11-02T00:00:00Z')
        with patch.object(sr,'sky_detail'):
            found=sr.evidence(db,t,{t['url']:(source,b'new')})
        self.assertEqual(found[0]['revalidated_version_of'],original['sha256'])
        sr.retain(db,*found)
        self.assertEqual(json.loads(t['evidence_json'])['source']['sha256'],original['sha256'])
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

    def test_association_allows_only_omission_of_confirmed_unused_subs(self):
        from squad_pipeline import club_duplicate as du
        people=[dict(shirt=i,role='starters' if i<12 else 'bench',status='STARTER' if i<12 else 'UNUSED_SUBSTITUTE',
                     derived_minutes=90 if i<12 else 0,player_id=i,name='Test Player '+str(i)) for i in range(1,14)]
        left=dict(players=people[:-1],complete_events=True,complete_squad=True,club_id=42)
        right=dict(left,players=people)
        omissions=[]
        with patch.object(du,'lookup',lambda db,c,p:p['player_id']):
            with self.assertRaises(ValueError):du.compare_players(None,42,left,right)
            self.assertEqual(du.compare_players(None,42,left,right,association=omissions),12)
            self.assertEqual(omissions,[('13','bench')])
            people[-1].update(status='SUBSTITUTE_USED',derived_minutes=1)
            with self.assertRaises(ValueError):du.compare_players(None,42,left,right,association=[])

    def test_calendar_dependency_change(self):
        row=['10','2026-09-01',['one','two'],'1','STATUS_PENDING']
        team={'items':[row],'details':{}}
        stored={'1':{'10':[row[:4],dict(status='FT',sha256='old')]}}
        team['details']['10']=dict(sha256='new')
        sr.replay_calendar(dict(clubs={'1':team}),stored)
        self.assertEqual(row[-1],'STATUS_PENDING')
        team['details'].clear()
        sr.replay_calendar(dict(clubs={'1':team}),stored)
        self.assertEqual(row[-1],'FT')

    def test_provider_scoped_cup(self):
        self.assertEqual(sr.directory_competition(dict(name='Coppa Italia',leagueId=141)),'137')
        self.assertEqual(sr.directory_competition(dict(name='Coupe de France',leagueId=134)),'141')
        with self.assertRaises(ValueError):
            sr.directory_competition(dict(name='Other',leagueId=141))

    def test_directory_alias_needs_exact_id(self):
        self.assertTrue(sr.directory_team(dict(id=9789,name='Dortmund'),'Borussia Dortmund'))
        self.assertFalse(sr.directory_team(dict(id=999,name='Dortmund'),'Borussia Dortmund'))
        self.assertFalse(sr.directory_team(dict(id=9789,name='Dortmund'),'Other'))

    def test_retained_source_does_not_change_minutes_or_drop_a_played_zero(self):
        db=sqlite3.connect(':memory:')
        db.execute('create table player_match_minutes(player_id,participation_status,minutes,club_id,match_id)')
        players=[dict(shirt=i,role='starters',status='STARTER',derived_minutes=90) for i in range(1,12)]
        players.append(dict(shirt=12,role='bench',status='SUBSTITUTE_USED',derived_minutes=0))
        sheet=dict(complete_events=True,complete_squad=True,provider='Sky',players=players)
        for z in players:
            db.execute('insert into player_match_minutes values(?,?,?,1,2)',(z['shirt'],z['status'],z['derived_minutes'] or 1))
        with patch.object(sr,'resolved',side_effect=lambda db,c,z,d,*scope:z['shirt']):
            self.assertEqual(sr.check_workload(db,1,2,sheet,'')[11][-2:], [1,0])
            players[-1]['derived_minutes']=10
            with self.assertRaisesRegex(ValueError,'CLOCK'):
                sr.check_workload(db,1,2,sheet,'')
            players[-1]['derived_minutes']=0
            db.execute("insert into player_match_minutes values(13,'SUBSTITUTE_USED',0,1,2)")
            with self.assertRaisesRegex(ValueError,'OMITTED_ACTIVE'):
                sr.check_workload(db,1,2,sheet,'')
            players[-1]['status']='UNUSED_SUBSTITUTE'
            with self.assertRaisesRegex(ValueError,'PARTICIPATION'):
                sr.check_workload(db,1,2,sheet,'')

    def test_register_expansion_requires_unique_legal_name_and_prior_slot(self):
        db=sqlite3.connect(':memory:')
        db.execute('create table validation_player_aliases(provider_key,player_id,identity_json)')
        p=dict(player_id=-1,provider_key='sky:1:ajones',name='A Jones',role='bench',shirt=22,status='SUBSTITUTE_USED')
        z=dict(p,provider_key='sky-name:1:alexjones',name='Alex Jones')
        doc=json.dumps(dict(names=['A Jones','Alex Lee Jones'],
            method='UNIQUE_KNOWN_NAME_TOKENS_IN_LEGAL_SENIOR_REGISTER;NOT_JERSEY'))
        for k in [p['provider_key'],'pl-registered:1:abc']:
            db.execute('insert into validation_player_aliases values(?,-1,?)',(k,doc))
        self.assertEqual(sr.registered_slot(db,1,p,z)['pid'],-1)
        for other in [dict(z,shirt=21),dict(z,name='Andy Jones'),dict(z,status='UNUSED_SUBSTITUTE')]:
            self.assertIsNone(sr.registered_slot(db,1,p,other))
        db.execute("insert into validation_player_aliases values('pl-registered:1:def',-2,?)",(doc,))
        self.assertIsNone(sr.registered_slot(db,1,p,z))

    def test_final_clock_requires_live_substitution_and_explicit_bench(self):
        people=[dict(playerId=str(i),shirtNumber=i,position='Defender' if i<=11 else 'Substitute',
                     substitution=[],stat=[dict(type='minsPlayed',value=str(m))] if m else
                     [dict(type='formationPlace',value='0')]) for i,m in enumerate([60]+[90]*10+[30,0],1)]
        team=dict(contestantId='c',player=people)
        swap=dict(contestantId='c',playerOnId='12',playerOffId='1',periodId=2,timeMin=60)
        summary=sr.official_clock(team,[swap])
        self.assertEqual(summary['12'][1:],('SUBSTITUTE_USED',30))
        self.assertEqual(summary['13'][1:],('UNUSED_SUBSTITUTE',0))
        with self.assertRaises(ValueError):sr.official_clock(team,[swap,swap])
        with self.assertRaises(ValueError):sr.official_clock(team,[])
        people[-1]['stat']=[]
        with self.assertRaises(ValueError):sr.official_clock(team,[swap])

    def test_ambiguous_embedded_feed_is_rejected(self):
        with self.assertRaises(ValueError):
            sr.match_feed(b'{"matchInfo":{},"matchInfo":{}}')

    def test_dismissal_not_a_second_substitute(self):
        from squad_pipeline.live_parse import _attach_dismissal
        p=dict(name='Test Player',provider_key='u',role='bench',shirt='7')
        marker=dict(p,shirt='')
        enter=dict(type='sub-on',provider_key='u',clock=dict(base=44))
        red=dict(type='red-card',provider_key='u',clock=dict(base=71))
        for extra,e in [(dict(marker,shirt='9'),red),(dict(marker,name='Another Player'),red),
                        (marker,dict(red,type='yellow-card')),(marker,dict(red,clock=dict(base=43)))]:
            players=[p,extra]
            self.assertFalse(_attach_dismissal(players,[enter,e],extra,[e]))
            self.assertEqual(len(players),2)
        players=[p,marker]
        events=[enter,red]
        self.assertTrue(_attach_dismissal(players,events,marker,[red]))
        self.assertEqual(players,[p])
        self.assertEqual(events,[enter,red])
