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
from .historical_static import project as accepted_facts
from .historical_workload.facts import rows


def restore_frozen(context,h,cache):
    """The catalog is a locator. Only the original accepted SQL facts are authoritative."""
    for key,meta in h['accepted_snapshots'].items():
        snapshot=context['snapshots'][key]
        expected=h['latest_delivery']['snapshot_check'][key]
        path=safe(cache,cache/meta['sha256'])
        check(sha(path)==meta['sha256']==expected['database'],'FROZEN_ORIGINAL')
        players=snapshot['frozen_roster']['player_ids']
        snapshot['facts']=accepted_facts(path,snapshot['unit'],players)
        check(snapshot['facts_sha256']==expected['facts'] and
              engine.verify_snapshot(snapshot,key,meta['sha256'])==expected['freeze'],'FROZEN_FACTS')
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
            db.row_factory=sqlite3.Row
            snapshot['events']=[r for r in rows(db,'club_management_events')
                if r['player_id'] in players and r['club_id']==snapshot['unit']['club_id']]
            snapshot['profiles']=[r for r in rows(db,'verified_identity_links')
                if r['provider']=='FotMob' and r['player_id'] in players]
        check(len(snapshot['events'])==expected['events'] and
              len(snapshot['profiles'])==expected['profile_links'],'FROZEN_DEPENDENCIES')



def extract(store,cache,parent,manifest,stored,by_layer,present):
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
                from shutil import copyfileobj
                dest=safe(cache,cache/t)
                tmp=safe(cache,cache/(t+'.part'))
                with package.extractfile(member) as src,tmp.open('wb') as out:
                    copyfileobj(src,out,1024*1024)
                check(sha(tmp)==t,'RAW_MEMBER')
                tmp.replace(dest)
                present.add(t)
        check(not members,'LAYER_MISSING')
        if len(parts)>1:blob.unlink()


def restore_records(store,cache,parent,manifest,records):
    """Only fetch layers containing current locator dependencies."""
    stored={r['sha256']:r for r in records}
    held=set()
    groups=defaultdict(dict)
    for t,r in stored.items():
        path=safe(cache,cache/t)
        if path.is_file() and sha(path)==t:
            held.add(t)
        else:groups[r.get('layer',0)][r.get('member',r['path'])]=t
    extract(store,cache,parent,manifest,stored,groups,held)
    return held


def bindings(store,cache,parent,manifest):
    records=[r for r in manifest['files'] if '/artifacts/' in r['path'] or
             r['path'].endswith(('/catalogues.json','/senior-directory.json','/directory.json'))]
    restore_records(store,cache,parent,manifest,records)
    return records


