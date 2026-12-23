"""Index immutable response packs and existing match-bound raw artifacts."""
from collections import defaultdict
from pathlib import Path
import base64,gzip,hashlib,io,json,re

from squad_pipeline.cloud.quality import sha
from ops.cloud.historical_squad_material import SKY


def references(root,track,spec,database,*,required=None):
    """Recover an archive only through the checked-out handoff and its two matching reports."""
    prior=track.get('autonomous',{})
    refs={}
    def include(item):
        if required is not None and item['sha256'] not in required:
            return
        if refs.setdefault(item['path'],item['sha256'])!=item['sha256']:raise ValueError('REPLAY_PACK_CONFLICT')
    for item in [*prior.get('response_bundles',[]),*spec.get('response_bundles',[])]:include(item)
    path=track.get('report','')
    if required is None and re.fullmatch(r'reports/historical/\d{8}/[A-Za-z0-9_-]+\.md',path):
        start=(root/path).with_suffix('')
        evidence,club=(start.with_name(start.name+s) for s in ('-evidence.json','-club.json'))
        if evidence.is_file() and club.is_file():
            e,c=(json.loads(p.read_bytes()) for p in (evidence,club))
            name=e.get('rawArchive')
            if (name and e.get('db')==database and str(e.get('run','')).split('/')[-1]==str(prior.get('epoch'))
                    and re.fullmatch(r'[A-Za-z0-9_-]+-sources\.json',name)):
                p=start.with_name(name)
                if (not p.resolve().is_relative_to((root/'reports/historical').resolve()) or p.stat().st_size>64000000
                        or any(e[k]!=c[k] for k in ('task','code','db','candidate','head','run'))):
                    raise ValueError('REPLAY_REPORT_BINDING')
                index=json.loads(p.read_bytes())['bundles']
                for group,record in zip(index,c['rawIndex'],strict=True):
                    keys=('match','native','sha256','url','size','offset')
                    if (record['encodedCheck'] is not True or
                            any(group[k]!=record[k] for k in ('provider_group','raw_bytes','encoded_sha256')) or
                            [{k:i[k] for k in keys} for i in group['index']]!=record['index']):
                        raise ValueError('REPLAY_REPORT_INDEX')
                include(dict(path=str(p.relative_to(root)),sha256=sha(p)))
    return [dict(path=k,sha256=v) for k,v in sorted(refs.items())]


def unpack(root,refs,work,index):
    """Only explicitly pinned private inputs. The index supplies hints, never facts."""
    hints=defaultdict(list)
    for ref in refs:
        p=(root/ref['path']).resolve()
        if not p.is_relative_to((root/'reports/historical').resolve()) or p.stat().st_size>64000000 or sha(p)!=ref['sha256']:
            raise ValueError('REPLAY_PACK_BINDING')
        for group in json.loads(p.read_bytes())['bundles']:
            data=group['payload'].encode('ascii')
            if hashlib.sha256(data).hexdigest()!=group['encoded_sha256']:
                raise ValueError('REPLAY_PACK_ENCODING')
            with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode(data,validate=True))) as stream:
                raw=stream.read(64000001)
            if len(raw)>64000000 or len(raw)!=group['raw_bytes']:raise ValueError('REPLAY_PACK_SIZE')
            for row in group['index']:
                lo,size,token=row['offset'],row['size'],row['sha256']
                body=raw[lo:lo+size]
                if lo<0 or size<=0 or len(body)!=size or hashlib.sha256(body).hexdigest()!=token:
                    raise ValueError('REPLAY_PACK_RESPONSE')
                if token not in index[0]:
                    path=work/'replay-bodies'/(token+'.response')
                    path.parent.mkdir(exist_ok=True)
                    path.write_bytes(body)
                    index[0][token]=path
                if sha(index[0][token])!=token:raise ValueError('REPLAY_BODY_CHANGED')
                hints[row['match']].append(dict(row,pack=ref['sha256']))
    return hints


