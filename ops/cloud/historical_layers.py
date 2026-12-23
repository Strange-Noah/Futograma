"""Flat immutable evidence sets. No parent manifest is required to restore."""
from contextlib import closing
import shutil
import tarfile
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_store import digest


def retained_files(files, streamed, written):
    saved=[dict(r) for r in files if r['path'] in streamed]
    if (len(saved)!=len(streamed) or {r['path']:r['sha256'] for r in saved}!=streamed
            or any(r['path'] in streamed for r in written)):
        raise ValueError('STREAMED_SNAPSHOT_CONFLICT')
    return saved


def bundle(root, candidate, parent, assets, writer, streamed=None, *, inherit=False, selection=None):
    if selection is not None:
        if selection.get('mode','SELECTED')!='SELECTED':
            raise ValueError('INVALID_INHERITANCE_SCOPE')
        if 'dependencies' in selection and plan(parent,selection['objects'])['dependencies']!=selection['dependencies']:
            raise ValueError('SELECTION_PARENT_CHANGED')
        if selection.get('omitted_status')!='NOT_LOADED_NOT_VERIFIED':
            raise ValueError('INVALID_INHERITANCE_SCOPE')
        inherit=True
    old = parent['evidence_archive']
    layers = list(old.get('layers', [dict(size=old['size'], sha256=old['sha256'], parts=assets)]))
    if [p for layer in layers for p in layer['parts']] != assets:
        raise ValueError('PARENT_PARTS_CHANGED')
    objects = {}
    for item in parent['files']:
        objects.setdefault(item['sha256'], (item.get('layer', 0), item.get('member', item['path'])))
    files, additions = [], []
    for path in sorted((root / '.cloud').rglob('*')):
        if path.is_symlink():
            raise ValueError('HISTORICAL_SYMLINK_FORBIDDEN')
        if not path.is_file() or path == candidate or path.name.endswith(('.lock', '.download.gz')):
            continue
        rel, key = str(path.relative_to(root)), sha(path)
        if key not in objects:
            objects[key] = (len(layers), rel)
            additions.append((path, rel))
        group, member = objects[key]
        files.append(dict(path=rel, size=path.stat().st_size, sha256=key, layer=group, member=member))
    retained = dict(streamed or {})
    if inherit:
        written = {r['path'] for r in files}
        for item in parent['files']:
            if item['path'] not in written:
                retained.setdefault(item['path'],item['sha256'])
    files.extend(retained_files(parent['files'],retained,files))
    for item in files:
        item.setdefault('layer',0)
    if additions:
        writer.offset = max(int(p['name'][-7:-3]) for p in assets)
        with closing(writer), tarfile.open(fileobj=writer, mode='w|gz', compresslevel=4) as package:
            for path, rel in additions:
                package.add(path, arcname=rel, recursive=False)
        layers.append(dict(size=writer.size, sha256=writer.digest.hexdigest(), parts=writer.bound_parts))
    # Omit layers with no surviving objects from this manifest only.
    live = sorted({entry['layer'] for entry in files})
    layers = [layers[i] for i in live]
    for entry in files:
        entry['layer'] = live.index(entry['layer'])
    parts = [p for group in layers for p in group['parts']]
    return files, dict(format='flat-v1', layers=layers, sha256=digest(layers), size=sum(g['size'] for g in layers),
                       parts=parts, added_bytes=writer.size if additions else 0, new_objects=len(additions))


def archived_trials(manifest):
    """Only historical intermediates. Never select live, reference or accepted snapshots."""
    return {r['path']:r['sha256'] for r in manifest['files'] if r['path']!=manifest.get('candidate')
            and __import__('re').fullmatch(r'\.cloud/[^/]+/batch-\d+/(?:ingestion|minutes)-\d+/candidate\.sqlite',r['path'])}


def transport_objects(files):
    """These archives were downloaded to derive separately retained observations.
    They remain immutable members. Only a full restore needs materialized copies.
    """
    import re
    return {x['path']:x['sha256'] for x in files if re.fullmatch(
        r'\.cloud/(?:[^/]+/)*delivery-\d+(?:-review-\d+)?/(?:[a-f0-9]{64}/directory|full-reports)\.tar\.gz',x['path'])
        and '..' not in x['path'].split('/')}


