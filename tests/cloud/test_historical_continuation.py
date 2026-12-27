"""Independent append-only histories, including the pre-binding index format."""
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest

from ops.cloud.historical_local import resume_prior


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, obj):
    path.write_text(json.dumps(obj))
    return checksum(path)


class Continuations(unittest.TestCase):
    base = '/repos/fixture'

    def inputs(self, cache, commit, path):
        self.assertEqual(commit, self.args.parent)
        return self.files[path]

    def api(self, method, url):
        self.assertEqual(method, 'GET')
        if '/compare/' in url:
            earlier, later = url.split('/compare/')[1].split('...')
            return {'merge_base_commit': {'sha': earlier if int(earlier, 16) <= int(later, 16) else later}}
        name, ref = url.split('/contents/')[1].split('?ref=')
        return {'sha': self.history[ref, name]}

    def build(self, count, refs=True):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root/'production'
        self.folder.mkdir()
        db = self.folder/'candidate.sqlite'
        connection = sqlite3.connect(db)
        connection.execute('CREATE TABLE historical_workload_state(name,checksum,value)')
        connection.close()
        start = checksum(db)
        self.binding = dict(database=start, input='i', restore='r', full=True,
                            parent='c'*40, task='new')
        self.files, self.history, versions, steps = {}, {}, {}, []
        before = start
        for n in range(1, count+1):
            task = f'HIST-20260512-{n:03}'
            path = 'reports/historical/20260512/'+task+'/index.json'
            ref = f'{n*10:040x}'
            directory = self.root/('prior' if n == count else 'old' if n == count-1
                                   else 'ancestors/'+task)
            directory.mkdir(parents=True)
            (directory/'candidate.sqlite').write_bytes(bytes(range(n)))
            after = checksum(directory/'candidate.sqlite')
            bind = dict(self.binding, task=task, parent=ref, code=str(n), tree='tree')
            versions[str(n)] = dict(sha=str(n), tree='tree', state='approved', conclusion='success')
            result = 'step.json'
            proof = save(directory/result, [n, after])
            steps.append(dict(position=n, before=before, after=after, execution_binding=bind,
                              result=result, digest=proof))
            journal = dict(database=after, position=n, binding=bind, batches=steps)
            index = dict(base=before, result=after)
            if n > 1:
                journal.update(origin=before, inherited=previous)
                index.update(base_path=prior, binding=bind, position=n, task=task)
                if refs:
                    index['base_parent'] = old = f'{n*10-1:040x}'
                    b = self.files[prior].read_bytes()
                    self.history[old, prior] = hashlib.sha1(b'blob %d\0' % len(b)+b).hexdigest()
            index['files'] = {result: proof, 'progress.json': save(directory/'progress.json', journal)}
            self.files[path] = self.root/(task+'.json')
            save(self.files[path], index)
            before, previous, prior = after, bind, path
        self.tip, self.after = self.files[path], after
        self.files['historical-software.json'] = self.root/'versions'
        save(self.root/'versions', dict(versions=versions))
        self.args = SimpleNamespace(action='restore', parent=self.binding['parent'],
                                    restore='r', continuation=path)

    def restore(self):
        resume_prior(self, self.root, self.folder, self.binding, self.args, lambda: None)

    def rejected(self, reason):
        def snapshot():
            return {p.name: p.read_bytes() for p in self.folder.iterdir()}
        original = snapshot()
        with self.assertRaisesRegex(ValueError, reason):
            self.restore()
        self.assertEqual(original, snapshot())

    def test_direct_short_three_and_deep_restart(self):
        for size, refs in [(1, False), (2, False), (3, True), (8, True)]:
            with self.subTest(size=size):
                self.build(size, refs)
                self.restore()
                journal = (self.folder/'progress.json').read_bytes()
                self.assertEqual(json.loads(journal)['position'], size)
                self.restore()
                self.assertEqual(checksum(self.folder/'candidate.sqlite'), self.after)
                self.assertEqual(journal, (self.folder/'progress.json').read_bytes())

    def test_bad_index_preserves_adopted_database_and_journal(self):
        self.build(3)
        self.restore()
        good = json.loads(self.tip.read_bytes())
        for field, bad, reason in [
            ('base', 'wrong', 'ANCESTOR_BASE'), ('result', 'wrong', 'ANCESTOR_DATABASE'),
            ('binding', {}, 'ANCESTOR_BINDING'), ('position', 1, 'ANCESTOR_BINDING'),
            ('base_path', None, 'CONTINUATION_SCOPE'),
            ('base_path', self.args.continuation, 'ANCESTOR_CYCLE'),
            ('base_path', '../escape', 'CONTINUATION_SCOPE'),
            ('base_path', good['base_path'].replace('index.', 'indexX'), 'CONTINUATION_SCOPE'),
            ('base_parent', 'f'*40, 'ANCESTOR_REF'), ('base_parent', '../ref', 'ANCESTOR_REF'),
            ('base', self.binding['database'], 'ANCESTOR_TERMINUS')]:
            with self.subTest(field=field, reason=reason):
                save(self.tip, dict(good, **{field:bad}))
                self.rejected(reason)

    def test_detached_index_and_physical_tampering(self):
        self.build(4)
        key = next(iter(self.history))
        self.history[key] = '0'*40
        self.rejected('ANCESTOR_INDEX')
        for k, reason in [('old/candidate.sqlite','ANCESTOR_DATABASE'),
                          ('ancestors/HIST-20260512-001/candidate.sqlite','ANCESTOR_DATABASE'),
                          ('prior/progress.json','ANCESTOR_JOURNAL'), ('prior/step.json','PRIOR_ASSET')]:
            with self.subTest(k=k):
                self.build(3)
                (self.root/k).write_bytes(b'changed')
                self.rejected(reason)

    def test_skipped_layer_and_wrong_legacy_base(self):
        self.build(3, False)
        first = next(iter(self.files))
        save(self.tip, dict(json.loads(self.tip.read_bytes()), base_path=first))
        self.rejected('ANCESTOR_JOURNAL')
        self.build(1)
        save(self.tip, dict(json.loads(self.tip.read_bytes()), base='other'))
        self.rejected('ANCESTOR_BASE')


