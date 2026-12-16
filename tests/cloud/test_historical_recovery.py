import hashlib,json,os,sqlite3,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from ops.cloud.historical_acceptance import dependencies
from ops.cloud.historical_queue import Queue,Result,task
from ops.cloud.historical_static import publish_static,update_static_progress
from squad_pipeline.international_store import digest

class Crash(BaseException):pass


class BusinessKey(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
          CREATE TABLE matches(match_id,home_id,away_id,local_date);
          CREATE TABLE player_match_minutes(match_id,player_id,minutes);
          CREATE TABLE squad_observations(match_id,player_id);
          CREATE TABLE canonical_fixture_sources(match_id,proof);
          CREATE TABLE verified_identity_links(player_id);
          CREATE TABLE club_management_events(player_id,day);
          CREATE TABLE players(player_id);
          CREATE TABLE national_affiliation_events(player_id,team_key);
          CREATE TABLE international_matches(match_id,home_team_key,away_team_key,madrid_date);
          CREATE TABLE international_appearances(match_id,player_id);
          INSERT INTO matches VALUES(1,1,3,5),(2,2,4,6);
          INSERT INTO player_match_minutes VALUES(1,10,22),(2,20,56);
          INSERT INTO national_affiliation_events VALUES(10,5);
        """)

    def scope(self,cid,rules=1):
        return dependencies(self.db,dict(club_id=cid,start=1,end_exclusive=8),
                dict(player_ids=[cid*10,30]),1,[],rules,1)

    def test_only_affected_scopes(self):
        pair=lambda:[self.scope(i)for i in (1,2)]
        a=pair()
        self.db.execute('UPDATE player_match_minutes SET minutes=23 WHERE match_id=1')
        b=pair()
        self.assertNotEqual(a[0],b[0])
        self.assertEqual(a[1],b[1])
        self.db.execute('INSERT INTO club_management_events VALUES(30,7)')
        c=pair()
        self.assertTrue(all(x!=y for x,y in zip(b,c)))
        self.db.execute('INSERT INTO international_matches VALUES(4,5,6,4)')
        d=pair()
        self.assertNotEqual(d[0],c[0])
        self.assertEqual(d[1],c[1])
        self.db.commit()
        self.db.execute('VACUUM')
        self.assertEqual(d,pair())
        self.assertNotEqual(d[0],self.scope(1,2))

    def test_uncommitted_and_committed_interruption(self):
        def ingest(commit):
            with self.db:
                self.db.execute('UPDATE player_match_minutes SET minutes=23 WHERE match_id=1 AND minutes=22')
                if commit:self.db.commit()
                raise Crash()
        for flag,expected in [(False,22),(True,23),(True,23)]:
            with self.assertRaises(Crash):ingest(flag)
            self.assertEqual(self.db.execute('SELECT minutes FROM player_match_minutes WHERE match_id=1').fetchone()[0],expected)

    def test_parse_before_commit(self):
        fresh=task('PARSE_EVIDENCE','url',1)
        q=Queue()
        def kill(t):raise Crash()
        with self.assertRaises(Crash):q.run(lambda:[fresh],{'PARSE_EVIDENCE':kill},lambda q:None)
        restored=Queue(q.snapshot())
        restored.run(lambda:[fresh],{'PARSE_EVIDENCE':lambda t:Result(facts=1)},lambda q:None)
        self.assertEqual(restored.progress['data_progress'],1)


class Remote:
    base='/test'
    ref='codex/historical-isolated'
    def __init__(self):
        self.release=None
        self.files={}
        self.fail=True
    def api(self,verb,url,data=None,allow404=False):
        if verb=='GET':
            if '/tags/' in url:return self.release
            return []
        if verb=='POST':
            if self.release:raise AssertionError('DUPLICATE_RELEASE')
            self.release=dict(data,id=1,assets=[])
        if verb=='PATCH':self.release.update(data)
        return self.release
    def upload(self,release,path):
        if path.name in self.files:raise AssertionError('DUPLICATE_UPLOAD')
        body=path.read_bytes()
        self.files[path.name]=body
        record=dict(name=path.name,id=path.name,digest='sha256:'+hashlib.sha256(body).hexdigest())
        self.release['assets'].append(record)
        if self.fail:
            self.fail=False
            raise Crash()
        return record
    def download(self,key,destination):
        b=self.files[key]
        return len(b),hashlib.sha256(b).hexdigest()


class Delivery(unittest.TestCase):
    def test_partial_publish_lost_receipt_and_delivery_only_retry(self):
        remote=Remote()
        with tempfile.TemporaryDirectory()as t,patch.dict(os.environ,GITHUB_RUN_ID='123'):
            folder=Path(t)
            db=folder/'snapshot'
            db.write_bytes(b'isolated fixture')
            unit=dict(club_id=1,start='2024-07-01',end_exclusive='2025-01-01')
            freeze=dict(unit=unit,player_ids=[1],observed_population_accepted=True)
            freeze['freeze_sha256']=digest(freeze)
            verdict=folder/'receipt'
            verdict.write_text(json.dumps(dict(frozen_union_sha256=freeze['freeze_sha256'],data_accepted=True)))
            key='1:2024/25-H1'
            matrix=dict(units=[dict(unit='2024/25-H1',club_id=1)])
            handoff=dict(release='retained',accepted_snapshots={key:dict(receipt=str(verdict),database=str(db))})
            facts=dict(club_fixtures=[],national_fixtures=[],club_appearances=[],national_appearances=[])
            def run():
                with patch('ops.cloud.historical_static.local_path',side_effect=Path),patch('ops.cloud.historical_static.frozen_receipts',return_value={freeze['freeze_sha256']:freeze}),patch('ops.cloud.historical_static.project',return_value=facts):
                    return publish_static(remote,handoff,{},matrix,folder,lambda *a,**k:None,[key])
            with self.assertRaises(Crash):run()
            self.assertEqual(len(remote.files),1)
            projection=run()
            self.assertFalse(remote.release['draft'])
            # Simulate termination before the verified remote receipt was incorporated.
            self.assertEqual(projection,run())
            status=update_static_progress(dict(pending={key:{}}),projection)
            self.assertEqual(update_static_progress(status,run()),status)
            self.assertEqual(status['units'],[key])
            self.assertEqual(len(remote.files),2)

    def test_static_queue_remote_check_required(self):
        from ops.cloud.historical_controller import static_queue
        from ops.cloud.historical_queue import Queue
        q=Queue().snapshot()
        h=dict(workstream_checkpoint=dict(autonomous=q,static={}))
        report={}
        result=static_queue(h,{},dict(unit={}),report,lambda keys:dict(release=None,results={'unit':dict(status='UNREAD')}))
        self.assertFalse(result['units'])
        self.assertEqual(q['phase'],'WAITING_FOR_RETRY')
        self.assertEqual(q['progress']['delivery_progress'],0)
        self.assertEqual(static_queue(h,result,dict(unit={}),report,lambda keys:self.fail('premature retry')),result)


class Senior(unittest.TestCase):
    def test_discovery_from_native_and_partial_interval(self):
        from ops.cloud.historical_membership import senior_periods,profile_tasks
        import gzip,base64
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""create table verified_identity_links(player_id,provider,provider_player_id);
         insert into verified_identity_links values(1,'FotMob','21'),(1,'DFB','31');
         create table players(player_id,display_name);
         insert into players values(1,'Test Name');""")
        self.assertEqual(next(profile_tasks(db,{'1':[{'unit':'x'}]}))['url'],'https://datencenter.dfb.de/en/profile/31')
        from squad_pipeline.six_club_validation import CLUBS
        cid=next(iter(CLUBS))
        row=dict(participantId=21,teamId=cid,teamGender='male',hasUncertainData=False,active=False,appearances='1',
                 startDate='2022-01-01T00:00:00',endDate='2022-03-01T00:00:00')
        data=dict(id=21,name='Test Name',gender='male',careerHistory=dict(careerItems=dict(senior=dict(teamEntries=[row]))))
        def evidence():
            raw=('<script id="__NEXT_DATA__">'+json.dumps(dict(props=dict(pageProps=dict(data=data))))+'</script>').encode()
            return dict(task=dict(native='21',player=1),url='https://www.fotmob.com/players/21',observed='2024-01-01',
                     body=base64.b64encode(gzip.compress(raw)).decode(),sha256=hashlib.sha256(raw).hexdigest())
        ev,=senior_periods(db,evidence(),cid)
        self.assertEqual((ev.effective_from,ev.end_exclusive),('2022-01-02','2022-03-01'))
        row['endDate']=None
        self.assertFalse(list(senior_periods(db,evidence(),cid)))
        with self.assertRaises(ValueError):list(senior_periods(db,dict(evidence(),sha256='invalid'),cid))

