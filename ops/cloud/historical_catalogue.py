"""Generate competition obligations independently of the matches recorded for a unit."""
from collections import Counter, defaultdict
from pathlib import Path
from contextlib import closing
import json,sqlite3
from urllib.parse import urlsplit
from ops.cloud.foundation_acceptance import match_side, replay, certificate
from ops.cloud.foundation_hops import FOTMOB_LEAGUE_ROUTES
from ops.cloud.historical_batch import unit_window,write
from squad_pipeline.canonical_fixture import instant, score_fields
from squad_pipeline.international_store import digest
from squad_pipeline.source_interface import EvidenceStore, SourceService, SourceRequest
from squad_pipeline.cloud.quality import sha

# Provider directory identifiers are not necessarily internal competition IDs.
DOMESTIC={47:(132,133,247),53:(134,207),54:(209,),55:(137,),87:(138,139)}
GLOBAL=(42,74,78)
ROUTES={**FOTMOB_LEAGUE_ROUTES,42:'champions-league',74:'uefa-super-cup',78:'fifa-club-world-cup',
        132:'fa-cup',133:'efl-cup',134:'coupe-de-france',138:'copa-del-rey',139:'supercopa-de-espana',
        207:'trophee-des-champions',247:'community-shield'}


def season_scope(db,row):
    w=unit_window(row)
    year=int(row['unit'][:4])
    leagues={r[0] for r in db.execute("""SELECT DISTINCT competition_id FROM matches
        WHERE ? IN (home_id,away_id) AND local_date>=? AND local_date<?""",
        (w['club_id'],f'{year}-07-01',f'{year+1}-07-01')) if r[0] in DOMESTIC}
    ids=set(GLOBAL)
    for league in leagues:ids.update((league,*DOMESTIC[league]))
    return sorted((str(n),str(year+1) if n==78 else f'{year}-{year+1}') for n in ids),len(leagues)==1


def requests(db,rows):
    grouped=defaultdict(list)
    for r in rows:
        if r['source_ready'] or r['data_accepted'] or r['unknown_minutes']:continue
        for native,edition in season_scope(db,r)[0]:
            if int(native) not in ROUTES:continue
            url=f'https://www.fotmob.com/leagues/{native}/overview/{ROUTES[int(native)]}?season={edition}'
            grouped[native,edition,url].append(str(r['club_id'])+':'+r['unit'])
    for (native,edition,url),units in sorted(grouped.items(),key=lambda x:(-len(x[1]),x[0])):
        yield SourceRequest('FotMob','competition_history',url,'Complete competition and season catalogue',
            expected_ids={'competition':native},context={'season':edition},policy='LIVE_ALLOWED'),sorted(units)


def index(roots):
    result={}
    for root in roots:
        for path in sorted(Path(root).glob('**/artifacts/*.json')):
            if path.is_symlink() or path.stat().st_size>1000000:continue
            obj=json.loads(path.read_bytes())
            if not isinstance(obj,dict):continue
            req=obj.get('request',{})
            if req.get('provider')!='FotMob' or req.get('category')!='competition_history':continue
            url=urlsplit(req['url'])
            key=(str(req['expected_ids']['competition']),req['context']['season'])
            if url.scheme!='https' or url.netloc!='www.fotmob.com' or not url.path.startswith('/leagues/'+key[0]+'/'):continue
            req['policy']='ARCHIVE_ONLY'
            folder=path.parent.parent
            body=(folder/obj['locator']).resolve()
            if not body.is_relative_to(Path(root).resolve()) or not body.is_file():continue
            if sha(body)!=obj['content_sha256']:raise ValueError('CATALOGUE_SOURCE_CORRUPT')
            result.setdefault(key,{})[obj['content_sha256']]=(folder,obj)
    return result


