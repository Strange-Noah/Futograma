import unittest,sqlite3,json
from unittest.mock import patch
from squad_pipeline.workload.routing import Routes
from squad_pipeline.workload.dimensions import sheet,Audit
from squad_pipeline.workload.gaps import migrate
from squad_pipeline.workload.repository import DDL
from squad_pipeline.workload.evidence import Evidence

class Cases(unittest.TestCase):
    def setUp(self):
        db=self.db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.executescript(DDL)
        migrate(db)
        db.executescript("""
            create table match_retry_queue(url,state,escalation_status,last_error,provider,failure_classification,provider_match_id);
            create table international_acquisition_queue(url,state);
        """)

    def test_local_only_sky(self):
        db=self.db
        u='https://www.skysports.com/football/a-v-b/teams/77'
        err='IdentityError:NEW_SOURCE_IDENTITY_UNRESOLVED:Test One:NEW_SOURCE_PLAYER_REQUIRES_REAL_STABLE_PROVIDER_KEY'
        db.execute("insert into match_retry_queue values(?,'QUARANTINED','REQUIRES_REVIEW',?,'Sky','ROSTER_IDENTITY_CONFLICT','77')",(u,err))
        f=dict(claim='c',provider='Sky',source=dict(url=u),final=True,sides=[[dict(name='Test One'),dict(name='Test Two')],[]])
        db.execute("insert into wl_response values('r',?,'d','t','x','v')",(u,))
        db.execute("insert into wl_claim values('c','r','sheet',?)",(json.dumps(f),))
        db.execute("insert into wl_binding values('c','CLUB','m','Sky','77')")
        rules=Routes(db)
        self.assertIn(u,rules.network)
        self.assertEqual(rules.reuse('m'),{u})
        self.assertTrue(rules.admissible(f))
        self.assertFalse(rules.admissible(dict(f,claim='unbound')))
        self.assertEqual([rules.protected(f,r) for r in f['sides'][0]],[True,False])
        db.execute("insert into international_acquisition_queue values(?,'MANUAL')",(u,))
        self.assertFalse(Routes(db).admissible(f))
        self.assertFalse(Routes(db).reuse('m'))

    def test_route_history(self):
        rec=dict(url='https://www.fotmob.com/matches/a/xyz#1',id='r',sha256='h',acquired_at='1')
        g=dict(matchId=2,homeTeam=dict(id=3),awayTeam=dict(id=4))
        with patch('squad_pipeline.workload.routing.payload',return_value=dict(general=g)):
            Routes(self.db).observe(rec,'')
        e=Evidence(self.db,None,None,'archive')
        with patch.object(e,'request') as send:
            for kind in ('national_match','match_detail','due_detail'):e.route(rec['url'],kind)
            send.assert_not_called()
            e.route(rec['url'].replace('xyz','new'),'match_detail')
            send.assert_called_once()
        self.db.execute("insert into wl_detail values('r2',?,'h2','2','1','1','[]','1','',1)",(rec['url'],))
        self.assertNotIn(rec['url'],Routes(self.db).network)

    def test_clock_and_participation(self):
        side=[dict(role='starters',events=[]) for i in range(11)]
        side[2]['events']=[('red',103)]
        side.append(dict(role='bench',events=[('red',21)]))
        self.assertEqual(sheet(side,120),(103,))
        self.assertIsNone(sheet(side,90))
        side[1]['events']=[('out',90)]
        self.assertIsNone(sheet(side,120))
        side.append(dict(role='bench',events=[('in',90)]))
        self.assertEqual(sheet(side,120),(103,))
        a=Audit.__new__(Audit)
        a.lengths={'m':{120}}
        a.sheets={('m',1):[side,side]}
        a.review={('m',1):{4}}
        a.cohorts={}
        r=a.compare(1,{'m':'day'},{('m',2):('STARTER',None),('m',3):('STARTER',90)},
            [('m','3','pending',90)],{'4':{'pending':['m']}})['m']
        self.assertEqual(r['expected'],1303)
        self.assertIsNone(r['difference'])
        self.assertEqual((r['pending'],r['missing_regular'],r['unknown_minutes']),(90,['4'],['2']))

    def test_quarantined_legacy_parser_needs_independent_proof(self):
        db=self.db
        db.executescript("""
            ALTER TABLE international_acquisition_queue ADD COLUMN entity_type;
            ALTER TABLE international_acquisition_queue ADD COLUMN provider;
            ALTER TABLE international_acquisition_queue ADD COLUMN failure_classification;
            ALTER TABLE international_acquisition_queue ADD COLUMN provider_entity_id;
            ALTER TABLE international_acquisition_queue ADD COLUMN player_id;
        """)
        url='https://www.fotmob.com/players/9'
        db.execute("""INSERT INTO international_acquisition_queue VALUES(?,'QUARANTINED',
                    'PLAYER_HISTORY','FotMob','PARSER_OR_SCHEMA_REGRESSION','9',18)""",(url,))
        self.assertNotIn(url,Routes(db).history)
        db.execute("insert into wl_response values('r',?,'h','t','x','v')",(url+'/slug',))
        db.execute("insert into wl_progress values('profile:18','t','h')")
        ev=Evidence(db,None,None,'archive')
        with patch.object(ev,'request') as send:
            ev.route(url,'due_detail')
            send.assert_not_called()
            ev.route(url,'player_history')
            send.assert_called_once()
        db.execute("insert into match_retry_queue(url,state) values(?,'MANUAL')",(url,))
        self.assertNotIn(url,Routes(db).history)

    def test_same_sheet_hold_includes_alternative_spelling(self):
        db=self.db
        u='https://www.skysports.com/football/r-v-s/teams/88'
        db.executescript("""
            alter table match_retry_queue add column club_id;
            create table squad_observations(club_id,source_name,player_id);
            insert into squad_observations values(8,'First Example',9),(8,'Second Example',9);
        """)
        err='IdentityError:NEW_SOURCE_IDENTITY_UNRESOLVED:First Example:NEW_SOURCE_PLAYER_REQUIRES_REAL_STABLE_PROVIDER_KEY'
        db.execute("insert into match_retry_queue values(?,'QUARANTINED','REQUIRES_REVIEW',?,'Sky','ROSTER_IDENTITY_CONFLICT','88',8)",(u,err))
        f=dict(claim='c',provider='Sky',source=dict(url=u),final=True,sides=[[dict(name='Second Example'),dict(name='Independent')],[]])
        db.execute("insert into wl_response values('r',?,'d','t','x','v')",(u,))
        db.execute("insert into wl_claim values('c','r','sheet',?)",(json.dumps(f),))
        db.execute("insert into wl_binding values('c','CLUB','m','Sky','88')")
        rules=Routes(db)
        self.assertEqual([rules.protected(f,r) for r in f['sides'][0]],[True,False])