class Publication(unittest.TestCase):
    def test_verified_release_before_and_after_ref_update(self):
        from ops.cloud.historical_delivery import HistoricalStore,StaleWriter
        from unittest.mock import Mock
        store=HistoricalStore('owner/test','synthetic','codex/historical-test')
        pointer=dict(current={'version':'unchanged'})
        live=['old']
        calls=[]
        seen={}
        def endpoint(method,url,data=None):
            if '/git/commits/'in url:return dict(tree=dict(sha='tree'))
            if url.endswith('blobs'):
                seen['body']=data
                return dict(sha='blob')
            if url.endswith('trees'):return dict(sha='newtree')
            if url.endswith('commits'):return dict(sha='new')
            if method=='PATCH':
                self.assertFalse(data['force'])
                live[0]=data['sha']
                calls.append(live[0])
                raise Crash()
            raise AssertionError(url)
        store.head=Mock(side_effect=lambda:(live[0],pointer))
        store.api=Mock(side_effect=endpoint)
        remote=Remote()
        remote.fail=False
        with tempfile.TemporaryDirectory()as t:
            asset=Path(t)/'payload'
            asset.write_bytes(b'verified')
            release=remote.api('POST','/releases',dict(tag_name='isolated'))
            item=remote.upload(release['id'],asset)
            remote.api('PATCH','/releases/1',dict(draft=False))
            for stage in ('before','after'):
                with self.assertRaises(Crash):
                    self.assertEqual(remote.download(item['id'],None),(8,hashlib.sha256(b'verified').hexdigest()))
                    self.assertEqual(store.head(),('old',pointer))
                    if stage=='before':raise Crash()
                    store.publish_foundation_receipt('old',b'{}',{'receipt.json':{'asset_id':item['id']}})
            self.assertEqual(store.head(),('new',pointer))
            with self.assertRaises(StaleWriter):
                store.publish_foundation_receipt('old',b'{}',{})
            self.assertEqual(calls,['new'])
            self.assertEqual(len(remote.files),1)

