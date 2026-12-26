"""Walk only disclosed, verified personal cursors. No absence inference."""
from collections import defaultdict
from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
from ops.cloud.historical_local_state import read, save, safe
from squad_pipeline.source_interface import SourceRequest, RawSourceArtifact
from squad_pipeline.identity_sources import next_data
from squad_pipeline.international_store import digest


def join(games):
    by_match=defaultdict(list)
    for row in games:
        by_match[str(row['provider_match_id'])].append(row)
    result=[]
    for mid,group in by_match.items():
        unique={}
        for r in group:
            clean={k:v for k,v in r.items() if k!='witnesses'}
            unique.setdefault(digest(clean),clean)
        group=list(unique.values())
        best=max(group,key=lambda r:(r.get('minutes') is not None, bool(r.get('result'))))
        item=dict(best)
        fields=('kickoff','opponent_id','home','minutes','played','competition')
        finals={(r['result'].get('homeScore'),r['result'].get('awayScore')) for r in group if r.get('result')}
        conflicts=[k for k in fields if len({r.get(k) for r in group if r.get(k) is not None})>1]
        item['witnesses']=[{k:x.get(k) for k in ('path','url','page_sha256')} for x in group]
        if len(finals)>1:conflicts.append('result')
        if any(x.get('conflicts') for x in group):
            conflicts.append('prior_conflict')
        if conflicts:
            item.update(conflicts=conflicts,minutes=None,versions=group)
        result.append(item)
    return result


