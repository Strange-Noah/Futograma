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
from ops.cloud.historical_scope import native_season,calendar_exception,describe,team_pages,edition
from ops.cloud.historical_official import ADAPTERS,fixture_bridge,reference,official_rows,verify_calendar

# Provider directory identifiers are not necessarily internal competition IDs.
DOMESTIC={47:(132,133,247),53:(134,207),54:(209,),55:(137,),87:(138,139)}
GLOBAL=(42,74,78)
ROUTES={**FOTMOB_LEAGUE_ROUTES,42:'champions-league',74:'uefa-super-cup',78:'fifa-club-world-cup',
        132:'fa-cup',133:'efl-cup',134:'coupe-de-france',138:'copa-del-rey',139:'supercopa-de-espana',
        207:'trophee-des-champions',209:'dfb-pokal',247:'community-shield'}


def season_scope(db,row):
    w=unit_window(row)
    year=int(row['unit'][:4])
    leagues={r[0] for r in db.execute("""SELECT DISTINCT competition_id FROM matches
        WHERE ? IN (home_id,away_id) AND local_date>=? AND local_date<?""",
        (w['club_id'],f'{year}-07-01',f'{year+1}-07-01')) if r[0] in DOMESTIC}
    ids=set(GLOBAL)
    for league in leagues:ids.update((league,*DOMESTIC[league]))
    # League identification is not evidence of full-season coverage.
    return sorted((str(n),native_season(n,row['unit'][:-3])) for n in ids if not calendar_exception(n,row['unit'][:-3])),len(leagues)==1


def requests(db,rows):
    grouped=defaultdict(list)
    for r in rows:
        if r['source_ready'] or r['data_accepted']:continue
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


