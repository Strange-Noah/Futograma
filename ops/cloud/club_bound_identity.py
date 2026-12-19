"""A match-specific identity bridge. Never turns a display name into a global ID."""
import json
import re
from squad_pipeline.identity_sources import key
from squad_pipeline.identity_registry import lookup
from .club_identity_review import known, require


def roster_identity(db,club,pid,fid,day):
    """Only certificates for this native player and club. Refuse transfers and DOB disagreements."""
    identities={}
    birthdays=set()
    sources=[]
    for provider,stable,raw in db.execute(
            'SELECT provider,provider_player_id,evidence_json FROM verified_identity_links WHERE player_id=?',(pid,)):
        cert=json.loads(raw)
        src=cert.get('source_record',{})
        if cert.get('identity_status')!='VERIFIED' or not cert.get('identity_proof'):continue
        if str(src.get('provider_ids',{}).get(provider))!=str(stable):continue
        if not re.fullmatch('[a-f0-9]{64}',src.get('source_sha256') or ''):continue
        require(provider not in identities or identities[provider]==stable,'PROVIDER_ID_CONFLICT')
        identities[provider]=stable
        if src.get('birth_date'):birthdays.add(src['birth_date'])
        if str(club) in map(str,src.get('official_clubs',[])):
            sources.append(src)
    require(identities.get('FotMob')==fid and len(birthdays)<=1,'CERTIFICATE_CONFLICT')
    for other,start,end in db.execute("""SELECT club_id,start_date,end_date FROM player_affiliations
            WHERE player_id=? AND verification_status='VERIFIED'""",(pid,)):
        if (not start or start<=day) and (not end or day<=end):
            require(other==club,'TRANSFER_OR_CLUB_CONFLICT')
    return sources


def observations(club,day,players,secondary,claims,primary_hash,secondary_hash):
    """Use complete lineups on both sides. No shirt or similarity score enters this comparison."""
    from hashlib import sha256
    def token(name):
        return sha256((str(club)+'|'+key(name)).encode()).hexdigest()
    left=[[token(p['name']),p['status'],p['derived_minutes']] for p in players]
    right=[[str(p['provider_player_id']),p['participation_status'],p['minutes']] for p in secondary]
    if (len(left)!=len(right) or len(left)<11 or len(set(x[0] for x in left))!=len(left)
            or len(set(x[0] for x in right))!=len(right)):return None
    return dict(club=club,day=day,primary=primary_hash,secondary=secondary_hash,
                left=left,right=right,claims=sorted({str(c['player_provider_id']) for c in claims
                if str(c['represented_team_provider_id'])==str(club)}))


def independent_pattern(club,player,fid,day,observed):
    from hashlib import sha256
    from datetime import date
    name=sha256((str(club)+'|'+key(player['name'])).encode()).hexdigest()
    possible=None
    alternatives=None
    used={}
    minutes=set()
    personal=0
    for obs in observed:
        if (not obs or obs['club']!=club or
                abs((date.fromisoformat(obs['day'])-date.fromisoformat(day)).days)>60):continue
        left={n:(s,m) for n,s,m in obs['left']}
        if name not in left:continue
        right={n:(s,m) for n,s,m in obs['right']}
        if fid not in right or right[fid]!=left[name] or left[name][1] is None:return []
        if obs['day'] in used:
            if used[obs['day']]!=[obs['primary'],obs['secondary']]:return []
            continue
        used[obs['day']]=[obs['primary'],obs['secondary']]
        minutes.add(left[name][1])
        personal+=int(fid in obs['claims'] and left[name][1]>0)
        fits={k for k,v in right.items() if v==left[name]}
        others={k for k,v in left.items() if v==right[fid]}
        possible=fits if possible is None else possible&fits
        alternatives=others if alternatives is None else alternatives&others
    if (day not in used or len(used)<3 or len(minutes)<2 or personal<2 or possible!={fid}
            or alternatives!={name} or len({v[0] for v in used.values()})!=len(used)
            or len({v[1] for v in used.values()})!=len(used)):return []
    return sorted(used.items())


def certified_alias(db,club,pid,fid,player,member,day,claims,observed=()):
    """Require independent identity, plus an attested spelling. Never admit on a shirt match."""
    sources=roster_identity(db,club,pid,fid,day)
    primary=player['name']
    names=key(primary)
    require(names and len(primary.split())>=2,'NO_FULL_SOURCE_NAME')
    official=[s for s in sources if s.get('authority')=='OFFICIAL' and s.get('provider_ids')]
    birthdays=[s for s in sources if s.get('birth_date')]
    require(official and len({s['provider'] for s in birthdays})>=2 and
            any(s['provider']=='FotMob' for s in birthdays),'OFFICIAL_AND_INDEPENDENT_DOB_REQUIRED')
    require(any(s['provider']=='FotMob' and key(member['name']) in {key(n) for n in s['names']} for s in sources),
            'UNCERTIFIED_SECONDARY_LABEL')
    proof=[]
    for r in sources:
        if names in {key(n) for n in r['names']}:
            proof.append(r['source_sha256'])
    # Prior observations must have a stable provider URL explicitly bound to the same person.
    for digest,raw in db.execute("""SELECT version_sha,payload_json FROM live_sheets s
            JOIN matches m USING(match_id) WHERE s.club_id=? AND m.local_date!=?
            AND abs(julianday(m.local_date)-julianday(?))<=90""",(club,day,day)):
        if not re.fullmatch('[a-f0-9]{64}',digest):continue
        sheet=json.loads(raw)
        if sheet['source']['sha256']!=digest:continue
        for previous in sheet['players']:
            if key(previous['name'])!=names:continue
            require(previous.get('player_id')==pid,'AMBIGUOUS_PREVIOUS_NAME')
            stable=previous.get('provider_key','')
            if stable.startswith('https://torlytics.de/spieler/') and known(db,'Torlytics',stable)==pid:
                proof.append(digest)
    if not proof:
        pattern=independent_pattern(club,player,fid,day,observed)
        require(pattern and any(s.get('birth_date') for s in official),'DOCUMENTED_ALIAS_REQUIRED')
        return dict(rule='ISOLATED_CROSS_MATCH_REVIEW',player_id=str(pid),fid=fid,club=club,
                    day=day,alias=primary,observations=pattern,
                    certificates=sorted({x['source_sha256'] for x in birthdays+official}))
    return dict(rule='STABLE_PRIOR_ALIAS',player_id=str(pid),fid=fid,club=club,
                day=day,alias=primary,hashes=sorted(set(proof)),
                certificates=sorted({x['source_sha256'] for x in birthdays+official}))


