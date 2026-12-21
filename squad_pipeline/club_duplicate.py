"""Close a duplicate source task only against a unique independently recorded club side."""
from collections import Counter
from contextlib import closing
import gzip
import os
import zlib
import hashlib
import json
import re
import sqlite3

from . import canonical_fixture as cf
from .club_calendar import roster
from .identity_registry import lookup
from .live_parse import canon, torly_detail
from .pending_matches import key

ERROR = 'ValueError:POSSIBLE_EXISTING_FIXTURE_REQUIRES_ENTITY_EVIDENCE'
RULE = 'duplicate-fixture-v2-effective-streams'


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def match(db, fixture, club, *, names=None):
    matches = []
    for mid, home, away in db.execute("""SELECT match_id,home_key,away_key
            FROM canonical_fixtures WHERE domain='CLUB' AND competition_key=?
            AND ? IN (home_key,away_key)""", (str(fixture['competition_id']), 'club:'+str(club))):
        if cf.value(db, mid, 'kickoff') == (cf.instant(fixture['kickoff']), 'VERIFIED'):
            matches.append((mid,home,away))
    require(len(matches)==1, 'NO_UNIQUE_KICKOFF')
    mid,home,away = matches[0]
    meta = cf.metadata(db,mid)
    for side,team in [('home',home),('away',away)]:
        known = cf.resolve_entity(db,'TEAM','Torlytics',fixture['source_team_names'][side])
        require(known in (None,team), 'ENTITY_CONFLICT')
        if fixture.get(side+'_id') is not None:
            require(team=='club:'+str(fixture[side+'_id']), 'ORDER_CONFLICT')
        require(canon(meta[side+'_team'])==fixture[side+'_team'] or known==team or (names and names(fixture[side+'_team'],canon(meta[side+'_team']))), 'ORDERED_TEAMS')
    score = cf.score_fields(fixture['score'])
    require(set(score)=={'home_score','away_score'} and all(
        cf.value(db,mid,k)==(v,'VERIFIED') for k,v in score.items()), 'SCORE_CONFLICT')
    require(cf.value(db,mid,'match_status') in (('FINISHED','VERIFIED'),('COMPLETED','VERIFIED')), 'NOT_FINAL')
    return mid


def compare_players(db, club, left, right, *, association=None,day=None,mid=None):
    def indexed(sheet):
        require(sheet['complete_squad'] is True and sheet['complete_events'] is True
                and not sheet.get('issues') and sheet['club_id']==club, 'SHEET_INCOMPLETE:'+','.join(sheet.get('issues') or ['STRUCTURE']))
        rows=sheet['players']
        slots={(str(p['shirt']),p['role']):p for p in rows}
        require(len(slots)==len(rows)>11 and all(k[0].isdigit() for k in slots)
                and sum(p['status']=='STARTER' for p in rows)==11, 'SLOTS')
        return slots
    original,independent=indexed(left),indexed(right)
    if association is not None:
        # A source omitting unused substitutes can corroborate a fixture. It cannot
        # certify the omitted people, an absence or a zero-minute appearance.
        require(original.keys()<=independent.keys(),'BENCH_DIFFERENCE')
        for k in sorted(independent.keys()-original.keys()):
            p=independent[k]
            require(k[1]=='bench' and p['status']=='UNUSED_SUBSTITUTE' and p['derived_minutes']==0,'MISSING_ACTIVE')
            association.append(k)
    else:
        require(original.keys()==independent.keys(), 'BENCH_DIFFERENCE')
    context={}
    for slot,item in original.items():
        other=independent[slot]
        require(item['status']==other['status'] and item['derived_minutes'] is not None,'PARTICIPATION')
        if item['derived_minutes']!=other['derived_minutes']:
            from .club_calendar import agrees
            fact=db.execute("""select minutes,participation_status from player_match_minutes
                    where club_id=? and match_id=? and player_id=?""",(club,mid,other['player_id'])).fetchone() if mid else None
            require(fact and agrees(db,mid,club,left,dict(item,player_id=other['player_id']),fact[:])
                    and agrees(db,mid,club,right,other,fact[:]),'PARTICIPATION')
        if day:
            from .identity_registry import resolve_club_player
            person,_=resolve_club_player(db,club,day,left['provider'],item,match_id=mid,context=context)
        else:
            person=lookup(db,club,item)
        if person is None and association is not None:
            from .identity_sources import key
            require(len(item['name'].split())>=2 and key(item['name'])==key(other['name'])
                    and len([p for p in independent.values() if key(p['name'])==key(item['name'])])==1
                    and len([p for p in original.values() if key(p['name'])==key(item['name'])])==1,'IDENTITY')
            # Same event, complete active roster, identical full name, role, shirt,
            # status and clock. This creates no reusable player mapping.
            person=other['player_id']
        require(person==other['player_id'] and other['player_id'] is not None, 'IDENTITY')
    return len(original)