def compare(db,row,sources,body=None,extra=()):
    w=unit_window(row)
    club=str(w['club_id'])
    dims,league=season_scope(db,row)
    scope=[dict(r)for r in db.execute("""SELECT m.*,f.home_key,f.away_key FROM matches m JOIN canonical_fixtures f USING(match_id)
          WHERE f.domain='CLUB' AND ? IN (f.home_key,f.away_key) AND local_date>=? AND local_date<? ORDER BY m.match_id""",
          ('club:'+club,w['start'],w['end_exclusive']))]
    bound,miss,conflicts,hold,used,other=[],[],[],[],[],[]
    bindings=[]
    diagnostics=[]
    exceptions=[v for n in GLOBAL if (v:=calendar_exception(n,row['unit'][:-3]))]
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
        try:
            meta=describe(key,row['unit'][:-3],fixtures,w)
        except (KeyError,ValueError) as e:
            diagnostics.append(dict(key=key,issue=str(e)[:100],rows=len(fixtures),proof=proof,
                dates=sorted({v['kickoff'][:10] for v in fixtures})[:12],
                competitions=sorted({str(v['competition_key']) for v in fixtures})))
            hold.append([*key,str(e)[:100]])
            continue
        present=[f for f in fixtures if club in (str(f['home']['id']),str(f['away']['id']))]
        used.append(dict(competition=key[0],season=key[1],capture=proof,observed=len(present),identity=meta))
        for f in present:
            if not w['start']<=f['kickoff'][:10]<w['end_exclusive']:continue
            canonical=meta['canonical_id']
            by_date=[x for x in scope if x['competition_id']==canonical and x['local_date']==f['kickoff'][:10]]
            exact=[x for x in by_date if all(match_side(db,x,s,f[s]) for s in ('home','away'))
                   and instant(f['kickoff']) in {instant(x[k]) for k in ('kickoff','scheduled_kickoff') if x[k]}
                   and x['match_state']=='COMPLETED' and x['result'] and f['score']
                   and score_fields(x['result'])==score_fields(f['score'])]
            if not exact and len(by_date)==1 and (bridge:=fixture_bridge(db,by_date[0],f,proof,extra,body,fixtures,scope)):
                bindings.append(bridge)
                exact=by_date
            target=dict(fixture=f,source=proof)
            if len(exact)==1:bound.append(dict(target,match=exact[0]['match_id']))
            elif by_date:conflicts.append(dict(target,candidates=[x['match_id'] for x in by_date]))
            else:miss.append(target)
    ids=Counter(r['match']for r in bound)
    for r in scope:
        if ids[r['match_id']]!=1:other.append([r['match_id'],r['competition_id'],r['local_date'],ids[r['match_id']]])
    ref=None
    if body and bound:
        ref=reference(db,w['club_id'],row['unit'][:-3].replace('/','-'),body)
        diagnostics.append(dict(official=(ref or {}).get('sha256'),sources=sorted({s[0] for v in scope for s in
            db.execute("SELECT provider FROM canonical_fixture_sources WHERE domain='CLUB' AND match_id=?",(v['match_id'],))})))
        uncovered=[]
        for r in scope:
            sources_for_game=[(p,json.loads(e)) for p,e in db.execute(
                "SELECT provider,evidence_json FROM canonical_fixture_sources WHERE domain='CLUB' AND match_id=?",(r['match_id'],))]
            inputs=[list(v) for v in db.execute("""SELECT a.sha256,count(*) FROM squad_observations o
                JOIN raw_artifacts a ON a.artifact_id=o.artifact_id WHERE o.club_id=? AND o.match_id=?
                GROUP BY a.sha256""",(w['club_id'],r['match_id']))]
            if not any(e.get('complete_squad') and e.get('sha256') in {x[0] for x in inputs} for _,e in sources_for_game):
                uncovered.append(dict(match=r['match_id'],providers=[[p,e.get('sha256'),e.get('url')] for p,e in sources_for_game],
                    artifacts=inputs,available=[t for t,n in inputs if t and body(t)]))
        diagnostics.append(dict(replay_required=uncovered))
        for gap in conflicts:
            for r in scope:
                if r['match_id'] not in gap['candidates']:continue
                opp='away' if r['home_key']=='club:'+club else 'home'
                name=db.execute("SELECT name FROM canonical_entities WHERE kind='TEAM' AND entity_id=?",(r[opp+'_key'],)).fetchone()
                from squad_pipeline.canonical_fixture import resolve_entity
                diagnostics.append(dict(match=r['match_id'],opponent=r[opp+'_key'],name=name and name[0],
                    stored=r[opp+'_id'],time=r['kickoff'],result=r['result'],state=r['match_state'],
                    directory_opponent=gap['fixture'][opp],directory_kickoff=gap['fixture']['kickoff'],
                    directory_score=gap['fixture']['score'],
                    alias=resolve_entity(db,'TEAM','FotMob',provider_id=gap['fixture'][opp]['id']),
                    sources=[list(v) for v in db.execute("SELECT provider,provider_match_id FROM canonical_fixture_sources WHERE domain='CLUB' AND match_id=?",(r['match_id'],))]))
        if ref:
            from squad_pipeline.live_parse import ParseError,Pending
            try:
                raw=official_rows(ref,Path(ref['path']),w['club_id'],ref['season'])
                diagnostics.append(dict(days=[[v['date'],v['label']] for v in raw],
                    details=[v['names'] for v in raw if v['date'] in {g['fixture']['kickoff'][:10] for g in conflicts}]))
            except (ValueError,KeyError,TypeError,ParseError,Pending) as exc:
                diagnostics.append(dict(official_error=str(exc)[:120]))
                ref=None
    if other or miss or conflicts:ref=None
    supplemental=[dict(b['report'],path=str(body(b['report']['sha256']))) for b in bindings if b.get('report')]
    for record in list(supplemental):
        if ref_profile:=record.get('club_profile'):
            supplemental.append(dict(ref_profile,path=str(body(ref_profile['sha256']))))
    for entry in list(hold):
        if entry[0]=='247' and body:
            from ops.cloud.historical_reviewed_sources import shield_day
            year=int(row['unit'][:4])
            refs=[v for v in extra if '/news/'+str(year)+'/' in v['url']
                  and 'community-shield' in v['url'] and v.get('sha256')]
            if len(refs)!=1:continue
            try:day=shield_day(refs[0],body,year)
            except ValueError as e:
                diagnostics.append(dict(final_error=str(e)))
                continue
            if not w['start']<=day<w['end_exclusive'] and not any(r['competition_id']==247 for r in scope):
                exceptions.append(dict(native_id=247,canonical_edition=str(year),date=day,
                    status='OUTSIDE_WINDOW',source=refs[0]['sha256']))
                hold.remove(entry)
                supplemental.append(dict(refs[0],path=str(body(refs[0]['sha256']))))
            continue
        if entry[0]!='74' or not body:continue
        from ops.cloud.historical_reviewed_sources import final_day
        year=int(row['unit'][:4])
        proofs=[v for v in extra if '/SuperCup/'+str(year)+'/' in v['url'] and v.get('sha256')]
        if len(proofs)!=1:continue
        verified=proofs[0]
        try:day=final_day(verified,body,year)
        except ValueError as e:
            diagnostics.append(dict(final_error=str(e)[:90]))
            continue
        if not w['start']<=day<w['end_exclusive']:
            exceptions.append(dict(native_id=74,canonical_edition=str(year),date=day,
                              status='OUTSIDE_WINDOW',source=verified['sha256']))
            hold.remove(entry)
            supplemental.append(dict(verified,path=str(body(verified['sha256']))))
    if ref:
        if ref['provider'] in ADAPTERS:
            try:
                calendar=verify_calendar(ref,Path(ref['path']),w,[item['fixture'] for item in bound])
                # A postponed super cup must be positively found in the same season outside this half.
                for entry in list(hold):
                    from ops.cloud.historical_official import name_key,season_calendar
                    if entry[0]=='74':
                        # A season-filtered official calendar can independently establish
                        # the entire club window even if a league page ignores its year.
                        inside=[v for v in calendar if w['start']<=v['date']<w['end_exclusive']]
                        if (season_calendar(ref) and inside and all(v.get('label') for v in inside)
                                and not any('supercup' in name_key(v['label']) for v in inside)
                                and not any(str(t['fixture']['competition_key'])=='74' for t in bound)):
                            exceptions.append(dict(native_id=74,canonical_edition=row['unit'][:4],
                                status='NO_CLUB_FIXTURE_IN_VERIFIED_WINDOW',superseded=entry,
                                source=ref['sha256'],covered=len(inside)))
                            hold.remove(entry)
                        continue
                    if entry[0]!='207':continue
                    days=[v['date'] for v in calendar if name_key(v.get('label') or '') in ('tropheedeschampions','tropheechampions','frenchsupercup','supercoupe','tdc')]
                    if len(days)==1 and not w['start']<=days[0]<w['end_exclusive']:
                        exceptions.append(dict(native_id=207,canonical_edition=row['unit'][:4],date=days[0],
                                      status='OUTSIDE_WINDOW',superseded=entry,source=ref['sha256']))
                        hold.remove(entry)
            except (ValueError,KeyError,TypeError) as exc:
                ref=None
                hold.append(['official',row['unit'],str(exc)[:120]])
    # Require a replayable calendar even after every individual join succeeds.
    return dict(season_complete=bool(league and used and scope and not
                (other or miss or conflicts or hold) and len(bound)==len(scope)),
                supplemental=supplemental,diagnostics=diagnostics,window=w,league_bound=league,official_calendar=ref,bindings=bindings,exceptions=exceptions,canonical=len(scope),bound=bound,unmatched_canonical=other,
                missing_from_candidate=miss,conflicts=conflicts,unverified=hold,directories=used)


