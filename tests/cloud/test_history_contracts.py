"""Regressions reduced to public competition attributes and synthetic identities."""
import unittest
from ops.cloud.historical_queue import Queue, task, Result, resume, eligible

class HistoricalContracts(unittest.TestCase):
    def test_no_charge_before_transport(self):
        for status,reason in [('RETRY','RATE_LIMITED'),('BLOCKED','ACCESS_RESTRICTED'),('DEFERRED','REQUEST_BUDGET')]:
            with self.subTest(reason=reason):
                job=task('DISCOVER_SOURCE','url',['same'])
                job['attempts']=1
                q=Queue()
                q.run(lambda:[job],{'DISCOVER_SOURCE':lambda t:Result(status,details=dict(attempted=False,reason=reason))},lambda q:None)
                self.assertEqual(q.tasks[job['task_id']]['attempts'],1)

    def test_resume_preserves_real_history(self):
        job=task('ACQUIRE_SOURCE','url',['same'])
        old=dict(job,status='RETRY',attempts=1,retry_after=100,
                 result=dict(details=dict(reason='PROVIDER_PAUSED_OR_BUDGET',attempted=False)))
        for now in (99,100,101):
            t=resume(job,{job['task_id']:old},now)
            self.assertEqual(t['attempts'],1)
            self.assertEqual(eligible(t,now),now>=100)

    def test_native_season_and_mapping(self):
        from ops.cloud.historical_scope import edition
        world=edition('FotMob','78','2024/25','2025')
        self.assertEqual(world['native_season'],'2025')
        self.assertEqual(world['canonical_edition'],'2025')
        self.assertEqual(edition('FotMob','134','2024/25','2024-2025','Coupe de France')['canonical_id'],141)
        with self.assertRaises(ValueError):edition('FotMob','78','2024/25','2024')
        with self.assertRaises(ValueError):edition('FotMob','134','2024/25','2024-2025','Wrong')
        with self.assertRaises(ValueError):edition('FotMob','47','2024/25','2025')

    def test_exclusion_requires_positive_scope(self):
        from ops.cloud.historical_coverage import complete_sheet
        for bad in ('INCOMPLETE','INCOMPLETE_SHEET','NOT_COMPLETE',None,''):
            self.assertFalse(complete_sheet(bad))
        self.assertTrue(complete_sheet('COMPLETE_SHEET'))

    def test_scope_requires_proof(self):
        from ops.cloud.historical_scope import applicability
        self.assertEqual(applicability([], '2024-07-01','2025-01-01',False),'UNPROVEN')
        self.assertEqual(applicability(['2025-01-05'],'2024-07-01','2025-01-01',True),'OUTSIDE_WINDOW')
        self.assertEqual(applicability(['2025-01-05'],'2025-01-01','2025-07-01',True),'APPLICABLE')
        self.assertEqual(applicability([], '2025-07-01','2026-07-01',True,not_held=True),'NOT_HELD')

    def test_returned_edition_and_period(self):
        from ops.cloud.historical_scope import describe,calendar_exception
        w=dict(start='2024-07-01',end_exclusive='2025-01-01')
        def report(native,requested,day):
            return describe((native,requested),'2024/25',[dict(competition_key=native,
                            competition_label='Test',kickoff=day+'T12:00:00Z')],w)
        self.assertEqual(report('207','2024-2025','2025-01-05')['status'],'OUTSIDE_WINDOW')
        self.assertEqual(report('78','2025','2025-06-17')['canonical_edition'],'2025')
        with self.assertRaises(ValueError):report('78','2025','2026-06-17')
        with self.assertRaises(ValueError):report('207','2024-2025','2026-01-05')
        self.assertIsNone(calendar_exception('78','2024/25'))
        self.assertEqual(calendar_exception('78','2025/26')['status'],'NOT_HELD')

    def test_page_chain_and_layoff(self):
        from ops.cloud.historical_scope import validate_chain
        w=dict(start='2024-07-01',end_exclusive='2025-01-01')
        def row(i,d):return dict(id=i,status=dict(utcTime=d+'T12:00:00Z'))
        a=dict(hasMore=True,nextCursor='B',fixtures=[row(1,'2024-08-19')],coverage=dict(w,complete=True,endExclusive=w['end_exclusive']))
        b=dict(cursor='B',hasMore=False,fixtures=[row(2,'2024-12-22')])
        self.assertEqual(len(validate_chain([a,b],w)),2)
        for pages in ([],[a],[a,dict(b,cursor='C')],[a,dict(b,fixtures=[])],
                      [a,dict(b,fixtures=a['fixtures'])],[dict(a,coverage={}),b],[a,b,b]):
            with self.assertRaises(ValueError):validate_chain(pages,w)

    def test_binding_rejects_wrong_team_time_and_conflicts(self):
        import sqlite3
        from contextlib import closing
        from ops.cloud.historical_official import fixture_bridge,provider_for
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""CREATE TABLE canonical_entities(kind,entity_id,name);
                    CREATE TABLE canonical_fixture_sources(domain,match_id,provider,provider_match_id,evidence_json);
                    CREATE TABLE canonical_provider_entities(kind,provider,provider_id,entity_id);
                    CREATE TABLE canonical_entity_aliases(kind,provider,alias,entity_id);
                    INSERT INTO canonical_entities VALUES('TEAM','other','Club Deportivo Example');
                    INSERT INTO canonical_fixture_sources VALUES('CLUB','m','UEFA','a','{"verified":true}');""")
            r=dict(competition_id=42,match_id='m',home_key='club:1',away_key='other',away_id=None,
                   kickoff='2024-10-10T12:00:00Z',match_state='COMPLETED',result='1 - 0')
            f=dict(provider_match_id='5',home=dict(id='1'),away=dict(id='9',name='Deportivo Example'),
                   kickoff=r['kickoff'],score=r['result'])
            proof=dict(sha256='f'*64)
            self.assertEqual(fixture_bridge(db,r,f,proof)['canonical'],'other')
            for bad in (dict(f,away=dict(id='9',name='Other')),dict(f,score='0 - 1'),
                        dict(f,kickoff='2024-10-10T12:30:00Z')):
                self.assertIsNone(fixture_bridge(db,r,bad,proof))
            db.execute("INSERT INTO canonical_provider_entities VALUES('TEAM','FotMob','9','fotmob-club:9')")
            db.execute("INSERT INTO canonical_entities VALUES('TEAM','fotmob-club:9','Deportivo Example')")
            self.assertEqual(fixture_bridge(db,r,f,proof)['registry']['key'],'fotmob-club:9')
            db.execute("UPDATE canonical_entities SET name='Incompatible' WHERE entity_id='fotmob-club:9'")
            self.assertIsNone(fixture_bridge(db,r,f,proof))
            db.execute("UPDATE canonical_provider_entities SET entity_id='different'")
            self.assertIsNone(fixture_bridge(db,r,f,proof))
        with self.assertRaises(ValueError):provider_for(dict(provider='PSG',url='https://www.psg.fr.example.org/'))

    def test_queue_replay_scheduled_or_attempted(self):
        q=Queue()
        offered=[task('DISCOVER_SOURCE',str(i),'fp') for i in range(56)]
        offered.extend(task('ACQUIRE_SOURCE',str(i+56),'fp') for i in range(19))
        offered[0].update(attempts=1,retry_after=42,status='RETRY')
        def skip(t):
            return Result('DEFERRED',details={'attempted':False,'reason':'REQUEST_BUDGET'})
        q.run(lambda:offered,dict(ACQUIRE_SOURCE=skip,DISCOVER_SOURCE=skip),lambda _:None)
        q.finish_window(0,False)
        snap=q.snapshot()
        self.assertEqual(len(snap['tasks']),75)
        self.assertEqual(sum(x['attempts'] for x in snap['tasks']),1)
        self.assertEqual(Queue(snap).phase(),'CONTINUE')
        self.assertTrue(all(x['retry_after']==0 and x['windows']==1 for x in snap['tasks']))

    def test_shared_budget_and_immutable_identity(self):
        from ops.cloud.historical_allocation import allowance,score,reconcile
        from ops.cloud.historical_squad_material import sky_request
        a=task('ACQUIRE_SOURCE','url',[])
        self.assertLess(allowance([a],11,100),11)
        self.assertLess(score(4,1,2,6,0,0),score(4,1,2,0,0,0))
        cohort=dict(ref='v1',tasks=[dict(id=a['task_id'],url='url')])
        self.assertEqual(reconcile(cohort,[a],{})['counts'],{'PENDING':1})
        with self.assertRaises(ValueError):reconcile(cohort,[dict(a,entity='other')],{})
        with self.assertRaises(ValueError):sky_request('https://www.skysports.com.evil/football/a/teams/99')

    def test_separate_official_references(self):
        from ops.cloud.historical_reviewed_sources import approved_url,result_pair
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from squad_pipeline.cloud.quality import sha
        for url in ('https://www.uefa.com.example.org/newsfiles/UNL/2025/1_FR.pdf',
                    'https://www.uefa.com/newsfiles/UNL/2025/1_FRxpdf'):
            with self.assertRaises(ValueError):approved_url(url)
        with TemporaryDirectory() as folder:
            refs={}
            paths={}
            for role,url,content in [('result','https://www.premierleague.com/en/news/1','Report: Alpha 2-1 Bravo 1 May 2025'),
                                     ('clock','https://www.chelseafc.com/en/news/article/test','Alpha v Bravo 1 May 2025 3pm BST')]:
                path=Path(folder)/role
                path.write_text('<p>'+content+'</p>')
                paths[sha(path)]=path
                refs[role]=dict(sha256=sha(path),url=url)
            f=dict(home=dict(name='Alpha'),away=dict(name='Bravo'),score='2 - 1',
                   kickoff='2025-05-01T14:00:00Z',competition_key='47')
            self.assertEqual(result_pair(f,refs,paths.get)[0],('alpha','bravo'))
            for bad in (dict(f,score='1 - 1'),dict(f,kickoff='2025-05-01T15:00:00Z'),dict(f,competition_key='42')):
                with self.assertRaises(ValueError):result_pair(bad,refs,paths.get)

    def test_transport_receipts_and_changed_dependencies(self):
        from ops.cloud.historical_queue import transport_count
        policy=dict(url='https://example.org/robots.txt',purpose='robots')
        self.assertEqual(transport_count([policy]),0)
        self.assertEqual(transport_count([policy,dict(url='https://example.org',purpose='player')]),1)
        item=task('ACQUIRE_SOURCE','url',['v1'])
        history=[dict(at=10,outcome='TEMPORARILY_FAILED')]
        old=dict(item,history=history,attempts=1,status='RETRY',retry_after=42)
        prior={item['task_id']:old}
        for i in range(2):
            next_task=resume(task('ACQUIRE_SOURCE','url',['v2']),prior,41)
            self.assertEqual(next_task['history'],history)
            self.assertFalse(eligible(next_task,41))
            self.assertTrue(eligible(next_task,42))
            self.assertEqual(next_task['attempts'],1)
        denied=dict(old,status='EXHAUSTED',attempts=3)
        self.assertFalse(eligible(resume(task('ACQUIRE_SOURCE','url',['v3']),{item['task_id']:denied}),100))

    def test_publication_reserve(self):
        from ops.cloud.historical_delivery import publication_workspace
        from pathlib import Path
        tmp=Path('scratch')
        self.assertEqual(publication_workspace(tmp,920981504,340578304,4000000000,3000000000),Path('/dev/shm'))
        self.assertEqual(publication_workspace(tmp,920981504,3000000000,0,0),tmp)
        with self.assertRaises(ValueError):publication_workspace(tmp,920981504,340578304,0,3000000000)

    def test_report_alias_must_match_retained_header_and_order(self):
        from unittest.mock import patch
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from ops.cloud.historical_official import report_binding
        from squad_pipeline.cloud.quality import sha
        with TemporaryDirectory() as folder:
            p=Path(folder)/'report'
            p.write_bytes(b'header-fixture')
            f=dict(competition_key='42',kickoff='2025-03-04T18:00:00Z',
                   home=dict(name='Example City'),away=dict(name='Central'))
            refs=[dict(url='https://www.uefa.com/newsfiles/UCL/2025/456_FR.pdf',sha256=sha(p))]
            def bind(name='Example',provider='UEFA'):
                return report_binding({},f,'home',name,[(provider,'456','abc')],refs,lambda token:p)
            cells=[(90,183,'Example City FC'),(400,184,'Central FC')]
            with patch('ops.cloud.historical_official.report_sides',return_value=cells):
                self.assertIsNotNone(bind())
                self.assertIsNone(bind('Different'))
                self.assertIsNone(bind(provider='Sky'))
            with patch('ops.cloud.historical_official.report_sides',return_value=[(90,180,'Central FC'),(400,180,'Example City FC')]):
                self.assertIsNone(bind())

    def test_direct_and_discovered_routes(self):
        from ops.cloud.historical_queue import hint_units
        direct=dict(unit='1:2024/25-H2',match='one',date='2025-03-16')
        self.assertEqual(hint_units(direct),(direct['unit'],))
        self.assertEqual(hint_units(dict(match='one',units=['a','b','b'])),('a','b'))
        for bad in (dict(match='one'),dict(direct,units=['other']),dict(match='one',units='invalid')):
            with self.assertRaises(ValueError):hint_units(bad)

    def test_recover_prior_gap_only_against_same_fresh_directory(self):
        from ops.cloud.historical_queue import restore_gap
        first=task('ACQUIRE_SOURCE','example',['old'],priority=4,refs=['proof'])
        first.update(catalogue_gap=True,status='RETRY',attempts=1,retry_after=120)
        now=dict(task('ACQUIRE_SOURCE','example',['new'],priority=4,refs=['proof']),catalogue_gap=True)
        restored=restore_gap(now,first)
        self.assertEqual(restored['attempts'],1)
        self.assertEqual(restored['dependency_fingerprint'],now['dependency_fingerprint'])
        self.assertFalse(eligible(restored,119))
        self.assertTrue(eligible(restored,120))
        for changed in (dict(now,evidence_refs=['other']),dict(now,entity='other')):
            with self.assertRaises(ValueError):restore_gap(changed,first)

class HistoricalReplays(unittest.TestCase):
    def test_detail_routes(self):
        from ops.cloud.historical_routes import match_number
        for url in ('https://www.fotmob.com/match/123','https://www.fotmob.com/matches/a-vs-b/abc#123'):
            self.assertEqual(match_number(url),'123')
        for url in ('https://www.fotmob.com.example/match/123','https://www.fotmob.com/match/123#456'):
            with self.assertRaises(ValueError):match_number(url)

    def test_report_cohort(self):
        from ops.cloud.historical_uefa_sheet import sheet
        left=[(35,235+10*i,str(i+1)) for i in range(20)]+[(58,235+10*i,'Player')for i in range(20)]
        left.append((30,490,'Coach:'))
        self.assertEqual(sheet(left,True)['11']['role'],'starters')
        self.assertEqual(sheet(left,True)['12']['role'],'bench')
        with self.assertRaises(ValueError):sheet(left,False)

    def test_controller_local_calls_not_shadowed(self):
        import ast,inspect
        from ops.cloud import historical_controller
        tree=ast.parse(inspect.getsource(historical_controller.apply))
        defs={n.name for n in tree.body[0].body if isinstance(n,ast.FunctionDef)}
        assigned={n.id for n in ast.walk(tree) if isinstance(n,ast.Name) and isinstance(n.ctx,ast.Store)}
        self.assertTrue(defs.isdisjoint(assigned),defs & assigned)

    def test_extra_time_and_shootout(self):
        from ops.cloud.historical_uefa_sheet import timeline
        roster={str(i):dict(role='starters' if i<=11 else 'bench') for i in range(1,15)}
        swaps=[{'in':'12','out':'5','minute':67},{'in':'13','out':'12','minute':105}]
        rows=timeline(roster,swaps,120)
        self.assertEqual(rows['12']['minutes'],38)
        self.assertEqual(rows['13']['minutes'],15)
        self.assertEqual(rows['14']['status'],'UNUSED_SUBSTITUTE')
        self.assertEqual(sum(p['minutes'] for p in rows.values()),1320)
        with self.assertRaises(ValueError):timeline(roster,swaps,90)
        with self.assertRaises(ValueError):timeline(roster,swaps*2,120)

    def test_legacy_label_never_grants_exclusion(self):
        from ops.cloud.historical_inspection import audit_exclusion
        item=dict(scope='COMPLETE_RETAINED_SENIOR_SQUAD_AND_DOCUMENTED_NATIONAL_SELECTION',
                  match='match',player=42,evidence=[])
        self.assertEqual(audit_exclusion(item),'SUPPLEMENT_REQUIRED')
        claim=dict(match_id='match',player_id=42,represented_team_key='a',evidence_scope=item['scope'],
                   participation_status='NOT_IN_MATCHDAY_SQUAD',minutes=0)
        item['evidence']=[dict(sha256='a'*64,url='https://example.org',team='a',minutes=0,claim=claim)]
        self.assertEqual(audit_exclusion(item),'REPLAY_REQUIRED')
        claim['player_id']=43
        self.assertEqual(audit_exclusion(item),'CLAIM_CONFLICT_REVIEW')

    def test_large_historical_companion(self):
        from unittest.mock import patch
        import base64
        from ops.cloud.historical_delivery import HistoricalStore, GitHubStore
        store=HistoricalStore('test/candidate','dummy','isolated')
        payload=b'x'*1100000
        item=dict(sha='a'*40,encoding='none',size=len(payload),content='')
        blob=dict(sha=item['sha'],encoding='base64',content=base64.b64encode(payload).decode())
        with patch.object(GitHubStore,'api',side_effect=[item,blob]):
            actual=store.api('GET',store.base+'/contents/checkpoint.json?ref=rev')
            self.assertEqual(base64.b64decode(actual['content']),payload)
        with patch.object(GitHubStore,'api',side_effect=[item,dict(blob,sha='b'*40)]):
            with self.assertRaises(ValueError):store.api('GET',store.base+'/contents/checkpoint.json?ref=rev')

    def test_same_surname_requires_joint_official_sheet(self):
        from ops.cloud.historical_national_sheet import separate_names
        peers={'1':dict(name='Alba Smith'),'2':dict(name='Beth Smith')}
        panel=dict(teams=['A','B'],sides=dict(home=peers,away={}))
        evidence=[dict(date='2025-03-05',source={},selection=panel)]
        def proof(number):
            return separate_names('Alba Smith','Beth Smith',number,'A','2025-01-01',evidence)
        self.assertTrue(proof('2'))
        self.assertIsNone(proof('1'))
        del peers['1']
        self.assertIsNone(proof('2'))

    def test_shared_ceiling_after_profile_requests(self):
        from ops.cloud.historical_allocation import distribute
        job=task('DISCOVER_SOURCE','sample',[])
        for age in range(15):
            a=distribute([job],11,age,True,True)
            self.assertGreaterEqual(a['routine'],3)
            self.assertGreaterEqual(a['review']-a['profile'],2)
            self.assertEqual(a['review']+a['routine'],11)
        self.assertEqual(distribute([job],11,3,False,False)['review'],0)

    def test_verified_day_is_player_and_role_specific(self):
        from ops.cloud.historical_national_sheet import dated_player
        one=dict(name='Alpha Bravo',status='SUBSTITUTE_USED',minutes=31)
        self.assertEqual(dated_player({7:one},'Alpha Bravo','SUBSTITUTE_USED',31),'7')
        for rows,name,role,minutes in [({7:one},'Bravo','SUBSTITUTE_USED',31),
              ({7:one,10:one},'Alpha Bravo','SUBSTITUTE_USED',31),
              ({7:one},'Alpha Bravo','STARTER',31),({7:one},'Alpha Bravo','SUBSTITUTE_USED',32)]:
            with self.assertRaises(ValueError):dated_player(rows,name,role,minutes)

    def test_mixed_shirt_geometry(self):
        from ops.cloud.historical_uefa_sheet import sheet
        data=[(458,240+i*10,str(i+1)+' Full Name') for i in range(18)]
        data.extend([(454,490,'23'),(480,489,'Test Player'),(450,510,'Coach: Example')])
        self.assertEqual(sheet(data,False)['23']['name'],'Test Player')
        with self.assertRaises(ValueError):sheet(data+[(454,480,'23 Other')],False)
        with self.assertRaises(ValueError):sheet(data[:-1],False)

    def test_failed_parse_remains_on_cached_replay(self):
        from ops.cloud.historical_allocation import reconcile
        item=task('ACQUIRE_SOURCE','example',[])
        item.update(status='BLOCKED',attempts=1,transport='CACHE',result=dict(details=dict(parser='MALFORMED')))
        ledger=dict(ref='original',tasks=[dict(id=item['task_id'],url=item['entity'])])
        self.assertEqual(reconcile(ledger,[item],{})['counts'],{'FAILED':1})
