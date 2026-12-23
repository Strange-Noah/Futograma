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
        best=max(group,key=lambda r:r.get('minutes') is not None)
        item=dict(best)
        fields=('kickoff','opponent_id','home','minutes','played','competition')
        conflicts=[k for k in fields if len({r.get(k) for r in group if r.get(k) is not None})>1]
        item['witnesses']=[{k:x.get(k) for k in ('path','url','page_sha256')} for x in group]
        if any(x.get('conflicts') for x in group):
            conflicts.append('prior_conflict')
        if conflicts:
            item.update(conflicts=conflicts,minutes=None,versions=group)
        result.append(item)
    return result


def walk(service, target, folder, *, online=True, prior=None):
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
        if previous:
            try:
                service.admit_player_history_link(previous,url,{club:[native]})
            except (ValueError,TypeError,KeyError) as exc:
                issues.append(str(exc)[:80])
                break
        req=SourceRequest('FotMob','player_history',url,'Historical date gap',
                          expected_ids={'player':native},context={'club_id':club},policy='CACHE_FIRST')
        cached=state['captures'].get(url)
        if cached:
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
        record=dict(observed=seed['metadata']['response_timestamp'],sha256=seed['content_sha256'],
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
                entry.update(start=min(a,entry['start']),end_exclusive=max(b,entry['end_exclusive']),
                             rank=min(entry['rank'],rank+1))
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
                same['games']=join(same['games']+row['games'])
    return careers


def season_index(db,observations,fixtures,paths,players=None):
    """Rebuild independent personal timelines from already verified season directories.

    Recheck the raw anchor and ordered sides. The existing row supplies the
    physical key, never a new clock, so provider overlap cannot inflate load.
    """
    from .facts import eleven
    from squad_pipeline.cloud.quality import sha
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
            path=paths[token]
            if sha(path)!=token:
                raise ValueError('SEASON_DIGEST')
            decoded[token]=eleven(path.read_bytes())['teams']
        table=decoded[token]
        column='Starting lineup' if r['role']=='STARTER' else 'On the bench'
        matches=[(side,i) for side,cols in table.items() for i,(_,anchors) in enumerate(cols.get(column,[]))
            for name,native in anchors if unquote(native)==unquote(r['native'])]
        if len(matches)!=1 or matches[0][0]!=r.get('side') or list(table)!=panel['item']['teams']:
            continue
        if sides[list(table).index(r['side'])]!=r['team']:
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