def compare(db,row,sources):
    w=unit_window(row)
    club=str(w['club_id'])
    dims,league=season_scope(db,row)
    scope=[dict(r)for r in db.execute("""SELECT m.*,f.home_key,f.away_key FROM matches m JOIN canonical_fixtures f USING(match_id)
          WHERE f.domain='CLUB' AND ? IN (f.home_key,f.away_key) AND local_date>=? AND local_date<? ORDER BY m.match_id""",
          ('club:'+club,w['start'],w['end_exclusive']))]
    bound,miss,conflicts,hold,used,other=[],[],[],[],[],[]
    for key in dims:
        records=sources.get(key,{})
        if not records:
            hold.append([*key,'DIRECTORY_UNAVAILABLE'])
            continue
        if len(records)>1:
            hold.append([*key,'RECONCILE_SOURCE_REVISIONS'])
            continue
        folder,obj=next(iter(records.values()))
        service=SourceService(EvidenceStore(folder),'catalogue',set(),max_calls=0)
        try:
            req,obs,proof=replay(service,obj)
        except (KeyError,ValueError) as e:
            hold.append([*key,str(e)[:100]])
            continue
        fixtures=obs.native['matches']
        if not fixtures or any(str(f['competition_key'])!=key[0] for f in fixtures):
            hold.append([*key,'EMPTY_OR_CONFLICTING_EDITION'])
            continue
        present=[f for f in fixtures if club in (str(f['home']['id']),str(f['away']['id']))]
        if not any(key[1].split('-')[0] <= f['kickoff'][:4] <= key[1].split('-')[-1] for f in fixtures):
            hold.append([*key,'WRONG_DATES'])
            continue
        used.append(dict(competition=key[0],season=key[1],capture=proof,observed=len(present)))
        for f in present:
            if not w['start']<=f['kickoff'][:10]<w['end_exclusive']:continue
            canonical=141 if key[0]=='134' and f['competition_label']=='Coupe de France' else int(key[0])
            by_date=[x for x in scope if x['competition_id']==canonical and x['local_date']==f['kickoff'][:10]]
            exact=[x for x in by_date if all(match_side(db,x,s,f[s]) for s in ('home','away'))
                   and instant(f['kickoff']) in {instant(x[k]) for k in ('kickoff','scheduled_kickoff') if x[k]}
                   and x['match_state']=='COMPLETED' and x['result'] and f['score']
                   and score_fields(x['result'])==score_fields(f['score'])]
            target=dict(fixture=f,source=proof)
            if len(exact)==1:bound.append(dict(target,match=exact[0]['match_id']))
            elif by_date:conflicts.append(dict(target,candidates=[x['match_id'] for x in by_date]))
            else:miss.append(target)
    ids=Counter(r['match']for r in bound)
    for r in scope:
        if ids[r['match_id']]!=1:other.append([r['match_id'],r['competition_id'],r['local_date'],ids[r['match_id']]])
    # Discovery is not an assertion that the competition universe is closed.
    return dict(window=w,league_bound=league,canonical=len(scope),bound=bound,unmatched_canonical=other,
                missing_from_candidate=miss,conflicts=conflicts,unverified=hold,directories=used)


def assemble(candidate,row,comparison,sources,work,universe):
    if (not comparison['league_bound'] or not comparison['bound'] or any(comparison[k] for k in
            ('unverified','unmatched_canonical','missing_from_candidate','conflicts'))):
        raise ValueError('INCOMPLETE_INDEPENDENT_DIRECTORIES')
    if not universe or sorted(universe)!=sorted(d['competition'] for d in comparison['directories']):
        raise ValueError('INDEPENDENT_CLUB_SEASON_SCOPE_REQUIRED')
    work.mkdir(exist_ok=True)
    store=EvidenceStore(work)
    supplied=dict(directories=[])
    for d in comparison['directories']:
        key=d['competition'],d['season']
        folder,obj=sources[key][d['capture']['sha256']]
        from ops.cloud.historical_unit import artifact
        original=artifact(obj)
        body=EvidenceStore(folder).read(original)
        store.import_body(original.request,body,original.metadata,original.authority)
        if original.locator!='bodies/'+original.content_sha256+'.response':raise ValueError('BAD_CAPTURE_PATH')
        supplied['directories'].append(dict(provider='FotMob',competition=int(key[0]),capture=obj))
    write(work/'foundation-input.json',supplied)
    verdict=certificate(candidate,row,supplied,SourceService(store,'foundation',set(),max_calls=0))
    write(work/'frozen.json',verdict['population'])
    return verdict