def assemble(candidate,row,comparison,sources,work,universe):
    if (not comparison['league_bound'] or not comparison['bound'] or any(comparison[k] for k in
            ('unverified','unmatched_canonical','missing_from_candidate','conflicts'))):
        raise ValueError('INCOMPLETE_INDEPENDENT_DIRECTORIES')
    if not universe or sorted(universe)!=sorted(d['competition'] for d in comparison['directories']):
        raise ValueError('INDEPENDENT_CLUB_SEASON_SCOPE_REQUIRED')
    work.mkdir(exist_ok=True)
    store=EvidenceStore(work)
    from shutil import copyfile
    ref=comparison.get('official_calendar') or comparison['club_calendar']
    pages=[ref,*ref.get('pages',[])]
    scope=dict(kind='official' if comparison.get('official_calendar') else 'team',
               pages=[{k:v for k,v in p.items() if k not in ('path','pages')} for p in pages],
               supplemental=[{k:v for k,v in p.items() if k!='path'} for p in comparison.get('supplemental',[])],
               exceptions=comparison['exceptions'])
    supplied=dict(directories=[],rejected_directories=[],calendar=scope,bindings=comparison['bindings'])
    (work/'bodies').mkdir(exist_ok=True)
    for p in pages+comparison.get('supplemental',[]):
        if sha(Path(p['path']))!=p['sha256']:raise ValueError('SCOPE_CAPTURE_CHANGED')
        copyfile(p['path'],work/'bodies'/(p['sha256']+'.response'))
    for d in comparison['directories']:
        key=d['competition'],d['season']
        folder,obj=sources[key][d['capture']['sha256']]
        from ops.cloud.historical_unit import artifact
        original=artifact(obj)
        body=EvidenceStore(folder).read(original)
        store.import_body(original.request,body,original.metadata,original.authority)
        if original.locator!='bodies/'+original.content_sha256+'.response':raise ValueError('BAD_CAPTURE_PATH')
        supplied['directories'].append(dict(provider='FotMob',competition=d['identity']['canonical_id'],identity=d['identity'],capture=obj))
    for d in comparison['diagnostics']:
        if 'issue' not in d:continue
        from ops.cloud.historical_unit import artifact
        folder,obj=sources[tuple(d['key'])][d['proof']['sha256']]
        a=artifact(obj)
        store.import_body(a.request,EvidenceStore(folder).read(a),a.metadata,a.authority)
        supplied['rejected_directories'].append(obj)
    if comparison.get('squad_material'):
        from ops.cloud.historical_unit import artifact
        supplied['squad_captures']={}
        for mid,record in comparison['squad_material'].items():
            original=artifact(record)
            source=EvidenceStore(Path(comparison['squad_root']))
            store.import_body(original.request,source.read(original),original.metadata,original.authority)
            supplied['squad_captures'][mid]=record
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
    w=comparison['window']
    team=str(w['club_id'])
    if not ref or ref['url']!='https://www.fotmob.com/teams/'+team+'/fixtures':
        raise ValueError('INDEPENDENT_CLUB_SEASON_SCOPE_REQUIRED')
    rows=team_pages(ref,team,w)
    dates=[r['status']['utcTime'][:10] for r in rows]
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
    if comparison.get('official_calendar'):
        universe=sorted(d['competition'] for d in comparison['directories'])
    else:universe=club_scope(comparison.get('club_calendar'),comparison)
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
        if not row['source_ready']:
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
    def stable(r):
        return {k:v for k,v in r.items() if k not in ('path','pages')}|{'pages':[stable(p) for p in r.get('pages',[])]} if r else None
    return dict(diff,supplemental=[stable(v) for v in diff.get('supplemental',[])],club_calendar=stable(ref),official_calendar=stable(diff.get('official_calendar')))