def walk(service, target, folder, *, online=True, prior=None, archive=None):
    """A capture index is committed after each response. Replay revalidates every link."""
    native,club,pid=target['native'],int(target['club']),target['player']
    folder.mkdir(parents=True,exist_ok=True)
    index=safe(folder,folder/(str(club)+'-'+native+'.json'))
    state=read(index) if index.exists() else dict(player=pid,native=native,club=club,captures={})
    if prior and all(prior['target'][k]==target[k] for k in ('native','player','club')):
        state['captures']={**prior.get('captures',{}),**state['captures']}
    if (state['player'],state['native'],state['club'])!=(pid,native,club):
        raise ValueError('HISTORY_BINDING')
    url='https://www.fotmob.com/players/'+native
    pages=[]; seen=set(); hashes=set(); previous=None; last=None
    body=None; payloads=[]; issues=[]
    while True:
        if url in seen:
            issues.append('CURSOR_LOOP')
            break
        seen.add(url)
        if previous and not online and url not in state['captures'] and (not archive or url not in archive[0]):
            issues.append('MISSING_PAGE')
            break
        if previous:
            try:
                service.admit_player_history_link(previous,url,{club:[native]})
            except (ValueError,TypeError,KeyError) as exc:
                issues.append(str(exc)[:80])
                break
        req=SourceRequest('FotMob','player_history',url,'Historical date gap',
                          expected_ids={'player':native},context={'club_id':club},policy='CACHE_FIRST')
        cached=state['captures'].get(url)
        token=archive and archive[0].get(url)
        if token and token in archive[1]:
            from squad_pipeline.cloud.quality import sha
            path=archive[1][token]
            import hashlib
            raw=path.read_bytes()
            if hashlib.sha256(raw).hexdigest()!=token:
                issues.append('PROFILE_DIGEST')
                break
            metadata=(cached or {}).get('metadata',{})
            if len(archive)>2 and url in archive[2] and archive[2][url][-1]==token:
                metadata=dict(metadata,response_timestamp=archive[2][url][0])
            art=RawSourceArtifact(req,token,path.name,metadata)
            state['captures'][url]=dict(content_sha256=token,locator=path.name,metadata=metadata)
        elif cached:
            art=RawSourceArtifact(req,cached['content_sha256'],cached['locator'],cached['metadata'])
            try:
                raw=service.store.read(art)
            except FileNotFoundError:
                issues.append('RESTORE_PAGE_DEPENDENCY')
                break
        else:
            if not online:
                issues.append('MISSING_PAGE')
                break
            got=service.acquire(req)
            if got.outcome!='FOUND':
                issues.append(got.outcome+':'+str(got.reason)[:60])
                break
            art=got.artifact
            raw=service.store.read(art)
            state['captures'][url]={k:v for k,v in asdict(art).items() if k in
                                    ('content_sha256','locator','metadata')}
            save(index,state)
        if art.content_sha256 in hashes:
            issues.append('REPEATED_PAGE')
            break
        hashes.add(art.content_sha256)
        try:
            if previous is None:
                data=next_data(raw.decode())['data']
                if str(data['id'])!=native or data.get('gender')!='male' or data.get('isCoach'):
                    raise ValueError('PROFILE_ID')
                page=data.get('initialMatchesPage')
                body=raw
                # Redirect-aware profile fetch. Rebind the verified body as a profile
                # for the existing cursor reader, retaining request URL and metadata.
                previous=replace(art,request=replace(req,category='profile'))
            else:
                page=json.loads(raw)
                previous=art
            if (not isinstance(page,dict) or not isinstance(page.get('matches'),list)
                    or str(page.get('playerId',native))!=native):
                raise ValueError('PAGE_SCHEMA')
        except (AttributeError,ValueError,KeyError,TypeError):
            issues.append('UNVERIFIED_PAGE')
            break
        matches=page['matches']
        dates=[]
        for row in matches:
            try:
                stamp=datetime.fromisoformat(row['matchDate']['utcTime'].replace('Z','+00:00'))
                if stamp.tzinfo is None:
                    raise ValueError
                dates.append(stamp.astimezone(timezone.utc).date().isoformat())
            except (TypeError,ValueError,KeyError,AttributeError):
                issues.append('UNDATED_ROW')
        cursor=page.get('previous')
        pages.append(dict(url=url,sha256=art.content_sha256,locator=art.locator,player=pid,native=native,
                          earliest=min(dates,default=None),latest=max(dates,default=None),
                          cursor=cursor,rows=len(matches)))
        if len(pages)>1:
            payloads.append((pages[-1],matches))
        if not dates:
            issues.append('EMPTY_PAGE')
            break
        if dates!=sorted(dates,reverse=True) or (last and max(dates)>last):
            issues.append('OUT_OF_ORDER')
        last=min(dates)
        if last<=target['start'] and not issues:
            break
        if not cursor:
            if 'previous' not in page or cursor is not None:
                issues.append('CURSOR_MISSING')
            break
        if not isinstance(cursor,str):
            issues.append('CURSOR_TYPE')
            break
        url=cursor
    terminal=bool(pages and 'previous' in page and pages[-1]['cursor'] is None and not issues)
    state_name=('UNAVAILABLE' if not pages else 'PARTIAL' if issues else
                'WINDOW_REACHED' if last<=target['start'] else 'TERMINAL' if terminal else 'PARTIAL')
    report=dict(target=target,pages=pages,state=state_name,terminal=terminal,captures=state['captures'],
                errors=issues,profile_read=body is not None,certified_complete=False)
    if body:
        from .collect import national_rows
        seed=state['captures']['https://www.fotmob.com/players/'+native]
        record=dict(observed=seed['metadata'].get('response_timestamp'),sha256=seed['content_sha256'],
                    url='https://www.fotmob.com/players/'+native)
        try:
            report['careers']=national_rows(body,native,pid,record,payloads)
        except (TypeError,KeyError,ValueError,AttributeError):
            report.update(state='PARTIAL',terminal=False)
            issues.append('CAREER_SCHEMA')
    return report


