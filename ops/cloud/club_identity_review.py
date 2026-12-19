"""Verify separate people against a club directory and a stable match provider."""
import json
import re
from datetime import date
from urllib.parse import urlsplit

from squad_pipeline.identity_pipeline import (
    Candidate, Record, ranked_candidates, persist_verified_alias, verify_identity)
from squad_pipeline.identity_sources import next_data, fotmob, base, key
from squad_pipeline.source_redirects import fetch_public_redirects, fetch_fixture_discovery
from squad_pipeline.six_club_experiment import addplayer
from squad_pipeline.identity_registry import lookup


def require(test, reason):
    if not test:
        raise ValueError(reason)


def distinct(first, second):
    return (first.birth_date and second.birth_date and first.birth_date != second.birth_date
            and first.provider_ids['FotMob'] != second.provider_ids['FotMob'])


def known(db, provider, stable):
    row = db.execute('SELECT player_id FROM verified_identity_links WHERE provider=? '
                     'AND provider_player_id=?', (provider, stable)).fetchone()
    return row[0] if row else None


def profiles(client, directory, club):
    """The directory is configured per club. Club IDs are never inferred from a name."""
    origin = urlsplit(directory)
    require(origin.scheme == 'https' and origin.netloc == 'www.inter.it'
            and re.fullmatch(r'/en/teams/[a-z0-9-]+', origin.path), 'BAD_DIRECTORY')
    pages = {}

    def page(url):
        if url not in pages:
            rec, body = fetch_public_redirects(client, url, 'official_identity',
                    allowed_hosts={origin.hostname}, path_allowed=lambda p: p == urlsplit(url).path)
            require(rec.get('status') == 'SUCCESS' and rec['url'] == url, 'UNAVAILABLE_DIRECTORY')
            pages[url] = (rec, next_data(body.decode()))
        return pages[url]

    source, data = page(directory)
    team = origin.path.split('/')[-1]
    require(data['page']['slug'] == team, 'DIRECTORY_SCOPE_MISMATCH')

    def name(row):
        return ' '.join((row['firstName'], row['lastName'])).strip()

    def verify(full, fid):
        require(len(full.split()) >= 2 and re.fullmatch('[1-9][0-9]*', fid), 'UNBOUND_PERSON')
        hits = [p for p in data['players'] if (p.get('team') or {}).get('slug') == team
                and key(name(p)) == key(full)]
        require(len(hits) == 1, 'UNIQUE_OFFICIAL_CARD_REQUIRED')
        card = hits[0]
        require(re.fullmatch('[a-z0-9-]+', card['slug']), 'INVALID_CARD_SLUG')
        rec, details = page(directory + '/player/' + card['slug'])
        bio = details['player']
        stable = card['sys']['id']
        require(stable and bio['sys']['id'] == stable and bio['slug'] == card['slug']
                and name(card) == name(bio), 'OFFICIAL_CARD_CONFLICT')
        dob = date.fromisoformat(bio['dateOfBirth'][:10]).isoformat()
        official = base(rec, 'pageProps.player', 'Inter', [name(bio)], provider_ids={'Inter':stable},
                        birth_date=dob, official_clubs=[str(club)], authority='OFFICIAL',
                        scope='IDENTITY_ONLY')
        src, raw = fetch_fixture_discovery(client, 'https://www.fotmob.com/players/'+fid, 'identity_profile')
        require(src.get('status') == 'SUCCESS', 'PROFILE_NOT_AVAILABLE')
        [record] = fotmob(raw.decode(), src)
        require(record.provider_ids['FotMob'] == fid and key(full) in {key(n) for n in record.names},
                'PROVIDER_NAME_OR_ID_CONFLICT')
        out = verify_identity(record, Candidate(int(fid), [full], [official]))
        require(out['verified'] and any(v['method'].startswith('INDEPENDENT_DOB_NAME_')
                and str(club) in v.get('clubs', v.get('historical_clubs', []))
                for v in out['proof']), 'DOB_AND_CLUB_REQUIRED')
        return record, official, dict(directory=source['sha256'], card=stable, proofs=out['proof'])
    return verify