def gap_routes(differences, *, unresolved=None):
    """Follow actual edition links once across tracked sides. Never invent an opponent ID."""
    grouped=defaultdict(list)
    for key,diff in sorted(differences.items()):
        if unresolved is not None and not diff.get('season_complete'):
            unresolved[key]=dict(held=diff.get('unverified',[]),missing=len(diff['missing_from_candidate']),
                                 unmatched=len(diff.get('unmatched_canonical',[])))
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


def retained_fifa(root):
    """Reuse the same retained FIFA venue clocks that the foundation verifier consumes."""
    scopes={}
    for name in ('club-fixtures-input.json','foundation-input.json'):
        for path in root.rglob(name):
            if not path.resolve().is_relative_to(root.resolve()) or path.stat().st_size>16000000:continue
            record=json.loads(path.read_bytes())
            if not isinstance(record,dict):continue
            items=[(x.get('official',{}),x.get('official_team_aliases',{}))
                   for x in record.get('batches') or [record] if isinstance(x,dict)]
            items.extend((x.get('capture',{}),x.get('team_aliases',{})) for x in record.get('directories',[])
                         if isinstance(x,dict) and x.get('provider')=='FIFA')
            for scope,aliases in items:
                if (not isinstance(scope,dict) or scope.get('url')!='https://fifaclubworldcup25.hospitality.fifa.com/scores/'
                    or not isinstance(scope.get('venue_timezones'),dict) or not scope.get('sha256')):continue
                item=dict(scope={k:scope[k] for k in ('url','sha256','venue_timezones')},aliases=aliases or {})
                scopes[digest(item)]=item
    return [scopes[k] for k in sorted(scopes)]