def review_partition(snapshots, delivered, checked):
    """Require a current, independently reviewed static copy for each reusable unit."""
    reused, pending = {}, {}
    for key, snapshot in snapshots.items():
        review = checked.get(key)
        if (key in delivered and isinstance(review, dict) and review.get('revision') == 3
                and review.get('snapshot') == snapshot['sha256']
                and review.get('static_equivalent') is True and isinstance(review.get('items'), list)):
            reused[key] = review
        else:
            pending[key] = snapshot
    return reused, pending


def stream_plan(handoff, manifest):
    streams = handoff.get('workstream_checkpoint', {})
    snapshots = handoff['accepted_snapshots']
    reusable, pending = review_partition(snapshots, streams.get('static', {}).get('units', []),
                                         streams.get('autonomous', {}).get('exclusion_review', {}))
    # If two units share a path, a single reader is enough to require materialization.
    required = {manifest['candidate']} | {s['database'] for s in pending.values()}
    plan = {**transport_objects(manifest['files']), **archived_trials(manifest)}
    for key in reusable:
        item = snapshots[key]
        if item['database'].endswith('.sqlite'):
            plan[item['database']] = item['sha256']
    return {path: token for path, token in plan.items() if path not in required}


def restore(store, root, manifest, assets, streamed=None, observers=None, *, required=None):
    import hashlib
    streamed=streamed or {}
    retained_files(manifest['files'],streamed,[])
    from ops.cloud.verify_historical_handoff import EvidenceArchiveReader, relative_path
    spec = manifest['evidence_archive']
    layers = spec['layers']
    parts = [p for layer in layers for p in layer['parts']]
    if (not parts or spec['format'] != 'flat-v1' or parts != assets or parts != spec['parts']
            or digest(layers) != spec['sha256'] or sum(p['size'] for p in parts) != spec['size']
            or len({p['id'] for p in parts}) != len(parts)):
        raise ValueError('EVIDENCE_PART_MANIFEST_MISMATCH')
    selected=plan(manifest,required) if required is not None else None
    pending = {}
    for f in manifest['files']:
        if selected and f['path'] not in required:
            continue
        relative_path(f['member'])
        pending.setdefault((f['layer'], f['member']), []).append(f)
    for index, group in enumerate(layers):
        if selected and index not in selected['layers']:
            continue
        with closing(EvidenceArchiveReader(store, group['parts'], root)) as stream:
            with tarfile.open(fileobj=stream, mode='r|gz') as tar:
                for member in tar:
                    relative_path(member.name)
                    if not member.isfile():
                        raise ValueError('INVALID_EVIDENCE_MEMBER')
                    source = None
                    targets=pending.pop((index, member.name), [])
                    # Extract once when another path needs this object. A snapshot
                    # without consumers is still verified byte-for-byte in transit.
                    if targets and all(d['path'] in streamed for d in targets):
                        inspect = [d for d in targets if d['path'] in (observers or {})]
                        if inspect:
                            from tempfile import NamedTemporaryFile
                            with NamedTemporaryFile(dir=root,suffix='.sqlite') as copy:
                                with tar.extractfile(member) as data:
                                    shutil.copyfileobj(data,copy)
                                copy.flush()
                                from pathlib import Path
                                file = Path(copy.name)
                                token = sha(file)
                                if any(d['size']!=member.size or d['sha256']!=token for d in targets):
                                    raise ValueError('STREAMED_SNAPSHOT_HASH_MISMATCH')
                                for d in inspect:
                                    observers[d['path']](file,token)
                        else:
                            with tar.extractfile(member) as data:
                                token=hashlib.file_digest(data,'sha256').hexdigest()
                        if any(d['size']!=member.size or d['sha256']!=token for d in targets):
                            raise ValueError('STREAMED_SNAPSHOT_HASH_MISMATCH')
                        continue
                    for dest in sorted(targets,key=lambda d:d['path'] in streamed):
                        path = root / relative_path(dest['path'])
                        path.parent.mkdir(parents=True, exist_ok=True)
                        if dest['size'] != member.size:
                            raise ValueError('INVALID_EVIDENCE_SIZE')
                        if dest['path'] in streamed:
                            if not source or sha(source)!=dest['sha256']:
                                raise ValueError('STREAMED_SNAPSHOT_ALIAS')
                            if dest['path'] in (observers or {}):
                                observers[dest['path']](source,dest['sha256'])
                            continue
                        with path.open('xb') as output:
                            with (source.open('rb') if source else tar.extractfile(member)) as inp:
                                shutil.copyfileobj(inp, output)
                        if sha(path) != dest['sha256']:
                            raise ValueError('EVIDENCE_MEMBER_HASH_MISMATCH')
                        source = path
            while stream.read(1024**2):
                pass
            if stream.digest.hexdigest() != group['sha256'] or stream.size != group['size']:
                raise ValueError('EVIDENCE_LAYER_MISMATCH')
    if pending:
        raise ValueError('EVIDENCE_MEMBERS_MISSING')
    if selected:
        return selected['dependencies'],selected['bytes']
    return digest(layers), sum(g['size'] for g in layers)


