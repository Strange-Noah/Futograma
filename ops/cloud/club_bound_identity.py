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


def certified_alias(db,club,pid,fid,player,member,day,claims):
    """Require independent identity, plus an attested spelling. Never admit on a shirt match."""
    sources=roster_identity(db,club,pid,fid,day)
    primary=player['name']
    names=key(primary)
    require(names and len(primary.split())>=2,'NO_FULL_SOURCE_NAME')
    official=[s for s in sources if s.get('authority')=='OFFICIAL' and s.get('provider_ids')]
    birthdays=[s for s in sources if s.get('birth_date')]
    require(official and len({s['provider'] for s in birthdays})>=2,'OFFICIAL_AND_INDEPENDENT_DOB_REQUIRED')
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
    require(proof,'DOCUMENTED_ALIAS_REQUIRED')
    return dict(rule='STABLE_PRIOR_ALIAS',player_id=str(pid),fid=fid,club=club,
                day=day,alias=primary,hashes=sorted(set(proof)),
                certificates=sorted({x['source_sha256'] for x in birthdays+official}))


def prepare_bound(db,club,day,players,secondary,claims):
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
                evidence=certified_alias(db,club,pid,fid,player,member,day,claims)
            audit.append(evidence)
            player['original_provider_key']=player['provider_key']
            player['provider_key']='fotmob:'+fid
        except ValueError as err:
            blockers.append([player['name'],str(err).split(':')[0]])
    return audit,blockers
