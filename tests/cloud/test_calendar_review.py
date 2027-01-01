"""Isolation, fixture binding, queue and source handling for the review path."""
import base64
from collections import defaultdict
from datetime import datetime, timezone
import json
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from squad_pipeline.workload.calendar_delivery import DATABASE, digest, parent_calendar
from squad_pipeline.workload.calendar_review import (queue, signature, check_side, national_review,
                                                     protect, OUT)
from squad_pipeline.workload.evidence import HOSTS, detail_due, national_order
from squad_pipeline.workload.offers import ROOTS, plan
from squad_pipeline.workload.paths import omission_offers, SECONDARY
from squad_pipeline.workload.update import conflicting_shirt


class Review(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.scope = SimpleNamespace(until=datetime(2000,1,2,tzinfo=timezone.utc), clubs=(),
                                     start='1999-07-01', end='2000-01-02')

    def test_open_queue_reuses_shared_urls_without_duplicate_tasks(self):
        self.db.executescript("""
            CREATE TABLE en_calendar_evidence(club_id,match_id,source_url,evidence_type);
            INSERT INTO en_calendar_evidence VALUES (1,'g','https://example.org/report','MATCH_REPORT'),
                (1,'g','https://example.org/report','MATCH_REPORT'),(1,'g','https://example.org/no','OTHER');
            CREATE TABLE en_absence_queue(club_id,match_id,match_day,player_key,dataset);
            INSERT INTO en_absence_queue VALUES (1,'g','1998-11-01','1','history'),
                (1,'g','1998-11-01','2','history'),(2,'g','2000-01-01','1','current');
        """)
        tasks = queue(self.db)
        self.assertEqual(len(tasks),3)
        self.assertEqual(tasks[1,'g','2']['reports'],['https://example.org/report'])
        self.assertEqual(tasks[2,'g','1']['reports'],[])
        self.db.execute("INSERT INTO en_absence_queue SELECT * FROM en_absence_queue LIMIT 1")
        with self.assertRaisesRegex(ValueError,'duplicate_absence'):
            queue(self.db)

    def test_official_directories_and_history(self):
        self.assertEqual(len(ROOTS),9)
        self.assertLessEqual(set(SECONDARY),HOSTS)
        for slug in ('liverpool','atleticomadrid','realmadrid'):
            host, roots = ROOTS[slug]
            page = 'https://'+host+SECONDARY[host][0]+'team-news-against-example'
            row = dict(match_day='1998-07-01', season_starts=16, run_games=2,
                       player_name='Example Player', known_goalkeeper=False, evidence_ids='[]',
                       home_team='Home', away_team='Example', club_name='Home',
                       reports=[page, page+'?id=1', 'https://other.example/news/', 'https://'+host+'/account'])
            flow = SimpleNamespace(scope=self.scope,clubs={1:dict(canonical_slug=slug,club_id=1)},
                provider_ids=defaultdict(set),found={page:'proof'},retained=set(),
                live=SimpleNamespace(omissions={(1,'g',p):row for p in ('1','2')}))
            needs = {}
            jobs = dict(plan(needs,list(omission_offers(flow,needs))))
            self.assertEqual(len(jobs),len(roots)+1)
            self.assertEqual(jobs[page]['rank'],2)
            for binding in ('absence_report','fixture_news'):
                self.assertEqual(len(jobs[page]['bindings'][binding]),2)

    def test_protect_accepted_omissions(self):
        old = {('C','m','p'):dict(role_code=OUT,appearance_basis='COMPLETE_TEAM_SHEET')}
        r = dict(domain='C',match_id='m',player_key='p',role_code='UNKNOWN')
        with self.assertRaisesRegex(ValueError,'changed_squad'):
            protect(old,[r])
        protect(old,[dict(r,role_code='STARTER'),dict(r,domain='N')])

    def test_review_is_exact_and_repeatable(self):
        side = [dict(club_id=1,match_id='m',match_day='1999-11-01',kickoff='18:00',
                     home_team='A',away_team='B',competition_code='league',player_key=str(i),
                     player_name='Player '+str(i),role_code='STARTER' if i<11 else 'UNUSED_SUBSTITUTE',
                     minutes=90 if i<11 else 0) for i in range(14)]
        review = dict(hold='13',before=signature(side),after=signature(side[:-1]),size=13,minutes=990)
        self.assertEqual(check_side(side,review),side[:-1])
        self.assertEqual(check_side(side[:-1],review),side[:-1])
        for field,val in [('away_team','C'),('minutes',45),('player_key','20'),('role_code','STARTER')]:
            with self.assertRaisesRegex(ValueError,'sheet_review'):
                check_side(side[:-1]+[dict(side[-1],**{field:val})],review)

    def test_starter_with_disputed_minutes_is_never_zero(self):
        r = dict(role_code='UNKNOWN',scope='review',team_basis='WINDOW',source_role_code='NO_RECORD',
                 observations=0,in_workload=0,minutes=None,source_minutes=None,domain='N',home_team='A',
                 away_team='B',represented_team='A',competition_name='Friendly',kickoff='20:00')
        proof = dict(r,role='STARTER',code='STARTER',urls=['https://a.example/1','https://b.example/2'])
        for edit in [dict(observations=1),dict(scope='managed'),dict(away_team='C'),dict(minutes=0)]:
            with self.assertRaisesRegex(ValueError,'national_review_changed'):
                national_review(dict(r,**edit),proof)
        with self.assertRaisesRegex(ValueError,'national_start_proof'):
            national_review(r,dict(proof,urls=proof['urls'][:1]))
        out = dict(r)
        national_review(out,dict(proof,role=OUT,code='SUSPENSION'))
        self.assertEqual((out['role_code'],out['minutes']),(OUT,0))
        national_review(r,proof)
        self.assertEqual((r['role_code'],r['minutes']),('STARTER',None))

    def test_per_url_cooldown_keeps_recent_and_explicit_retries(self):
        self.db.executescript("""
            CREATE TABLE wl_gap(id,dependency,state);
            CREATE TABLE wl_path_retry(id,url,dependency,retry);
            INSERT INTO wl_gap VALUES ('x','v','OPEN');
            INSERT INTO wl_path_retry VALUES ('x','url','v','2000-01-03T00:00:00+00:00');
        """)
        def due(url='url',date='1999-07-01',tasks=()):
            return detail_due(self.db,self.scope,tasks,'m',url,date,'1999-12-30',{'m'})
        self.assertFalse(due())
        self.assertTrue(due(url='other'))
        self.assertTrue(due(date='2000-01-01'))
        self.assertTrue(due(tasks={'url'}))
        self.db.execute("UPDATE wl_gap SET dependency='new'")
        self.assertTrue(due())

    def test_failed_scans_rotate_but_do_not_verify(self):
        self.db.executescript("""
            CREATE TABLE wl_scan(subject,kind,stamp);
            CREATE TABLE wl_progress(id,stamp);
            INSERT INTO wl_scan VALUES ('2','national','2000-01-01');
            INSERT INTO wl_progress VALUES ('national:1','2000-01-02');
        """)
        urls = ['/'+i+'/fixtures' for i in '123']
        self.assertEqual(national_order(self.db,urls),urls[::-1])
        self.assertEqual(self.db.execute("SELECT count(*) FROM wl_scan").fetchone()[0],1)

    def test_shirt_is_a_conflict_not_identity(self):
        item = [(1,{},dict(shirt=32,role='bench'),0)]
        self.assertEqual(conflicting_shirt([(5,'a','32')],9,item),{5})
        self.assertFalse(conflicting_shirt([(9,'a','32'),(5,'a','')],9,item))
        self.assertFalse(conflicting_shirt([(5,'a','0')],9,[(1,{},dict(shirt='0',role='bench'),1)]))

    def test_cached_archive_cannot_bypass_parent_or_manifest(self):
        manifest = dict(path=DATABASE,archive_sha256=digest(b'payload'),source_sha256='source',
                        generation=3,version='v',as_of='2000-01-01')
        def api(method,path):
            return dict(sha='archive',content=base64.b64encode(json.dumps(manifest).encode()))
        store = SimpleNamespace(base='',api=api)
        before = dict(current=dict(database=dict(sha256='source'),version='v'),generation=3)
        with patch('squad_pipeline.workload.calendar_delivery.blob',return_value=b'payload') as get:
            for head in ('x','x','y'):
                parent_calendar(store,head,before,'2000-01-01')
            self.assertEqual(get.call_count,2)
            manifest['generation'] = 4
            with self.assertRaisesRegex(ValueError,'calendar_unbound'):
                parent_calendar(store,'y',before,'2000-01-01')
