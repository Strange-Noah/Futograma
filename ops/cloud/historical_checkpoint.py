"""Restore a registered full candidate from a private Release, without replaying old deltas."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tarfile
import tempfile
from contextlib import closing

from .historical_local_state import safe, read
from squad_pipeline.cloud.quality import sha


def check(ok, error):
    if not ok:
        raise ValueError(error)


def registered_point(store, cache, parent, key, policy, path, ancestor):
    entry = policy.get('recovery_points', {}).get(key)
    if entry is None:
        return None
    # A sidecar alone cannot grant checkpoint authority. Confirm the policy
    # blob against the pinned Git commit even on a warm cache.
    raw = store.inputs(cache, parent, 'historical-software.json').read_bytes()
    blob = store.api('GET', store.base+'/contents/historical-software.json?ref='+parent)
    check(hashlib.sha1(b'blob %d\0' % len(raw)+raw).hexdigest() == blob['sha'], 'POINT_POLICY')
    point_file = store.inputs(cache, parent, entry['manifest'])
    check(sha(point_file) == entry['sha256'], 'POINT_DIGEST')
    point = read(point_file)
    check(point['schema'] == 1 and point['path'] == key and point['layers']
          and point['layers'][-1]['index'] == sha(path), 'POINT_INDEX')
    ancestor(point['source'], parent)
    original = store.api('GET', store.base+'/contents/'+key+'?ref='+point['source'])
    raw = path.read_bytes()
    check(original['sha'] == hashlib.sha1(b'blob %d\0' % len(raw)+raw).hexdigest(), 'POINT_SOURCE')
    return point


def verify_lineage(point, state, versions, binding):
    # The registered proof was issued after all old databases were hashed.
    # Recheck each boundary against the unabridged journal and live approvals.
    steps = state['batches']
    before, position = binding['database'], 0
    tasks = set()
    for item in point['layers']:
        n, b = item['position'], item['binding']
        check(position < n <= len(steps) and item['task'] == b['task'] and b['task'] not in tasks
              and b['full'] is True and all(b[k] == binding[k] for k in ('restore','database','input'))
              and item['base'] == before == steps[position]['before']
              and steps[n-1]['after'] == item['result']
              and steps[n-1]['execution_binding'] == b, 'POINT_LINEAGE')
        version = versions[b['code']]
        check(version['state'] == 'approved' and version['conclusion'] == 'success'
              and version['tree'] == b['tree'] and version['sha'] == b['code'], 'POINT_VERSION')
        tasks.add(b['task'])
        before, position = item['result'], n
    check(position == len(steps) == state['position'] and before == state['database']
          and b == state['binding'] and state.get('origin',binding['database']) == item['base']
          and (len(tasks) == 1 or state['inherited'] == point['layers'][-2]['binding']), 'POINT_TIP')


def unpack(archive, dest, index):
    expected = {'candidate.sqlite': index['result'], **index.get('previous_network', {}),
                **{k:v for k,v in index['files'].items() if k != 'pages'}}
    check(expected['candidate.sqlite'] == index['result'], 'POINT_DATABASE')
    with tarfile.open(archive, 'r|gz') as source:
        for member in source:
            name = member.name
            check(name in expected and member.isfile() and not member.sparse
                  and str(Path(name)) == name and not Path(name).is_absolute(), 'POINT_MEMBER')
            target = safe(dest, dest/name)
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.extractfile(member) as src, target.open('xb') as out:
                shutil.copyfileobj(src, out, 1024*1024)
            check(sha(target) == expected.pop(name), 'POINT_CONTENT')
    check(not expected, 'POINT_MISSING')


def hydrate(store, root, directory, point, index, tip):
    # Never replace an existing recovery directory or fall back on a damaged one.
    if directory.exists():
        return
    directory.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix='checkpoint-') as tmp:
        folder = Path(tmp)/'stage'
        folder.mkdir()
        archive = Path(tmp)/'snapshot.tar.gz'
        asset = point['asset']
        store.download(asset['id'], archive)
        check(archive.stat().st_size == asset['size'] and sha(archive) == asset['sha256'], 'POINT_ASSET')
        unpack(archive, folder, index)
        with closing(sqlite3.connect((folder/'candidate.sqlite').as_uri()+'?mode=ro&immutable=1',
                                     uri=True)) as db:
            check(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
                  and db.execute('PRAGMA foreign_key_check').fetchone() is None, 'POINT_INTEGRITY')
        if tip:
            # Generation inputs already verified by the normal restore. Wire
            # payloads from later batches are embedded only once in the archive.
            wires = {p.name:p for p in folder.glob('network/*/wire/*')}
            for token in point['responses']:
                check(re.fullmatch('[0-9a-f]{64}', token), 'POINT_TOKEN')
                name = token+'.response'
                src = wires.get(token, safe(root, root/'production'/name))
                check(src.is_file() and sha(src) == token, 'POINT_RESPONSE')
                os.link(src, folder/name)
            source = safe(root, root/'production'/'input.json')
            check(sha(source) == index['binding']['input'], 'POINT_INPUT')
            shutil.copyfile(source, folder/'input.json')
        check(not directory.exists(), 'POINT_EXISTS')
        folder.rename(directory)
