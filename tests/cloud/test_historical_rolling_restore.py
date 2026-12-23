"""Incremental restore must not make the whole archive resident after one promotion."""
import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from ops.cloud import historical_layers as layers, verify_historical_handoff as verification
from ops.cloud import historical_controller as controller, historical_acceptance as acceptance
from squad_pipeline.international_store import digest


class RollingRestore(unittest.TestCase):
    def setUp(self):
        self.snapshots={str(i):dict(database=f'.cloud/s{i}.sqlite',sha256=str(i)*64) for i in range(7)}
        self.reviews={k:dict(snapshot=s['sha256'],revision=3,items=[],static_equivalent=True)
                      for k,s in self.snapshots.items() if k!='6'}
        self.streams=dict(static=dict(units=list(self.snapshots),releases=[]),
                          autonomous=dict(exclusion_review=self.reviews))
        self.handoff=dict(code_commit='a'*40,accepted_snapshots=self.snapshots,
                          evidence_assets=[],workstream_checkpoint=self.streams)
        self.manifest=dict(candidate='.cloud/live.sqlite',evidence_archive=dict(layers=[]),files=[])

    def planned(self,automatic=True):
        raw=json.dumps(self.manifest).encode()
        self.handoff['manifest_asset']=dict(id=1,sha256=hashlib.sha256(raw).hexdigest())
        store=Mock()
        store.download.side_effect=lambda ident,path:path.write_bytes(raw)
        with tempfile.TemporaryDirectory() as tmp,patch.object(verification.subprocess,'check_output',
                return_value=self.handoff['code_commit']),patch.object(layers,'restore',side_effect=StopIteration) as restore:
            with self.assertRaises(StopIteration):
                verification.verify(store,self.handoff,Path(tmp)/'root',Path(tmp),stream_delivered=automatic)
            return restore.call_args.args[4]

    def test_verified_responses_share_space_before_candidate_unpack(self):
        payload=b'original evidence'
        token=hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            paths=[root/f'cache{i}'/(token+'.response') for i in range(2)]
            for path in paths:
                path.parent.mkdir()
                path.write_bytes(payload)
            manifest=dict(files=[dict(path=str(p.relative_to(root)),size=len(payload),sha256=token)
                                 for p in paths])
            def unpack(candidate):
                self.assertTrue(paths[0].samefile(paths[1]))
                self.assertEqual(paths[0].read_bytes(),payload)
                self.assertEqual(candidate,root/'candidate.sqlite')
                return 'head',{}
            store=Mock()
            store.restore.side_effect=unpack
            self.assertEqual(verification.restore_candidate(store,root/'candidate.sqlite',root,manifest,True),
                             ('head',{},len(payload)))

    def test_deduplication_refuses_damaged_copy_before_unpack(self):
        token=hashlib.sha256(b'good').hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            files=[]
            for n,body in enumerate((b'good',b'changed')):
                path=root/str(n)/(token+'.response')
                path.parent.mkdir()
                path.write_bytes(body)
                files.append(dict(path=str(path.relative_to(root)),size=len(body),sha256=token))
            store=Mock()
            with self.assertRaisesRegex(ValueError,'IMMUTABLE_RESPONSE_HASH'):
                verification.restore_candidate(store,root/'db',root,dict(files=files),True)
            store.restore.assert_not_called()

    def test_six_old_and_one_new_then_reuse(self):
        self.assertEqual(set(self.planned()),{s['database'] for k,s in self.snapshots.items() if k!='6'})
        self.assertEqual(self.planned(False),{})
        fresh=dict(snapshot='6'*64,revision=3,items=[],static_equivalent=True)
        with patch('ops.cloud.historical_inspection.review_accepted',return_value={'6':fresh}) as fn:
            result=controller.refresh_exclusions(self.snapshots,self.streams['static'],self.reviews,{},None,None,{})
        self.assertEqual(list(fn.call_args.args[0]),['6'])
        self.assertEqual(result,dict(self.reviews,**{'6':fresh}))
        self.streams['autonomous']['exclusion_review']=result
        self.assertEqual(len(self.planned()),7)

    def test_stale_unpublished_candidate_and_shared_path(self):
        self.reviews['0']['revision']=2
        self.reviews['1']['snapshot']='b'*64
        self.streams['static']['units'].remove('2')
        self.manifest['candidate']=self.snapshots['3']['database']
        self.snapshots['6']=dict(self.snapshots['4'])
        self.reviews['retired']=self.reviews['5']
        self.assertEqual(set(self.planned()),{'.cloud/s5.sqlite'})
        report={}
        with patch('ops.cloud.historical_inspection.review_accepted',side_effect=ValueError('TEST_HOLD')):
            result=controller.refresh_exclusions(self.snapshots,self.streams['static'],self.reviews,{},None,None,report)
        self.assertEqual(set(result),{'3','4','5'})
        self.assertEqual(report['review_hold'],'TEST_HOLD')

    def test_archives_independent_of_cached_reviews(self):
        self.reviews.clear()
        trial='.cloud/run/batch-1/minutes-1/candidate.sqlite'
        archive='.cloud/run/delivery-1/full-reports.tar.gz'
        self.manifest['files']=[dict(path=path,sha256='c'*64) for path in [trial,archive]]
        self.assertEqual(set(self.planned()),{trial,archive})
        self.snapshots['0']['database']=trial
        self.assertEqual(set(self.planned()),{archive})
        self.assertEqual(self.planned(False),{})

    def test_streamed_only_layer_rejects_corruption(self):
        path='.cloud/old.sqlite'
        buf=io.BytesIO()
        with tarfile.open(fileobj=buf,mode='w:gz') as tar:
            member=tarfile.TarInfo(path)
            member.size=3
            tar.addfile(member,io.BytesIO(b'bad'))
        data=buf.getvalue()
        part=dict(id=1,name='historical-evidence-part-0001.gz',size=len(data),sha256=hashlib.sha256(data).hexdigest())
        groups=[dict(size=len(data),sha256=part['sha256'],parts=[part])]
        file=dict(path=path,member=path,layer=0,size=3,sha256='0'*64)
        manifest=dict(files=[file],evidence_archive=dict(format='flat-v1',layers=groups,parts=[part],
                      size=len(data),sha256=digest(groups)))
        store=Mock()
        store.download.side_effect=lambda ident,dest:dest.write_bytes(data)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError,'STREAMED_SNAPSHOT_HASH_MISMATCH'):
                layers.restore(store,Path(tmp),manifest,[part],{path:file['sha256']})
            self.assertFalse((Path(tmp)/path).exists())

    def test_mixed_layer_restores_only_pending_database_and_rebundles_all_paths(self):
        from ops.cloud.historical_delivery import EvidenceArchiveWriter
        from squad_pipeline.cloud.quality import sha

        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/'source'
            (source/'.cloud').mkdir(parents=True)
            for key,snap in self.snapshots.items():
                db=source/snap['database']
                db.write_bytes(('verified-'+key).encode())
                snap['sha256']=sha(db)
                if key in self.reviews:self.reviews[key]['snapshot']=snap['sha256']
            # A materialized alias of a streamed member must still be extracted once.
            alias='.cloud/copy.bin'
            (source/alias).write_bytes((source/'.cloud/s0.sqlite').read_bytes())
            parts={}
            def retain(file):
                index=len(parts)+1
                parts[index]=file.read_bytes()
                return dict(name=file.name,id=index,size=len(parts[index]),sha256=sha(file))
            writer=EvidenceArchiveWriter(root,limit=96,retain=retain)
            with tarfile.open(fileobj=writer,mode='w|gz') as tar:
                for snap in self.snapshots.values():
                    tar.add(source/snap['database'],arcname=snap['database'])
            writer.close()
            parent=dict(files=[dict(path=s['database'],size=(source/s['database']).stat().st_size,
                                   sha256=s['sha256']) for s in self.snapshots.values()],
                        evidence_archive=dict(size=writer.size,sha256=writer.digest.hexdigest()))
            files,spec=layers.bundle(source,None,parent,writer.bound_parts,EvidenceArchiveWriter(root,limit=96,retain=retain))
            manifest=dict(candidate='.cloud/live.sqlite',files=files,evidence_archive=spec)
            store=Mock()
            store.download.side_effect=lambda index,dest:dest.write_bytes(parts[index])
            for mode in ('incremental','reviewed','full'):
                out=root/mode
                out.mkdir()
                plan=layers.stream_plan(self.handoff,manifest) if mode!='full' else {}
                self.assertEqual(layers.restore(store,out,manifest,spec['parts'],plan),
                                 (spec['sha256'],spec['size']))
                actual={str(x.relative_to(out)) for x in out.rglob('*') if x.is_file()}
                self.assertEqual(actual,{r['path'] for r in files}-set(plan))
                self.assertEqual((out/alias).read_bytes(),b'verified-0')
                expected={'incremental':1,'reviewed':0,'full':7}
                self.assertEqual(len(list(out.rglob('*.sqlite'))),expected[mode])
                rebound,new=layers.bundle(out,None,manifest,spec['parts'],
                    EvidenceArchiveWriter(root,limit=96,retain=retain),plan)
                self.assertEqual(new['new_objects'],0)
                self.assertEqual({x['path']:x['sha256'] for x in rebound},{x['path']:x['sha256'] for x in files})
                self.reviews['6']=dict(snapshot=self.snapshots['6']['sha256'],revision=3,items=[],static_equivalent=True)

    def test_matrix_promoted_only_from_matching_audit(self):
        old=dict(status='EXECUTED',metrics=dict(opportunities=1))
        row=dict(data_accepted=True,club_id=1,unit='2024/25-H2',audit_execution=old,
                 R1_R6='EXECUTED / WHOLE-UNIT ACCEPTANCE PENDING',next_action='verify',next_action_priority=1)
        audit=dict(stages=['R1','R2','R5','R3_R4','R6'],metrics=dict(opportunities=30),resolution_states={})
        verdict=dict(data_accepted=True,unit='1:2024/25-H2',metrics=audit['metrics'],stable={'status':'STABLE'},
                     sqlite_sha256='a'*64,review_sha256='b'*64)
        with self.assertRaises(ValueError):
            acceptance.sync_audit(row,dict(verdict,metrics={}),audit,'run')
        self.assertEqual(row['audit_execution'],old)
        for _ in range(2):acceptance.sync_audit(row,verdict,audit,'run')
        self.assertEqual(row['previous_audit_execution'],old)
        self.assertEqual(row['audit_execution']['metrics'],audit['metrics'])
        self.assertEqual(row['acceptance_assessment'],'DATA-ACCEPTED')
        self.assertNotIn('next_action',row)
        self.assertNotIn('next_action_priority',row)
        self.assertTrue(row['R1_R6'].startswith('PASS'))