class SealedBaseline(unittest.TestCase):
    def setUp(self):
        self.fixture = Continuations()
        self.addCleanup(self.fixture.doCleanups)
        t = self.fixture
        t.build(3)
        self.steps = json.loads((t.root/'prior/progress.json').read_bytes())
        self.policy = json.loads((t.root/'versions').read_bytes())
        self.layers = []
        origin = t.binding['database']
        for step in self.steps['batches']:
            b = step['execution_binding']
            self.layers.append(dict(task=b['task'], binding=b.copy(), base=origin,
                                    result=step['after'], position=step['position']))
            origin = step['after']

    def check_lineage(self):
        from ops.cloud.historical_checkpoint import verify_lineage
        verify_lineage({'layers':self.layers}, self.steps, self.policy['versions'], self.fixture.binding)

    def test_compact_lineage(self):
        self.check_lineage()
        self.layers.pop(1)
        with self.assertRaisesRegex(ValueError, 'POINT_LINEAGE'):
            self.check_lineage()

    def test_retired_version_is_still_checked(self):
        self.policy['versions']['1']['state'] = 'revoked'
        with self.assertRaisesRegex(ValueError, 'POINT_VERSION'):
            self.check_lineage()

    def test_registered_anchor_needs_no_old_database(self):
        t = self.fixture
        t.files['historical-software.json'] = t.root/'historical-software.json'
        source = 'a'*40
        entry = t.args.continuation
        self.layers[-1].update(index=checksum(t.tip), journal=checksum(t.root/'prior/progress.json'))
        t.files['point.json'] = t.root/'point.json'
        digest = save(t.files['point.json'],dict(schema=1, path=entry, source=source,
                                                layers=self.layers, responses=[]))
        self.policy['recovery_points'] = {entry:dict(manifest='point.json',sha256=digest)}
        save(t.files['historical-software.json'],self.policy)
        def blob(p):
            data = p.read_bytes()
            return hashlib.sha1(b'blob %d\0'%len(data)+data).hexdigest()
        t.history[source,entry] = blob(t.tip)
        t.history[t.args.parent,'historical-software.json'] = blob(t.files['historical-software.json'])
        (t.root/'old').rename(t.root/'unused')
        (t.root/'ancestors').rename(t.root/'unused2')
        t.restore()
        self.assertEqual(checksum(t.folder/'candidate.sqlite'), t.after)
        t.files['point.json'].write_text('{}')
        t.rejected('POINT_DIGEST')

    def test_unpack_rejects_substitution_traversal_and_missing(self):
        from ops.cloud.historical_checkpoint import unpack
        import io,tarfile
        for n,(name,body,error) in enumerate([('candidate.sqlite',b'ok',None),
                ('candidate.sqlite',b'bad','POINT_CONTENT'),('../escape',b'ok','POINT_MEMBER'),
                (None,None,'POINT_MISSING')]):
            root = self.fixture.root
            stage = root/f'stage{n}'
            stage.mkdir()
            with tarfile.open(root/'pack','w:gz') as archive:
                if name:
                    item = tarfile.TarInfo(name)
                    item.size = len(body)
                    archive.addfile(item,io.BytesIO(body))
            args = root/'pack',stage,dict(files={},result=hashlib.sha256(b'ok').hexdigest())
            if error:
                with self.assertRaisesRegex(ValueError,error):
                    unpack(*args)
            else:
                unpack(*args)
                self.assertEqual((stage/'candidate.sqlite').read_bytes(),b'ok')
            self.assertFalse((root/'escape').exists())