class Batches(unittest.TestCase):
    def test_three_batches_interruption_and_reuse(self):
        from ops.cloud import historical_membership as m
        from types import SimpleNamespace
        import shutil
        calls=[]
        class Service:
            client=SimpleNamespace(calls=0)
            bytes=0
            max_bytes=32000000
        svc=Service()
        def fetch(db,g,*args):
            svc.client.calls+=2
            calls.append(sorted(g))
            return {p:dict(task=dict(player=int(p)),status='FOUND')for p in g}
        class Storage:
            base='isolated'
            files={}
            def api(self,*a):
                return [dict(id=n,name=n,digest='sha256:'+hashlib.sha256(v).hexdigest(),size=len(v))for n,v in self.files.items()]
            def upload(self,r,path):
                if path.name in self.files:raise AssertionError('DUPLICATE')
                self.files[path.name]=path.read_bytes()
                return dict(id=path.name)
            def download(self,n,dest):
                v=self.files[n]
                if dest:dest.write_bytes(v)
                elif len(self.files)==2:raise Crash()
                return len(v),hashlib.sha256(v).hexdigest()
        store=Storage()
        items={str(k):[dict(unit=str(k%3))]for k in range(6)}
        def run():
            with tempfile.TemporaryDirectory()as tmp,patch.object(m,'registered_profiles',side_effect=fetch):
                return m.profile_batches(None,items,{},store,Path(tmp),svc,dict(database_sha256='a'*64),1)
        with self.assertRaises(Crash):run()
        result,receipts=run()
        self.assertEqual(len(calls),3)
        self.assertEqual(set(items),set(result))
        self.assertEqual([r['requests']for r in receipts],[0,0,2])