def team_index(roots):
    from squad_pipeline.international_discovery import team_payload
    refs={}
    for root in roots:
        for path in sorted(Path(root).glob('**/artifacts/*.json')):
            if path.is_symlink() or path.stat().st_size>1000000:continue
            record=json.loads(path.read_bytes())
            if not isinstance(record,dict):continue
            req=record.get('request',{})
            if req.get('provider')!='FotMob' or req.get('category')!='team_history':continue
            team=str(req['expected_ids'].get('team',''))
            if not team.isdigit() or req['url']!='https://www.fotmob.com/teams/'+team+'/fixtures':continue
            body=(path.parent.parent/record['locator']).resolve()
            if not body.is_relative_to(Path(root).resolve()) or not body.is_file():continue
            if sha(body)!=record['content_sha256']:raise ValueError('TEAM_CAPTURE_CORRUPT')
            refs.setdefault(team,{})[record['content_sha256']]=dict(path=str(body),url=req['url'],sha256=record['content_sha256'])
    return {team:next(iter(v.values()))for team,v in refs.items()if len(v)==1}


def club_scope(ref,comparison):
    from squad_pipeline.international_discovery import team_payload
    w=comparison['window']
    team=str(w['club_id'])
    if not ref or ref['url']!='https://www.fotmob.com/teams/'+team+'/fixtures':
        raise ValueError('INDEPENDENT_CLUB_SEASON_SCOPE_REQUIRED')
    path=Path(ref['path'])
    if sha(path)!=ref['sha256']:raise ValueError('CLUB_SOURCE_MISMATCH')
    page=team_payload(path.read_text(),team)[0]['fixtures']['allFixtures']
    if not isinstance(page,dict) or page.get('hasMore') is not False:raise ValueError('PARTIAL_TEAM_CALENDAR')
    rows=page['fixtures']
    dates=[r['status']['utcTime'][:10]for r in rows]
    if not dates or min(dates)>w['start'] or max(dates)<w['end_exclusive']:raise ValueError('CLUB_PERIOD_TRUNCATED')
    observed=[]
    for row,day in zip(rows,dates):
        if not w['start']<=day<w['end_exclusive'] or row['status'].get('cancelled'):continue
        if row.get('isFriendly') is True:continue
        if not row['status'].get('finished') or not row['status'].get('scoreStr'):raise ValueError('NON_FINAL_FIXTURE')
        observed.append((str(row['id']),str(row['home']['id']),str(row['away']['id']),
                         instant(row['status']['utcTime']),str(row['status']['scoreStr'])))
    external=[(f['provider_match_id'],str(f['home']['id']),str(f['away']['id']),instant(f['kickoff']),str(f['score']))
              for f in (r['fixture']for r in comparison['bound'])]
    if not external or Counter(external)!=Counter(observed):raise ValueError('CLUB_SEASON_DIFFERENCE')
    return sorted(d['competition'] for d in comparison['directories'])


def replay_package(candidate,row,comparison,sources,work):
    import tarfile
    universe=club_scope(comparison.get('club_calendar'),comparison)
    folder=work/'inputs'
    first=assemble(candidate,row,comparison,sources,folder,universe)
    bundle=work/'foundation-evidence.tar.gz'
    with tarfile.open(bundle,'w:gz') as archive:
        for name in ('foundation-input.json','bodies'):archive.add(folder/name,arcname=name)
    target=work/'replay'
    target.mkdir()
    with tarfile.open(bundle,'r:gz') as archive:archive.extractall(target,filter='data')
    second=certificate(candidate,row,json.loads((target/'foundation-input.json').read_bytes()),
                       SourceService(EvidenceStore(target),'independent-foundation',set(),max_calls=0))
    if digest(first)!=digest(second):raise ValueError('INDEPENDENT_FOUNDATION_MISMATCH')
    return second


