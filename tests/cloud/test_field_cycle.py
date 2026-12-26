import hashlib
import json
from datetime import datetime,timezone
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from squad_pipeline.workload import dump, repository, gaps, sources, paths, reports, field_review
from squad_pipeline.workload.evidence import Evidence
from squad_pipeline.workload.offers import plan
from squad_pipeline.workload.resolve import decide
from squad_pipeline.workload.routing import Routes


class Cycle(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:');self.addCleanup(self.db.close)
        self.db.row_factory=sqlite3.Row
        self.db.executescript(repository.DDL+gaps.DDL)
        self.t=datetime(2026,12,27,tzinfo=timezone.utc)
        self.scope=SimpleNamespace(until=self.t,stamp=self.t.isoformat(),start='2026-07-01',end='2026-12-27')
        self.u='https://www.psg.fr/content/report/'
        self.client=SimpleNamespace(calls=0,budget=0,previous={})
        self.live=Evidence(self.db,self.scope,self.client,'local')
        self.flow=SimpleNamespace(dirty=set(),rechecked=set(),db=self.db,scope=self.scope,live=self.live,indices={},cursors=set(),
            history=set(),evaluated=set(),ledger=[],trace=[],reasons=defaultdict(set),raw_seen=set(),
            seen_profiles=set(),clubs={})
        self.live.targeted=lambda:iter(())
        self.add('a','participation',1)

    def add(self,uid,field,p):
        k=['CLUB','m',11,p]
        self.db.execute('insert or replace into wl_need values(?,?,?,?,?,?,?,?)',
            (uid,field,dump(k+[field]),'version'+uid,dump({dump(k):[[0],1]}),0,'?',self.scope.stamp))

    def test_cooldown_refresh_and_new_binding(self):
        self.flow.discover=lambda needs:[(self.u,'card','seen',needs),(self.u,'story','index',needs)]
        self.live.seen.add(self.u);self.flow.history.add(self.u)
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'body';p.write_bytes(b'x')
            h=hashlib.sha256(b'x').hexdigest()
            self.client.root=Path(td)
            r=dict(url=self.u,sha256=h,acquired_at=self.scope.stamp,path='body',http_status=200,status='SUCCESS')
            self.client.previous[self.u]=r
            self.assertEqual(len(paths.advance(self.flow)),1)
            self.flow.indices[self.u]=r
            for _ in range(2):self.assertEqual(paths.advance(self.flow),[])
            self.assertEqual(len(self.flow.ledger),2)
            self.add('b','management',2)
            paths.advance(self.flow)
            self.assertEqual([x[-1] for x in self.flow.ledger],[['a'],['a'],['b'],['b']])
            self.assertEqual(self.client.calls,0)
            self.live.routes.held.add(self.u)
            self.assertFalse(list(self.live.retained_versions(self.u)))
            self.live.routes.held.clear()
            r['acquired_at']='2027-01-01T00:00:00+00:00'
            self.assertFalse(list(self.live.retained_versions(self.u)))

    def test_alternative_after_unavailable_and_resume(self):
        self.flow.discover=lambda needs:[(self.u+i,'story','d',needs) for i in ('1','2','3')]
        def request(u,k):
            self.client.calls+=1;self.live.seen.add(u)
            if u.endswith('3'):return dict(sha256='body'),b'found'
        self.live.request=request
        self.client.budget=1
        self.assertEqual(paths.advance(self.flow),[])
        self.assertEqual(self.db.execute('select count(*) from wl_attempt').fetchone()[0],1)
        self.client.budget=3
        self.flow.history.clear();self.live.seen.clear()
        self.assertEqual(paths.advance(self.flow)[0][1],b'found')
        self.assertEqual(self.client.calls,3)
        self.assertEqual(paths.advance(self.flow),[])

    def test_six_clubs_and_sources(self):
        for c in range(1,7):
            for provider in ['Sky','FotMob']:
                a=sources.actor('Alex Blue','7','bench',str(c),0,sources.SUB)
                b=sources.actor('Alex Blue','7','unknown',str(c),None,'APPEARED')
                bad=sources.actor('Alex Blue','7','bench',str(c),0,sources.UNUSED)
                for rows in ([a,b],[b,a],[a,a,b]):
                    with self.assertRaises(ValueError):decide([a,bad])
                    self.assertEqual(decide([dict(x,provider=provider) for x in rows])[:2],(sources.SUB,0))
                self.assertEqual(decide([b])[:2],('APPEARED',None))
                self.assertEqual(decide([a,dict(a,reported=10)])[:2],(sources.SUB,None))

    def test_profile_explicit_role(self):
        d=dict(id=2,name='Tester')
        g=dict(teamId=1,teamName='T',opponentTeamId=3,opponentTeamName='B',isHomeTeam=True,
            homeScore=1,awayScore=0,id=4,leagueId=47,leagueName='Premier League',
            matchDate={'utcTime':self.scope.stamp},minutesPlayed=0,playedInMatch=True)
        for flag,expected in [({},'APPEARED'),({'subbedIn':True},sources.SUB),
                              ({'started':True,'subbedIn':True},'APPEARED')]:
            self.assertEqual(sources.personal(d,dict(g,**flag))['sides'][0][0]['state'],expected)

    def test_exact_unavailable(self):
        check=lambda s:field_review.availability(s,'Alex Grey','Brighton')
        for s in ['Alex Grey might miss Brighton','Alex Grey is not suspended for Brighton',
                  'Alex Grey was unavailable for City','Alex Grey returns for Brighton',
                  'Will Alex Grey miss Brighton?','Another Grey was unavailable for Brighton']:
            self.assertIsNone(check(s))
        self.assertTrue(check('Alex Grey was unavailable for Brighton'))

    def test_identity_with_independent_stable_peer(self):
        self.db.execute('create table verified_name_aliases(player_id,source_name)')
        self.db.execute("insert into verified_name_aliases values(1,'A Grey')")
        for c in range(1,7):
            reg=SimpleNamespace(db=self.db,members={(c,1):[dict(start='2026-07-01',end='2027-01-01')]},
                                 names={'agrey':{1}},sides=defaultdict(list))
            bridge=lambda team,peers:field_review.bridge(reg,team,'m','2026-11-01',dict(name='A Grey',shirt='7'),peers)
            self.assertEqual(bridge(c,[(1,'agrey','7')]),1)
            self.assertIsNone(bridge(c+1,[(1,'agrey','7')]))
            self.assertIsNone(bridge(c,[(1,'agrey','7'),(2,'agrey','8')]))
            self.assertIsNone(bridge(c,[(1,'agrey','7'),(2,'other','7')]))

    def test_wrong_and_held(self):
        r=Routes(self.db)
        f=dict(claim='claim',source={'url':self.u})
        for hold in [r.wrong,r.held]:
            hold.add(self.u)
            self.assertFalse(r.admissible(f))
            hold.clear()
        self.assertTrue(r.admissible(f))


    def test_same_body_refines_role_in_both_orders(self):
        from squad_pipeline.workload.update import select_actor_versions
        for states in [('APPEARED',sources.SUB),(sources.SUB,'APPEARED')]:
            items=[]
            for state in states:
                raw=dict(provider='FotMob',source=dict(url='same',sha256='one'),personal=True,native='match',claim=state)
                items.append((5,raw,sources.actor('Person',None,'unknown','1',14,state),0))
            self.assertEqual(decide(select_actor_versions(self.db,items))[:2],(sources.SUB,14))

    def test_corroborated_clock_or_open(self):
        from squad_pipeline.workload.settled_sheet import replay
        people=[dict(player_id=i,status=sources.START,role='starters',entry=None,exit=None) for i in range(11)]
        people[0]['exit']=dict(base=90,added=5)
        people.append(dict(player_id=11,status=sources.SUB,role='bench',entry=dict(base=90,added=5),exit=None))
        match=dict(players=people,complete_squad=True,complete_events=True,events=[dict(type='SUB',base=90)])
        facts={i:(v['status'],0 if i==11 else 90) for i,v in enumerate(people)}
        self.assertIsNone(replay(match,facts))
        self.assertIsNone(replay(match,facts,{1:90}))
        self.assertIsNone(replay(match,facts,{1:90,2:120}))
        self.assertEqual(replay(match,facts,{1:90,2:90})[0],90)
        self.assertEqual(replay(match,facts,{1:120,2:120})[0],120)
        match['events']*=2
        self.assertIsNone(replay(match,facts,{1:90,2:90}))

    def test_medical_dates_and_treatment_language(self):
        game=dict(home_id=5,local_date='2026-11-20',competition_id=53,metadata_json='{"away_team":"Nice"}')
        def parse(line,stamp='2026-11-19'):
            return field_review.medical_notice(dict(url='https://www.psg.fr/content/point-medical-avant-nice-ligue-1/'),
                'Le point médical avant Nice Football masculin • - Alex Grey '+line,stamp,game,5,'Alex Grey')
        self.assertTrue(parse('restera en soins ces prochains jours'))
        for line in ['a repris son entraînement','poursuit son protocole de soins','pourrait être absent',
                     'est forfait par précaution','est forfait sauf reprise']:
            self.assertIsNone(parse(line))
        for day in ['2026-11-18','2026-11-21']:self.assertIsNone(parse('est forfait',day))

    def test_national_level_and_calendar_rejection(self):
        from squad_pipeline.workload import representative as r
        self.assertTrue(r.family('UEFA Nations League Group 1','9806'))
        self.assertFalse(r.family('UEFA Youth League','9806'))
        self.assertFalse(r.family('UEFA Nations League','114'))
        self.db.execute('create table football_teams(team_key,display_name,team_type,level,verification_status)')
        for level in ('U21','SENIOR','U18'):
            self.db.execute("insert into football_teams values(?,?,'NATIONAL',?,'EVIDENCED_MATCH_PARTICIPANT')",(level,'One',level))
        self.assertEqual(r.senior(self.db),{'SENIOR':'One'})

    def test_six_clubs_preserve_both_sides(self):
        for order in (range(6),reversed(range(6))):
            needs={str(i):dict(first_seen='2026-12-01',field='participation',
                affected=dump({dump(['CLUB','game'+str(i//2),i,32]):[None,1]})) for i in order}
            requests=list(plan(needs,[('url','match','index',set(needs)),('url','match','index',set(needs)),
                              ('url','registered','second',set(needs))]))
            self.assertEqual(len(requests),1)
            self.assertEqual(len(requests[0][1]['keys']),6)
            self.assertEqual(set(requests[0][1]['bindings']),{'match','registered'})

    def test_country_aliases_do_not_mix_age_levels(self):
        from squad_pipeline.workload.representative import country
        for x,y in [('Turkey','Türkiye'),('Czech Republic','Czechia')]:
            self.assertEqual(country(x),country(y))
            self.assertNotEqual(country(x+' U21'),country(y))
            self.assertNotEqual(country(x+' Women'),country(y))
