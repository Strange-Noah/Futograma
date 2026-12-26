"""Content-addressed provider fields shared by archive and fresh captures."""
import hashlib
import inspect
from functools import lru_cache

from squad_pipeline.cloud.quality import sha


@lru_cache(None)
def revision(decoder):
    return hashlib.sha256(inspect.getsource(decoder).encode()).hexdigest()


class Fields:
    def __init__(self, paths, cache):
        self.paths, self.cache = paths, cache
        self.decoded, self.hits, self.panels = set(), set(), {}

    def read(self, kind, token, decoder, *args):
        path = self.paths.get(token)
        if path is None:
            raise ValueError('NO_BODY')
        key = f'fields-v5:{kind}:{revision(decoder)}:{token}'
        if key not in self.cache:
            if sha(path) != token:
                raise RuntimeError('EVIDENCE_DIGEST_CHANGED')
            self.decoded.add(token)
            try:
                value = decoder(path.read_bytes(), *args)
            except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
                value = {'decode_error': str(exc)[:100]}
            self.cache[key] = value
        else:
            self.hits.add(token)
        value = self.cache[key]
        if 'decode_error' in value:
            raise ValueError(value['decode_error'])
        return value

    def panel(self, token, native):
        from .facts import club_detail
        value = self.read('FotMob:national-v1:'+native, token, club_detail, native)
        self.panels[token] = value
        return value

    def sheet(self, token):
        from .facts import eleven
        return self.read('11v11:eleven4', token, eleven)