def team_routes(db,rows,plans):
    targets=defaultdict(set)
    linked={}
    for row in rows:
        if row['data_accepted']:continue
        key=str(row['club_id'])+':'+row['unit']
        if not row['source_ready'] and not row['unknown_minutes']:
            targets[str(row['club_id']),'CLUB'].add(key)
        for team in plans.get(key,{}).get('national',{}).get('team_keys',()):
            native={str(r[0]) for r in db.execute("""SELECT provider_team_id FROM football_team_provider_ids
                      WHERE provider='FotMob' AND team_key=? AND evidence_id IS NOT NULL""",(team,))}
            if len(native)!=1:continue
            token=native.pop()
            if token.isdigit():
                targets[token,'NATIONAL'].add(key)
                linked[team]=token
    return targets,linked


def dependency_view(diff):
    # The worker's absolute checkout and extraction paths are not business inputs.
    ref=diff.get('club_calendar')
    return dict(diff,club_calendar={k:ref[k] for k in ('url','sha256')} if ref else None)


def gap_routes(differences):
    """Follow actual edition links once across tracked sides. Never invent an opponent ID."""
    grouped=defaultdict(list)
    for key,diff in sorted(differences.items()):
        for item in diff['missing_from_candidate']:
            f=item['fixture']
            native=str(f['provider_match_id'])
            if (not native.isascii() or not native.isdigit() or f.get('domain')!='CLUB'
                    or f.get('url')!='https://www.fotmob.com/match/'+native
                    or str(diff['window']['club_id']) not in [str(f[s]['id']) for s in ('home','away')]
                    or not diff['window']['start']<=f['kickoff'][:10]<diff['window']['end_exclusive']):
                continue
            grouped[native].append(dict(unit=key,fixture=f,source=item['source']))
    for native,obligations in sorted(grouped.items()):
        f=obligations[0]['fixture']
        context=dict(domain='CLUB',home_id=str(f['home']['id']),away_id=str(f['away']['id']),
                     competition_id=str(f['competition_key']),kickoff=f['kickoff'])
        yield SourceRequest('FotMob','match',f['url'],'Unmatched official competition fixture',
                            expected_ids={'match':native},context=context,policy='LIVE_ALLOWED'),obligations


def gap_result(request,obligations,native):
    """A provider lineup cannot substitute for official admission or canonical player binding."""
    out=dict(match=request.expected_ids['match'],units=sorted({o['unit'] for o in obligations}),
             directories=sorted({o['source']['sha256'] for o in obligations}))
    sides={r['side']:r for r in native.get('sheets',())}
    if len(sides)!=2 or set(sides)!={'home','away'} or len(native['sheets'])!=2:
        return 'BLOCKED',dict(out,reason='MISSING_TEAM_SHEET')
    for entry in obligations:
        f=entry['fixture']
        if (str(native['provider_match_id'])!=str(f['provider_match_id'])
                or str(native['competition_key'])!=str(f['competition_key'])
                or any(str(sides[k]['provider_team_id'])!=str(f[k]['id']) for k in sides)
                or instant(native['kickoff_utc'])!=instant(f['kickoff'])
                or not f['score'] or not native.get('score')
                or score_fields(native['score'])!=score_fields(f['score'])):
            return 'CONFLICT',dict(out,reason='DIRECTORY_DETAIL_CONFLICT')
    out['sheets']={k:dict(players=len(s['players']),starters=sum(p['role']=='starters' for p in s['players']),
                   unknown=sum(p['minutes'] is None or p['participation_status']=='BENCH_PARTICIPATION_UNKNOWN'
                               for p in s['players'])) for k,s in sides.items()}
    if (native.get('identity_issues') or any(not s['complete_squad'] for s in sides.values())
            or any(s['starters']!=11 or s['players']<=11 or s['unknown'] for s in out['sheets'].values())):
        return 'BLOCKED',dict(out,reason='OPEN_LINEUP_IDENTITY_OR_MINUTES')
    return 'BLOCKED',dict(out,reason='OFFICIAL_RESULT_AND_CANONICAL_ROSTER_REQUIRED')