def prepare_bound(db,club,day,players,secondary,claims,observed=()):
    require(len(players)==len(secondary),'SQUAD_SIZE_CONFLICT')
    occupied=set()
    audit=[]
    blockers=[]
    for player in players:
        try:
            slot=(player['role'],str(player['shirt']))
            hits=[m for m in secondary if (m['role'],str(m['shirt']))==slot]
            require(len(hits)==1 and slot[1].isdigit(),'AMBIGUOUS_SLOT')
            member=hits[0]
            require(member['participation_status']==player['status'] or
                    member['participation_status']=='BENCH_PARTICIPATION_UNKNOWN' and
                    player['status']=='UNUSED_SUBSTITUTE','STATUS_CONFLICT')
            minutes=member['minutes']
            require(player['derived_minutes'] is not None and (minutes is None or
                    abs(minutes-player['derived_minutes'])<5),'MINUTES_CONFLICT')
            fid=str(member['provider_player_id'])
            pid=known(db,'FotMob',fid)
            first=lookup(db,club,player)
            require(pid is not None,'NO_STABLE_BINDING')
            require(pid not in occupied,'DUPLICATE_PERSON')
            occupied.add(pid)
            if first is not None:
                require(pid==first,'PLAYER_LINK_CONFLICT')
                continue
            if key(player['name'])==key(member['name']) and len(player['name'].split())>=2:
                roster_identity(db,club,pid,fid,day)
                evidence=dict(rule='EXACT_BOUND_PERSON',player_id=str(pid),fid=fid)
            else:
                evidence=certified_alias(db,club,pid,fid,player,member,day,claims,observed)
            audit.append(evidence)
            player['original_provider_key']=player['provider_key']
            player['provider_key']='fotmob:'+fid
        except ValueError as err:
            blockers.append([player['name'],str(err).split(':')[0]])
    return audit,blockers


def recover_binding(db,club,player,member,verify,day):
    """Only inside an isolated trial or authorized transaction. Preserve existing local identities."""
    from .club_identity_review import register_distinct
    from squad_pipeline.identity_pipeline import persist_verified_alias
    fid=str(member['provider_player_id'])
    require(db.in_transaction and known(db,'FotMob',fid) is None,'NATIVE_ALREADY_EXISTS')
    require(key(player['name'])==key(member['name']) and len(player['name'].split())>=2,
            'NON_IDENTICAL_UNBOUND_NAMES')
    pid=lookup(db,club,player)
    if pid is None:
        return register_distinct(db,club,player,member,verify,day)
    person,card,proof=verify(player['name'],fid)
    require(known(db,card.provider,proof['card']) in (None,pid),'OFFICIAL_ID_CONFLICT')
    require(not db.execute("SELECT 1 FROM verified_identity_links WHERE player_id=? AND provider='FotMob'",
                           (pid,)).fetchone(),'NATIVE_PLAYER_CONFLICT')
    evidence=[]
    for provider,native,raw in db.execute('SELECT provider,provider_player_id,evidence_json FROM '
            'verified_identity_links WHERE player_id=?',(pid,)):
        src=json.loads(raw).get('source_record',{})
        if src.get('birth_date'):
            require(src['birth_date']==person.birth_date,'DOB_CONFLICT')
            if (str(src.get('provider_ids',{}).get(provider))==native
                    and str(club) in map(str,src.get('official_clubs',[]))):
                evidence.append(src['source_sha256'])
        if provider==card.provider:
            require(native==proof['card'],'OFFICIAL_PLAYER_CONFLICT')
            evidence.append(src.get('source_sha256'))
    require(any(evidence),'UNPROVEN_PRIOR_BIRTH_OR_OFFICIAL_ID')
    result=dict(identity_status='VERIFIED',player_id=str(pid),identity_proof=proof['proofs'],
                prior_sha256=evidence,no_management_assertion=True)
    for r in (person,card):
        persist_verified_alias(db,r,dict(result,source_record=r.evidence()),day)
    return dict(fid=fid,official=proof['card'],dob=person.birth_date,prior=str(pid),
                provider_sha=person.source_sha256,official_sha=card.source_sha256)
