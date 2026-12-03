"""Execute retained audit obligations through existing source and fact boundaries.

This runner owns isolated copies and audit records. It neither collects through
a second transport nor writes canonical football tables itself.
"""
import argparse,json,re,sqlite3,shutil
from pathlib import Path
from collections import Counter,defaultdict
from dataclasses import asdict
from squad_pipeline.source_interface import EvidenceStore,SourceService,SourceRequest,RawSourceArtifact,sha
from squad_pipeline.reconstruction.retained_adapter import RetainedAdapter
from squad_pipeline.reconstruction.engine import run,digest,day
from squad_pipeline.reconstruction.calendar import fifa_windows
from squad_pipeline.identity_registry import lookup
from squad_pipeline.minute_policy import select


def obligations(path):
    db=sqlite3.connect('file:'+str(Path(path).resolve())+'?mode=ro',uri=True)
    rows=[json.loads(v) for v, in db.execute('SELECT payload FROM reconstruction_findings')]
    db.close()
    return [r for r in rows if r.get('assessment',{}).get('confidence_status')=='NOT_CHECKED']



def corroborated_club_fixture(db, existing, parsed, request):
    """Use the official ordered fixture tuple when one legacy native side is unset."""
    from datetime import datetime
    from squad_pipeline.live_parse import canon

    if (request.provider != 'FotMob' or not parsed.completeness.get('squad')
            or str(existing['competition_id']) != str(parsed.native.get('competition_key'))):
        return False
    found = db.execute(
        "SELECT evidence_json FROM canonical_fixture_sources WHERE domain='CLUB' AND match_id=?",
        (existing['match_id'],)).fetchall()
    sides = parsed.native.get('sheets', ())
    score = str(parsed.native.get('score', '')).replace(' ', '').split('-')
    if len(sides) != 2 or len(score) != 2 or not all(value.isdigit() for value in score):
        return False
    ids = [str(sheet['provider_team_id']) for sheet in sides]
    known = [existing['home_id'], existing['away_id']]
    if sum(value is not None for value in known) != 1 or any(
            value is not None and str(value) != native for value, native in zip(known, ids)):
        return False
    names = [canon(sheet['name']) for sheet in sides]
    kickoff = datetime.fromisoformat(existing['kickoff'])
    if datetime.fromisoformat(parsed.native['kickoff_utc']) != kickoff:
        return False
    for row in found:
        proof = json.loads(row[0]).get('fixture_correspondence') or {}
        if (proof.get('explicit_utc') and datetime.fromisoformat(proof['explicit_utc']) == kickoff
                and proof.get('score') == [int(value) for value in score]
                and [canon(label) for label in proof.get('ordered_teams', ())] == names):
            return True
    return False



def corroborated_sky_kickoff(db, match, parsed, artifact, service):
    """Verify a retained Sky schedule against an admitted delayed kickoff decision."""
    from datetime import datetime
    from urllib.parse import urlsplit
    from squad_pipeline.live_parse import canon

    native = artifact.request.expected_ids.get('match')
    fixture = parsed.native.get('fixture') or {}
    if (not parsed.completeness.get('squad') or not parsed.completeness.get('events')
            or artifact.request.provider != 'Sky' or not native):
        return False
    proofs = db.execute(
        "SELECT c.evidence_json FROM canonical_fixture_sources c WHERE c.match_id=? AND c.domain='CLUB'",
        (match['match_id'],)).fetchall()
    for row in proofs:
        correspondence = json.loads(row[0]).get('fixture_correspondence') or {}
        clock = correspondence.get('kickoff_adjudication') or {}
        digest = clock.get('sha256', '')
        if (clock.get('provider') != 'Sky' or not re.fullmatch(r'[0-9a-f]{64}', digest)
                or urlsplit(clock.get('url', '')).path.rsplit('/', 1)[-1] != str(native)):
            continue
        if not all((fixture.get('kickoff'), clock.get('original_pdf_scheduled_utc'),
                    clock.get('revised_published_kickoff_utc'), match['kickoff'])):
            continue
        if (datetime.fromisoformat(fixture['kickoff']) != datetime.fromisoformat(clock['original_pdf_scheduled_utc'])
                or datetime.fromisoformat(match['kickoff']) != datetime.fromisoformat(clock['revised_published_kickoff_utc'])):
            continue
        labels = [canon(label) for label in correspondence.get('ordered_teams', ())]
        if labels != [canon(fixture.get('home_team', '')), canon(fixture.get('away_team', ''))]:
            continue
        source_score = str(fixture.get('score') or '').replace(' ', '').split('-')
        if not all(part.isdigit() for part in source_score) or list(map(int, source_score)) != correspondence.get('score'):
            continue
        body = service.store.root / 'bodies' / (digest + '.response')
        if body.is_file() and sha(body.read_bytes()) == digest:
            return True
    return False