def shareable(path,key):
    from pathlib import PurePath
    import re
    return bool(re.fullmatch('[a-f0-9]{64}',key) and PurePath(path).name==key+'.response')


def immutable_cache(root,manifest):
    """Only disposable runner files. The archive retains all paths and independent hashes."""
    import os
    aliases={}
    saved=0
    for item in manifest['files']:
        key=item['sha256']
        if not shareable(item['path'],key):continue
        path=root/item['path']
        if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink() or not path.is_file():
            raise ValueError('IMMUTABLE_RESPONSE_PATH')
        other=aliases.setdefault(key,path)
        if other==path or other.samefile(path):continue
        if sha(path)!=key or sha(other)!=key:raise ValueError('IMMUTABLE_RESPONSE_HASH')
        tmp=path.with_suffix('.dedup-link')
        try:os.link(other,tmp)
        except OSError:continue
        os.replace(tmp,path)
        saved+=item['size']
    return saved


def reserve(size,free):
    if free<size+256*1024**2:raise ValueError('INSUFFICIENT_PEAK_SPACE')

def plan(manifest, required=None):
    """None is disaster recovery. An explicit set never certifies omitted objects."""
    files = {r['path']:r for r in manifest['files']}
    need = set(files) if required is None else set(required)
    if any(not isinstance(p,str) or p.startswith('/') or '..' in p.split('/') for p in need):
        raise ValueError('UNSAFE_LAYER_PATH')
    if len(files)!=len(manifest['files']) or need-files.keys():
        raise ValueError('UNRESOLVED_LAYER_DEPENDENCY')
    layers=manifest['evidence_archive']['layers']
    indices=sorted({files[p]['layer'] for p in need})
    parts=[p for i in indices for p in layers[i]['parts']]
    return dict(mode='DISASTER' if required is None else 'SELECTED',
                objects=sorted(need),untouched=len(files)-len(need),layers=indices,
                parts=[p['id'] for p in parts],bytes=sum(p['size'] for p in parts),
                dependencies=digest([files[p] for p in sorted(need)]))


def restore_selected(store, root, manifest, assets, required):
    """Fetch only unresolved dependencies, checking each selected layer end to end."""
    from .verify_historical_handoff import relative_path
    from .historical_local_state import safe
    root.mkdir(parents=True,exist_ok=True)
    if required is None:
        raise ValueError('EXPLICIT_SELECTION_REQUIRED')
    required=set(required)
    request=plan(manifest,required)
    todo=[]
    for item in manifest['files']:
        if item['path'] not in required:
            continue
        target=safe(root,root/relative_path(item['path']))
        if not target.exists():
            todo.append(item['path'])
        elif not target.is_file() or sha(target)!=item['sha256'] or target.stat().st_size!=item['size']:
            raise ValueError('MATERIALIZED_OBJECT_CHANGED')
    if todo:
        restore(store,root,manifest,assets,required=set(todo))
    return dict(request,verified=sorted(required),retrieved=len(todo),
                omitted_status='NOT_LOADED_NOT_VERIFIED')