PSG_DETAIL=re.compile(r'https://www\.psg\.fr/en/matches/mens-football/\d{8}/[a-z0-9-]+')


def packed_panel(db,mid,item,raw,keys):
    """A verified capture may restore a missing locator, never a conflicting match ID."""
    native=str(item['native'])
    url,token=item['url'],item['sha256']
    declared=item.get('declared_ids') or {}
    meta=item.get('metadata') or {}
    if (not native or not declared.get('team') or declared.get('match')!=native or
            (meta.get('url'),meta.get('returned_resource_url',url),meta.get('http_status'),
             meta.get('sha256'),meta.get('size'),meta.get('status'))!=(url,url,200,token,item['size'],'SUCCESS')):
        return None,'CAPTURE_BINDING'
    if db.execute("""SELECT 1 FROM canonical_fixture_sources WHERE domain='CLUB' AND provider='PSG'
            AND ((provider_match_id=? AND match_id<>?) OR (provider_match_id<>? AND match_id=?))""",
            (native,mid,native,mid)).fetchone():
        return None,'FIXTURE_ID_CONFLICT'
    if any(PSG_DETAIL.fullmatch(loc or '') and loc!=url for _,loc in raw):
        return None,'ROSTER_DETAIL_CONFLICT'
    registered=('PSG',native) in keys
    if not raw or any(not digest for digest,_ in raw):
        return None,'MISSING_ROSTER_ORIGIN'
    same=all(digest==token for digest,_ in raw)
    if not same and not registered:
        return None,'NO_DIGEST_OR_REGISTRATION'
    return dict(provider='PSG',provider_match_id=native,sha256=token,url=url,
                via='ROSTER' if same else 'REGISTERED_EVENT',registered=registered,
                declared=declared,pack=item['pack']),None


def roster_sources(db,mid,club,hints,review=None):
    """A match identifier in a pack cannot establish the side or the source."""
    raw=list(db.execute("""SELECT DISTINCT a.sha256,s.url FROM squad_observations o
        JOIN raw_artifacts a ON o.artifact_id=a.artifact_id
        LEFT JOIN acquisition_sources s ON a.source_id=s.source_id
        WHERE o.match_id=? AND o.club_id=?""",(mid,club)))
    keys={(p,str(n)) for p,n in db.execute("""SELECT provider,provider_match_id
        FROM canonical_fixture_sources WHERE domain='CLUB' AND match_id=?""",(mid,))}
    panels=[i for i in hints.get(mid,[]) if PSG_DETAIL.fullmatch(i['url'])]
    for item in panels:
        src,reason=packed_panel(db,mid,item,raw,keys)
        if len({str(i['native']) for i in panels})>1:
            reason='MULTIPLE_PANEL_IDS'
        if review is not None:
            review.append(dict(match=mid,club=club,provider='PSG',sha256=item['sha256'],
                               route=reason or src['via'],observed_origins=len(raw)))
        if not reason:yield src
    for token,url in raw:
        if not token or not url:continue
        if SKY.fullmatch(url):
            yield dict(provider='Sky',sha256=token,url=url,via='ROSTER')
        known=[dict(sha256=token,url=url,native=n,pack=None) for p,n in keys
               if (p=='PSG' and url.startswith('https://www.psg.fr/')) or
                  (p=='BUNDESLIGA' and url.startswith('https://www.bundesliga.com/'))]
        for item in [*hints.get(mid,[]),*known]:
            if (item['sha256'],item['url'])!=(token,url):continue
            native=str(item['native'])
            if re.fullmatch(r'https://www\.bundesliga\.com/en/bundesliga/matchday/\d{4}-\d{4}/\d+/[a-z0-9-]+/liveticker',url):
                provider='BUNDESLIGA'
            elif PSG_DETAIL.fullmatch(url) and not panels:
                provider='PSG'
            else:continue
            if db.execute("""SELECT 1 FROM canonical_fixture_sources WHERE domain='CLUB' AND provider=? AND
                    ((match_id<>? AND provider_match_id=?) OR (match_id=? AND provider_match_id<>?))""",
                    (provider,mid,native,mid,native)).fetchone():continue
            yield dict(provider=provider,sha256=token,url=url,provider_match_id=native,
                       via='ROSTER',pack=item['pack'],registered=(provider,native) in keys)
    for item in hints.get(mid,[]):
        # DFL's official event feed and roster are distinct documents.
        # The independent feed must be registered for this exact canonical match.
        meta=item.get('metadata') or {}
        declared=item.get('declared_ids') or {}
        if (('BUNDESLIGA',str(item['native'])) in keys
            and re.fullmatch(r'https://www\.bundesliga\.com/en/bundesliga/matchday/\d{4}-\d{4}/\d+/[a-z0-9-]+/liveticker',item['url'])
            and (meta.get('url'),meta.get('http_status'),meta.get('sha256'),declared.get('match'))==
                (item['url'],200,item['sha256'],item['native'])
            and not db.execute("""SELECT 1 FROM canonical_fixture_sources WHERE domain='CLUB'
                AND provider='BUNDESLIGA' AND ((provider_match_id=? AND match_id<>?) OR
                (provider_match_id<>? AND match_id=?))""",(item['native'],mid,item['native'],mid)).fetchone()):
            yield dict(provider='BUNDESLIGA',provider_match_id=item['native'],via='REGISTERED_EVENT',
                       pack=item['pack'],url=item['url'],sha256=item['sha256'],declared=declared)
        match=SKY.fullmatch(item['url'])
        if match and str(item['native'])==match[1]:
            yield dict(provider='Sky',sha256=item['sha256'],url=item['url'],via='PACK',pack=item['pack'])