def observe_packet(db, packet, service):
    raw = packet['artifact']
    request = SourceRequest(**raw['request'])
    artifact = RawSourceArtifact(**dict(raw, request=request))
    acquired, parsed = service.observe(request, artifact)
    proof = packet.get('official_qualifier_evidence')
    if not proof or acquired.outcome != 'FOUND' or request.provider != 'FotMob':
        return acquired, parsed
    from dataclasses import replace
    from squad_pipeline.international_discovery import payload
    from squad_pipeline.international_fotmob import parse_public_match

    retained = db.execute(
        "SELECT m.*, e.source_url FROM international_matches m "
        "JOIN international_fact_evidence f USING(match_id) "
        "JOIN persistent_source_evidence e USING(evidence_id) "
        "WHERE m.match_id=? AND f.player_id=? AND f.accepted=1 AND e.body_sha256=?",
        (packet['match_id'], packet['player_id'], proof['sha256'])).fetchall()
    if len(retained) != 1 or retained[0]['competition_key'] != 'OFFICIAL_COMPETITION:CAF_AFCON_QUALIFIERS':
        raise ValueError('OFFICIAL_QUALIFIER_EVIDENCE_NOT_BOUND_TO_FACT')
    fixture = retained[0]
    locator = service.store.root / 'bodies' / (proof['sha256'] + '.response')
    if (fixture['source_url'] != proof['url'] or not re.fullmatch(r'[0-9a-f]{64}', proof['sha256'])
            or sha(locator.read_bytes()) != proof['sha256']):
        raise ValueError('OFFICIAL_QUALIFIER_EVIDENCE_HASH_MISMATCH')
    sides = []
    for key in ('home_team_key', 'away_team_key'):
        rows = db.execute(
            "SELECT provider_team_id FROM football_team_provider_ids WHERE provider='FotMob' "
            "AND team_key=? AND evidence_id IS NOT NULL", (fixture[key],)).fetchall()
        if len(rows) != 1:
            raise ValueError('OFFICIAL_QUALIFIER_TEAM_ID_NOT_BOUND')
        sides.append(dict(id=str(rows[0][0])))
    match_body = service.store.read(artifact).decode()
    general = payload(match_body)['general']
    if not str(general.get('leagueName', '')).startswith('Africa Cup of Nations Qualification'):
        raise ValueError('OFFICIAL_QUALIFIER_COMPETITION_DIFFERS')
    native = str(request.expected_ids['match'])
    exact = dict(provider_match_id=native, home=sides[0], away=sides[1],
                 kickoff=fixture['kickoff_utc'], level='SENIOR',
                 competition_key=str(general.get('parentLeagueId') or general['leagueId']),
                 official_mens_fixture=dict(scope='EXACT_OFFICIAL_MENS_QUALIFIER', provider_match_id=native,
                    match_source_sha256=artifact.content_sha256, official_source_sha256=proof['sha256']))
    observed = parse_public_match(match_body, dict(url=request.url, sha256=artifact.content_sha256), exact)
    if observed['score'].replace(' ', '') != fixture['score'].replace(' ', '') or observed['identity_issues']:
        raise ValueError('OFFICIAL_QUALIFIER_FACTS_DIFFER')
    return acquired, replace(parsed, native=observed, outcome='INCOMPLETE',
                              completeness=dict(source_identity=True, squad=True))


