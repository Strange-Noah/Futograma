"""Reconcile retained club sheets with separately acquired, exact-ID match evidence."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
import sqlite3
import tarfile
from urllib.parse import urlsplit

from ops.cloud import release_acceptance as release
from ops.cloud.retained_scope import discover
from squad_pipeline.cloud.quality import sha
from squad_pipeline.core import ROOT, BASE
from squad_pipeline.international_fotmob import parse_public_club_match, instant
from squad_pipeline.live_parse import sky_detail, torly_detail, canon
from squad_pipeline.live_ingest import apply_sheet
from squad_pipeline.live_sources import Client
from squad_pipeline.source_redirects import fetch_fixture_discovery
from squad_pipeline.identity_registry import lookup
from squad_pipeline.source_player_registration import register
from squad_pipeline.identity_pipeline import variants
from squad_pipeline.minute_policy import select


def bind(f, sheet, claim, match):
    club=str(sheet['club_id'])
    side='home' if str(f.get('home_id'))==club else 'away'
    if (str(f.get(side+'_id'))!=club or claim[side]['id']!=club
            or str(f['competition_id'])!=match['competition_key']
            or instant(f['kickoff'])!=instant(match['kickoff_utc'])
            or f['score']!=(match['score'] or '').replace(' ','')
            or match['provider_match_id']!=claim['provider_match_id']):
        raise ValueError('ORDERED_MATCH_SCOPE_MISMATCH')
    [own]=[s for s in match['sheets'] if s['side']==side and s['provider_team_id']==club]
    if not own['complete_squad']:
        raise ValueError('INCOMPLETE_SECONDARY_LINEUP')
    return own['players']


def counterpart(p, players):
    def key(item):
        return (item['role'],str(item['shirt']),variants(item['name'])['forms'].get('LATIN_TRANSLITERATION'))
    matches=[x for x in players if key(p)==key(x)]
    if len(matches)!=1 or not str(p['shirt']).isdigit() or not key(p)[2]:
        raise ValueError('UNBOUND_PLAYER:'+p['name'])
    return matches[0]


def reconcile(db, fixture, sheet, secondary, source, run, day):
    club=sheet['club_id']
    bindings=[]
    for p in sheet['players']:
        if lookup(db,club,p) is not None:
            continue
        other=counterpart(p,secondary)
        if other['participation_status'] not in (p['status'],'BENCH_PARTICIPATION_UNKNOWN'):
            raise ValueError('MATERIAL_PARTICIPATION_CONFLICT')
        if other['minutes'] is not None and other['participation_status']==p['status']:
            decision=select([dict(status=p['status'],provider='FotMob',minutes=other['minutes']),
                             dict(status=p['status'],provider='DERIVED_CLOCK',minutes=p['derived_minutes'])])
            if not decision['accepted']:
                raise ValueError('MATERIAL_MINUTE_CONFLICT')
        key='fotmob:'+other['provider_player_id']
        native=dict(provider_key=key,name=other['name'],json_path=other['source_path'])
        hit=db.execute("SELECT player_id FROM verified_identity_links WHERE provider='FotMob' AND provider_player_id=?",
                       (other['provider_player_id'],)).fetchone()
        pid=hit[0] if hit else register(db,club,native,source)
        if lookup(db,club,native)!=pid:
            raise ValueError('IDENTITY_BINDING_FAILED')
        bindings.append(dict(original=p['provider_key'],verified=key,locator=other['source_path'],
                             player_id=pid,role=p['role'],shirt=p['shirt']))
        p['original_provider_key']=p['provider_key']
        p['provider_key']=key
    sheet['source']['match_crosscheck']=dict(source=source,bindings=bindings)
    outcome=apply_sheet(db,fixture,sheet,run,day)
    if outcome['status']!='NEW_MATCH' or outcome.get('updated_rows'):
        raise ValueError('ONLY_NEW_FACTS_PERMITTED')
    count=db.execute('SELECT count(*) FROM player_match_minutes').fetchone()[0]
    db.execute('SAVEPOINT repeated')
    again=apply_sheet(db,fixture,sheet,run,day)
    if again['status']!='UNCHANGED' or count!=db.execute('SELECT count(*) FROM player_match_minutes').fetchone()[0]:
        raise ValueError('NON_IDEMPOTENT_REPLAY')
    db.execute('ROLLBACK TO repeated')
    db.execute('RELEASE repeated')
    return dict(outcome,bindings=len(bindings),repeat=again['status'])


def apply(db, archive, cfg, client):
    start,end=cfg['start'],cfg['end']
    scope,sheets=discover(archive,db,start,end)
    tasks=list(db.execute("SELECT * FROM match_retry_queue WHERE match_date BETWEEN ? AND ? AND state!='RESOLVED'",(start,end)))
    results=[]
    for mid,claims in sorted(scope.items()):
        f=claims[0]
        if any(any(c[k]!=f[k] for k in ('home','away','kickoff','competition_key')) for c in claims):
            raise ValueError('CONFLICTING_HISTORY')
        for club in sorted({int(c['represented_team_provider_id']) for c in claims}):
            day=f['kickoff'][:10]
            if db.execute('SELECT 1 FROM player_match_minutes p JOIN matches m USING(match_id) WHERE club_id=? AND m.local_date=?',(club,day)).fetchone():
                continue
            result=dict(club_id=club,match_date=day,competition=f['competition_key'],fixture=mid,status='OPEN')
            results.append(result)
            try:
                relevant=[r for r in tasks if r['club_id']==club and r['match_date']==day]
                if not relevant:
                    raise ValueError('NO_RETAINED_PRIMARY_SHEET')
                if urlsplit(f['url']).hostname!='www.fotmob.com':
                    raise ValueError('INVALID_MATCH_LINK')
                src,b=fetch_fixture_discovery(client,f['url'],'independent_club_directory')
                if src.get('status')!='SUCCESS':
                    raise ValueError(str(src.get('error') or src.get('http_status')))
                src=dict(src,provider='FotMob',provider_match_id=mid,acquired_at=src['response_timestamp'])
                match=parse_public_club_match(b.decode('utf-8','replace'),src,f,claims)
                task=min(relevant,key=lambda t:t['provider']!='Sky')
                c=json.loads(task['candidate_json'])
                original=json.loads(task['evidence_json'])['source']
                record,raw=sheets[original['sha256']]
                if record['url']!=task['url'] or record['url']!=c['url']:
                    raise ValueError('RETAINED_URL_MISMATCH')
                fixture,ss=(sky_detail if task['provider']=='Sky' else torly_detail)(raw,dict(record,catalog_candidate=c))
                [sheet]=[x for x in ss if x['club_id']==club]
                secondary=bind(fixture,sheet,f,match)
                if task['provider']=='Torlytics':
                    # Require the opponent's own provider URL from the retained event.
                    import re
                    event=next(x for x in (json.loads(v) for v in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',raw,re.S)) if isinstance(x,dict) and x.get('@type')=='SportsEvent')
                    fixture['provider_team_keys']={}
                    for side in ['home','away']:
                        url=event[side+'Team'].get('url','')
                        if re.fullmatch('https://torlytics.de/verein/[a-z0-9-]+',url):
                            fixture['provider_team_keys'][side]=url
                if len({c['player_provider_id'] for c in claims})<2:
                    raise ValueError('INSUFFICIENT_PROFILE_SCOPE')
                sheet['source']['retained_archive']=cfg['asset']
                with db:
                    db.execute('BEGIN')
                    out=reconcile(db,fixture,sheet,secondary,src,os.environ['GITHUB_RUN_ID'],end)
                result.update(out)
            except (ValueError,KeyError,TypeError,StopIteration,RuntimeError) as exc:
                db.rollback()
                result['error']=type(exc).__name__+':'+str(exc)[:180]
            print('RECONCILE',json.dumps({k:v for k,v in result.items() if k!='source'}),flush=True)
    return results


def run(database,work,isolated=False):
    release.guard()
    if not isolated:
        raise ValueError('ISOLATED_ONLY')
    cfg=json.loads(os.environ['REVIEW_INPUT'])
    if sha(work/'input.sqlite')!=cfg['db']:
        raise ValueError('INPUT_HASH_CHANGED')
    archive=work/'retained.tar.gz'
    release.store(release.REF).download(cfg['asset'],archive)
    if sha(archive)!=cfg['sha256']:
        raise ValueError('EVIDENCE_CHANGED')
    client=Client('club-'+os.environ['GITHUB_RUN_ID'],budget=65,allowed_hosts={'www.fotmob.com'})
    with closing(sqlite3.connect(database)) as db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        results=apply(db,archive,cfg,client)
    if not any(x['status']=='NEW_MATCH' for x in results):
        raise ValueError('NO_VERIFIED_INCREMENT')
    latest=BASE/'audit/live_deployment/latest_run.json'
    latest.parent.mkdir(parents=True,exist_ok=True)
    latest.write_text(json.dumps(dict(results=results,catalogs=[],window_start_utc=cfg['start'],status='SUPPLEMENTARY_REPLAY')))
    evidence=work/'reconciliation.tar.gz'
    with tarfile.open(evidence,'w:gz') as pack:
        for r in client.records:
            if r.get('path'):
                file=(ROOT/r['path']).resolve()
                if not file.is_relative_to(ROOT):
                    raise ValueError('UNSAFE_CAPTURE')
                pack.add(file,arcname=r['path'])
                pack.add(file.with_suffix('.metadata.json'),arcname='metadata/'+file.stem+'.metadata.json')
        pack.add(latest,arcname='scope.json')
    return dict(evidence_tag='club-reconciliation-'+os.environ['GITHUB_RUN_ID'],evidence_archive=str(evidence),
                retained=cfg,replay=results,quarantine_policy='PRESERVED_PENDING_REVIEW')


def main():
    release.guard()
    s=release.store(release.REF)
    cfg=json.loads(os.environ['REVIEW_INPUT'])
    head,pointer=s.head()
    if head!=os.environ['GITHUB_SHA'] or pointer['current']['database']['sha256']!=cfg['db']:
        raise ValueError('STALE_RECOVERY_HEAD')
    if release.store('main').head()[0]!=cfg['production']:
        raise ValueError('STALE_PRODUCTION_BASE')
    release.run=run
    release.producer(expected_input=(head,pointer),expected_destination=head)


if __name__=='__main__':
    main()