def demands(tasks, covered, natives):
    """A read profile does not satisfy a prior season. Coalesce same-person page chains."""
    requests={}
    for task in tasks.values():
        if task['kind'] not in ('lineup','history','management','calendar','minutes'):
            continue
        for unit,pid,rank,weight,windows,*_ in task['targets']:
            if unit=='unmapped' or not pid or len(natives.get(pid,()))!=1:
                continue
            if not unit.split(':')[0].isdigit() or not isinstance(windows,list):
                continue
            club=int(unit.split(':')[0])
            for a,b in windows:
                entry=requests.setdefault(pid,dict(player=pid,native=next(iter(natives[pid])),
                    club=club,start=a,end_exclusive=b,rank=rank+1))
                entry.setdefault('windows',[]).append([a,b])
                entry.update(start=min(a,entry['start']),end_exclusive=max(b,entry['end_exclusive']),
                             rank=min(entry['rank'],rank+1))
    from .demand import windows as union
    for r in requests.values():r['windows']=union(r['windows'])
    return sorted((v for k,v in requests.items() if not (
        (covered.get(k,{}).get('state') in ('WINDOW_REACHED','TERMINAL') or
         any(issue.startswith(('CURSOR_','UNVERIFIED_','REPEATED_PAGE','OUT_OF_ORDER','EMPTY_PAGE',
                               'EXACT_PUBLIC','HISTORICAL_START','NON_DECREASING','UNAVAILABLE:',
                               'REDIRECT_REQUIRES_REVIEW','MALFORMED:','ACCESS_RESTRICTED:'))
             for issue in covered.get(k,{}).get('errors',[]))) and
        covered[k]['target']['start']<=v['start'] and covered[k]['target']['end_exclusive']>=v['end_exclusive']
        and covered[k]['target']['native']==v['native'])),key=lambda x:(x['rank'],x['start'],x['player']))


def merge(careers, reports):
    for pid,report in reports.items():
        spells=careers.setdefault(pid,[])
        for row in report.get('careers',[]):
            same=next((s for s in spells if (s['native'],s['team_id'],s['lo'],s['hi'])==
                      (row['native'],row['team_id'],row['lo'],row['hi'])),None)
            if same is None:
                spells.append(dict(row))
            else:
                old={str(g['provider_match_id']):g for g in same['games']}
                links=[g for g in row['games'] if not any(x.get('path')==g.get('path') and
                       x.get('page_sha256')==g.get('page_sha256') for x in
                       old.get(str(g['provider_match_id']),{}).get('witnesses',[]))]
                if links:same['games']=join(same['games']+links)
    return careers


def season_index(db,observations,fixtures,paths,players=None,*,fields=None):
    """Rebuild independent personal timelines from already verified season directories.

    Recheck the raw anchor and ordered sides. The existing row supplies the
    physical key, never a new clock, so provider overlap cannot inflate load.
    """
    from urllib.parse import unquote
    sheets={(f.get('match'),f.get('sha256')):f for f in fixtures if f.get('status')=='BOUND' or f.get('scope')=='INDEPENDENT_OCCURRENCE'}
    index={}; decoded={}; conflicts=[]
    for pos,r in enumerate(observations):
        pid,token,mid=r.get('player'),r.get('sha256'),r.get('match')
        if (not pid or (players is not None and pid not in players) or r.get('source')!='11v11'
                or token not in paths
                or r.get('role') not in ('STARTER','SUBSTITUTE_USED')):
            continue
        panel=sheets.get((mid,token))
        if not panel or not panel.get('directory') or panel.get('native')!=r.get('source_match'):
            continue
        day=panel['day']
        sides=panel['teams']
        match=db.execute('SELECT madrid_date,home_team_key,away_team_key FROM international_matches '
                         'WHERE match_id=?',(mid,)).fetchone()
        if not match or list(match)!=[day,*sides] or day!=r.get('day') or r['team'] not in sides:
            continue
        if token not in decoded:
            if fields is None:
                from .adapters import Fields
                fields=Fields(paths,{})
            decoded[token]=fields.sheet(token)['teams']
        table=decoded[token]
        column='Starting lineup' if r['role']=='STARTER' else 'On the bench'
        matches=[(side,i) for side,cols in table.items() for i,(_,anchors) in enumerate(cols.get(column,[]))
            for name,native in anchors if unquote(native)==unquote(r['native'])]
        if len(matches)!=1 or matches[0][0]!=r.get('side') or set(table)!=set(panel['item']['teams']):
            continue
        if sides[panel['item']['teams'].index(r['side'])]!=r['team']:
            continue
        fact=db.execute('SELECT represented_team_key,participation_status,minutes FROM international_appearances '
                        'WHERE match_id=? AND player_id=?',(mid,pid)).fetchone()
        if not fact or fact[0]!=r['team'] or fact[1]!=r['role'] or (
                r['minutes'] is not None and fact[2] is not None and fact[2]!=r['minutes']):
            conflicts.append([pid,mid,token])
            continue
        key=(pid,mid,r['team'])
        witness=dict(sha256=token,url=panel['url'],directory=panel['directory'],native=r['native'],
                     match_native=panel['native'],locator=[r['side'],column,matches[0][1]],observation=pos)
        item=index.setdefault(key,dict(player=pid,match=mid,team=r['team'],day=day,minutes=fact[2],
            role=fact[1],witnesses=[],other_sources=[]))
        if witness not in item['witnesses']:
            item['witnesses'].append(witness)
    for r in observations:
        key=(r.get('player'),r.get('match'),r.get('team'))
        if key not in index or r.get('source')=='11v11':
            continue
        item=index[key]
        if r.get('minutes') is not None and item['minutes'] is not None and item['minutes']!=r['minutes']:
            conflicts.append([*key,r.get('sha256'),r['source'],r['minutes'],item['minutes']])
        elif r.get('role')==item['role'] and r.get('sha256'):
            proof=[r['source'],r['sha256']]
            if proof not in item['other_sources']:
                item['other_sources'].append(proof)
    return dict(games=list(index.values()),conflicts=conflicts)