def corroborated_club_player(db, packet, observed, artifact, service):
    """Bind an archived Sky player to one verified matchday shirt and official name."""
    from unicodedata import normalize, combining
    from urllib.parse import urlsplit
    from squad_pipeline.live_parse import Tree

    proof = packet['official_club_player_evidence']
    parsed_url = urlsplit(proof['url'])
    digest = proof['sha256']
    if (parsed_url.scheme != 'https' or parsed_url.hostname not in
            {'www.laliga.com', 'www.fcbarcelona.com', 'players.fcbarcelona.com'}
            or not re.fullmatch(r'[0-9a-f]{64}', digest) or artifact.request.provider != 'Sky'):
        return False
    club, match, pid = packet['managing_club_id'], packet['match_id'], packet['player_id']
    registry = db.execute(
        "SELECT 1 FROM canonical_fixture_sources WHERE domain='CLUB' AND match_id=? "
        "AND provider='Sky' AND json_extract(evidence_json,'$.sha256')=?",
        (match, artifact.content_sha256)).fetchone()
    lineup = db.execute(
        'SELECT s.shirt_number, p.display_name FROM squad_observations s JOIN players p USING(player_id) '
        'WHERE s.club_id=? AND s.match_id=? AND s.player_id=?', (club, match, pid)).fetchall()
    if not registry or len(lineup) != 1 or not observed.get('shirt') or str(lineup[0][0]) != str(observed['shirt']):
        return False
    shirt_count = db.execute(
        'SELECT count(*) FROM squad_observations WHERE club_id=? AND match_id=? AND shirt_number=?',
        (club, match, lineup[0][0])).fetchone()[0]
    if shirt_count != 1 or not str(packet['player'].get('provider_key', '')).startswith('fotmob:'):
        return False

    def normalized(value):
        return ' '.join(''.join(c for c in normalize('NFKD', value.casefold()) if not combining(c)).split())

    body = (service.store.root / 'bodies' / (digest + '.response')).read_bytes()
    if sha(body) != digest:
        return False
    document = Tree(body.decode()).root
    canonical, source = map(normalized, (lineup[0][1], observed['name']))
    def contains(text, name):
        return re.search(r'(?<!\w)' + re.escape(name) + r'(?!\w)', text) is not None

    text = normalized(document.txt())
    if contains(text, canonical) and contains(text, source):
        return True
    if parsed_url.hostname != 'www.fcbarcelona.com':
        return False
    for link in document.all(tag='a'):
        target = urlsplit(link.attrs.get('href', ''))
        if target.hostname not in (None, parsed_url.hostname) or normalized(link.txt()) != canonical:
            continue
        profile = re.fullmatch(r'/en/football/first-team/players/[0-9]+/([a-z0-9-]+)', target.path)
        if profile and contains(normalized(profile[1].replace('-', ' ')), source):
            return True
    return False