def inventory(cache,records,urls,stored,roster):
    """Typed locator metadata only. Do not trust a file name as a match binding."""
    import re
    from .historical_squad_material import SKY
    from urllib.parse import urlsplit
    history,fixtures,calendar,profiles,versions={},{},{},{},defaultdict(list)
    versions_meta={}
    unsupported=defaultdict(int)
    for item in sorted(records,key=lambda r:(r.get('layer',0),r['path'])):
        t=item['sha256']
        if '/artifacts/' in item['path']:
            d=json.loads((cache/t).read_bytes())
            q=d.get('request',{});u=q.get('url','');token=d.get('content_sha256')
            if token not in stored or not u:continue
            kind=q.get('category');provider=q.get('provider')
            if provider=='FotMob' and urlsplit(u).netloc=='www.fotmob.com':
                if kind=='competition_history':calendar[t]=d
                elif kind=='match' and q['context'].get('domain')=='CLUB':
                    fixtures[u]=q['context']
                elif kind=='player_history':
                    if str(q['expected_ids'].get('player')) not in roster:continue
                    history[u]=t
                    versions_meta[token]=d.get('metadata',{}).get('response_timestamp')
                elif kind!='match':
                    unsupported[provider+'/'+kind]+=1
                    continue
            elif not (provider=='Sky' and SKY.fullmatch(u)):
                unsupported[str(provider)+'/'+str(kind)]+=1
                continue
            if token not in versions[u]:versions[u].append(token)
            if urls.get(u) not in stored:urls[u]=token
        elif item['path'].endswith('/senior-directory.json'):
            for pid,r in json.loads((cache/t).read_bytes()).items():
                if r.get('status')!='FOUND' or not r.get('body') or not r.get('sha256'):continue
                native=str(r.get('task',{}).get('native',''))
                if native not in roster or not re.fullmatch(r'https://www[.]fotmob[.]com/players/'+re.escape(native)+r'(?:/[a-zA-Z0-9-]+)?/?',r.get('url','')):continue
                key='https://www.fotmob.com/players/'+native
                token=r['sha256']
                versions_meta[token]=r.get('observed')
                if token not in versions[key]:versions[key].append(token)
                if key not in profiles or profiles[key][0]<r.get('observed',''):
                    profiles[key]=(r.get('observed',''),t,pid,token)
    for url,(observed,t,pid,token) in profiles.items():
        urls[url]=token
        if not (cache/token).exists():
            r=json.loads((cache/t).read_bytes())[pid]
            body=gzip.decompress(base64.b64decode(r['body'],validate=True))
            check(hashlib.sha256(body).hexdigest()==token,'PROFILE_HASH')
            (cache/token).write_bytes(body)
    return dict(catalogues=calendar,club_details=fixtures,profiles=profiles,versions=versions,
                observed=versions_meta,unsupported=dict(unsupported),records=len(records),locator_hash=digest(sorted(r['sha256'] for r in records)))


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
    with closing(sqlite3.connect(candidate.as_uri()+'?mode=ro',uri=True)) as db:
        roster={str(v) for v, in db.execute("SELECT provider_player_id FROM verified_identity_links WHERE provider='FotMob'")}
        roster.update(str(v['native']) for rows_ in context['careers'].values() for v in rows_)
        for url,t in db.execute("SELECT source_url,body_sha256 FROM persistent_source_evidence WHERE source_url IS NOT NULL"):
            if t in stored and url not in urls:urls[url]=t
    bound=inventory(cache,bindings(store,cache,parent,manifest),urls,stored,roster)
    import re
    for url,t in list(urls.items()):
        m=re.fullmatch('https://www.fotmob.com/matches/[^#]+#([0-9]+)',url)
        if m and t in stored:urls.setdefault('https://www.fotmob.com/match/'+m[1],t)
    needed={t for u,t in urls.items() if any(s in u for s in
            ('11v11.com/','skysports.com/','fotmob.com/match/','fotmob.com/players/'))}
    needed.update(t for u,ts in bound['versions'].items() for t in ts if t in stored and
                  ('skysports.com/football/' in u or '/players/' in u))
    needed.update(v['content_sha256'] for v in bound['catalogues'].values())
    needed.update(r['sha256'] for r in context['profiles'])
    originals={x['sha256'] for x in h['accepted_snapshots'].values()}
    needed.update(originals)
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
    extract(store,cache,parent,manifest,stored,by_layer,present)
    check(originals<=present,'ORIGINALS_MISSING')
    restore_frozen(context,h,cache)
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
    bound['alternates']={u:[t for t in ts if t in present and t!=urls.get(u)] for u,ts in bound['versions'].items()
                         if len(ts)>1}
    context.update(inventory=bound,archive_path=archive,matrix=matrix,views=previous,directories=list(dirs.values()),offline=True,
                   index=dict(index,urls=urls),stop_first=False,archive_origin=origin,
                   bodies={u:t for u,t in urls.items() if t in present and '11v11.com/matches/' in u},
                   captures={u:t for u,t in urls.items() if t in present and '11v11.com/matches/' not in u},
                   profiles=[r for r in context['profiles'] if r['sha256'] in present],
                   missing_material=sorted(needed-present))
    inputs=build_inputs(folder,context,None,lambda t:safe(cache,cache/t).read_bytes())
    check(inputs['matrix']['units'],'EMPTY_PRODUCTION_SCOPE')
    return inputs