class RangeRecovery(unittest.TestCase):
    def setUp(self):
        from collections import Counter
        from types import SimpleNamespace
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name).resolve()
        self.store=SimpleNamespace(directory=self.root,base='/repos/example',stats=Counter(),token='fixture')
        self.item=dict(id=3,size=8,sha256=hashlib.sha256(b'abcdefgh').hexdigest())

    def fetch(self,*items,**kw):
        from ops.cloud.historical_transfer import fetch
        self.opener=Mock()
        self.opener.open.side_effect=items
        return fetch(self.store,self.item,'base',opener=self.opener,pause=lambda x:None,**kw)

    def response(self,data,status=200,content='bytes 4-7/8'):
        f=io.BytesIO(data)
        f.status=status
        f.headers={'Content-Range':content}
        return f

    def prefix(self):
        self.assertIsNone(self.fetch(self.response(b'abcdefgh'),checkpoint_bytes=4))

    def test_short_read_and_reuse(self):
        path=self.fetch(self.response(b'abcd'),self.response(b'efgh',206))
        self.assertEqual(path.read_bytes(),b'abcdefgh')
        self.assertEqual(self.fetch(),path)
        self.assertEqual(self.store.stats['wire_bytes'],8)

    def test_reopen_and_server_ignores_range(self):
        self.prefix()
        self.assertEqual(self.fetch(self.response(b'abcdefgh')).stat().st_size,8)
        self.assertEqual(self.store.stats['range_ignored'],1)

    def test_changed_asset_or_parent(self):
        self.prefix()
        self.item.update(size=11)
        with self.assertRaisesRegex(ValueError,'BINDING_CHANGED'):
            self.fetch()

    def test_wrong_range_start(self):
        self.prefix()
        with self.assertRaisesRegex(ValueError,'RANGE_MISMATCH'):
            self.fetch(self.response(b'efgh',206,'bytes 3-7/8'))
        self.assertEqual(self.fetch(self.response(b'efgh',206)).read_bytes(),b'abcdefgh')

    def test_expired_redirect_does_not_forward_auth(self):
        from urllib.error import HTTPError
        target='https://release-assets.githubusercontent.com/x'
        redirect=HTTPError('fixture',302,'',{'Location':target},None)
        expired=HTTPError(target,403,'',{},None)
        self.fetch(redirect,expired,self.response(b'abcdefgh'))
        reqs=[x.args[0] for x in self.opener.open.call_args_list]
        self.assertEqual([x.has_header('Authorization') for x in reqs],[True,False,True])

    def test_range_not_satisfiable_and_corruption(self):
        from urllib.error import HTTPError
        self.prefix()
        self.fetch(HTTPError('fixture',416,'',{},None),self.response(b'badbytes'),self.response(b'abcdefgh'))
        self.assertEqual(self.store.stats['corrupt'],1)

    def test_layer_scope(self):
        from ops.cloud.historical_layers import plan
        manifest=dict(files=[dict(path='a',layer=0),dict(path='b',layer=1)],
            evidence_archive=dict(layers=[dict(parts=[dict(id=i,size=5)]) for i in (1,2)]))
        self.assertEqual(plan(manifest,{'b'})['parts'],[2])
        self.assertEqual(plan(manifest)['bytes'],10)
        with self.assertRaises(ValueError):
            plan(manifest,{'other'})