def corroborated_matchday_player(db, packet, observed, source, service):
    """Cross-check one exact Sky squad member with a complete native match lineup."""
    from datetime import datetime
    from squad_pipeline.live_parse import canon
    from ops.cloud.historical_unit import artifact as load_artifact

    club, match = packet['managing_club_id'], packet['match_id']
    registered = db.execute(
        "SELECT 1 FROM canonical_fixture_sources WHERE domain='CLUB' AND match_id=? "
        "AND provider='Sky' AND json_extract(evidence_json,'$.sha256')=?",
        (match, source.content_sha256)).fetchone()
    alternative = load_artifact(packet['matchday_identity_evidence'])
    _, detail = service.observe(alternative.request, alternative)
    if (not registered or source.request.provider != 'Sky'
            or not detail or not detail.completeness.get('source_identity')):
        return False
    if alternative.request.provider == 'PSG':
        # The club's match-specific sheet may use a legal name or expose no shirt.
        # Bind its verified native person and explicit aliases to the exact Sky bench.
        from squad_pipeline.canonical_fixture import instant, score_fields
        fixture = detail.native.get('fixture', {})
        bound = db.execute(
            "SELECT m.kickoff,m.result FROM matches m JOIN canonical_fixture_sources f USING(match_id) "
            "WHERE m.match_id=? AND f.domain='CLUB' AND f.provider='PSG' AND f.provider_match_id=?",
            (match, fixture.get('provider_match_id'))).fetchone()
        if (not bound or not detail.completeness.get('roster_structure')
                or instant(fixture.get('kickoff')) != instant(bound[0])):
            return False
        _, sky = service.observe(source.request, source)
        sky_fixture = sky.native.get('fixture', {}) if sky else {}
        if (not sky or not sky.completeness.get('squad') or not sky.completeness.get('events')
                or instant(sky_fixture.get('kickoff')) != instant(bound[0])
                or score_fields(sky_fixture.get('score')) != score_fields(bound[1])):
            return False
        name = canon(observed['name'])
        people = [p for sheet in detail.native['sheets'] if sheet['configured_club_id'] == club
                  for p in sheet['players'] if name in {canon(n) for n in [p['name'], *p['source_names']]}]
        if len(people) != 1 or people[0]['role'] != observed['role']:
            return False
        try:
            return lookup(db, club, people[0]) == packet['player_id']
        except ValueError:
            return False
    if alternative.request.provider != 'FotMob' or not detail.completeness.get('squad'):
        return False
    existing = db.execute('SELECT home_id,away_id,kickoff,competition_id,result FROM matches WHERE match_id=?',
                          (match,)).fetchone()
    native = detail.native
    sides = [str(sheet['provider_team_id']) for sheet in native['sheets']]
    if (sides != [str(existing[0]), str(existing[1])]
            or datetime.fromisoformat(existing[2]) != datetime.fromisoformat(native['kickoff_utc'])
            or str(existing[3]) != str(native['competition_key'])
            or existing[4].replace(' ', '') != native['score'].replace(' ', '')):
        return False
    hits = [p for sheet in native['sheets'] if str(sheet['provider_team_id']) == str(club)
            for p in sheet['players'] if str(p.get('shirt')) == str(observed.get('shirt'))]
    return (len(hits) == 1 and observed.get('shirt')
            and canon(hits[0]['name']) == canon(observed['name'])
            and str(hits[0]['provider_player_id']) == str(packet['player']['provider_player_id'])
            and hits[0]['role'] == observed['role'])

