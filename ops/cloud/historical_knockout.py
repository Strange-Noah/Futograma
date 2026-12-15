"""Reconcile retained national knockout sheets with authority and named club reports."""
import datetime
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit
from .historical_frozen_scope import verified_registrations, verify_scope
from .historical_duration import OFFICIAL_HOSTS
from squad_pipeline.international_store import evidence, put_match, put_appearance, encoded
from squad_pipeline.international_parse import parse_sky
from squad_pipeline.live_parse import Tree, uk_datetime, catalogs
from squad_pipeline.minute_policy import select
from squad_pipeline.roster_policy import roster_decision


def admit(db, data, unit, retained, freeze, cohort, registration):
    verify_scope(db,freeze,unit)
    profiles = verified_registrations(db,freeze,cohort,registration)
    if data['competition_key'] != 'OFFICIAL_COMPETITION:' + data['authority'] + '_' + data['competition_label']:
        raise ValueError('KNOCKOUT_COMPETITION_NOT_BOUND')
    sources = {}
    trees = {}
    for role in ('official','club','directory','provider','resolution'):
        artifact = data[role]
        raw, path = retained(artifact)
        url = artifact['request']['url']
        target = urlsplit(url)
        allowed = {'www.skysports.com'} if role in ('provider','directory') else (
            {data['club_host']} if role == 'club' else OFFICIAL_HOSTS)
        if target.scheme != 'https' or target.netloc not in allowed or artifact['metadata']['http_status'] != 200:
            raise ValueError('KNOCKOUT_SOURCE_NOT_VERIFIED')
        sources[role] = dict(url=url,provider=artifact['request']['provider'],sha256=artifact['content_sha256'],
                             path=str(path),response_timestamp=artifact['metadata']['response_timestamp'])
        trees[role] = Tree(raw.decode()).root
    source = sources['provider']
    url = source['url']
    detail = retained(data['provider'])[0].decode()
    header = trees['provider'].one('sdc-site-match-header')
    canonical = [x.attrs.get('href') for x in trees['provider'].all(tag='link') if x.attrs.get('rel')=='canonical']
    native = url.rsplit('/',1)[-1]
    if (canonical != [url] or not native.isdigit() or header.attrs.get('data-status') != '8'
            or native != data['provider']['request']['expected_ids']['match']):
        raise ValueError('KNOCKOUT_DETAIL_NOT_EXACT')
    kickoff = uk_datetime(header.one('sdc-site-match-header__detail-time').txt())
    date = datetime.datetime.fromisoformat(kickoff)
    madrid = date.astimezone(ZoneInfo('Europe/Madrid')).date().isoformat()
    if not unit['start'] <= madrid < unit['end_exclusive']:
        raise ValueError('KNOCKOUT_OUTSIDE_UNIT')
    home,away = [x.txt().strip() for x in header.all('sdc-site-match-header__team-name-block-target')]
    scores = [int(x.txt().strip()) for x in header.all('sdc-site-match-header__team-score-block')]
    if len(scores)!=2 or scores[0]==scores[1]:
        raise ValueError('KNOCKOUT_SCORE_UNVERIFIED')
    score = '-'.join(map(str,scores))
    directory = retained(data['directory'])[0].decode()
    month = sources['directory']['url'].rsplit('/',1)[-1]
    matches = [r for r in catalogs(directory,'Sky',None,month) if r['url']==url]
    if (len(matches)!=1 or month[:7]!=madrid[:7] or matches[0]['date']!=madrid
            or [matches[0]['catalog_team_labels'][side]['full_name'] for side in ('home','away')] != [home,away]
            or matches[0]['catalog_competition']!=data['competition_label']):
        raise ValueError('KNOCKOUT_DIRECTORY_DIFFERS')
    text = {role:' '.join(t.txt().split()) for role,t in trees.items()}
    winner = home if scores[0]>scores[1] else away
    if (f'{home} {score} {away} (AET)' not in text['official']
            or date.strftime('%-d %B %Y') not in text['official']
            or data['competition_label'] not in text['official']
            or not data['resolution_statement'] or winner not in data['resolution_statement']
            or data['resolution_statement'] not in text['resolution']
            or data['competition_year'] not in text['official'] or data['competition_year'] not in text['resolution']
            or data['competition_title'] not in text['resolution']
            or data['competition_title'] not in text['official']):
        raise ValueError('KNOCKOUT_OFFICIAL_RESULT_NOT_CONFIRMED')
    ids = []
    for team in (home,away):
        rows = db.execute("SELECT team_key FROM football_teams WHERE lower(display_name)=lower(?) "
                          "AND team_type='NATIONAL' AND level='SENIOR'",(team,)).fetchall()
        if len(rows)!=1:
            raise ValueError('KNOCKOUT_NATIONAL_TEAM_NOT_UNIQUE')
        ids.append(rows[0][0])
    pid = data['player_id']
    club = unit['club_id']
    if pid not in freeze['player_ids'] or (pid not in profiles and not roster_decision(db,club,pid,madrid)['included']):
        raise ValueError('KNOCKOUT_DATED_REGISTRATION_REQUIRED')
    name = db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()[0]
    selected = data['represented_team']
    side = [home,away].index(selected)
    if (not db.execute('SELECT 1 FROM international_appearances a JOIN international_matches m USING(match_id) '
            'WHERE player_id=? AND represented_team_key=? AND m.competition_key=? AND madrid_date<? AND madrid_date>=?',
            (pid,ids[side],data['competition_key'],madrid,unit['start'])).fetchone()
            or len(db.execute('SELECT player_id FROM players WHERE display_name=?',(name,)).fetchall())!=1):
        raise ValueError('KNOCKOUT_PRIOR_SELECTION_REQUIRED')
    if (name not in text['club'] or date.strftime('%-d %B %Y') not in text['club']
            or not all(x in data['club_result'] for x in (home,away,score,'extra-time','final'))
            or data['club_result'] not in text['club']
            or not data['club_statement'] or data['club_statement'] not in text['club']
            or not all(x in data['club_statement'] for x in ('started','added time',str(data['nominal_exit'])))):
        raise ValueError('KNOCKOUT_NAMED_CLUB_CORROBORATION_REQUIRED')
    mid = 'nt_sky_header:' + native
    others = db.execute('SELECT match_id FROM international_matches WHERE madrid_date=? AND '
                        '(home_team_key in (?,?) OR away_team_key in (?,?))',(madrid,*ids,*ids)).fetchall()
    if any(r[0]!=mid for r in others):
        raise ValueError('KNOCKOUT_DUPLICATE_OR_CONFLICTING_FIXTURE')
    context = dict(home=home,away=away,home_team_key=ids[0],away_team_key=ids[1],kickoff=kickoff,level='SENIOR',
                   competition_key=data['competition_key'],competition_label=data['competition_label'],evidence=sources['official'])
    meta = dict(sources=sources,competition_label=data['competition_label'],
                source_stage=header.one('sdc-site-match-header__detail-fixture').txt().strip(),
                stage_basis='OFFICIAL_ORGANIZER_AND_CLUB_FINAL;PROVIDER_STAGE_NOT_USED',registration=profiles.get(pid))
    proof = [evidence(db,record,'EXACT_NATIONAL_FIXTURE_CORROBORATION','RAW_RESPONSE_VERIFIED') for record in sources.values()]
    fixture = dict(match_id=mid,home_team_key=ids[0],away_team_key=ids[1],kickoff_utc=kickoff,madrid_date=madrid,
                   competition_key=data['competition_key'],stage='FINAL',match_state='COMPLETED',score=score,
                   duration_minutes=120,extra_time_status='VERIFIED_EXTRA_TIME',identity_status='VERIFIED',
                   metadata_json=encoded(meta))
    if put_match(db,fixture,'Sky',native,proof[3])!=mid:
        raise ValueError('KNOCKOUT_CANONICAL_ID_CHANGED')
    parsed = parse_sky(detail,source,dict(context,verified_duration_minutes=120,
        duration_evidence=dict(scope='EXACT_MATCH_DURATION',sha256=source['sha256'],accepted_match_id=mid)))
    player, = [p for p in parsed['sheets'][side]['players'] if p['name']==name]
    minutes = player['derived_minutes']
    status = player['participation_status']
    selected_minutes = select([dict(status=status,minutes=minutes,provider='DERIVED_CLOCK')])
    if (status!='STARTER' or not selected_minutes['accepted'] or minutes!=data['nominal_exit']
            or not player['exit'] or not player['exit']['added'] or player['exit']['base']!=data['nominal_exit']):
        raise ValueError('KNOCKOUT_CLUB_CLOCK_CONFLICT')
    fact = dict(match_id=mid,player_id=pid,represented_team_key=ids[side],participation_status=status,minutes=minutes,
                derived_minutes=minutes,minutes_precision=player['minute_precision'],revision=1,
                verification_status='VERIFIED_IDENTITY_AND_PARTICIPATION',evidence_scope='EXACT_NAMED_CLUB_AND_PAIRED_EVENTS',
                metadata_json=encoded(dict(provider_player=player,source=source,independent_coverage=proof)))
    added = put_appearance(db,fact)
    for eid in proof:
        db.execute('INSERT OR IGNORE INTO international_fact_evidence VALUES(?,?,?,?,?,?,?)',
                   (mid,pid,eid,'lineup_and_minutes',encoded(fact),1,'EXACT_VERIFIED_RECOVERY'))
    return dict(new_matches=int(not others),new_player_facts=int(added),known_minutes=1,minutes=minutes,
                source_stage=meta['source_stage'],stage='FINAL',match=mid)