def register_distinct(db, club, player, member, verify, day):
    """Never use ranking to admit or merge. Every near hit must independently separate."""
    fid = str(member['provider_player_id'])
    require(db.in_transaction and known(db,'FotMob',fid) is None, 'EXPECTED_UNBOUND_ID')
    full = player['name']
    require(key(full) == key(member['name']), 'UNBOUND_SECONDARY_NAME')
    record, official, proof = verify(full, fid)
    require(known(db,'Inter',proof['card']) is None, 'EXISTING_OFFICIAL_BINDING')
    candidates = {pid:Candidate(pid,[n]) for pid,n in db.execute('SELECT player_id,display_name FROM players')}
    for pid, raw in db.execute('SELECT player_id,identity_json FROM validation_player_aliases'):
        if pid in candidates:
            candidates[pid].names.extend(json.loads(raw).get('names', []))
    for pid, alias in db.execute('SELECT player_id,source_name FROM verified_name_aliases'):
        if pid in candidates:
            candidates[pid].names.append(alias)
    rejected = []
    for hit in ranked_candidates(record, list(candidates.values()), limit=len(candidates)):
        if hit['score'] < .82:
            continue
        pid = int(hit['player_id'])
        ids = list(db.execute("SELECT provider_player_id FROM verified_identity_links "
                              "WHERE player_id=? AND provider='FotMob'",(pid,)))
        require(len(ids)==1,'PRIOR_IDENTITY_UNPROVEN')
        other, card, prior = verify(candidates[pid].names[0], str(ids[0][0]))
        require(distinct(record, other) and card.provider_ids != official.provider_ids
                and known(db,'Inter',prior['card']) in (None,pid), 'PRIOR_IDENTITY_CONFLICT')
        rejected.append(dict(pid=str(pid), stable=other.provider_ids, sha=other.source_sha256,
                             dob=other.birth_date, official=prior))
    pid = int(fid)
    require(pid not in candidates,'LOCAL_ID_COLLISION')
    addplayer(db,dict(player_id=pid, display_name=full,
        identity_status='VERIFIED_SOURCE_ENTITY;CROSS_PROVIDER_NOT_ASSUMED',
        provider_keys=['fotmob:'+fid],source_names=[full],fotmob_id=pid))
    result=dict(identity_status='VERIFIED',player_id=str(pid),excluded=rejected,
                identity_proof=[dict(method='NEW_STABLE_SOURCE_ENTITY;INDEPENDENT_OFFICIAL_DOB',
                                     evidence=proof,no_management_assertion=True)])
    for rec in (record, official):
        persist_verified_alias(db,rec,dict(result,source_record=rec.evidence()),day)
    return dict(fid=fid,official=proof['card'],dob=record.birth_date,excluded=rejected,
                provider_sha=record.source_sha256,official_sha=official.source_sha256)


def prepare(db, client, directory, sheet, secondary, day):
    from ops.cloud.club_reconciliation import counterpart
    club = sheet['club_id']
    checks, verify = [], None
    for p in sheet['players']:
        slot = (str(p['shirt']), p['role'])
        [member] = [m for m in secondary if (str(m['shirt']),m['role'])==slot]
        fid = str(member['provider_player_id'])
        pid = lookup(db,club,p)
        bound = known(db,'FotMob',fid)
        if pid is not None:
            require(bound == pid, 'EXISTING_PLAYER_LINK_REQUIRED')
            continue
        counterpart(p,secondary)
        if bound is None:
            require(client and directory, 'INDEPENDENT_PROFILE_REQUIRED')
            verify = verify or profiles(client,directory,club)
            checks.append(register_distinct(db,club,p,member,verify,day))
        p['original_provider_key'] = p['provider_key']
        p['provider_key'] = 'fotmob:'+fid
    return checks