def adjudicate(db,packet,service,on):
    """Validate a staged packet, then call the established persistence functions."""
    from ops.cloud.coldstart_acceptance import apply_appearance
    from squad_pipeline.international_store import evidence,put_appearance,complete_missing_minutes
    from squad_pipeline.quality_pipeline import verify_participation
    acquired, parsed = observe_packet(db, packet, service)
    artifact = acquired.artifact
    request = SourceRequest(**packet['artifact']['request'])
    if acquired.outcome!='FOUND' or parsed is None or not parsed.completeness.get('source_identity'):
        return dict(state='HELD_SOURCE_PROOF',reason=acquired.outcome if not parsed else parsed.outcome)
    p=packet['player'];pid=packet['player_id'];mid=packet['match_id'];cid=packet['managing_club_id']
    try:resolved=lookup(db,cid,p)
    except ValueError:return dict(state='HELD_IDENTITY',reason='Existing registry reports ambiguous identity')
    if resolved is None or int(resolved)!=pid:return dict(state='HELD_IDENTITY',reason='Existing verified registry does not bind the exact source entity; acceptance is not revoked')
    if packet['domain']=='CLUB':
        existing=db.execute('SELECT * FROM matches WHERE match_id=?',(mid,)).fetchone()
        if not existing:return dict(state='HELD_FIXTURE',reason='Existing accepted fixture required')
        context=request.context
        ids_match = str(context.get('home_id')) == str(existing['home_id']) and str(context.get('away_id')) == str(existing['away_id'])
        if packet.get('retained_sky_kickoff_binding'):
            if not corroborated_sky_kickoff(db, existing, parsed, artifact, service):
                return dict(state='HELD_FIXTURE', reason='Retained official kickoff corroboration required')
        elif not ids_match and not corroborated_club_fixture(db, existing, parsed, request):
            return dict(state='HELD_FIXTURE', reason='Ordered fixture context differs')
        table='player_match_minutes';where='club_id=? AND match_id=? AND player_id=?';args=(cid,mid,pid)
    else:
        existing=db.execute('SELECT * FROM international_matches WHERE match_id=?',(mid,)).fetchone()
        if not existing or packet['team'] not in {existing['home_team_key'],existing['away_team_key']}:return dict(state='HELD_FIXTURE',reason='Exact represented team/fixture required')
        table='international_appearances';where='match_id=? AND player_id=?';args=(mid,pid)
    native=[]
    for sheet in parsed.native.get('sheets',[]):
        if packet['domain']=='CLUB':
            if str(sheet.get('provider_team_id') or sheet.get('configured_club_id'))!=str(cid):continue
        else:
            represented=sheet.get('represented_team_key')
            if represented is None:
                rows=db.execute('SELECT team_key FROM football_team_provider_ids WHERE provider=? AND provider_team_id=?',('FotMob',str(sheet.get('provider_team_id')))).fetchall()
                represented=rows[0][0] if len(rows)==1 else None
            if represented!=packet['team']:continue
        for player in sheet['players']:
            key=player.get('provider_key') or 'fotmob:'+str(player.get('provider_player_id'))
            if key == packet.get('source_player_key', p['provider_key']):
                native.append(player)
    if len(native)!=1:return dict(state='HELD_SOURCE_PROOF',reason='Unique exact-player native claim required')
    observed=native[0];state=observed.get('participation_status') or observed.get('status')
    if 'source_player_key' in packet:
        if packet['domain'] != 'CLUB':
            return dict(state='HELD_IDENTITY', reason='Cross-source club proof required')
        if 'matchday_identity_evidence' in packet:
            identity_ok = corroborated_matchday_player(db, packet, observed, artifact, service)
        else:
            identity_ok = ('official_club_player_evidence' in packet
                           and corroborated_club_player(db, packet, observed, artifact, service))
        if not identity_ok:
            return dict(state='HELD_IDENTITY', reason='Verified independent source and exact matchday shirt required')
    if state!=p['participation_status']:return dict(state='HELD_SOURCE_PROOF',reason='Packet participation differs from replay')
    values=[dict(status=state,minutes=observed.get('reported_minutes'),provider=packet['source']['provider']),dict(status=state,minutes=observed.get('derived_minutes'),provider='DERIVED_CLOCK')]
    selection=select(values)
    if not selection['accepted'] or selection['minutes']!=p['minutes']:return dict(state='HELD_SOURCE_PROOF',reason='Existing minute policy does not select the staged value')
    old=db.execute('SELECT * FROM '+table+' WHERE '+where,args).fetchone();before=dict(old) if old else None
    if old and (old['participation_status'],old['minutes'])==(state,p['minutes']):return dict(state='UNCHANGED_ACCEPTED',before=before,after=before)
    if old and old['minutes'] is not None:
        selection=select([dict(status=old['participation_status'],minutes=old['minutes'],provider='RETAINED_ACCEPTED'),dict(status=state,minutes=p['minutes'],provider=packet['source']['provider'])])
        return dict(state='RETAINED_ACCEPTED_POLICY' if selection['accepted'] and old['participation_status']==state else 'HELD_MATERIAL_CONTRADICTION',before=before,reason=selection['reason'])
    try:
        if packet['domain']=='CLUB':
            result=apply_appearance(db,cid,mid,p,packet['source'],on,'BACKFILL',canonical_player_id=pid,supplement_unknown=True)
            if result['state'] not in {'RECORDED','SUPPLEMENTED_UNKNOWN'}:return dict(result,before=before)
        else:
            quality=verify_participation(db,mid,p,packet['source'],on,'BACKFILL')
            if quality['decision']!='ACCEPT':return dict(state='HELD_PARTICIPATION_CONTRACT',before=before)
            eid=evidence(db,packet['source'],'EXACT_RECONSTRUCTION_RECOVERY','RAW_RESPONSE_VERIFIED')
            appearance=dict(match_id=mid,player_id=pid,represented_team_key=packet['team'],participation_status=state,minutes=p['minutes'],reported_minutes=p.get('reported_minutes'),derived_minutes=p.get('derived_minutes'),minutes_precision=p.get('minutes_precision') or p.get('minute_precision') or 'SOURCE_REPORTED_INTEGER',verification_status=p.get('verification_status') or 'CROSS_PROVIDER_CERTIFIED_NAME_AND_PERSONAL_HISTORY_MATCH',evidence_scope='EXACT_SOURCE_IDENTITY_AND_REPLAY;ACCEPTED_CANONICAL_FIXTURE',revision=1,metadata_json=json.dumps(dict(source_provider=packet['source']['provider'],source_path=p.get('source_path'),artifact_key=artifact.key),sort_keys=True))
            if old:complete_missing_minutes(db,appearance,eid)
            else:put_appearance(db,appearance)
            db.execute('INSERT OR IGNORE INTO international_fact_evidence VALUES(?,?,?,?,?,?,?)',(mid,pid,eid,'lineup_and_minutes',json.dumps(appearance,sort_keys=True),1,'EXACT_VERIFIED_RECOVERY'))
        db.commit()
    except (ValueError,sqlite3.DatabaseError) as exc:
        db.rollback();return dict(state='HELD_EXISTING_ADJUDICATION_STANDARD',reason=str(exc),before=before)
    after=dict(db.execute('SELECT * FROM '+table+' WHERE '+where,args).fetchone())
    return dict(state='SUPPLEMENTED_UNKNOWN' if old else 'RECORDED_NEW',before=before,after=after)