def one_side(items, label):
    require(items, 'MISSING_'+label)
    require(len(items)==1, 'DUPLICATE_'+label)
    return items[0]


def independent_sheets(db, club, mid):
    """Keep tied, undated and independent URL streams for unanimous review."""
    from .club_calendar import effective_sheets
    rows=list(db.execute("""select version_sha,payload_json from live_sheets
                 where club_id=? and match_id=? and provider='Sky'""",(club,mid)))
    for digest,payload in rows:
        s=json.loads(payload)
        src=s['source']
        require(s['club_id']==club and s['match_id']==mid and s['provider']==src['provider']=='Sky'
                and re.fullmatch('[a-f0-9]{64}',digest) and digest==src['sha256']
                and re.match(r'https://(?:www[.])?(?:skysports[.]com|sport[.]sky[.]de)/',src['url']),
                'SKY_SCOPE_OR_DIGEST')
    live=[json.loads(v) for _,v in sorted(effective_sheets(rows))]
    require(live,'MISSING_SKY')
    def signature(s):
        require(s['complete_squad'] and s['complete_events'] and not s.get('issues'),'SKY_ISSUE:'+','.join(s.get('issues') or ['INCOMPLETE']))
        players=s['players']
        require(len({p['player_id'] for p in players})==len(players)
                and all(p['player_id'] is not None for p in players),'SKY_IDENTITIES')
        return sorted((str(p['shirt']),p['role'],p['player_id'],p['status'],
                       p['derived_minutes'],p.get('reported_minutes')) for p in players)
    first=signature(live[0])
    require(all(signature(s)==first for s in live[1:]),'CONFLICTING_EFFECTIVE_SKY')
    return live


def verify(db,t,src,raw,*,names=None):
    club=t['club_id']
    candidate=json.loads(t['candidate_json'])
    require(not candidate.get('manual_hold') and t.get('escalation_status') not in ('MANUAL_HOLD','HUMAN_HOLD'),'MANUAL_HOLD')
    require(t['url']==src['url']==candidate['url'] and candidate['club_id']==club
            and candidate['provider']==t['provider']=='Torlytics'
            and t['match_key']==key(candidate) and t['provider_match_id']==t['url'].rsplit('/',1)[-1]
            and re.fullmatch(r'https://torlytics[.]de/spiel/[a-z0-9-]+',t['url']), 'SOURCE_SCOPE')
    require(src['status']=='SUCCESS' and src['http_status']==200 and src.get('transport_mode')=='REAL_HTTP' and
            hashlib.sha256(raw).hexdigest()==src['sha256'], 'SOURCE_INTEGRITY')
    f,sheets=torly_detail(raw.decode(),src)
    require(f['match_date']==candidate['date']==t['match_date'], 'DATE')
    mid=match(db,f,club,names=names)
    state=roster(db,mid,club)
    require(t['canonical_match_id'] in (None,mid) and (state=='COMPLETE' or (names and state=='PARTIAL')), 'SIDE_NOT_VERIFIED')
    original=one_side([s for s in sheets if s['club_id']==club],'PRIMARY_SIDE')
    if state=='PARTIAL':
        saved=one_side(db.execute("""select detail from club_source_checks where scope='club-partial-v1' and unit=?
                         and state='PARTIAL'""",(str(club)+'/'+mid,)).fetchall(),'PARTIAL_SIDE')
        detail=json.loads(saved[0])
        require(detail['mid']==mid and detail['club']==club and detail['source']['provider']=='Sky','PARTIAL_SCOPE')
        independent=dict(match_id=mid,club_id=club,source=detail['source'],players=detail['primary'],
                         complete_squad=True,complete_events=True)
        require(src['sha256'] in detail['source']['crosscheck']['hashes'],'CHANGED_SOURCE')
        for p in independent['players']:
            if p['player_id'] is None:
                require(p['status']=='UNUSED_SUBSTITUTE' and p['role']=='bench','ACTIVE_PLAYER_MISSING')
                continue
            row=db.execute('select participation_status,minutes from player_match_minutes where match_id=? and club_id=? and player_id=?',
                           (mid,club,p['player_id'])).fetchone()
            require(row and row[:]==(p['status'],p['derived_minutes']),'PARTIAL_FACT')
        effective=[independent]
    else:
        effective=independent_sheets(db,club,mid)
        independent=effective[0]
    sky=independent['source']
    require(sky['provider']=='Sky' and independent['match_id']==mid and
            re.fullmatch('[a-f0-9]{64}',sky['sha256']) and sky['sha256']!=src['sha256'], 'INDEPENDENT_SOURCE')
    omitted=[] if names is not None else None
    count=compare_players(db,club,original,independent,association=omitted,day=f['match_date'],mid=mid)
    return mid,dict(rule=RULE,unused_not_listed=omitted,club=club,match_id=mid,url=t['url'],sha256=src['sha256'],
                    effective_sha256=sorted({s['source']['sha256'] for s in effective}),
                    independent_sha256=sky['sha256'],slots=count,kickoff=f['kickoff'],
                    score=f['score'],competition=f['competition_id'],ordered=[f['home_team'],f['away_team']])


