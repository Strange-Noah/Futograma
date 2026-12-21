"""Cross-check an isolated recovery by traversing hash-verified personal histories."""
from collections import defaultdict, Counter
from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import tarfile
from urllib.parse import urlsplit

from ops.cloud.release_acceptance import guard, store, REF
from squad_pipeline.cloud.quality import sha, readonly
from squad_pipeline.core import ROOT
from squad_pipeline.identity_registry import lookup
from squad_pipeline.international_discovery import profile_hints
from squad_pipeline.international_fotmob import parse_public_club_match
from squad_pipeline.live_parse import sky_detail, torly_detail
from squad_pipeline.live_sources import Client
from squad_pipeline.source_redirects import fetch_fixture_discovery


def records(archive,*,wanted=None,binary=False):
    # During the daily run the same evidence has not yet been packed.
    if isinstance(archive, (list,tuple)):
        seen=set()
        for rec in archive:
            if rec.get('http_status')!=200 or rec.get('status')!='SUCCESS':
                continue
            if wanted is not None and (rec['url'],rec['sha256']) not in wanted:continue
            key=(rec['url'],rec.get('purpose'),rec['sha256'])
            if key in seen:
                continue
            raw=(ROOT/rec['path']).resolve()
            if not raw.is_relative_to(ROOT) or not raw.is_file() or raw.stat().st_size>6000000:
                raise ValueError('INVALID_SOURCE_BODY')
            b=raw.read_bytes()
            if hashlib.sha256(b).hexdigest()!=rec['sha256']:
                raise ValueError('RETAINED_CAPTURE_HASH')
            seen.add(key)
            yield rec,b if binary else b.decode('utf-8','replace')
        return
    # Avoid rewinding the compressed Release for every metadata/body pair.
    pending={}
    with tarfile.open(archive,'r|*') as package:
        for item in package:
            if item.isfile() and item.name.startswith('metadata/') and item.name.endswith('.metadata.json'):
                rec=json.load(package.extractfile(item))
                if rec.get('http_status')==200 and (wanted is None or (rec['url'],rec['sha256']) in wanted):
                    pending.setdefault(rec['path'],[]).append(rec)
    with tarfile.open(archive,'r|*') as package:
        for body in package:
            if body.name not in pending:
                continue
            if not body.isfile() or body.size>6000000:
                raise ValueError('INVALID_SOURCE_BODY')
            b=package.extractfile(body).read()
            for rec in pending.pop(body.name):
                if hashlib.sha256(b).hexdigest()!=rec['sha256']:
                    raise ValueError('RETAINED_CAPTURE_HASH')
                yield rec,b if binary else b.decode('utf-8','replace')
    if pending:
        raise ValueError('MISSING_RETAINED_CAPTURE')


def discover(archive,db,start,end):
    scope=defaultdict(list)
    sheets={}
    clubs={str(r[0]) for r in db.execute('SELECT club_id FROM clubs')}
    rejected=Counter()
    for rec,raw in records(archive):
        url=rec.get('requested_url') or rec['url']
        match=re.fullmatch('https://www[.]fotmob[.]com/players/([0-9]+)',url)
        if rec.get('purpose')=='match_detail':
            sheets[rec['sha256']]=(rec,raw)
        if not match:
            continue
        try:
            hints=profile_hints(raw,rec,start,end,include_club=True)
            if hints['provider_player_id']!=match[1]:
                raise ValueError('PROFILE_ID')
            for f in hints['matches']:
                if f['domain']=='CLUB' and f['represented_team_provider_id'] in clubs:
                    scope[f['provider_match_id']].append(f)
        except (ValueError,KeyError,TypeError) as exc:
            rejected[str(exc)[:80]]+=1
    print('DISCOVERY',len(scope),len(sheets),dict(rejected),flush=True)
    return scope,sheets


def inspect(db,archive,start,end):
    scope,sheets=discover(archive,db,start,end)
    client=Client('review-'+os.environ['GITHUB_RUN_ID'],budget=65,allowed_hosts={'www.fotmob.com'})
    tasks=list(db.execute("SELECT * FROM match_retry_queue WHERE match_date BETWEEN ? AND ? AND state!='RESOLVED'",(start,end)))
    for mid,claims in sorted(scope.items()):
        f=claims[0]
        if any(any(c[k]!=f[k] for k in ('home','away','kickoff','competition_key')) for c in claims):
            print('INCONSISTENT_HISTORY',mid)
            continue
        club=int(f['represented_team_provider_id'])
        print('DIRECTORY',club,f['kickoff'],f['competition_key'],f['competition_label'],mid,len(claims),flush=True)
        if not any(t['club_id']==club and t['match_date']==f['kickoff'][:10] for t in tasks):
            continue
        if urlsplit(f['url']).hostname!='www.fotmob.com':
            continue
        try:
            src,b=fetch_fixture_discovery(client,f['url'],'independent_club_directory')
            if src.get('status')!='SUCCESS':
                raise ValueError(str(src.get('error') or src.get('http_status')))
            report=parse_public_club_match(b.decode('utf-8','replace'),src,f,claims)
            sheet=next(x for x in report['sheets'] if x['provider_team_id']==str(club))
            print('SHEET',mid,sheet['complete_squad'],report['score'],[(x['name'],x['shirt'],x['role']) for x in sheet['players']
                  if not lookup(db,club,dict(name=x['name'],provider_key='fotmob:'+x['provider_player_id']))],flush=True)
        except (KeyError,TypeError,ValueError,StopIteration) as exc:
            print('UNAVAILABLE',mid,str(exc)[:150],flush=True)
    for task in tasks:
        c=json.loads(task['candidate_json'])
        src=json.loads(task['evidence_json']).get('source') or {}
        if src.get('sha256') not in sheets:
            continue
        record,raw=sheets[src['sha256']]
        try:
            f,ss=(sky_detail if task['provider']=='Sky' else torly_detail)(raw,dict(record,catalog_candidate=c))
            own=next(x for x in ss if x['club_id']==task['club_id'])
            unknown=[(p['name'],p['shirt'],p['role'],p['provider_key']) for p in own['players'] if not lookup(db,task['club_id'],p)]
            print('SCOPE',task['provider'],task['club_id'],task['match_date'],f['competition_id'],f['home_team'],f['away_team'],f['score'],unknown)
        except (KeyError,TypeError,ValueError,StopIteration) as exc:
            print('REPLAY_ERROR',task['club_id'],str(exc)[:120])


def main():
    guard()
    cfg=json.loads(os.environ['REVIEW_INPUT'])
    path=ROOT/'.cloud/scope'
    path.mkdir(parents=True)
    s=store(REF)
    head,p=s.restore(path/'snapshot.sqlite')
    if head!=cfg['head'] or p['current']['database']['sha256']!=cfg['db']:
        raise ValueError('REVIEW_BASE_CHANGED')
    s.download(cfg['asset'],path/'archive')
    if sha(path/'archive')!=cfg['sha256']:
        raise ValueError('ARCHIVE_CHANGED')
    with closing(readonly(path/'snapshot.sqlite')) as db:
        import sqlite3
        db.row_factory=sqlite3.Row
        inspect(db,path/'archive',cfg['start'],cfg['end'])


if __name__=='__main__':
    main()