class ScopedLayerValidation(unittest.TestCase):
    def test_missing_is_not_loaded(self):
        from ops.cloud.historical_layers import plan
        with self.assertRaises(ValueError):
            plan({'files':[]},{'absent'})

    def test_changed_selection_rejected(self):
        from ops.cloud.historical_layers import bundle
        parent=dict(files=[],evidence_archive=dict(layers=[]))
        with self.assertRaisesRegex(ValueError,'SELECTION_PARENT'):
            bundle(None,None,parent,[],None,selection=dict(dependencies='stale',objects=[]))

    def test_shard_integrity_no_fallback(self):
        from ops.cloud.historical_dependencies import blob
        class Corrupt:
            base=''
            def api(self,*args):
                return dict(content='YQ==',sha='old')
        with self.assertRaises(ValueError):
            blob(Corrupt(),'old')

    def test_directory_not_a_static_bundle(self):
        from ops.cloud.historical_dependencies import select
        d=dict(directories=[dict(url='team',match_links=[dict(day='2025-02-01',url='a')])],bodies={'a':'token'})
        self.assertEqual(select(d,[['team','2025-02-01','2025-02-02']]),{'a':'token'})
        self.assertFalse(select(d,[['other','2025-02-01','2025-02-02']]))
        self.assertFalse(select(d,[['team','2025-01-01','2025-02-01']]))


class ChangeBoundary(unittest.TestCase):
    def test_dependency_by_side(self):
        from ops.cloud.historical_workload.history import dependency
        def key(team):
            return dependency(dict(teams=['Spain','Portugal']),'body','version',[],
                              {'7':[dict(team=team)]},{},None)
        self.assertEqual(key('Poland'),key('England'))
        self.assertNotEqual(key('Poland'),key('Spain'))

    def test_missing_is_not_a_cache_hit(self):
        from ops.cloud.historical_material_index import select_material
        self.assertIsNone(select_material({},'url',{}))
        with self.assertRaisesRegex(ValueError,'CACHE_CORRUPT'):
            select_material(dict(bodies={'url':'t'}),'url',{})
        self.assertEqual(select_material(dict(index={'urls':{'url':'t'}}),'url',{})['status'],'INDEX_ONLY')


class IdentityRestart(unittest.TestCase):
    def test_unique_anchor(self):
        from ops.cloud.historical_workload.identity import relink
        a=dict(number='2',player='-9007199254740993')
        self.assertEqual(relink([a,a]),[a])
        self.assertEqual(len(relink([a,dict(a,revoked=True)])),2)
