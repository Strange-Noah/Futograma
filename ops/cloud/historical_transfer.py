"""Resumable GitHub Release GETs for historical assets only."""
import os
import re
import time
from urllib.request import Request, build_opener
from urllib.parse import urlsplit
from urllib.error import HTTPError
from squad_pipeline.acquisition import NoRedirect
from squad_pipeline.cloud.quality import sha
from .historical_local_state import read, safe, save

CDN = ('release-assets.githubusercontent.com','objects.githubusercontent.com','github.com')


def fetch(store, item, parent, *, opener=None, pause=time.sleep, checkpoint_bytes=None):
    root = store.directory
    cache = safe(root,root/'asset-cache')
    cache.mkdir(exist_ok=True)
    ident = int(item['id'])
    size = int(item['size'])
    if ident<=0 or not 0<size<1900000000 or not re.fullmatch('[0-9a-f]{64}',item['sha256']):
        raise ValueError('BAD_ASSET_SPEC')
    binding = dict(parent=parent,id=ident,size=size,sha256=item['sha256'])
    name = str(ident)
    path, temp, meta = (safe(root,cache/(name+s)) for s in ('','.part','.json'))
    if meta.exists() and read(meta)!=binding:
        # Never carry an unverified partial prefix across parent manifests.
        if (not path.is_file() or temp.exists() or dict(read(meta),parent=parent)!=binding or
            path.stat().st_size!=size or sha(path)!=item['sha256']):
            raise ValueError('ASSET_BINDING_CHANGED')
        save(meta,binding)
    if not meta.exists():
        if path.exists() or temp.exists():
            raise ValueError('UNBOUND_PREFIX')
        save(meta,binding)
    if path.exists():
        if path.stat().st_size!=size or sha(path)!=item['sha256']:
            raise ValueError('CACHE_DIGEST')
        store.stats['reuse_bytes']+=size
        return path
    op = opener or build_opener(NoRedirect())
    for trial in range(6):
        offset = temp.stat().st_size if temp.exists() else 0
        if offset>size:
            raise ValueError('INVALID_PREFIX_LENGTH')
        if offset==size:
            if sha(temp)==item['sha256']:
                temp.replace(path)
                return path
            temp.unlink()
            store.stats['corrupt']+=1
            offset=0
        url='https://api.github.com'+store.base+'/releases/assets/'+name
        headers={'Accept':'application/octet-stream','User-Agent':'FutbolSnapshot/1.0',
                 'Authorization':'Bearer '+store.token}
        try:
            for _ in range(4):
                if offset:
                    headers['Range']='bytes=%d-'%offset
                try:
                    store.stats['http_gets']+=1
                    response=op.open(Request(url,headers=headers),timeout=75)
                    break
                except HTTPError as exc:
                    if exc.code not in (301,302,303,307,308):
                        raise
                    dest=urlsplit(exc.headers.get('Location',''))
                    if dest.scheme!='https' or dest.netloc not in CDN:
                        raise ValueError('UNSAFE_REDIRECT') from None
                    url=dest.geturl()
                    headers={'Accept':'application/octet-stream','User-Agent':'FutbolSnapshot/1.0'}
            else:
                raise ValueError('REDIRECT_LIMIT')
            with response:
                if response.status==206:
                    match=re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)',response.headers.get('Content-Range',''))
                    if not match or tuple(map(int,match.groups()))!=(offset,size-1,size):
                        raise ValueError('RANGE_MISMATCH')
                    store.stats['resumed']+=1
                elif response.status==200:
                    if offset:
                        store.stats['range_ignored']+=1
                    offset=0
                else:
                    raise ValueError('UNEXPECTED_ASSET_RESPONSE')
                with temp.open('ab' if offset else 'wb') as out:
                    for body in iter(lambda:response.read(checkpoint_bytes or 1024*1024),b''):
                        store.stats['wire_bytes']+=len(body)
                        if out.tell()+len(body)>size:
                            raise ValueError('OVERSIZE')
                        out.write(body)
                        if checkpoint_bytes and out.tell()<size:
                            out.flush()
                            os.fsync(out.fileno())
                            return None
                    out.flush()
                    os.fsync(out.fileno())
                if temp.stat().st_size==size and sha(temp)==item['sha256']:
                    temp.replace(path)
                    return path
                store.stats['short_or_corrupt']+=1
        except HTTPError as exc:
            if exc.code==416 and offset:
                temp.unlink()
            elif exc.code not in (403,408,500,502,503,504):
                raise ValueError('ASSET_HTTP_'+str(exc.code)) from None
        except OSError:
            store.stats['interrupted']+=1
        pause(min(2**trial,10))
    raise RuntimeError('ASSET_UNVERIFIED')