def fifa_packet(f,source,canonical,refs,body):
    from ops.cloud.historical_club_fixtures import official_scores
    from squad_pipeline.live_parse import canon
    valid={}
    for ref in refs:
        scope=ref['scope']
        page=body(scope['sha256'])
        if not page:continue
        if sha(page)!=scope['sha256']:raise RuntimeError('FIFA_CAPTURE_CORRUPT')
        if page.name!=scope['sha256']+'.response' or page.parent.name!='bodies':continue
        from types import SimpleNamespace
        offline=SimpleNamespace(store=SimpleNamespace(root=page.parent.parent))
        names=[f[s]['name'] for s in ('home','away')]
        aliases={name:ref['aliases'].get(name,name) for name in names}
        ordered=tuple(canon(aliases[name]) for name in names)
        target=(ordered,instant(f['kickoff']),score_fields(f['score']))
        if len(set(ordered))!=2 or list(official_scores(scope,offline)).count(target)!=1:continue
        packet=dict(official=scope,official_team_aliases=aliases,competition='78',canonical_competition=str(canonical),
                    competition_label=f['competition_label'],competition_edition=source['request']['context']['season'],
                    directory=source)
        valid[digest(packet)]=packet
    if len(valid)>1:raise ValueError('FIFA_DIRECTORY_CONFLICT')
    return next(iter(valid.values()),None)


