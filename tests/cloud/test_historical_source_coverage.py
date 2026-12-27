"""Contract checks against fixed inputs, without source requests."""
import sqlite3
import unittest

from ops.cloud.historical_workload import coverage,online
from ops.cloud.historical_promotion import minute_status


class SourceCoverage(unittest.TestCase):
    def offer(self,key,focused):
        return dict(key=key,route='team' if focused else 'directory',explore=True,
                    url='https://www.example.org/'+key,cost=[1,3],state='OPEN',
                    focus=[key] if focused else [],older=[key] if focused else [],
                    targets={key:dict(minutes=1 if focused else 90,primary=False,
                                      probability=.0001 if focused else 1)})

    def test_rotation_not_estimated_minutes(self):
        pages=[self.offer(prefix+str(i),prefix=='g') for prefix in 'bg' for i in range(8)]
        blocked=[dict(self.offer(state,True),state=state)
                 for state in ('BACKOFF','USED','HELD','RESTRICTED','EXHAUSTED','EXPLORATION_PAUSE')]
        for group in [pages,pages[::-1]]:
            queue=group+blocked
            scheduled=[]
            for size in (6,6,4):
                one=online.choose(queue,12)
                keys={x['key'] for x in one}
                self.assertEqual(len(keys),size)
                self.assertEqual([x['key'][0] for x in one],list('gb'*(size//2)))
                scheduled.extend(keys)
                queue=[x for x in queue if x['key'] not in keys]
            self.assertCountEqual(scheduled,[p['key'] for p in pages])
            self.assertEqual(online.choose(queue,12),[])
        self.assertEqual(len(online.choose(pages[:8],12)),6)
        self.assertEqual(len(online.choose(pages,12,requests=4)),3)
        self.assertEqual(len(online.choose(pages,12,seconds=10)),2)

    def test_fresh_before_deferred_and_no_probe_price_floor(self):
        late=dict(self.offer('g',True),deferred=['g'])
        late['targets']['g'].update(probability=0,minutes=0)
        fresh=self.offer('b',False)
        self.assertEqual([r['key'] for r in online.choose([late,fresh],2)],['b','g'])
        self.assertEqual(online.choose([late],1)[0]['lane'],'gap')
        self.assertFalse(online.choose([dict(late,explore=False)],1))

    def test_anchor_attribution_follows_evidence_even_after_handoff(self):
        report=dict(url='original',route='club',sha256='r',status='CAPTURED',explore=True,
                    marginal=['gap'],target_versions={'gap':'v'})
        profile=dict(url='profile',route='profile',player='8',sha256='p',status='CAPTURED')
        other=dict(report,url='other',sha256='s')
        owners={'r':report,'p':profile,'s':other}
        facts={'g':['1:unit','8','2025-03-02','C','one',24,'SUBSTITUTE_USED'],
               'h':['1:unit','8','2025-03-06','C','two',74,'STARTER']}
        spans=[[[1,8,'2025-03-02','2025-03-03','p'],['one','r','sub']],
               [[1,8,'2025-03-06','2025-03-07','p'],['two','p','history',['one','r','sub']]]]
        credit=dict(credited=facts,origin={k:dict(sources=['p']) for k in facts},
                    yields={'club':{},'profile':{}})
        ledger=dict(attempts=owners,books={'earlier':credit},yields={'club':{},'profile':{}})
        def check(rows,total):
            ledger['profile_parents']=online.profile_parents(rows,facts,owners)
            online.route_yield(ledger,owners)
            self.assertEqual(ledger['yields']['profile']['minutes'],98)
            self.assertEqual(ledger['yields']['club']['minutes'],0)
            self.assertEqual(ledger['yields']['club']['downstream'],total)
        check(spans,98)
        check(spans,98)
        self.assertFalse(online.exploration_cooldown(ledger))
        check(spans[:1],24)
        check(spans+[[spans[0][0],['one','s','other']]],74)
        check([],0)
        self.assertEqual(online.exploration_cooldown(ledger),{('club','gap','v')})
        profile['player']='9'
        check(spans,0)

    def test_youth_shortfall_is_scoped_and_reopens(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
          CREATE TABLE football_teams(team_key,team_type,level);
          CREATE TABLE international_matches(match_id,home_team_key,away_team_key);
          INSERT INTO football_teams VALUES('home','NATIONAL','U19'),('away','NATIONAL','U19');
          INSERT INTO international_matches VALUES('match','home','away');
        """)
        player=dict(included=[['2025-03-04','N','match',None,'STARTER']],
                    missing_minutes=[['N','match','STARTER']],stages={'match':'MINUTES'})
        people={'11':player}
        log=dict(attempts={'q':dict(route='sky',status='CAPTURED',sha256='s',marginal=['k'])})
        panel=dict(status='PARSED',sha256='s',match='match')
        packets={'s':dict(output=dict(panels=[panel]))}
        def blockers(state='NEED_NEW_EVIDENCE',removed=()):
            cases=coverage.minute_reviews(db,{'u':people},{('11','N','match'):'k'},{'u'},log,packets,removed)
            result=minute_status(people,'u',dict(coverage=dict(minute_reviews=cases,resolution={'k':state})))
            self.assertEqual(result['missing_minutes'],1)
            self.assertIsNone(player['included'][0][3])
            return result['blocking_minutes']
        self.assertEqual(blockers(),0)
        self.assertEqual(blockers('ELIGIBLE'),1)
        self.assertEqual(blockers(removed=['s']),1)
        panel['status']='AGE_BINDING'
        self.assertEqual(blockers(),1)
        panel['status']='PARSED'
        player['clock_review']=[dict(match='match',accepted=False)]
        self.assertEqual(blockers(),1)
        player['clock_review']=[]
        db.execute("UPDATE football_teams SET level='SENIOR' WHERE team_key='away'")
        self.assertEqual(blockers(),1)
        db.execute("UPDATE football_teams SET level='SENIOR'")
        self.assertEqual(blockers(),1)

    def test_observed_bounds_are_not_a_complete_calendar(self):
        from ops.cloud.historical_workload.discovery import calendar_ranges,window_status
        row={'url':'team1','day':'2026-03-01'}
        r=calendar_ranges({'a':[row,dict(row,day='2026-04-02')],'b':[row]})
        self.assertEqual(r,{'team1':('2026-03-01','2026-04-02')})
        self.assertEqual(window_status(None,'2026-04-02'),'NO_DATED_ROWS')
        self.assertEqual(window_status(r['team1'],'2025-03-01'),'OUTSIDE_WINDOW')
        self.assertEqual(window_status(r['team1'],'2026-04-03'),'OUTSIDE_WINDOW')
        self.assertEqual(window_status(r['team1'],'2026-03-05'),'IN_RANGE_ONLY')

    def test_scoped_venue_spellings_and_conflicting_zone(self):
        from ops.cloud.historical_workload.collect import detail_zones
        def lookup(label,zones=None):
            return detail_zones(dict(labels={'Venue':[label]}),zones or {})
        self.assertEqual(lookup('Stadion Śląski, Chorzow'),{'Chorzow':'Europe/Warsaw'})
        self.assertEqual(lookup('Saputo Stadium, Montreal'),{'Montreal':'America/Toronto'})
        self.assertEqual(lookup('St Jakob Park, Basel'),{'Basel':'Europe/Zurich'})
        self.assertFalse(lookup('Other Stadium, Chorzów'))
        label="Grand Stade d'Al Hoceima, Al Hoceima"
        self.assertEqual(lookup(label),{'Al Hoceima':'Africa/Casablanca'})
        self.assertFalse(lookup('Other Stadium, Al Hoceima'))
        self.assertIsNone(lookup(label,{'Al Hoceima':'UTC'})['Al Hoceima'])
        self.assertIsNone(lookup('Saputo Stadium, Montréal',{'Montréal':'Europe/Paris'})['Montréal'])

    def test_personal_calendar_must_have_one_owner_and_a_live_anchor(self):
        from types import SimpleNamespace
        source=dict(source='11v11',player='9',side='Example',sha256='s',outcome='EXISTING',
                    unambiguous=True,location='/players/test-person-1234/')
        index={('g','national-a'):[source]}
        fields=SimpleNamespace(paths={'s':True})
        self.assertEqual(set(coverage.player_links(index,fields)),{('9','national-a')})
        self.assertFalse(coverage.player_links(index,SimpleNamespace(paths={})))
        index['h','national-a']=[dict(source,player='7')]
        self.assertFalse(coverage.player_links(index,fields))

    def test_participation_without_role_does_not_override_clock_tolerance(self):
        from ops.cloud.historical_workload.facts import promote
        import json
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
        CREATE TABLE international_appearances(match_id,player_id,represented_team_key,participation_status,minutes);
        INSERT INTO international_appearances VALUES('m',9,'a','PLAYED_ROLE_UNKNOWN',84);
        """)
        def report(team,role,minutes):
            proof=dict(url='https://www.example.org/m',sha256='e',provider='11v11')
            return promote(db,'m',9,team,'2026-01-01',role,minutes,proof)
        self.assertEqual(report('a','STARTER',89),'RECONCILED')
        verdict=json.loads(db.execute('SELECT payload_json FROM minute_policy_decisions').fetchone()[0])
        self.assertEqual(verdict['minutes'],84)
        self.assertEqual([x['observed_status']for x in verdict['observations']],['PLAYED_ROLE_UNKNOWN','STARTER'])
        self.assertEqual(report('a','STARTER',90),'CONFLICT')
        self.assertEqual(report('b','STARTER',84),'CONFLICT')
        self.assertEqual(report('a','UNUSED_SUBSTITUTE',0),'CONFLICT')
        self.assertEqual(db.execute('SELECT participation_status,minutes FROM international_appearances').fetchone(),
                         ('PLAYED_ROLE_UNKNOWN',84))
        db.execute("UPDATE international_appearances SET participation_status='STARTER'")
        self.assertEqual(report('a','SUBSTITUTE_USED',84),'CONFLICT')
