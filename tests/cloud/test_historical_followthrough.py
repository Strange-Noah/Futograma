"""Independent acceptance cases for discovery, handoff and fixture labels."""
import sqlite3
import unittest

from ops.cloud import historical_national as nt
from ops.cloud.historical_workload import demand, facts, online


class BindingTests(unittest.TestCase):
    def setUp(self):
        db = self.db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE football_teams(team_key,level,team_type);
            INSERT INTO football_teams VALUES ('a','SENIOR','NATIONAL'),('b','SENIOR','NATIONAL');
            CREATE TABLE international_matches(match_id,home_team_key,away_team_key,
                madrid_date,kickoff_utc,score,duration_minutes,competition_key,match_state);
            INSERT INTO international_matches VALUES ('m','a','b','2025-11-12',
                '2025-11-12T17:00:00Z','2 - 1',90,'114','COMPLETED');
            CREATE TABLE international_match_provider_ids(match_id,provider,evidence_id);
            INSERT INTO international_match_provider_ids VALUES ('m','FotMob','source');
        """)
        self.event = dict(day='2025-11-12',kickoff='2025-11-12T19:30:00+02:00',
                          score='2-1',duration=90,provider='11v11',level='SENIOR',
                          competition='INTERNATIONAL_FRIENDLY')
        self.diff = dict(match='m',fields=['competition_key'],incoming_keys=['a','b'],
                         existing_keys=['a','b'],existing_competition='114',
                         incoming_competition=self.event['competition'])

    def test_time_inclusive_and_unknown(self):
        row = self.db.execute('SELECT * FROM international_matches').fetchone()
        nt.check_fixture_columns(row,['a','b'],self.event,True)
        for stamp in ['2025-11-12T17:30:00.001Z','2025-11-12T16:29:59Z','2025-11-12T17:00:00']:
            with self.assertRaises(ValueError):
                nt.check_fixture_columns(row,['a','b'],dict(self.event,kickoff=stamp),True)
        with self.assertRaisesRegex(ValueError,'PHYSICAL'):
            nt.check_fixture_columns(row,['b','a'],self.event,True)

    def test_local_label_uses_evidence_and_all_columns(self):
        self.assertEqual(facts.occurrence_label(self.db,self.diff,self.event),'114')
        self.assertFalse(nt.competition_agrees('114',self.event))
        for change in [dict(level='U21'),dict(provider='other'),dict(day='2025-11-13'),
                       dict(duration=120),dict(kickoff=None),dict(kickoff='2025-11-12T18:00:00Z'),
                       dict(competition='OFFICIAL_COMPETITION:AFCON')]:
            self.assertIsNone(facts.occurrence_label(self.db,self.diff,dict(self.event,**change)))
        for change in [dict(incoming_keys=['b','a']),dict(fields=['competition_key','score'])]:
            self.assertIsNone(facts.occurrence_label(self.db,dict(self.diff,**change),self.event))
        with self.assertRaisesRegex(ValueError,'PHYSICAL'):
            facts.occurrence_label(self.db,self.diff,dict(self.event,score='1-2'))
        self.db.execute('UPDATE international_match_provider_ids SET evidence_id=NULL')
        self.assertIsNone(facts.occurrence_label(self.db,self.diff,self.event))

    def test_named_cup_keeps_source_and_existing_class(self):
        label = 'INTERNATIONAL_FRIENDLY'
        cup = 'OFFICIAL_COMPETITION:KIRIN_CHALLENGE_CUP'
        self.db.execute('UPDATE international_matches SET competition_key=?',(label,))
        info = dict(self.diff,existing_competition=label,incoming_competition=cup)
        event = dict(self.event,competition=cup)
        self.assertIsNone(facts.occurrence_label(self.db,info,event))
        self.db.execute("UPDATE international_match_provider_ids SET provider='Sky'")
        self.assertEqual(facts.occurrence_label(self.db,info,event),label)
        self.assertEqual(event['competition'],cup)
        self.assertFalse(nt.competition_agrees(label,event))


class ExplorationTests(unittest.TestCase):
    def offer(self,key,route,value,calls=0):
        return dict(key=key,url='https://www.11v11.com/'+key,cost=[1,1],state='OPEN',
                    route=route,explore=route!='eleven',basis=dict(calls=calls),
                    targets={key:dict(minutes=value,probability=1,primary=False)})

    def test_probe_rotation_converts_reports_and_keeps_independent_sources(self):
        pool = [self.offer('d1','directory',90,4),self.offer('d2','directory',80,4),
                self.offer('c','caps',21),self.offer('e','eleven',45)]
        for offers in [pool,pool[::-1]]:
            chosen=online.choose(offers,12)
            self.assertEqual([r['key'] for r in chosen],['e','c','d1','d2'])
        for change in [dict(state='RESTRICTED'),dict(cost=[99,99])]:
            offers=pool[:2]+[dict(pool[2],**change)]+pool[3:]
            self.assertEqual([r['key'] for r in online.choose(offers,12)],['e','d1','d2'])
        overlap=dict(pool[2],targets={'d1':pool[2]['targets']['c']})
        result=online.choose([pool[0],overlap],12)
        self.assertEqual([r['marginal'] for r in result],[['d1']])
        self.assertEqual(online.choose(pool,1)[0]['key'],'e')

    def test_archived_downstream_win_survives_task_change(self):
        attempts={k:dict(explore=True,route='directory',url=k,status='CAPTURED',
                         marginal=['q'],target_versions={'q':'v'}) for k in ['d1','d2']}
        attempts['e']=dict(url='e',directory='d1',sha256='t')
        state=dict(attempts=attempts,books={'previous':dict(credited={'p':True},
                                      origin={'p':dict(sources=['t'])})})
        self.assertEqual(online.exploration_cooldown(state),set())
        state['books']['previous']['credited'].clear()
        self.assertEqual(online.exploration_cooldown(state),{('directory','q','v')})

    def test_player_table_is_a_lead_only(self):
        slug='/matches/france-v-denmark-02-may-2025-123456/'
        raw=('<tr><td>31</td><td>02 May 2025</td><td><a href="'+slug+
             '">France v Denmark</a></td><td>1 - 2</td><td>Sub</td></tr>').encode()
        self.assertEqual(demand.cap_fields(raw,'Denmark')['links'],[
            dict(day='2025-05-02',teams=['France','Denmark'],score='1-2',provider='11v11',
                 url='https://www.11v11.com'+slug)])
        self.assertEqual(demand.cap_fields(raw,'Poland')['links'],[])
        for bad in [raw.replace(b'02 May',b'03 May'),raw.replace(b'1 - 2',b'?'),
                    raw.replace(b'/matches/',b'https://example.org/matches/'),
                    raw.replace(b'Sub',b'0-0')]:
            self.assertEqual(demand.cap_fields(bad,'Denmark')['links'],[])
