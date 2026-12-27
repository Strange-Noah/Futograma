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