def materialize_window(graph,key,read_object,folder):
    """Resolve a requested business window only. No implicit fetch on a cache miss."""
    from .historical_squad_material import index
    from squad_pipeline.international_store import digest
    row=graph['groups'][key]
    if digest(row['scope'])!=key or row['scope']['database']!=graph['database']:
        raise ValueError('UNBOUND_WINDOW')
    x={name:json.loads(read_object(token)) for name,token in row['inputs'].items()}
    need=set(row['dependencies']['raw'])
    for token in sorted(need):
        if not re.fullmatch('[a-f0-9]{64}',token):
            raise ValueError('BAD_OBJECT')
        path=folder/(token+'.response')
        if not path.exists():
            path.write_bytes(read_object(token))
    bodies,_=index(folder,required=need)
    if bodies.keys()!=need:
        raise ValueError('NOT_LOADED_NOT_VERIFIED')
    x['objects']={t:p.read_bytes() for t,p in bodies.items()}
    return x


def select_material(base,refs,stock,queue,prior):
    """A request is a team-season/date predicate. Enumerate disclosed links, never infer absent results."""
    from squad_pipeline.international_store import digest
    seen=set()
    for directory in prior['directories']:
        items=[]
        for item in directory.get('match_links',[]):
            if not any(team==directory['url'] and lo<=item['day']<hi for team,lo,hi in prior['windows']):
                continue
            t=prior['bodies'].get(item['url'])
            if not t:
                prior['unloaded'].append(item['url'])
                continue
            if (item['provider'],t) in seen:
                continue
            seen.add((item['provider'],t))
            if t not in stock or sha(stock[t])!=t:
                raise ValueError('NOT_LOADED_NOT_VERIFIED')
            refs[item['url']]=dict(sha256=t)
            items.append(item)
        if items:
            base['directories'].append(dict(url=directory['url'],match_links=items))
    return dict(tasks={},calls=0,bytes=0,waiting=len(prior['unloaded']),pages={},holds=prior.get('holds',{}),
                unloaded=prior['unloaded'],queue_digest=digest(queue),selected=len(seen))
