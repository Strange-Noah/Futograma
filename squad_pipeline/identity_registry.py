"""Strict identity lookup after P1 verification; generated name keys are never stable IDs."""
import json
from .identity_pipeline import variants

from functools import lru_cache

@lru_cache(maxsize=8192)
def forms(name):return frozenset(variants(name)['forms'].values())
def lookup(db,club_id,player):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='verified_identity_links'").fetchone():return None
    provider_key=player.get('provider_key','');stable=None
    if provider_key.startswith('fotmob:'):stable=('FotMob',provider_key.split(':',1)[1])
    elif provider_key.startswith('https://torlytics.de/spieler/'):stable=('Torlytics',provider_key)
    if stable:
        row=db.execute('SELECT player_id FROM verified_identity_links WHERE provider=? AND provider_player_id=?',stable).fetchone()
        if row:return row[0]
    target=forms(player['name']);hits=set()
    for row in db.execute('SELECT player_id,source_name,evidence_json FROM verified_name_aliases'):
        if not target&forms(row['source_name']):continue
        certificate=json.loads(row['evidence_json']);source=certificate.get('source_record',{});proof=certificate.get('identity_proof',[])
        if certificate.get('identity_status')!='VERIFIED' or not proof:continue
        # A newly observed source entity is not a reusable cross-provider name certificate.
        if any(p.get('method','').startswith('NEW_STABLE_SOURCE_ENTITY') for p in proof):continue
        # A full documented mononym may be reused only with official ID/DOB/club evidence, never as a surname shortcut.
        if len(player['name'].split())<2:
            if source.get('authority')!='OFFICIAL' or not source.get('birth_date') or str(club_id) not in source.get('official_clubs',[]) or not source.get('provider_ids'):continue
            if not any(p['method'] in ('INDEPENDENT_DOB_NAME_OFFICIAL_AFFILIATION','SHARED_STABLE_PROVIDER_ID') for p in proof):continue
        hits.add(int(row['player_id']))
    if len(hits)>1:raise ValueError('AMBIGUOUS_VERIFIED_GLOBAL_ALIAS:'+player['name'])
    return next(iter(hits)) if hits else None


# Club-only lookup. No process-wide cache of identities or uncommitted proofs.
CLUB_RULE='dated-club-identity-v2'


def stable_id(db, key):
    if key.startswith('fotmob:'):
        pair=('FotMob',key[7:])
    elif key.startswith('https://torlytics.de/spieler/'):
        pair=('Torlytics',key)
    else:
        return None
    ids={r[0] for r in db.execute('select player_id from verified_identity_links where provider=? and provider_player_id=?',pair)}
    if len(ids)>1:
        raise ValueError('STABLE_ID_CONFLICT')
    return next(iter(ids),None)