def dependency(item,token,parser,links,careers,management,permit):
    """A new sheet does not change an unrelated sheet's parse or identity."""
    from ..historical_national import team_labels
    sides=set().union(*(team_labels(t) for t in item['teams']))
    relevant={p:[r for r in records if sides & team_labels(r['team'])]
              for p,records in careers.items()}
    relevant={p:g for p,g in relevant.items() if g}
    anchors=[r for r in links if sides & team_labels(r['side'])]
    players=set(relevant)|{a['player'] for a in anchors}
    return digest([item,token,parser,anchors,relevant,{p:management.get(p) for p in sorted(players)},permit])


def from_result(db,registry,game,spell,day,url,token,path,ids,options):
    """An explicit scored international on a bound profile can seed a missing game."""
    from .. import historical_national as nt
    from . import facts
    from .identity import team
    from squad_pipeline.international_discovery import level
    import re
    r=game['result']
    native=game['provider_match_id']
    labels=[spell['team'],game['opponent']]
    category=level(labels[0])
    if not game['home']:labels.reverse()
    if not (game['played'] is True and r.get('teamName') and team(r['teamName'])==team(spell['team'])
            and level(game['opponent'])==category==game['level']
            and re.fullmatch(r'/matches/[^#]+#'+re.escape(native),r.get('matchPageUrl') or '')
            and all(type(r.get(k))==int and 0<=r[k]<100 for k in ('homeScore','awayScore'))
            and game['competition'].isdigit() and r.get('leagueName')
            and url=='https://www.fotmob.com/players/'+spell['native'] and game.get('page_sha256')==token):
        return 'UNVERIFIED_HEADER'
    # Only regulation-only formats are known from this compact report.
    if ((game['competition'],r['leagueName'],category) not in
        {('114','Friendlies','SENIOR'),('10437','EURO U-21 Qualification','U21')} or
        (game.get('minutes') is not None and (type(game['minutes'])!=int or not 0<=game['minutes']<=90))):
        return 'DURATION_OR_EDITION_REQUIRED'
    if any(team(n) in list(map(team,labels)) for n, in db.execute("""SELECT t.display_name FROM international_matches m
            JOIN football_teams t ON t.team_key IN (m.home_team_key,m.away_team_key)
            WHERE abs(julianday(m.madrid_date)-julianday(?))<=1 AND t.level=?""",(day,category))):
        return 'NEARBY_OCCURRENCE'
    for nid,label in zip(ids,labels):
        for name,lvl in db.execute('''SELECT t.display_name,t.level FROM football_team_provider_ids b
            JOIN football_teams t USING(team_key) WHERE b.provider='FotMob' AND b.provider_team_id=?
            AND b.evidence_id IS NOT NULL AND (b.valid_from IS NULL OR b.valid_from<=?)
            AND (b.end_exclusive IS NULL OR b.end_exclusive>?)''',(nid,day,day)):
            if lvl!=category or team(name)!=team(label):return 'TEAM_CONFLICT'
    event=dict(provider='FotMob',native=native,teams=labels,level=category,day=day,
        competition='INTERNATIONAL_FRIENDLY' if category=='SENIOR' else 'UEFA_U21_QUALIFICATION',
        kickoff=game['kickoff'],duration=90,
        score=str(r['homeScore'])+'-'+str(r['awayScore']),
        source=dict(url=url,sha256=token,location=path,profile_path=path,level=category,
                    ordered_ids=ids,competition_id=game['competition'],competition_label=r['leagueName']))
    def insert():
        mid,_=nt.fixture(db,event,registry)
        db.execute("UPDATE international_matches SET identity_status='VERIFIED_PROVIDER_RECORD' WHERE match_id=?",(mid,))
        return db.execute("SELECT * FROM international_matches WHERE match_id=?",(mid,)).fetchone()
    options.append(facts.atomic(db,insert))
    return 'VERIFIED'


