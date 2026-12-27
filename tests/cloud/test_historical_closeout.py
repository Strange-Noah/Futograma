import sqlite3
import unittest
from ops.cloud.historical_workload import completion, online, routes
from ops.cloud.historical_closeout import disposition


def probe(key, route='caps', target='scope:x', **changes):
    row = dict(key=key, route=route, state='OPEN', explore=True, questions=[],
               targets={target:dict(primary=False, minutes=0, probability=0)},
               cost=[1,2], url='https://www.11v11.com/'+key)
    return dict(row, **changes)


def past():
    return dict(history={str(i):[dict(run=str(i), at=str(i), route='caps')]
                         for i in range(2)}, runs={str(i):dict(first=0, requests=1,
                         statuses={'CAPTURED':1}) for i in range(2)})


class CloseoutTests(unittest.TestCase):
    def test_stop_is_not_absence_or_deletion(self):
        item=probe('a')
        plan=dict(items=[item])
        self.assertEqual(online.planned(plan,past(),12),[])
        self.assertEqual(item['state'],'OPEN')
        for edit in [dict(first=10),dict(statuses={'UNAVAILABLE':1})]:
            ledger=past()
            ledger['runs']['1'].update(edit)
            self.assertEqual(len(online.planned(plan,ledger,12)),1)

    def test_protect_delayed_and_targeted_routes(self):
        for row in [probe('a',focus=['scope:x']),probe('b',state='NEW_VERSION'),
                    probe('c','directory'),probe('d',target='event'),
                    probe('e',questions=['management:player']),
                    probe('f',backtrack=[dict(target='scope:x')])]:
            self.assertFalse(online.control([row],past())['held'])
        row=probe('d','directory',deferred=['scope:x'])
        self.assertEqual(online.control([row],past())['held'],['d'])

    def test_native_and_mapping_are_distinct(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE verified_identity_links(player_id,provider,provider_player_id)')
        db.execute("INSERT INTO verified_identity_links VALUES(9,'Official','abc')")
        row=dict(player='9',reason='IDENTITY_REQUIRED',key='q')
        completion.assignment_evidence(db,[[row]])
        self.assertEqual(row['reason'],'CROSS_PROVIDER_LINK_REQUIRED')
        self.assertEqual(row['mapping'],'UNLINKED')
        work=completion.evidence_routes(row,[],{},[])
        self.assertEqual(work['next_step'],'CHECK_DATED_REGISTRATION')
        self.assertFalse(work['usable'])

    def test_ambiguous_fixture_not_closed(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
        CREATE TABLE canonical_fixture_sources(domain,provider,provider_match_id,match_id);
        CREATE TABLE matches(match_id,local_date,result,metadata_json,match_state,home_id,away_id);
        INSERT INTO canonical_fixture_sources VALUES('CLUB','PSG','42','one');
        INSERT INTO matches VALUES('one','2026-01-02','2 - 0','{"home_team":"A","away_team":"B"}','COMPLETED',1,2);
        """)
        gap=dict(unit='1:y',day='2026-01-02',names=['A','B'],score='2-0',
                 source=dict(url='https://www.psg.fr/x',id='42'))
        views={'1:y':{'p':dict(included=[['2026-01-02','C','one',20,'SUBSTITUTE_USED']])}}
        for change in [dict(names=['B','A']),dict(day='2026-02-02'),dict(score='1-1'),
                       dict(source=dict(url='https://example.org',id='42'))]:
            self.assertFalse(completion.reconcile_official(db,[dict(gap,**change)],views)[0])
        self.assertEqual(len(completion.reconcile_official(db,[gap],views)[0]),1)
        views['1:y']['p']['included']=[]
        self.assertFalse(completion.reconcile_official(db,[gap],views)[0])

    def test_duplicate_is_a_hint_only(self):
        claim=dict(teams=['France','Spain'],day='2025-03-01',score='1-1')
        by_day={('france','spain'):[(claim['day'],'m','1-1')]}
        people=[(claim['day'],'N','m',80,'STARTER')]
        self.assertTrue(routes.possible_duplicate(claim,by_day,{},people))
        by_day[('france','spain')].append((claim['day'],'m2','1-1'))
        self.assertFalse(routes.possible_duplicate(claim,by_day,{},people))

    def test_pending_does_not_certify(self):
        r=dict(state='SOURCE_WORK_REQUIRED',player='p',interval=['2026-01-01','2026-01-02'],
               canonical='m',domain='CLUB',trigger='R4')
        self.assertEqual(disposition(r,{}),'POPULATION_MISMATCH')
        group={'p':dict(included=[],periods=[['2026-01-01','2026-02-01','FIRST_TEAM']])}
        self.assertEqual(disposition(r,group),'MATCHDAY_EVIDENCE')
        self.assertEqual(disposition(dict(r,state='CONFLICT'),group),'CONFLICT')