def _dated_index(db,club,day,provider,mid):
    from .managed_roster import decision
    from .club_calendar import effective_sheets
    from collections import defaultdict
    tables={r[0] for r in db.execute("select name from sqlite_master where type='table'")}
    names=defaultdict(set)
    blocked=set()
    active={}
    local=defaultdict(set)
    if 'verified_identity_links' not in tables:
        return names,blocked,local
    established={r[0] for r in db.execute('select distinct player_id from verified_identity_links')}
    if 'player_affiliations' in tables:
        for pid,team in db.execute("""select player_id,club_id from player_affiliations
                where verification_status='VERIFIED' and coalesce(start_date,'')<=?
                and coalesce(end_date,'9999')>=?""",(day,day)):
            if team!=club:
                blocked.add(pid)
            else:
                active[pid]=None
    if 'club_management_events' in tables:
        for pid, in db.execute('select distinct player_id from club_management_events where club_id=?',(club,)):
            status=decision(db,club,pid,day)
            if status['included']:
                active[pid]=status.get('effective_from')
            elif status['state']=='EXCLUDED' or status['status']=='RETURN_UNVERIFIED':
                blocked.add(pid)

    def add(pid,label):
        if pid in active and pid not in blocked and len(label.split())>=2:
            for name in forms(label):
                names[name].add(pid)
    if 'players' in tables:
        for pid,label in db.execute('select player_id,display_name from players'):
            if pid in established:
                add(pid,label)
    if 'verified_name_aliases' in tables:
        for pid,label,raw in db.execute('select player_id,source_name,evidence_json from verified_name_aliases'):
            if pid not in active:continue
            cert=json.loads(raw)
            proof=cert.get('identity_proof') or []
            if cert.get('identity_status')=='VERIFIED' and proof and not any(
                    x.get('method','').startswith('NEW_STABLE_SOURCE_ENTITY') for x in proof):
                add(pid,label)
    if 'validation_player_aliases' in tables:
        for pid,raw in db.execute("select player_id,identity_json from validation_player_aliases where provider_key like ?",
                                  ('pl-registered:'+str(club)+':%',)):
            record=json.loads(raw)
            if pid in established and record.get('method')=='UNIQUE_KNOWN_NAME_TOKENS_IN_LEGAL_SENIOR_REGISTER;NOT_JERSEY':
                for label in record.get('names',[]):add(pid,label)
    proofs=defaultdict(list)
    if 'club_source_checks' in tables:
        from .canonical_fixture import digest as proof_digest
        for signature,raw in db.execute("select signature,detail from club_source_checks where scope=? and state='VERIFIED'",(CLUB_RULE,)):
            b=json.loads(raw)
            if b['club']==club and b['provider']==provider and signature==proof_digest(b):
                proofs[b['match_id'],b['response']].append(b)
    if 'live_sheets' in tables and 'matches' in tables:
        rows=db.execute("""select s.match_id,m.local_date,s.version_sha,s.payload_json
            from live_sheets s join matches m using(match_id)
            where s.club_id=? and s.provider=?""",(club,provider))
        for match,date,digest,raw in effective_sheets(rows):
            s=json.loads(raw)
            src=s.get('source',{})
            cross=src.get('match_crosscheck') or {}
            if (s.get('match_id')!=match or s.get('club_id')!=club
                    or src.get('provider')!=provider or src.get('sha256')!=digest):continue
            # Reconstruct the original side even when an already verified
            # player's name was stored without a separate crosscheck binding.
            if (match==mid and s.get('complete_squad') and s.get('complete_events')
                    and not s.get('issues') and provider=='Sky'):
                for p in s['players']:
                    if p.get('player_id') is not None:
                        original=p.get('original_provider_key') or p.get('provider_key')
                        local[original,p['name'],str(p['shirt']),p['role']].add(p['player_id'])
                        if (src.get('crosscheck') and stable_id(db,original or '')==p['player_id']):
                            from .live_parse import norm
                            original='sky-name:'+str(club)+':'+norm(p['name'])
                            local[original,p['name'],str(p['shirt']),p['role']].add(p['player_id'])
            # Historical backfill can be earlier than a recorded correction.
            # The two dates must belong to the same verified tenure.
            for b in proofs[match,digest]:
                if b['url']!=src['url'] or b['date']!=date or stable_id(db,b['verified'])!=b['player_id']:continue
                if match==mid:
                    local[b['original'],b['name'],str(b['shirt']),b['role']].add(b['player_id'])
            for b in cross.get('bindings',[]):
                pid=b['player_id']
                hits=[z for z in s['players'] if z.get('original_provider_key')==b['original']
                      and z['provider_key']==b['verified'] and z['player_id']==pid
                      and str(z['shirt'])==str(b['shirt']) and z['role']==b['role']]
                if len(hits)!=1 or stable_id(db,b['verified'])!=pid:continue
                if b.get('rule')==CLUB_RULE and not any(
                        all(cert.get(k)==v for k,v in b.items()) for cert in proofs[match,digest]):continue
                z=hits[0]
                if match==mid:
                    local[b['original'],z['name'],str(z['shirt']),z['role']].add(pid)
                # Same provider, independent stable bridge, uninterrupted tenure.
                elif (pid in active and 'club_management_events' in tables
                      and decision(db,club,pid,day)['included'] and decision(db,club,pid,date)['included']
                      and b.get('scope','DATED_TENURE')=='DATED_TENURE'
                      and (b['verified'].startswith('fotmob:') or
                           (b.get('support_sha256') and b['support_sha256']!=digest))
                      and cross['source'].get('provider')=='FotMob'
                      and cross['source'].get('sha256') not in (None,digest) and b.get('locator')
                      and not db.execute("""select 1 from club_management_events where player_id=? and club_id=?
                         and verification_status='VERIFIED' and status in ('LOAN_OUT','TRANSFERRED_OUT','MANAGEMENT_ENDED')
                         and coalesce(effective_from,observed_on) between ? and ?""",(pid,club,min(date,day),max(date,day))).fetchone()):
                    add(pid,z['name'])
    return names,blocked,local


def resolve_club_player(db,club_id,match_date,provider,player,*,match_id=None,context=None):
    """Return a canonical identity and a bounded proof path, never membership."""
    scope=(club_id,match_date,provider,match_id,db.total_changes)
    if context is None:context={}
    if context.get('scope')!=scope:
        context.clear()
        context.update(scope=scope,index=_dated_index(db,*scope[:-1]))
    names,blocked,local=context['index']
    key=player.get('provider_key','')
    if key.startswith('sky-name:') and not key.startswith('sky-name:'+str(club_id)+':'):
        raise ValueError('PLAYER_SIDE_CONFLICT')
    pid=stable_id(db,key)
    label=player['name']
    hits=set()
    if len(label.split())>=2:
        for name in forms(label):hits.update(names.get(name,()))
    same=local.get((key,label,str(player.get('shirt')),player.get('role')),set())
    if len(same)>1 or (pid is not None and same and pid not in same):
        raise ValueError('MATCH_BINDING_CONFLICT')
    if pid is not None or same:
        hit=pid if pid is not None else next(iter(same))
        if hit in blocked or (hits and hit not in hits):raise ValueError('STABLE_SIDE_CONFLICT')
        return hit,'VERIFIED_STABLE_ID' if pid is not None else 'VERIFIED_MATCH_ONLY'
    if len(hits)>1:raise ValueError('AMBIGUOUS_CLUB_ALIAS')
    if hits:
        hit=next(iter(hits))
        # A different stable identifier in the same namespace requires a bridge.
        namespace='FotMob' if key.startswith('fotmob:') else 'Torlytics' if key.startswith('https://torlytics.de/spieler/') else None
        if namespace and db.execute('select 1 from verified_identity_links where player_id=? and provider=?',(hit,namespace)).fetchone():
            raise ValueError('STABLE_KEY_CHANGED')
        return hit,'VERIFIED_DATED_CLUB_NAME'
    # Retain previously permitted independent certificates for call-ups.
    hit=lookup(db,club_id,player)
    if hit in blocked:raise ValueError('AFFILIATION_CONFLICT')
    if hit is not None and db.execute("select 1 from sqlite_master where name='club_management_events'").fetchone():
        from .managed_roster import decision
        for team, in db.execute('select distinct club_id from club_management_events where player_id=? and club_id!=?',(hit,club_id)):
            if decision(db,team,hit,match_date)['included']:raise ValueError('AFFILIATION_CONFLICT')
    return (hit,'VERIFIED_CERTIFICATE') if hit is not None else (None,'UNKNOWN')