def official_packet(db,row,entry,source,body,fifa=()):
    """Bind a provider gap to an existing official fixture before admitting any row."""
    from squad_pipeline.live_parse import canon
    f=entry['fixture']
    unit=unit_window(row)
    season=row['unit'][:-3].replace('/','-')
    cid=row['club_id']
    native=str(f['competition_key'])
    canonical=edition('FotMob',native,row['unit'][:-3],native_season(native,row['unit'][:-3]),f.get('competition_label'))['canonical_id']
    keys=list(db.execute("""SELECT c.match_id,s.provider_match_id,s.evidence_json,s.provider
         FROM canonical_fixtures c JOIN canonical_field_values k USING(match_id)
         JOIN canonical_fixture_sources s USING(match_id)
         WHERE c.domain='CLUB' AND s.domain='CLUB'
         AND k.field='kickoff' AND json_extract(k.value_json,'$')=? AND c.competition_key=?
         AND ? IN (c.home_key,c.away_key)""",(instant(f['kickoff']),str(canonical),'club:'+str(cid))))
    if native=='78' and row['unit']=='2024/25-H2' and fifa:
        if len({r[0] for r in keys})>1:raise ValueError('FIFA_CANONICAL_CONFLICT')
        packet=fifa_packet(f,source,canonical,fifa,body)
        if packet:return (keys[0][0] if keys else None),packet
    available=sorted({r[3] for r in keys})
    keys=[x for x in keys if x[3] in ADAPTERS]
    if len(keys)!=1:
        issue=ValueError('UNIQUE_SUPPORTED_OFFICIAL_DIRECTORY_REQUIRED')
        issue.directory_check=dict(competition=native,edition=season,providers=available,eligible=len(keys),
                                   reason='NO_CANONICAL_SOURCE_AT_KICKOFF' if not available else
                                   'NO_SUPPORTED_DIRECTORY' if not keys else 'NON_UNIQUE_DIRECTORY')
        raise issue
    mid,external,stored,provider=keys[0]
    if db.execute('SELECT 1 FROM matches WHERE match_id=?',(mid,)).fetchone():
        raise ValueError('EXISTING_MATCH_REVIEW_REQUIRED')
    official=json.loads(stored)
    token=official['sha256']
    page=body(token)
    if not page:raise ValueError('OFFICIAL_DIRECTORY_BODY_REQUIRED')
    if sha(page)!=token:raise RuntimeError('OFFICIAL_CAPTURE_CORRUPT')
    scope=dict(provider=provider,season=season,sha256=token,url=official['url'])
    fixtures=official_rows(scope,page,cid,season)
    linked=[v for v in fixtures if (v['id']==str(external) or v['id'] is None)
            and v['time']==instant(f['kickoff']) and v['score']==score_fields(f['score'])
            and unit['start']<=v['date']<unit['end_exclusive']]
    if len(linked)!=1:raise ValueError('OFFICIAL_IDENTIFIER_CONFLICT')
    item=linked[0]
    aliases={}
    for i,side in enumerate(('home','away')):
        expected=item['names'][i]
        if item.get('sides'):
            label=official['directory_team_labels'][side]
            if str(item['sides'][side]['id'])!=str(label['provider_team_id']):raise ValueError('OFFICIAL_TEAM_IDENTITY_CONFLICT')
            expected=label['full_name']
        if canon(expected)!=canon(f[side]['name']):raise ValueError('OFFICIAL_TEAM_IDENTITY_CONFLICT')
        aliases[f[side]['name']]=item['names'][i]
    scope['competition_label']=item['label']
    return mid,dict(official=scope,official_team_aliases=aliases,competition=str(f['competition_key']),
            canonical_competition=str(canonical),competition_label=f['competition_label'],
            competition_edition=source['request']['context']['season'],directory=source)


