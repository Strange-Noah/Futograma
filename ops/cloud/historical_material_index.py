"""Index immutable response packs and existing match-bound raw artifacts."""
from collections import defaultdict
from pathlib import Path
import base64,gzip,hashlib,io,json,re

from squad_pipeline.cloud.quality import sha
from ops.cloud.historical_squad_material import SKY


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


def roster_sources(db,mid,club,hints):
    """A match identifier in a pack cannot establish the side or the source."""
    raw=list(db.execute("""SELECT DISTINCT a.sha256,s.url FROM squad_observations o
        JOIN raw_artifacts a ON o.artifact_id=a.artifact_id
        JOIN acquisition_sources s ON a.source_id=s.source_id
        WHERE o.match_id=? AND o.club_id=?""",(mid,club)))
    keys={(p,str(n)) for p,n in db.execute("""SELECT provider,provider_match_id
        FROM canonical_fixture_sources WHERE domain='CLUB' AND match_id=?""",(mid,))}
    for token,url in raw:
        if not token or not url:continue
        if SKY.fullmatch(url):
            yield dict(provider='Sky',sha256=token,url=url,via='ROSTER')
        for item in hints.get(mid,[]):
            if (item['sha256'],item['url'])!=(token,url):continue
            native=str(item['native'])
            if re.fullmatch(r'https://www.bundesliga.com/en/bundesliga/matchday/\d{4}-\d{4}/\d+/[a-z0-9-]+/liveticker',url):
                provider='BUNDESLIGA'
            elif re.fullmatch(r'https://www.psg.fr/en/matches/mens-football/\d{8}/[a-z0-9-]+',url):
                provider='PSG'
            else:continue
            yield dict(provider=provider,sha256=token,url=url,provider_match_id=native,
                       via='ROSTER',pack=item['pack'],registered=(provider,native) in keys)
    for item in hints.get(mid,[]):
        match=SKY.fullmatch(item['url'])
        if match and str(item['native'])==match[1]:
            yield dict(provider='Sky',sha256=item['sha256'],url=item['url'],via='PACK',pack=item['pack'])
