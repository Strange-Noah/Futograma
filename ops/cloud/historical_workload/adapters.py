"""Content-addressed provider fields shared by archive and fresh captures."""
import hashlib
import inspect
from functools import lru_cache

import copy


@lru_cache(None)
def revision(decoder):
    return hashlib.sha256(inspect.getsource(decoder).encode()).hexdigest()


class Fields:
    def __init__(self, paths, cache):
        self.trace=[]
        self.paths, self.cache = paths, cache
        self.decoded, self.hits, self.panels = set(), set(), {}

    def read(self, kind, token, decoder, *args):
        path = self.paths.get(token)
        if path is None:
            raise ValueError('NO_BODY')
        key = f'fields-v5:{kind}:{revision(decoder)}:{token}'
        from squad_pipeline.international_store import digest
        if args:key+=':'+digest(args)
        self.trace.append([kind,token,key,'READ' if key not in self.cache else 'REUSE'])
        if key not in self.cache:
            raw=path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != token:
                self.trace[-1][-1]='CORRUPT'
                raise ValueError('CACHE_CORRUPT')
            self.decoded.add(token)
            try:
                value = decoder(raw, *args)
            except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
                value = {'decode_error': str(exc)[:100]}
            self.cache[key] = value
        else:
            self.hits.add(token)
        value = self.cache[key]
        if 'decode_error' in value:
            raise ValueError(value['decode_error'])
        return copy.deepcopy(value)

    def panel(self, token, native):
        from .facts import club_detail
        value = self.read('FotMob:national-v1:'+native, token, club_detail, native)
        self.panels[token] = value
        return value

    def sheet(self, token):
        from .facts import eleven
        return self.read('11v11:eleven4', token, eleven)