def verified_games(db, queue, careers, registry, aliases, permit, removed, *, retained=False, panels=(), journal=None):
    """Join typed reports to completed fixtures of the same level, never by date alone."""
    import re
    import sqlite3
    from . import facts
    from .identity import team, madrid
    wanted=defaultdict(set)
    for _,_,(kind,key),targets in queue:
        for unit,p,rank,score,intervals,*_ in targets:
            if p and isinstance(intervals,list):
                wanted[p].update(map(tuple,intervals))
    if retained:wanted.update({p:set() for p in careers})
    matches=defaultdict(list)
    labels={k:team(t) for k,t in db.execute("SELECT team_key,display_name FROM football_teams WHERE team_type='NATIONAL'")}
    for m in db.execute("SELECT * FROM international_matches WHERE kickoff_utc IS NOT NULL AND match_state IN ('FINISHED','COMPLETED')"):
        sides=[m[k+'_team_key'] for k in ('home','away')]
        if m['kickoff_utc'] and all(k in labels for k in sides) and m['score']:
            matches[tuple(labels[k] for k in sides)].append(m)
    from .engine import resume
    retired=resume(db,'event-registry') if db.execute("SELECT 1 FROM sqlite_master WHERE name='historical_workload_state'").fetchone() else {}
    originals=defaultdict(list)
    for k,target in retired.get('links',{}).items():
        for old in retired['archive'][k].get('international_matches',[]):
            originals[target].append(old['kickoff_utc'])
    records={}
    for p in sorted(wanted):
        for spell in careers.get(p,[]):
            number=spell['native']
            if str(spell.get('pid'))!=p or not number or registry['verified'].get(('FotMob',number))!={p}:continue
            for game in spell.get('games',[]):
                token=game.get('page_sha256') or spell['source']
                path=game.get('path')
                if token in removed or not path or game.get('conflicts'):continue
                if not re.fullmatch('[0-9a-f]{64}',token or ''):continue
                url=game.get('url') or ''
                if not game.get('page_sha256') and not re.fullmatch(
                        r'https://www\.fotmob\.com/players/'+re.escape(number)+r'(?:/[A-Za-z0-9-]+)?/?',url):
                    continue
                if not isinstance(game.get('home'),bool) or type(game.get('played'))!=bool:continue
                try:
                    day=madrid(game['kickoff'])
                    kick=datetime.fromisoformat(game['kickoff'])
                except (KeyError,TypeError,ValueError):
                    continue
                def covered(d):
                    return spell['lo']<=d<=spell['hi'] and (retained or any(a<=d<b for a,b in wanted[p]))
                sides=[team(spell['team']),team(game['opponent'])]
                ids=[str(spell['team_id']),str(game['opponent_id'])]
                mid=str(game['provider_match_id'])
                if not all(n.isdigit() and int(n)>0 for n in [mid,*ids]) or ids[0]==ids[1]:continue
                if not game['home']:sides.reverse();ids.reverse()
                from ops.cloud.historical_discovery import clock_relation
                options=[m for m in matches[tuple(sides)] if any(clock_relation(value,kick)=='COMPATIBLE'
                         for value in (m['kickoff_utc'],*originals.get(m['match_id'],())))]
                if len(options)==1:day=madrid(options[0]['kickoff_utc'])
                if not covered(day):continue
                if game.get('result') and not options and journal is not None and (permit is None or p in permit):
                    try:state=from_result(db,registry,game,spell,day,url,token,path,ids,options)
                    except (ValueError,TypeError,KeyError,sqlite3.IntegrityError) as exc:state='REVIEW:'+str(exc)[:80]
                    journal.append([p,token,mid,day,state])
                    if state=='VERIFIED':
                        for side,label in zip(('home','away'),sides):
                            labels[options[0][side+'_team_key']]=label
                if len(options)!=1:continue
                if game.get('result') and all(type(game['result'].get(k))==int for k in ('homeScore','awayScore')):
                    observed='-'.join(str(game['result'][k])for k in ('homeScore','awayScore'))
                    if observed!=options[0]['score'].replace(' ','').replace(':','-'):continue
                m,=options
                key=m['match_id']
                previous={a for a, in db.execute("SELECT match_id FROM international_match_provider_ids WHERE provider='FotMob' AND provider_match_id=?",(mid,))}
                if any(aliases.get(x,x)!=aliases.get(key,key) for x in previous):continue
                if str(m['competition_key']).isdigit() and str(m['competition_key'])!=str(game['competition']):continue
                pair=[m['home_team_key'],m['away_team_key']]
                if any(any(labels.get(t)!=sides[i] for t, in db.execute(
                       """SELECT team_key FROM football_team_provider_ids WHERE provider='FotMob' AND provider_team_id=?
                       AND evidence_id IS NOT NULL AND (valid_from IS NULL OR valid_from<=?)
                       AND (end_exclusive IS NULL OR end_exclusive>?)""",(tid,day,day))) for i,tid in enumerate(ids)):
                    continue
                own,other=pair if game['home'] else pair[::-1]
                if int(p) in facts.dated_side(db,day,key)[other]:continue
                value=game.get('minutes')
                if value is not None and (type(value)!=int or not 0<=value<=(m['duration_minutes'] or 120)):continue
                if not game['played'] and value!=0:continue
                role='PLAYED_ROLE_UNKNOWN' if game['played'] else 'DID_NOT_PLAY'
                claim=dict(match=key,source_match=mid,team=own,player=p,day=day,native=number,
                           name=spell.get('roster_name'),side=spell['team'],role=role,minutes=value,
                           source='FotMobHistory',location=path,sha256=token,url=url,outcome='OBSERVED')
                records[key,p,token,path]=claim
    for row in records.values():
        if row['role']=='DID_NOT_PLAY':continue
        pid,mid=row['player'],row['match']
        if permit is not None and pid not in permit:
            row['outcome']='OUTSIDE_SCOPE'
            continue
        old=db.execute('SELECT participation_status FROM international_appearances WHERE match_id=? AND player_id=?',
                       (mid,pid)).fetchone()
        # When a bound team sheet is available, let it supply the role
        # before inserting a less specific player-history assertion.
        if not old and row['source_match'] in panels:
            row['outcome']='AWAITING_SHEET'
            continue
        role=old[0] if old and old[0] in ('STARTER','SUBSTITUTE_USED') else row['role']
        proof=dict(row,provider='FotMob',reported=True,played=True,player_key=row['native'],
                   provider_match_id=row['source_match'],scope='RETAINED_PLAYER_HISTORY')
        try:
            row['outcome']=facts.atomic(db,lambda:facts.promote(db,mid,int(pid),row['team'],row['day'],role,row['minutes'],proof))
        except (ValueError,TypeError,KeyError,sqlite3.IntegrityError) as exc:
            row['outcome']='REVIEW:'+str(exc)[:100]
    return records