def replay_gap(db,row,entry,directories,detail,body,root,fifa=()):
    from ops.cloud.historical_club_fixtures import apply_club_fixtures
    from ops.cloud.historical_unit import artifact
    from shutil import copyfile
    f=entry['fixture']
    found=[v for (native,_),index in directories.items() for token,v in index.items()
           if native==str(f['competition_key']) and token==entry['source']['sha256']]
    if len(found)!=1:raise ValueError('EDITION_SOURCE_NOT_UNIQUE')
    path,src=found[0]
    if entry.get('reviewed'):
        from ops.cloud.historical_reviewed_sources import result_pair
        refs=entry['reviewed']
        result_pair(f,refs,body)
        meta=edition('FotMob',str(f['competition_key']),row['unit'][:-3],src['request']['context']['season'],f['competition_label'])
        mid=None
        packet=dict(official=dict(refs['result'],provider='OfficialReport',refs=refs),
                    competition=str(meta['native_id']),canonical_competition=str(meta['canonical_id']),
                    competition_label=f['competition_label'],competition_edition=meta['native_season'],directory=src)
    else:
        mid,packet=official_packet(db,row,entry,src,body,fifa)
    dest=EvidenceStore(root)
    for home,record in (found[0],detail):
        raw=artifact(record)
        archive=dest.import_body(raw.request,EvidenceStore(home).read(raw),raw.metadata,raw.authority)
        if archive.content_sha256!=raw.content_sha256:raise RuntimeError('CAPTURE_MISMATCH')
    if str(artifact(detail[1]).request.expected_ids['match'])!=str(f['provider_match_id']):
        raise ValueError('DIFFERENT_DETAIL_ID')
    official=packet['official']['sha256']
    copyfile(body(official),root/'bodies'/(official+'.response'))
    for ref in packet['official'].get('refs',{}).values():
        token=ref['sha256']
        copyfile(body(token),root/'bodies'/(token+'.response'))
    packet.update(details=[detail[1]])
    service=SourceService(dest,'independent-club-replay',set(),max_calls=0)
    unit=dict(unit_window(row),unit=row['unit'])
    db.execute('SAVEPOINT catalogue_gap')
    try:
        verified=[]
        counts,details=apply_club_fixtures(db,packet,service,unit,verified=verified)
        if mid is None and len(details)==1:
            mid=details[0]['canonical_match']
        if (len(details)!=1 or details[0]['canonical_match']!=mid or counts['new_matches']!=1
                or not counts['numeric_rows']):
            raise ValueError('CANONICAL_MATCH_OR_IDENTITIES_UNPROVEN')
        replay,again=apply_club_fixtures(db,packet,service,unit)
        if any(replay.values()) or details!=again:raise ValueError('REPLAY_MISMATCH')
        n,numeric,minutes=db.execute("""SELECT count(*),count(minutes),sum(minutes) FROM player_match_minutes
            WHERE match_id=? AND club_id=?""",(mid,row['club_id'])).fetchone()
        if n!=counts['new_player_match_rows'] or numeric!=counts['numeric_rows']:
            raise RuntimeError('INDEPENDENT_INCREMENT_MISMATCH')
        from ops.cloud.historical_routes import provider_players
        from ops.cloud.historical_match_report import reconcile,Hold
        (_,proof,raw,parsed),=verified
        side='home' if str(f['home']['id'])==str(row['club_id']) else 'away'
        reason=None
        filled=[]
        if n>numeric:
            db.execute('SAVEPOINT complete_events')
            try:
                if parsed['duration_minutes'] is None:
                    from squad_pipeline.international_discovery import payload
                    data=payload(raw.decode())
                    parsed=dict(parsed,duration_minutes=regulation_to_shootout(data['header']['status'],
                                         data['content']['matchFacts']['events']['events']))
                    proof=dict(proof,clock_basis='EXPLICIT_FT_90_DIRECT_SHOOTOUT')
                if details[0]['unresolved_provider_players'] or parsed['duration_minutes'] not in (90,120):
                    raise ValueError('INCOMPLETE_PLAYERS_OR_DURATION')
                players=provider_players(db,mid,row['club_id'],raw.decode(),parsed,side)
                evidence=dict(proof,duration=parsed['duration_minutes'],complete_events=True)
                filled=reconcile(db,mid,row['club_id'],dict(players=players),evidence)
                if reconcile(db,mid,row['club_id'],dict(players=players),evidence):
                    raise RuntimeError('EVENT_REPLAY_NOT_IDEMPOTENT')
                if any(v!=0 for _,v in filled):raise RuntimeError('UNEXPECTED_NONZERO_BENCH')
            except (Hold,ValueError,KeyError) as exc:
                db.execute('ROLLBACK TO complete_events')
                filled=[]
                reason=str(exc)[:150]
            finally:db.execute('RELEASE complete_events')
        return dict(match=mid,**counts,minutes=minutes,unknown=n-numeric-len(filled),holds=details[0]['unresolved_provider_players'],
                    unused_verified=len(filled),bench_review=reason,
                    official=official,detail=detail[1]['content_sha256'],directory=entry['source']['sha256'])
    except BaseException:
        db.execute('ROLLBACK TO catalogue_gap')
        raise
    finally:db.execute('RELEASE catalogue_gap')