def adjudicate_packets(db, packets, service, cutoff):
    """Group exact audit packets and use the normal minute and conflict policy."""
    grouped=defaultdict(list)
    for packet in packets:grouped[packet['domain'],packet['match_id'],packet['player_id']].append(packet)
    decisions=[]
    for key,items in sorted(grouped.items()):
        if len({p['player']['participation_status'] for p in items})!=1:
            decisions.append(dict(key=key,state='HELD_SOURCE_CONFLICT'));continue
        choice=select([dict(status=p['player']['participation_status'],minutes=p['player']['minutes'],provider=p['source']['provider'],source_url=p['source']['url']) for p in items])
        if not choice['accepted']:decisions.append(dict(key=key,state='HELD_SOURCE_CONFLICT'));continue
        items.sort(key=lambda p:(p['player']['minutes']!=choice['minutes'],p['source']['provider'],p['source']['url']))
        packet=items[0];result=adjudicate(db,packet,service,cutoff);db.commit();repeat=adjudicate(db,packet,service,cutoff);db.commit()
        decisions.append(dict(key=key,source_sha256=packet['source']['sha256'],result=result,repeat=repeat))
    return decisions


def execute(reference,seed,archive,source_store,capture_index,calendar,work,start,cutoff):
    reference,seed,archive,source_store,work=map(lambda p:Path(p).resolve(),(reference,seed,archive,source_store,work))
    for p in [reference,seed,source_store,work,Path(capture_index).resolve(),Path(calendar).resolve()]:
        if not p.is_relative_to(archive):raise ValueError('AUTHORIZED_PROJECT_BOUNDARY_REQUIRED')
    work.mkdir(parents=True,exist_ok=False);original=sha(reference.read_bytes());frozen=obligations(seed)
    dbpath=work/'candidate.sqlite';shutil.copyfile(reference,dbpath);db=sqlite3.connect(dbpath);db.row_factory=sqlite3.Row
    from ops.cloud.reconstruction_probe import snapshot
    preserved=snapshot(db)
    index={p.stem:[str(p)] for p in (source_store/'bodies').glob('*.response')}
    store=EvidenceStore(work/'sources',archives=[archive,source_store],index=index,records=json.loads(Path(capture_index).read_text()))
    service=SourceService(store,'obligation-replay',set(),max_calls=0)
    from datetime import datetime,timezone
    raw=Path(calendar).read_bytes();stamp=datetime.fromtimestamp(Path(calendar).stat().st_mtime,timezone.utc).isoformat()
    request=SourceRequest('FIFA','calendar','https://inside.fifa.com/tournament-organisation/international-match-calendars','calendar')
    artifact=store.import_body(request,raw,dict(retained_file_mtime=stamp),'ARCHIVED_RESPONSE');_,parsed=service.observe(request,artifact)
    windows=fifa_windows(raw,request.url,stamp,start,cutoff,'RETAINED_FILE_MTIME',parsed)
    required={(r['domain'],mid,r['player']) for r in frozen for mid in (r.get('opportunities',[]) if r['trigger']=='R3' else [r['canonical']])}
    packets={};audits={};adapters={}
    for club in db.execute('SELECT club_id FROM clubs ORDER BY club_id').fetchall():
        adapter=RetainedAdapter(db,archive,club[0],windows,source_service=service);result=run(db,adapter,start,cutoff,max_attempts=1500);db.commit()
        adapters[club[0]]=adapter;audits[club[0]]=result
        (work/('staged-'+str(club[0])+'-private.json')).write_text(json.dumps(list(adapter.candidate_packets.values()),sort_keys=True))
        for packet in adapter.candidate_packets.values():
            if (packet['domain'],packet['match_id'],str(packet['player_id'])) in required:packets[digest(packet)]=packet
    decisions=adjudicate_packets(db,packets.values(),service,cutoff)
    final={}
    for cid,adapter in adapters.items():final[cid]=run(db,adapter,start,cutoff,max_attempts=1500);db.commit()
    transitions=[]
    for obligation in frozen:
        relevant=[f for a in final.values() for f in a['final_opportunities'] if f['player']==obligation['player'] and f['team']==obligation['team'] and f['domain']==obligation['domain'] and (f['canonical']==obligation.get('canonical') if obligation['trigger']=='R4' else f['canonical'] in obligation.get('opportunities',[]))]
        unresolved=[f for f in relevant if f['state'] in {'INSUFFICIENT_COVERAGE','CONFLICT'} or f.get('challenge')]
        resolutions=[r for a in final.values() for r in a['resolutions'] if r['player']==obligation['player'] and r['team']==obligation['team'] and (r.get('canonical')==obligation.get('canonical') if obligation['trigger']=='R4' else r.get('canonical') in obligation.get('opportunities',[]))]
        checked=[a for r in resolutions for a in r['attempts'] if a['outcome'] in {'FOUND','NO_MATCH','CONFLICT','ACCESS_RESTRICTED','TEMPORARILY_FAILED','UNAVAILABLE'}]
        state='RESOLVED_ACCEPTED_EVIDENCE' if relevant and not unresolved and all(f.get('accepted_state_retained') for f in relevant) else 'RESOLVED_DEFENSIBLE_INFERENCE' if relevant and not unresolved else 'INVESTIGATED_PARTIAL' if checked else 'NOT_CHECKED_REQUIRES_SOURCE_WORK'
        refs={e['sha256'] for f in relevant for e in f.get('assessment',{}).get('evidence',[]) if e.get('sha256')}
        transitions.append(dict(claim='Sufficient exact matchday status within the original obligation scope',direction='SUPPORTS' if state.startswith('RESOLVED') else 'NO_SUFFICIENT_DIRECTION',confidence_status='CONFIRMED' if state=='RESOLVED_ACCEPTED_EVIDENCE' else 'SUPPORTED_BUT_UNCONFIRMED' if state=='RESOLVED_DEFENSIBLE_INFERENCE' else 'NOT_CHECKED' if state.startswith('NOT_CHECKED') else 'INDETERMINATE',limitations='Accepted scoped baseline reused; no new source claim' if state=='RESOLVED_ACCEPTED_EVIDENCE' else 'Complete exact-source squad exclusion; accepted provider alias or shared identity certificate; not an absence cause or canonical correction',next_action='Preserve accepted facts' if state=='RESOLVED_ACCEPTED_EVIDENCE' else 'Retain directional audit evidence; canonical adjudication required before any fact change',evidence_hashes=sorted(refs),claim_key=obligation['claim_key'],trigger=obligation['trigger'],domain=obligation['domain'],before='NOT_CHECKED',after=state,relevant_fixture_obligations=len(relevant),unresolved_fixture_obligations=len(unresolved),actual_evidence_path_checks=len(checked),human_pending=False))
    after=snapshot(db)
    lost={name:sum((rows-after[name]).values()) for name,rows in preserved.items() if rows!=after[name]}
    # Any canonical update must be individually accounted for by the established writer.
    permitted=defaultdict(Counter)
    for decision in decisions:
        result=decision.get('result',{})
        if result.get('state')=='SUPPLEMENTED_UNKNOWN':
            before=result['before'];table='player_match_minutes' if decision['key'][0]=='CLUB' else 'international_appearances'
            columns=[r[1] for r in db.execute('PRAGMA table_info('+table+')')]
            assert before['minutes'] is None
            permitted[table][tuple(before[c] for c in columns)]+=1
    for table,allowed in permitted.items():
        missing=(preserved[table]-after[table]);missing.subtract(allowed)
        lost[table]=sum(v for v in missing.values() if v>0)
    assert not any(lost.values()),lost
    repeat_stable=all(audits[cid]['final_opportunities']==final[cid]['final_opportunities'] and audits[cid]['final_gaps']==final[cid]['final_gaps'] for cid in audits) if not decisions else None
    assert repeat_stable is not False
    assert sha(reference.read_bytes())==original
    assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok' and not db.execute('PRAGMA foreign_key_check').fetchall()
    report=dict(original_tables_preserved=len(preserved),original_tables_unchanged=all(preserved[n]==after[n] for n in preserved),repeat_semantics_identical=repeat_stable,coverage={str(cid):dict(source=adapters[cid].coverage,first=audits[cid]['metrics'],repeat=final[cid]['metrics']) for cid in adapters},frozen_obligations=len(frozen),transitions=transitions,transition_counts=dict(Counter(t['after'] for t in transitions)),candidate_groups=len(grouped),decisions=decisions,network_requests=service.client.calls,parser_calls=service.parse_calls,parser_cache_hits=service.parse_cache_hits,reference_unchanged=True,production='NO-GO',gate_b='NOT_ACCEPTED_PENDING_FULL_ACCEPTANCE')
    (work/'result-private.json').write_text(json.dumps(report,ensure_ascii=False,sort_keys=True,allow_nan=False)+'\n')
    (work/'audits-private.json').write_text(json.dumps(final,ensure_ascii=False,sort_keys=True,allow_nan=False)+'\n');db.close();return report


if __name__=='__main__':
    p=argparse.ArgumentParser()
    for name in ['reference','seed','archive','source-store','capture-index','calendar','work','start','cutoff']:p.add_argument('--'+name,required=True)
    a=p.parse_args();r=execute(a.reference,a.seed,a.archive,a.source_store,a.capture_index,a.calendar,a.work,a.start,a.cutoff)
    print(json.dumps({k:v for k,v in r.items() if k not in {'transitions','decisions'}},indent=2))
