"""Verified GitHub material selection. No provider traffic or projected databases."""
from collections import defaultdict
from contextlib import closing
import base64
import gzip
import hashlib
import json
import sqlite3
import tarfile
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_store import digest
from .historical_dependencies import check, build_inputs, upgrade
from .historical_local_state import safe
from .historical_workload import engine
from .historical_transfer import fetch


def recover(store,root,parent,h,manifest,folder,candidate,archive,matrix):
    """Read the retained catalog by Git blob, immutable release layers by content."""
    cache=safe(root,root/'materials')
    cache.mkdir(exist_ok=True)

    def git(item):
        token=item['blob']
        path=safe(cache,cache/token)
        if not path.exists():
            data=store.api('GET',store.base+'/git/blobs/'+token)
            check(data['sha']==token,'GIT_BLOB')
            raw=base64.b64decode(data['content'])
            check(hashlib.sha256(raw).hexdigest()==item['sha256'],'CATALOG_HASH')
            path.write_bytes(raw)
        check(sha(path)==item['sha256'],'CACHED_HASH')
        return path.read_bytes()

    item=store.api('GET',store.base+'/contents/'+archive+'?ref='+parent)
    data=store.read_content(item)
    check(hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()==item['sha'],'LOCATOR_HASH')
    locator=json.loads(gzip.decompress(data))
    origin=h['latest_delivery'].get('archive_origin',h['database_sha256'])
    check(locator['D']==origin,'STOCK_ORIGIN')
    def get(name):
        b=git(locator['files'][name])
        return json.loads(gzip.decompress(b) if name=='context' or name.endswith('.gz') else b)
    context=get('context')
    spells=get('historical-workload-spells.json')
    context,_=upgrade(context,spells,h['latest_delivery']['files']['spells'])
    index=get('index.json.gz')
    extra=get('raw-index.json')
    check(set(context['snapshots'])==set(h['accepted_snapshots']),'SNAPSHOT_SET')
    refs=get('historical-workload-acquisition.json')['refs']
    urls={**index['urls'],**{u:r['sha256'] for u,r in refs.items() if r.get('sha256')},**extra['captures']}
    dirs={d['url']:d for d in context['directories']}
    for row in get('historical-workload-fixtures.json'):
        if not row.get('item') or not row.get('directory'):continue
        d=dirs.setdefault(row['directory'],dict(url=row['directory'],match_links=[]))
        if row['item'] not in d['match_links']:d['match_links'].append(row['item'])
        if row.get('sha256'):urls[row['url']]=row['sha256']
    catalog=get('catalog.json')
    sources={t:dict(blob=r['git'],sha256=r['sha256']) for t,r in catalog['objects'].items()}
    sources.update(locator['raw'])
    stored={r['sha256']:r for r in manifest['files']}
    urls.update({u:t for u,t in context['bodies'].items() if u not in urls})
    needed={t for u,t in urls.items() if any(s in u for s in
            ('11v11.com/','skysports.com/','fotmob.com/match/','fotmob.com/players/'))}
    needed.update(r['sha256'] for r in context['profiles'])
    present=set()
    by_layer=defaultdict(dict)
    for t in sorted(needed):
        p=safe(cache,cache/t)
        source=sources.get(t,{})
        if not p.exists() and 'blob' in source:
            b=gzip.decompress(git(source))
            if hashlib.sha256(b).hexdigest()!=t:
                b=base64.b64decode(json.loads(b)[t],validate=True)
            check(hashlib.sha256(b).hexdigest()==t,'RAW_HASH')
            p.write_bytes(b)
        if p.exists():
            check(sha(p)==t,'RAW_CHANGED')
            present.add(t)
        elif t in stored:
            r=stored[t]
            by_layer[r.get('layer',0)][r.get('member',r['path'])]=t
    for i,members in sorted(by_layer.items()):
        layer=manifest['evidence_archive']['layers'][i]
        parts=[fetch(store,r,parent) for r in layer['parts']]
        if len(parts)>1:
            from shutil import copyfileobj
            blob=cache/('layer-'+str(i))
            with blob.open('wb') as out:
                for part in parts:
                    with part.open('rb') as src:copyfileobj(src,out)
        else:blob=parts[0]
        check(sha(blob)==layer['sha256'],'LAYER_CHANGED')
        with tarfile.open(blob,'r|gz') as package:
            for member in package:
                if member.name not in members:continue
                t=members.pop(member.name)
                check(member.isfile() and member.size==stored[t]['size'],'MEMBER')
                b=package.extractfile(member).read()
                check(hashlib.sha256(b).hexdigest()==t,'RAW_MEMBER')
                safe(cache,cache/t).write_bytes(b)
                present.add(t)
        check(not members,'LAYER_MISSING')
        if len(parts)>1:blob.unlink()
    for u,t in urls.items():
        if '11v11.com/teams/' not in u or t not in present:continue
        from . import historical_national as national
        label=u.split('/teams/')[1].split('/')[0].replace('-',' ')
        # A directory is an independent discovery source.
        d=dirs.setdefault(u,dict(url=u,team=label,match_links=[]))
        d['sha256']=t
        try:
            links=national.match_links((cache/t).read_bytes(),d.get('team') or label,'2024-07-01','2026-07-01')
        except (ValueError,KeyError,TypeError,IndexError):continue
        for row in links:
            if row not in d['match_links']:d['match_links'].append(row)
    with closing(sqlite3.connect(candidate.as_uri()+'?mode=ro',uri=True)) as db:
        previous=engine.resume(db,'views')
    delivery=h['latest_delivery']
    context['delivery']={k:delivery[k] for k in ('accepted','source_ready','snapshot_check','files')}
    context.update(archive_path=archive,matrix=matrix,views=previous,directories=list(dirs.values()),offline=True,
                   index=dict(index,urls=urls),stop_first=False,archive_origin=origin,
                   bodies={u:t for u,t in urls.items() if t in present and '11v11.com/matches/' in u},
                   captures={u:t for u,t in urls.items() if t in present and '11v11.com/matches/' not in u},
                   profiles=[r for r in context['profiles'] if r['sha256'] in present],
                   missing_material=sorted(needed-present))
    inputs=build_inputs(folder,context,None,lambda t:safe(cache,cache/t).read_bytes())
    check(inputs['windows'] and inputs['bodies'],'EMPTY_PRODUCTION_PLAN')
    return inputs