def regulation_to_shootout(status,events):
    """Positive FT at 90 followed directly by a shootout. A sentinel event time is not playing time."""
    halves=status.get('halfs') or {}
    if ((status.get('reason') or {}).get('longKey')!='afterpenalties' or not status.get('finished')
            or not halves.get('secondHalfEnded') or not halves.get('gameEnded')
            or any(halves.get(k)!='' for k in ('firstExtraHalfStarted','secondExtraHalfStarted'))
            or len(events)<3 or events[-1]['type']!='PenaltyShootout'
            or [(e.get('time'),e.get('halfStrShort'))for e in events if e['type']=='Half'][-1:]!=[(90,'FT')]
            or events[-2]['type']!='Half' or any(e.get('time',0)>90 or e['type']=='PenaltyShootout' for e in events[:-1])):
        raise ValueError('SHOOTOUT_REGULATION_NOT_PROVEN')
    return 90


def retained_details(root):
    result=defaultdict(dict)
    for path in sorted(root.glob('**/artifacts/*.json')):
        if path.is_symlink() or path.stat().st_size>1000000:continue
        obj=json.loads(path.read_bytes())
        if not isinstance(obj,dict):continue
        req=obj.get('request',{})
        if (req.get('provider')!='FotMob' or req.get('category')!='match'
                or req.get('context',{}).get('domain')!='CLUB'):continue
        native=str(req.get('expected_ids',{}).get('match',''))
        if not native.isdigit() or req.get('url')!='https://www.fotmob.com/match/'+native:continue
        folder=path.parent.parent
        token=obj['content_sha256']
        if obj['locator']!='bodies/'+token+'.response':continue
        body=folder/obj['locator']
        if not body.is_file() or not body.resolve().is_relative_to(root.resolve()):continue
        if sha(body)!=token:raise RuntimeError('DETAIL_CAPTURE_CORRUPT')
        req['policy']='ARCHIVE_ONLY'
        result[req['url']][token]=(folder,obj)
    return {key:next(iter(v.values())) for key,v in result.items() if len(v)==1}


def replay_calendar(db,unit,supplied,service):
    """Reconstruct coverage, exclusions and joins from the isolated bundle only."""
    scope=supplied['calendar']
    root=service.store.root
    refs={}
    for item in scope['pages']+scope.get('supplemental',[]):
        token=item['sha256']
        if len(token)!=64 or set(token)-set('0123456789abcdef'):raise ValueError('SCOPE_DIGEST_INVALID')
        path=root/'bodies'/(token+'.response')
        if sha(path)!=token:raise ValueError('SCOPE_CHANGED')
        refs[token]=path
    sources={}
    for d in supplied['directories']:
        meta=d['identity']
        record=d['capture']
        key=(str(meta['native_id']),meta['native_season'])
        if key in sources:raise ValueError('DUPLICATE_SCOPE_DIRECTORY')
        sources[key]={record['content_sha256']:(root,record)}
    for record in supplied.get('rejected_directories',[]):
        req=record['request']
        key=(str(req['expected_ids']['competition']),req['context']['season'])
        if key in sources:raise ValueError('DUPLICATE_REJECTED_DIRECTORY')
        sources[key]={record['content_sha256']:(root,record)}
    row=dict(unit=unit.season+'-'+unit.half,club_id=unit.club_id)
    diff=compare(db,row,sources,refs.get,scope.get('supplemental',[]))
    if (not diff['league_bound'] or not diff['bound'] or any(diff[k] for k in
            ('unverified','unmatched_canonical','missing_from_candidate','conflicts'))
            or diff['bindings']!=supplied['bindings'] or diff['exceptions']!=scope['exceptions']):
        raise ValueError('SCOPE_REPLAY_CONFLICT')
    if scope['kind']=='official':
        if not diff.get('official_calendar') or diff['official_calendar']['sha256']!=scope['pages'][0]['sha256']:
            raise ValueError('INDEPENDENT_SEASON_REQUIRED')
    elif scope['kind']=='team':
        pages=[dict(p,path=str(refs[p['sha256']])) for p in scope['pages']]
        club_scope(dict(pages[0],pages=pages[1:]),diff)
    else:raise ValueError('UNKNOWN_CALENDAR_PATH')
    return {b['fixture']:b['match'] for b in diff['bindings']}
