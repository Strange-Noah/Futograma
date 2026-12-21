"""Reconcile retained club sheets with separately acquired, exact-ID match evidence."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
import sqlite3
import tarfile
from urllib.parse import urlsplit
from urllib.error import URLError
from http.client import IncompleteRead, RemoteDisconnected
import re
from squad_pipeline.live_ingest import IdentityError, Conflict

from ops.cloud import release_acceptance as release
from ops.cloud.retained_scope import discover, records
from squad_pipeline.cloud.quality import sha
from squad_pipeline.core import ROOT, BASE
from squad_pipeline.international_fotmob import parse_public_club_match, instant
from squad_pipeline.live_parse import sky_detail, torly_detail, catalogs
from squad_pipeline.live_ingest import apply_sheet
from squad_pipeline.identity_registry import resolve_club_player, CLUB_RULE
from squad_pipeline.live_sources import Client
from squad_pipeline.source_redirects import fetch_fixture_discovery
from squad_pipeline.identity_registry import lookup
from squad_pipeline.source_player_registration import register
from squad_pipeline.identity_pipeline import variants
from squad_pipeline.minute_policy import select
from squad_pipeline import pending_matches as retry


class ArchiveUnavailable(Exception):
    """Only a failed read of optional, already pinned evidence."""


class ArchiveMismatch(ValueError):
    """Reject the affected archive and escalate its tasks."""


def track(db, task, result, end, *, commit=True):
    failure=dict(result,status='SOURCE_UNAVAILABLE')
    observed=failure if result['status']=='OPEN' else result
    retry.observe(db,task,observed,os.environ['GITHUB_RUN_ID'],end)
    row=db.execute('SELECT state,next_retry_at FROM match_retry_queue WHERE match_key=?',
                   (retry.key(task),)).fetchone()
    if row:
        result['retry_state'],result['next_retry_at']=row
    if commit:
        db.commit()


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


def corroboration(db, tasks, sheets, secondary, fixture, club):
    """Bind exact, unique shirt-role identities to independently verified provider URLs."""
    links={}
    context={}
    # A successful second source has no open retry row. Include its retained
    # detail in the same match check without creating another task.
    candidates=list(tasks)
    seen={t['url'] for t in candidates if t['provider']=='Torlytics'}
    from squad_pipeline.club_calendar import effective_sheets
    rows=db.execute("""select s.version_sha,s.payload_json from live_sheets s join matches m using(match_id)
            where s.club_id=? and m.local_date=? and s.provider='Torlytics'""",(club,fixture['match_date']))
    for h,payload in effective_sheets(rows):
        saved=json.loads(payload)
        src=saved['source']
        if h not in sheets or src['url'] in seen or h!=src['sha256']:continue
        if saved['club_id']!=club or saved['provider']!=src['provider'] or saved.get('issues'):continue
        candidates.append(dict(provider='Torlytics',url=src['url'],candidate_json='{}',
                               evidence_json=json.dumps(dict(source=src))))
    for task in candidates:
        if task['provider']!='Torlytics':
            continue
        c=json.loads(task['candidate_json'])
        key=(json.loads(task['evidence_json']).get('source') or {}).get('sha256')
        if key not in sheets:
            continue
        record,raw=sheets[key]
        if record['url']!=task['url']:
            raise ValueError('RETAINED_URL_MISMATCH')
        f,ss=torly_detail(raw,dict(record,catalog_candidate=c))
        if (instant(f['kickoff'])!=instant(fixture['kickoff']) or f['score']!=fixture['score']
                or f['competition_id']!=fixture['competition_id']
                or f['home_id']!=fixture['home_id'] or f['away_id']!=fixture['away_id']
                or any(f[side+'_id'] is None and f[side+'_team']!=fixture[side+'_team'] for side in ('home','away'))):
            continue
        from squad_pipeline.club_duplicate import one_side
        own=one_side([x for x in ss if x['club_id']==club],'SECONDARY_SIDE')
        if own.get('issues') or not own['complete_squad'] or not own['complete_events']:continue
        for person in own['players']:
            pid,_=resolve_club_player(db,club,fixture['match_date'],'Torlytics',person,context=context)
            if pid is None:
                continue
            # Require the actual stable URL, not just a name certificate.
            hit=db.execute("SELECT player_id FROM verified_identity_links WHERE provider='Torlytics' AND provider_player_id=?",
                           (person['provider_key'],)).fetchone()
            if not hit:
                print('SECONDARY_ALIAS',person['name'],pid,person['shirt'],flush=True)
            if hit and hit[0]==pid:
                prior=links.get(person['provider_key'])
                if prior and (prior[1]!=pid or any(prior[0][k]!=person[k] for k in
                        ('name','shirt','role','status','derived_minutes'))):
                    raise ValueError('SECONDARY_VERSION_CONFLICT')
                links[person['provider_key']]=(person,pid,record['sha256'])
    return links


def shared_tasks(db, archive, sheets, end):
    # Both teams can use a single disclosed provider sheet. Never generate a fixture ID.
    by_url={r['url']:r for r,_ in sheets.values()}
    tasks=[]
    for r,body in records(archive):
        if not r.get('purpose','').startswith('catalog_') or urlsplit(r['url']).hostname!='www.skysports.com':
            continue
        club=int(r['purpose'].split('_')[1])
        try:
            entries=catalogs(body,'Sky',club,end)
        except ValueError as exc:
            print('::warning::Supplemental catalog rejected',club,type(exc).__name__)
            continue
        for c in entries:
            if c['url'] not in by_url or not c.get('catalog_completed'):
                continue
            c['catalog_source']=r
            tasks.append(dict(club_id=club,match_date=c['date'],url=c['url'],provider='Sky',
                candidate_json=json.dumps(c),evidence_json=json.dumps(dict(source=by_url[c['url']]))))
    return tasks


def exact_support(p, links):
    def full(x):
        return variants(x['name'])['forms'].get('LATIN_TRANSLITERATION')
    if not full(p) or len(p['name'].split())<2:
        return None
    matches=[q for q in links.values() if full(q[0])==full(p) and q[0]['role']==p['role']]
    if len(matches)>1:
        raise ValueError('AMBIGUOUS_CORROBORATION')
    if not matches:
        return None
    x=matches[0][0]
    if x['status']!=p['status'] or (str(x['shirt']).isdigit() and str(x['shirt'])!=str(p['shirt'])):
        raise ValueError('SECONDARY_ROLE_CONFLICT')
    return matches[0]


def prior_support(db, club, p, member, verified, links, day):
    # Both independent stable IDs must resolve to the same player, even for short labels.
    if verified:
        matches=[q for q in links.values() if q[1]==verified[0] and
                 str(q[0]['shirt'])==str(p['shirt']) and q[0]['role']==p['role'] and
                 q[0]['status']==p['status'] and q[0]['name']==member['name']]
        if len(matches)==1 and str(p['shirt']).isdigit() and p['name'].startswith(member['name']+' '):
            return matches[0]
        return None
    # A previous verified sheet has to identify the original provider entity by ID,
    # club, shirt and full name. Never insert a global cross-provider alias.
    if len(p['name'].split())<2 or not str(p['shirt']).isdigit():
        return None
    counterpart(p,[member])
    hits={}
    for pid,key,name in db.execute("""SELECT v.player_id,v.provider_player_id,p.display_name
        FROM verified_identity_links v JOIN players p USING(player_id) WHERE v.provider='Torlytics'"""):
        if name!=p['name'] or not key.startswith('https://torlytics.de/spieler/'):
            continue
        if db.execute("SELECT 1 FROM verified_identity_links WHERE player_id=? AND provider='FotMob'",(pid,)).fetchone():
            raise ValueError('EXISTING_OTHER_PROVIDER_ID')
        for sha256,payload in db.execute("""SELECT s.version_sha,s.payload_json FROM live_sheets s
            JOIN matches m USING(match_id) JOIN player_match_minutes a USING(match_id,club_id)
            WHERE s.club_id=? AND a.player_id=? AND m.local_date<? AND m.local_date>=date(?,'-90 days')
            ORDER BY m.local_date DESC""",(club,pid,day,day)):
            for row in json.loads(payload)['players']:
                if (row.get('player_id')==pid and row.get('provider_key')==key and row['name']==name and
                        str(row['shirt'])==str(p['shirt']) and len(sha256)==64):
                    hits[pid]=(row,pid,sha256)
        print('PRIOR_BRIDGE',club,pid,len(hits),flush=True)
    if len(hits)>1:
        raise ValueError('AMBIGUOUS_PREVIOUS_SHEETS')
    return next(iter(hits.values()),None)


def official_slot(db,club,p,member,verified):
    # A short display label supplies no identity. Use the verified full-name
    # sheet from the second provider and an independent official identity.
    if not verified or len(p['name'].split())!=1 or len(member['name'].split())<2:
        return None
    if not str(p['shirt']).isdigit() or p['name'] not in member['name'].split():
        return None
    pid=verified[0]
    if not db.execute("""SELECT 1 FROM squad_observations WHERE club_id=? AND player_id=?
          AND shirt_number=? AND source_name=?""",(club,pid,str(p['shirt']),member['name'])).fetchone():
        return None
    for row in db.execute("SELECT evidence_json FROM verified_identity_links WHERE player_id=? AND provider!='FotMob'",(pid,)):
        cert=json.loads(row[0])
        src=cert.get('source_record',{})
        if (cert.get('identity_status')=='VERIFIED' and cert.get('identity_proof') and
                src.get('authority')=='OFFICIAL' and str(club) in map(str,src.get('official_clubs',[]))
                and src.get('provider_ids') and len(src.get('source_sha256',''))==64):
            return (dict(name=member['name'],provider_key='fotmob:'+member['provider_player_id']),pid,src['source_sha256'])
    return None


def official_candidates(roster,name):
    # Rank only to select a biography for retrieval, never for acceptance.
    from squad_pipeline.identity_pipeline import similarity
    key=lambda n:variants(n)['forms'].get('LATIN_TRANSLITERATION')
    exact=[row for row in roster if key(name) and any(key(n)==key(name) for n in row.names)]
    return exact or [row for row in roster if any(similarity(n,name)>=.82 for n in row.names)]


def academy_anchor(db,club,p):
    """A missing historical shirt needs a prior, hash-backed club record and two new biographies."""
    rows=list(db.execute("""SELECT a.player_id,s.shirt_number,d.payload_json FROM players a
        JOIN squad_observations s USING(player_id)
        JOIN roster_verification_dossiers d ON d.player_id=a.player_id AND d.club_id=s.club_id
        WHERE s.club_id=? AND a.display_name=? AND s.role=?
        AND NOT EXISTS (SELECT 1 FROM verified_identity_links v WHERE v.player_id=a.player_id)
        AND NOT EXISTS (SELECT 1 FROM players other WHERE other.display_name=a.display_name
                        AND other.player_id<>a.player_id)""",(club,p['name'],p['role'])))
    if not rows or any(shirt is not None for _,shirt,_ in rows):
        return None
    evidence=[]
    for pid,_,raw in rows:
        dossier=json.loads(raw)
        if (dossier.get('academy_affiliation_status')!='VERIFIED_LEGACY_ACADEMY_ASSOCIATION'
                or dossier.get('name')!=p['name'] or str(dossier.get('club_id'))!=str(club)
                or str(dossier.get('player_id'))!=str(pid)):
            continue
        for bundle in dossier.get('academy_legacy_sources',[]):
            for source in bundle:
                if (source.get('status')=='SUCCESS' and len(source.get('sha256',''))==64
                        and source.get('url','').startswith('https://')):
                    evidence.append((pid,source['sha256']))
    return evidence[0] if evidence else None


def biography(db,club,p,member,fetch,on):
    from squad_pipeline.identity_sources import uefa_profile,uefa_squad,fotmob
    from squad_pipeline.identity_pipeline import resolve,Candidate,persist_verified_alias
    prior=list(db.execute("""SELECT DISTINCT a.player_id FROM players a JOIN squad_observations s USING(player_id)
        WHERE s.club_id=? AND a.display_name=? AND s.shirt_number=? AND s.role=?
        AND NOT EXISTS(SELECT 1 FROM verified_identity_links v WHERE v.player_id=a.player_id)""",
        (club,p['name'],str(p['shirt']),p['role'])))
    if len(prior)>1 or len(p['name'].split())<2 or not str(p['shirt']).isdigit():
        return
    academy=None if prior else academy_anchor(db,club,p)
    if not prior and not academy:
        return
    counterpart(p,[member])
    pid=prior[0][0] if prior else academy[0]
    roster=fetch('squad',club,uefa_squad)
    matching=official_candidates(roster,p['name'])
    if len(matching)!=1:
        raise ValueError('OFFICIAL_UNIQUE_CANDIDATE_REQUIRED')
    [record]=fetch('profile',matching[0].raw_fields['profile_url'],uefa_profile)
    if record.provider_ids!=matching[0].provider_ids or str(club) not in record.official_clubs:
        raise ValueError('OFFICIAL_ID_OR_CLUB_CONFLICT')
    [provider]=fetch('fotmob','https://www.fotmob.com/players/'+member['provider_player_id'],fotmob)
    if provider.provider_ids.get('FotMob')!=member['provider_player_id']:
        raise ValueError('PROFILE_MATCH_ID_CONFLICT')
    if academy and not all(p['name'] in rec.names for rec in (matching[0],record,provider)):
        raise ValueError('EXACT_ACADEMY_NAME_REQUIRED')
    checked=resolve(provider,[Candidate(pid,[p['name']],[record])])
    if (checked['identity_status']!='VERIFIED' or
            not any(x['method'] in ('INDEPENDENT_DOB_NAME_OFFICIAL_AFFILIATION',
                'INDEPENDENT_DOB_NAME_DOCUMENTED_CAREER_ASSOCIATION') and str(club) in x.get('clubs',x.get('historical_clubs',[]))
                    for x in checked['identity_proof'])):
        raise ValueError('OFFICIAL_DOB_CLUB_PROOF_REQUIRED')
    if academy:
        checked['prior_academy_source_sha256']=academy[1]
    persist_verified_alias(db,provider,checked,on)


def official_fetcher(client,entries,cache):
    from squad_pipeline.source_redirects import fetch_public_redirects
    def fetch(kind,key,parser):
        url=entries.get(str(key)) if kind=='squad' else key
        if not url:
            raise ValueError('NO_OFFICIAL_DIRECTORY')
        if url not in cache:
            if client is None:
                raise ValueError('IDENTITY_CAPTURE_MISSING')
            if kind=='fotmob':
                rec,body=fetch_fixture_discovery(client,url,'identity_profile')
            else:
                if urlsplit(url).hostname!='www.uefa.com':
                    raise Conflict('OFFICIAL_HOST_REQUIRED')
                rec,body=fetch_public_redirects(client,url,'official_identity',allowed_hosts={'www.uefa.com'})
            cache[url]=(rec,body)
        rec,body=cache[url]
        if rec.get('status')!='SUCCESS':
            raise ValueError(kind+':'+str(rec.get('error') or 'HTTP_'+str(rec.get('http_status'))))
        return parser(body.decode('utf-8','replace'),rec)
    return fetch


def reconcile(db, fixture, sheet, secondary, source, run, day, links, history, fetch):
    club=sheet['club_id']
    bindings=[]
    context={}
    for p in sheet['players']:
        existing,_=resolve_club_player(db,club,fixture['match_date'],sheet['provider'],p,context=context)
        if existing is not None:
            continue
        slot=(str(p['shirt']),p['role'])
        proof=exact_support(p,links)
        candidates=[x for x in secondary if (str(x['shirt']),x['role'])==slot]
        if len(candidates)!=1:
            raise ValueError('MISSING_OR_AMBIGUOUS_SECONDARY_SLOT:'+p['name'])
        member=candidates[0]
        fid=member['provider_player_id']
        verified=db.execute("SELECT player_id FROM verified_identity_links WHERE provider='FotMob' AND provider_player_id=?",(fid,)).fetchone()
        anchor=(club,fixture['kickoff'],sheet['provider'],sheet['source']['sha256'],p['name'],str(p['shirt']),fid,member['name'])
        if not proof and anchor not in history:
            proof=prior_support(db,club,p,member,verified,links,fixture['match_date'])
        if not proof and verified:
            proof=official_slot(db,club,p,member,verified)
        if proof:
            history[anchor]=proof
        elif anchor in history:
            proof=history[anchor]
        if proof:
            independent,known,checksum=proof
        elif not verified:
            biography(db,club,p,member,fetch,day)
        if proof and verified and proof[1]!=verified[0]:
            raise ValueError('INDEPENDENT_PLAYER_ID_CONFLICT')
        other=member if proof and verified and proof[1]==verified[0] else counterpart(p,secondary)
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
        if proof:
            pid=known
            key=independent['provider_key']
            native=independent
        else:
            pid=hit[0] if hit else register(db,club,native,source)
        if resolve_club_player(db,club,fixture['match_date'],sheet['provider'],native,context=context)[0]!=pid:
            raise Conflict('IDENTITY_BINDING_FAILED')
        bindings.append(dict(original=p['provider_key'],verified=key,locator=other['source_path'],
                             name=p['name'],provider=sheet['provider'],club=club,rule=CLUB_RULE,
                             date=fixture['match_date'],response=sheet['source']['sha256'],
                             independent=source['sha256'],secondary_id=fid,
                             scope='DATED_TENURE' if verified and pid==verified[0] and (proof or
                                   (key.startswith('fotmob:') and len(p['name'].split())>=2)) else 'MATCH_ONLY',
                             support_sha256=checksum if proof else None,player_id=pid,role=p['role'],shirt=p['shirt']))
        p['original_provider_key']=p['provider_key']
        p['provider_key']=key
    sheet['source']['match_crosscheck']=dict(source=source,bindings=bindings)
    outcome=apply_sheet(db,fixture,sheet,run,day)
    if outcome['status'] not in ('NEW_MATCH','UPDATED_MATCH','UNCHANGED') or outcome.get('updated_rows'):
        raise Conflict('ONLY_NEW_FACTS_PERMITTED')
    count=db.execute('SELECT count(*) FROM player_match_minutes').fetchone()[0]
    db.execute('SAVEPOINT repeated')
    again=apply_sheet(db,fixture,sheet,run,day)
    if again['status']!='UNCHANGED' or count!=db.execute('SELECT count(*) FROM player_match_minutes').fetchone()[0]:
        raise Conflict('NON_IDEMPOTENT_REPLAY')
    db.execute('ROLLBACK TO repeated')
    db.execute('RELEASE repeated')
    if bindings:
        # The caller owns the transaction. Do not publish a reusable proof
        # before both applications, and never replace the original snapshot.
        from squad_pipeline import canonical_fixture as cf
        mid=outcome['match_id']
        db.execute("""create table if not exists club_source_checks(scope text,unit text,state text,
                       signature text,detail text,run_id text,primary key(scope,unit))""")
        for b in bindings:
            stamp=dict(b,match_id=mid,url=sheet['source']['url'],
                       independent_provider=source.get('provider'),acquired_at=sheet['source']['acquired_at'])
            unit=cf.digest([club,mid,b['provider'],b['response'],b['original'],b['independent'],b['support_sha256']])
            saved=db.execute("select signature from club_source_checks where scope=? and unit=?",(CLUB_RULE,unit)).fetchone()
            if saved and saved[0]!=cf.digest(stamp):raise Conflict('CHANGED_IDENTITY_PROOF')
            db.execute('insert or ignore into club_source_checks values(?,?,?,?,?,?)',
                       (CLUB_RULE,unit,'VERIFIED',cf.digest(stamp),cf.encoded(stamp),run))
    return dict(outcome,bindings=len(bindings),repeat=again['status'])


def resolve_directory(client, claim, club, sheets, end, pages, cache):
    from squad_pipeline.live_sources import CLUB_FEEDS
    from squad_pipeline.live_parse import canon
    from squad_pipeline.source_redirects import fetch_public_redirects
    import re
    day=claim['kickoff'][:10]
    slug=CLUB_FEEDS[club][1]
    routes=[slug+'-results']
    if claim['competition_label']=='Champions League':
        routes+=['champions-league-scores-fixtures','champions-league-results']
    for path in routes:
        if path not in pages:
            record,data=cache.get('https://www.skysports.com/'+path) or fetch_public_redirects(client,'https://www.skysports.com/'+path,'secondary_catalog')
            pages[path]=[]
            if record.get('status')!='SUCCESS':
                print('SECONDARY_CATALOG',path,record.get('http_status'))
                continue
            try:
                items=catalogs(data.decode('utf-8','replace'),'Sky',club,end)
            except ValueError as exc:
                print('SECONDARY_CATALOG',path,str(exc)[:60])
                continue
            for item in items:
                item['catalog_source']=record
            pages[path]=items
        for c in pages[path]:
            if c['date']!=day or canon(slug) not in (c['catalog_home'],c['catalog_away']):
                continue
            if sum(x['date']==day for x in pages[path])>1 and any(
                    canon(claim[k]['name'])!=canon(c['catalog_'+k]) for k in ('home','away')):continue
            url=c['url']
            if not re.fullmatch(r'https://www[.]skysports[.]com/football/[a-z0-9-]+/teams/[0-9]+',url):
                continue
            if url.rsplit('/',1)[1]!=c['catalog_provider_id']:
                continue
            r,b=cache.get(url) or client.fetch(url,'match_detail',conditional=False)
            print('SECONDARY_SHEET',club,day,c['catalog_competition'],r.get('http_status'),flush=True)
            if r.get('status')!='SUCCESS':
                continue
            sheets[r['sha256']]=(r,b.decode('utf-8','replace'))
            return [dict(provider='Sky',club_id=club,match_date=day,url=url,
                         candidate_json=json.dumps(dict(c,club_id=club)),evidence_json=json.dumps(dict(source=r)))]
    raise ValueError('NO_VERIFIED_PRIMARY_SHEET')


def retry_changed(db,probe,claim,sheets,end):
    """Revisit a scoped business conflict only on changed input, within its review window."""
    import hashlib
    key=retry.key(probe)
    urls={v[0] for v in db.execute('SELECT url FROM match_retry_queue WHERE club_id=? AND match_date=?',
                                    (probe['club_id'],probe['date']))}
    data=[claim[k] for k in ('home','away','kickoff','competition_key')]
    from .season_recovery import side_dependencies
    data.append(side_dependencies(db,probe['club_id'],probe['date']))
    data.append(sorted((r[0]['url'],sha) for sha,r in sheets.items() if r[0].get('url') in urls))
    probe['scope_digest']=hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()
    hit=db.execute('SELECT * FROM match_retry_queue WHERE match_key=?',(key,)).fetchone()
    if not hit or hit['state']=='RESOLVED':return True
    old=json.loads(hit['candidate_json'])
    if (hit['state']!='QUARANTINED' or not old.get('business_hold')
            or old.get('scope_digest')==probe['scope_digest']):return False
    age=end-retry.dt(hit['match_completion_at'] or hit['first_observed_at'])
    if age.total_seconds()>=3600*retry.policy()['escalate_after_hours']:return False
    db.execute("""UPDATE match_retry_queue SET state='PENDING',next_retry_at=?,
               escalation_status='CHANGED_INPUT' WHERE match_key=?""",(retry.iso(end),key))
    db.commit()
    probe['reopened']=True
    return True


def complete_claim(db,club,mid,claim,sheets=None):
    from squad_pipeline.club_calendar import roster
    from squad_pipeline import canonical_fixture as cf
    if not cf.exists(db,'canonical_fixture_sources'):return False
    bound=list(db.execute("""SELECT match_id FROM canonical_fixture_sources
        WHERE domain='CLUB' AND provider='FotMob' AND provider_match_id=?""",(str(mid),)))
    if not bound and cf.exists(db,'canonical_fixtures'):
        from squad_pipeline.live_parse import canon
        for m, in db.execute("""SELECT match_id FROM canonical_fixtures
                    WHERE domain='CLUB' AND ? IN (home_key,away_key)""",('club:'+str(club),)):
            if cf.value(db,m,'kickoff')!=(cf.instant(claim['kickoff']),'VERIFIED'):continue
            meta=cf.metadata(db,m)
            if str(meta['competition_id'])==str(claim['competition_key']) and all(
                    canon(meta[k+'_team'])==canon(claim[k]['name']) for k in ('home','away')):
                bound.append((m,))
    if len(bound)!=1:return False
    canonical=bound[0][0]
    # First try the accepted side without a network request. Do not generate a
    # second failed claim solely because an old detail is absent from this run.
    if cf.exists(db,'match_retry_queue') and sheets is not None:
        rows=list(db.execute("""select * from match_retry_queue
            where club_id=? and match_date=? and provider in ('Sky','Torlytics')
            and state in ('PENDING','QUARANTINED') and last_error like 'IdentityError:%'
            and (canonical_match_id is null or canonical_match_id=?)""",
            (club,claim['kickoff'][:10],canonical)))
        if rows:
            from .season_recovery import Responses,reconcile_sources,response_key
            inputs=Responses()
            for row in rows:
                h=response_key(row)
                if h in sheets:
                    r,raw=sheets[h]
                    inputs.add(r,raw.encode())
            with db:
                checks=reconcile_sources(db,inputs,datetime.now(timezone.utc),keys={row['match_key'] for row in rows})
            held={r[0] for r in checks if r[1]=='HELD'}
            if any(row['match_key'] in held and response_key(row) in sheets for row in rows):
                return False
    return (cf.value(db,canonical,'kickoff')==(cf.instant(claim['kickoff']),'VERIFIED')
            and roster(db,canonical,club)=='COMPLETE')


def apply(db, archive, cfg, client, *, retained_cache=None):
    start,end=cfg['start'],cfg['end']
    scope,sheets=discover(archive,db,start,end)
    tasks=list(db.execute("SELECT * FROM match_retry_queue WHERE match_date BETWEEN ? AND ? AND state!='RESOLVED'",(start,end)))
    tasks.extend(shared_tasks(db, archive, sheets, end))
    cache=dict(retained_cache or {})
    if cfg.get('extra'):
        prior=ROOT/'.cloud/extra-replay.tar.gz'
        release.store(release.REF).download(cfg['extra']['asset_id'],prior)
        if sha(prior)!=cfg['extra']['sha256']:
            raise ValueError('SUPPLEMENTARY_ARCHIVE_CHANGED')
        cache={r['url']:(r,body.encode()) for r,body in records(prior)}
    if cfg.get('supplement'):
        later=ROOT/'.cloud/later-replay.tar.gz'
        release.store(release.REF).download(cfg['supplement']['asset_id'],later)
        if sha(later)!=cfg['supplement']['sha256']:
            raise ValueError('SUPPLEMENT_CHANGED')
        for r,body in records(later):
            cache[r['url']]=(r,body.encode())
    results=[]
    history={}
    pages={}
    if cfg.get('identity_asset'):
        asset=cfg['identity_asset']
        dossier=ROOT/'.cloud/identity-replay.tar.gz'
        release.store(release.REF).download(asset['asset_id'],dossier)
        if sha(dossier)!=asset['sha256']:
            raise ValueError('IDENTITY_ARCHIVE_CHANGED')
        for r,body in records(dossier):
            if r.get('purpose') in ('official_identity','identity_profile'):
                for url in [r['url'],r.get('requested_url')]:
                    if url:
                        cache[url]=(r,body.encode())
                if r.get('purpose')=='identity_profile' and '/players/' in r['url']:
                    native=r['url'].split('/players/')[1].split('/')[0]
                    if native.isdigit() and urlsplit(r['url']).hostname=='www.fotmob.com':
                        cache['https://www.fotmob.com/players/'+native]=(r,body.encode())
    fetch=official_fetcher(client,cfg.get('directories',{}),cache)
    for mid,claims in sorted(scope.items(),key=lambda i:(i[1][0]["competition_key"]=="42",i[0])):
        f=claims[0]
        if 'only' in cfg and not any(k[1]==str(mid) for k in cfg['only']):
            continue
        if cfg.get('bounds') and not cfg['bounds'][0]<=instant(f['kickoff'])<=cfg['bounds'][1]:
            continue
        disputed=any(any(c[k]!=f[k] for k in ('home','away','kickoff','competition_key')) for c in claims)
        for club in sorted({int(c['represented_team_provider_id']) for c in claims}):
            day=f['kickoff'][:10]
            task_key=(club,str(mid))
            if 'only' in cfg and task_key not in cfg['only']:
                continue
            probe=dict(task_kind='CLUB_CROSSCHECK',club_id=club,date=day,provider='FotMob',
                       provider_match_id=str(mid),url=f['url'],archive_tag=cfg['asset'])
            if cfg.get('bounds') and not cfg.get('only') and not retry_changed(db,probe,f,sheets,cfg['bounds'][1]):
                continue
            if not disputed and not probe.get('reopened') and not cfg.get('only') and complete_claim(db,club,mid,f,sheets):
                continue
            result=dict(club_id=club,match_date=day,competition=f['competition_key'],fixture=mid,status='OPEN')
            results.append(result)
            try:
                if disputed:raise Conflict('CONFLICTING_HISTORY')
                relevant=[r for r in tasks if r['club_id']==club and r['match_date']==day]
                # Never select an unrelated or absent body from an older queue entry.
                relevant=[r for r in relevant if (json.loads(r['evidence_json']).get('source') or {}).get('sha256') in sheets]
                if not relevant:
                    relevant=resolve_directory(client,f,club,sheets,end,pages,cache)
                if urlsplit(f['url']).hostname!='www.fotmob.com':
                    raise Conflict('INVALID_MATCH_LINK')
                src,b=cache.get(f['url']) or fetch_fixture_discovery(client,f['url'],'independent_club_directory')
                if src.get('status')!='SUCCESS':
                    raise ValueError(str(src.get('error') or 'HTTP_'+str(src.get('http_status'))))
                cache[f['url']]=(src,b)
                src=dict(src,provider='FotMob',provider_match_id=mid,acquired_at=src['response_timestamp'])
                match=parse_public_club_match(b.decode('utf-8','replace'),src,f,claims)
                # A calendar day is not a fixture identifier.
                def fits(t):
                    candidate=json.loads(t['candidate_json'])
                    return all(not candidate.get('catalog_'+side) or
                               canon(candidate['catalog_'+side])==canon(f[side]['name'])
                               for side in ('home','away'))
                from squad_pipeline.live_parse import canon
                relevant.sort(key=lambda t:(not fits(t),t['provider']!='Sky'))
                task=relevant[0]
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
                    links=corroboration(db,relevant,sheets,secondary,fixture,club)
                    pending=history.copy()
                    out=reconcile(db,fixture,sheet,secondary,src,os.environ['GITHUB_RUN_ID'],end,links,pending,fetch)
                history=pending
                result.update(out)
                from .season_recovery import reconcile_sources,Responses
                captures=Responses()
                for r,body in sheets.values():
                    if any(t['url']==r['url'] for t in relevant):
                        captures.add(r,body.encode())
                with db:
                    result['source_checks']=reconcile_sources(db,captures,datetime.now(timezone.utc),
                                                              keys={t['match_key'] for t in relevant if 'match_key' in dict(t)})
            except (IdentityError,Conflict) as exc:
                db.rollback()
                if str(exc) in ('INVALID_MATCH_LINK','OFFICIAL_HOST_REQUIRED','NON_IDEMPOTENT_REPLAY'):raise
                result.update(error=type(exc).__name__+':'+str(exc)[:180],kind='SIDE_CONFLICT',
                              reopen='REVIEW_CHANGED_FIXTURE_IDENTITY_OR_SHEET')
            except (TimeoutError,ConnectionError,URLError,IncompleteRead) as exc:
                db.rollback()
                result['error']='TimeoutError' if isinstance(exc,TimeoutError) else 'RemoteDisconnected:'+type(exc).__name__
            except (ValueError,KeyError,TypeError,StopIteration,RuntimeError) as exc:
                db.rollback()
                if isinstance(exc,RuntimeError) and str(exc)!='NETWORK_BUDGET_EXHAUSTED':
                    raise
                if any(k in str(exc) for k in ('RETAINED_URL_MISMATCH','REDIRECT','HASHED_VALIDATED',
                        'POLICY_RESTRICTED','DIGEST','CHECKSUM','HASH_MISMATCH','INTEGRITY')):
                    raise
                result.update(kind='SIDE_INPUT',reopen='REVIEW_CHANGED_FIXTURE_IDENTITY_OR_SHEET')
                result['error']=type(exc).__name__+':'+str(exc)[:180]
            result['task_key']=retry.key(probe)
            if cfg.get('bounds'):
                previous=cfg.get('only',{}).get(task_key)
                probe['business_hold']=bool(result.get('reopen'))
                if previous or probe.get('reopened') or result['status']=='OPEN':
                    track(db,previous or probe,result,cfg['bounds'][1])
            print('RECONCILE',json.dumps({k:v for k,v in result.items() if k!='source'}),flush=True)
    return results


def bind_daily_archive(database, tag, archive):
    """Bind outstanding cross-checks to the exact evidence uploaded before publication."""
    with closing(sqlite3.connect(database)) as db, db:
        digest=None
        for key,encoded in db.execute("SELECT match_key,candidate_json FROM match_retry_queue WHERE state IN ('PENDING','QUARANTINED')").fetchall():
            task=json.loads(encoded)
            if task.get('task_kind')=='CLUB_CROSSCHECK' and task['archive_tag']==tag and 'archive_digest' not in task:
                digest=digest or sha(archive)
                task['archive_digest']=digest
                db.execute('UPDATE match_retry_queue SET candidate_json=? WHERE match_key=?',(json.dumps(task),key))


def previous_input(tag, digest, work):
    if not re.fullmatch(r'daily-evidence-\d+',tag) or not re.fullmatch(r'[a-f0-9]{64}',digest):
        raise ValueError('UNBOUND_RECOVERY_ARCHIVE')
    store=release.store('main')
    archive=work/(tag+'.tar.gz')
    try:
        published=store.api('GET',store.base+'/releases/tags/'+tag)
        assets=[r for r in published['assets'] if r['name']=='daily-with-audits.tar.gz']
        if not assets:
            raise ArchiveUnavailable('MISSING_ASSET')
        if len(assets)!=1:
            raise ValueError('AMBIGUOUS_RECOVERY_ARCHIVE')
        store.download(assets[0]['id'],archive)
    except (TimeoutError,ConnectionError,URLError,IncompleteRead,RemoteDisconnected) as exc:
        raise ArchiveUnavailable(type(exc).__name__) from exc
    except RuntimeError as exc:
        reason=str(exc).split(' ',1)[0]
        if not re.fullmatch(r'(GITHUB_HTTP_|ASSET_DOWNLOAD_HTTP_)[0-9]{3}',reason):
            raise
        raise ArchiveUnavailable(reason) from exc
    if sha(archive)!=digest:
        raise ArchiveMismatch('CHANGED_RECOVERY_ARCHIVE')
    return archive


def daily(db, client, report, profiles, settings, start, end, asset, due=(), work=None):
    """Spend only unused club requests, in the original run and transaction domain."""
    limit=settings.get('max_requests',0)
    if type(limit) is not int or not 0<=limit<=65:
        raise ValueError('INVALID_RECOVERY_BUDGET')
    spent=client.calls
    available=min(limit,max(0,client.budget-spent))
    if not available:
        return dict(requests=0,budget=0,results=[],state='NO_BUDGET',deferred=len(due))
    start=min([start]+[instant(row['from_utc']) for row in report.get('missed_window_catchup',[])])
    cfg=dict(start=start.date().isoformat(),end=end.date().isoformat(),asset=asset,
             bounds=(start,end),directories=settings.get('directories',{}))
    # This hook runs after primary ingestion. Preserve rate limits, blocked hosts and robots.
    client.budget=spent+available
    client.hosts={'www.uefa.com','www.skysports.com','www.fotmob.com'}
    primary=profiles+client.records
    results=[]
    # Oldest group first, at most one retained archive per scheduled run.
    if due:
        tag=due[0]['archive_tag']
        group=[c for c in due if c['archive_tag']==tag]
        [digest]={c['archive_digest'] for c in group}
        try:
            archive=previous_input(tag,digest,work)
        except (ArchiveUnavailable,ArchiveMismatch) as exc:
            corrupt=isinstance(exc,ArchiveMismatch)
            reason=str(exc) if corrupt else 'ARCHIVE_UNAVAILABLE:'+str(exc)
            print(('::error::' if corrupt else '::warning::')+reason,tag,flush=True)
            for task in group:
                row=dict(status='OPEN',error=reason,club_id=task['club_id'],match_date=task['date'],
                         fixture=task['provider_match_id'],archive_tag=tag,archive_digest=digest)
                track(db,task,row,end)
                results.append(row)
        else:
            first=min(c['date'] for c in group)
            scoped=dict(cfg,start=first,asset=tag,bounds=(instant(first+'T00:00:00Z'),end),
                        only={(c['club_id'],str(c['provider_match_id'])):c for c in group})
            results.extend(apply(db,archive,scoped,client))
            attempted={(r['club_id'],str(r['fixture'])) for r in results}
            for key,task in scoped['only'].items():
                if key not in attempted:
                    row=dict(status='OPEN',error='RETRY_SCOPE_REQUIRES_REVIEW',club_id=key[0],
                             fixture=key[1],match_date=task['date'],archive_tag=tag)
                    track(db,task,row,end)
                    results.append(row)
    results.extend(apply(db,primary,cfg,client))
    deferred=len(due)-len(group) if due else 0
    return dict(requests=client.calls-spent,budget=available,results=results,deferred=deferred,
                state='OPEN' if deferred or any(r['status']=='OPEN' for r in results) else 'CHECKED')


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
    client=Client('club-'+os.environ['GITHUB_RUN_ID'],budget=65,timeout=cfg.get('timeout',18),allowed_hosts={'www.fotmob.com','www.skysports.com','www.uefa.com'})
    with closing(sqlite3.connect(database)) as db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        results=apply(db,archive,cfg,client)
    if not any(x.get('inserted_rows') for x in results):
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