def close(db,t,mid,proof,at):
    require(db.in_transaction,'TRANSACTION_REQUIRED')
    for provider_id in (t['url'],t['provider_match_id']):
        existing=db.execute("""SELECT match_id FROM canonical_fixture_sources WHERE
            domain='CLUB' AND provider='Torlytics' AND provider_match_id=?""",(provider_id,)).fetchone()
        require(not existing or existing[0]==mid, 'PRIOR_BINDING')
    db.execute("INSERT OR IGNORE INTO canonical_fixture_sources VALUES('CLUB','Torlytics',?,?,?)",
               (t['provider_match_id'],mid,cf.encoded(proof)))
    event=cf.digest([t['match_key'],proof])
    db.execute("INSERT OR IGNORE INTO canonical_revalidation_events VALUES(?,?,?,?,?,?,?)",
               (event,'match_retry_queue',t['match_key'],t['failure_classification'],'RESOLVED',
                'VERIFIED_DUPLICATE_SOURCE',cf.encoded(proof)))
    changed=db.execute("""UPDATE match_retry_queue SET state='RESOLVED',resolved_at=?,
            canonical_match_id=?,next_retry_at=NULL,escalation_status='RESOLVED'
            WHERE match_key=? AND state=? AND last_error=? AND evidence_json=?
            AND canonical_match_id is ? AND escalation_status is ?""",
            (at,mid,t['match_key'],t['state'],ERROR,t['evidence_json'],t.get('canonical_match_id'),t.get('escalation_status')))
    require(changed.rowcount==1,'STALE_TASK')


def process(database,at):
    counts=Counter()
    with closing(sqlite3.connect(database)) as db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        if not all(cf.exists(db,name) for name in ('club_source_checks','cloud_evidence_blobs',
                'canonical_fixture_sources','canonical_revalidation_events','live_sheets','match_retry_queue')):
            return {'state':'MISSING_DEPENDENCY'}
        tasks=db.execute("""SELECT * FROM match_retry_queue WHERE provider='Torlytics'
            AND state='QUARANTINED' AND failure_classification='PARSER_OR_SCHEMA_REGRESSION'
            AND last_error=? ORDER BY match_key""",(ERROR,)).fetchall()
        if not tasks:
            return {}
        def signature(sql,params=()):
            return cf.digest([tuple(r) for r in db.execute(sql,params)])
        identities=[signature('select * from '+table+' order by rowid') for table in
                    ('verified_identity_links','verified_name_aliases','canonical_entity_aliases','club_management_events','player_affiliations') if cf.exists(db,table)]
        scope=cf.digest(RULE)
        for task in tasks:
            t=dict(task)
            k=t['match_key']
            try:
                src=json.loads(t['evidence_json']).get('source') or {}
                require(type(src) is dict,'INVALID_SOURCE')
            except (ValueError,TypeError,AttributeError):
                counts['INVALID_SOURCE']+=1
                continue
            h=src.get('sha256')
            blob=db.execute('select payload_gzip from cloud_evidence_blobs where payload_sha256=?',(h,)).fetchone()
            parts=[t,identities,hashlib.sha256(blob[0]).hexdigest() if blob else None]
            if blob:
                parts.append(signature('select * from canonical_fixture_sources where provider=? and provider_match_id in (?,?)',(t['provider'],t['url'],t['provider_match_id'])))
                for table in ('player_match_minutes','live_sheets','canonical_field_values','canonical_fixtures'):
                    parts.append(signature('select * from '+table+' where match_id in (select match_id from matches where local_date=?) order by rowid',(t['match_date'],)))
            fingerprint=cf.digest(parts)
            prior=db.execute('select signature from club_source_checks where scope=? and unit=?',(scope,k)).fetchone()
            if prior and prior[0]==fingerprint:
                counts['UNCHANGED']+=1
                continue
            try:
                require(blob is not None,'BODY_UNAVAILABLE')
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    mid,proof=verify(db,t,src,gzip.decompress(blob[0]))
                    close(db,t,mid,proof,at.isoformat())
                counts['RESOLVED']+=1
            except (ValueError,TypeError,KeyError,IndexError,AttributeError,EOFError,gzip.BadGzipFile,zlib.error) as exc:
                reason=str(exc)[:120]
                counts[reason]+=1
                with db:
                    db.execute('INSERT OR REPLACE INTO club_source_checks VALUES(?,?,?,?,?,?)',
                        (scope,k,'HELD',fingerprint,json.dumps(dict(reason=reason)),os.environ['GITHUB_RUN_ID']))
        if db.execute('pragma foreign_key_check').fetchone() or db.execute('pragma integrity_check').fetchone()[0]!='ok':
            raise RuntimeError('CLUB_ASSOCIATION_INTEGRITY_FAILURE')
    return dict(counts)
