"""Historical discovery. Calendar rows are leads, never evidence of selection."""
from collections import defaultdict
import re

from squad_pipeline.international_store import digest
from .identity import madrid, team


def senior_ids(db):
    """Only unique, dated, explicitly evidenced national-team bindings."""
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    out=defaultdict(list)
    if not {'football_teams','football_team_provider_ids'} <= tables:
        return out
    for label,native,start,end in db.execute("""
        SELECT t.display_name,b.provider_team_id,b.valid_from,b.end_exclusive
        FROM football_team_provider_ids b JOIN football_teams t USING(team_key)
        WHERE t.team_type='NATIONAL' AND t.level='SENIOR'
          AND b.provider='FotMob' AND b.evidence_id IS NOT NULL
        ORDER BY t.team_key,b.provider_team_id"""):
        if re.fullmatch('[1-9][0-9]*',str(native)):
            out[team(label)].append((str(native),start or '',end or '9999'))
    return out


def dated_id(bindings,label,day):
    eligible={n for n,a,b in bindings.get(label,()) if a<=day<b}
    return next(iter(eligible)) if len(eligible)==1 else None


def profile_appearances(raw):
    from squad_pipeline.identity_sources import next_data
    data=next_data(raw.decode())['data']
    return dict(id=data['id'],rows=data['initialMatchesPage']['matches'])


def corroborated_game(rows,fixture,event,club,minutes,role):
    """One explicit appearance must agree with the existing club fact and calendar."""
    from .physical import clock_relation
    try:
        (i,r),=[(i,r) for i,r in enumerate(rows)
                if str(r.get('id'))==str(fixture['provider_match_id'])]
        home=r['isHomeTeam']
        teams=[str(fixture[k]['id']) for k in ('home','away')]
        value=r['minutesPlayed']
        if (type(home) is not bool or str(r['teamId'])!=str(club)
                or [str(r['teamId']),str(r['opponentTeamId'])]!=(teams if home else teams[::-1])
                or str(r['leagueId'])!=str(fixture['competition_key'])
                or str(r['homeScore'])+'-'+str(r['awayScore'])!=event['score']
                or clock_relation(r['matchDate']['utcTime'],event)!='COMPATIBLE'
                or r['playedInMatch'] is not True or r['onBench'] is not False
                or type(value) is not int or value<=0 or abs(value-minutes)>5):
            return
        if role=='STARTER':
            if r.get('subbedIn') or not r.get('lineupPositionId'):return
        elif role!='SUBSTITUTE_USED' or r.get('subbedIn') is not True:return
        return 'initialMatchesPage.matches[%d]'%i
    except (KeyError,AttributeError,TypeError,ValueError):
        return


def verified_labels(db):
    """Resolve exact, evidenced spellings only. Never expand a short name by similarity."""
    from .identity import exact
    labels=defaultdict(set)
    for p,name in db.execute("SELECT player_id,display_name FROM players"):
        if name:labels[exact(name)].add(str(p))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='verified_name_aliases'").fetchone():
        for p,name in db.execute("SELECT player_id,source_name FROM verified_name_aliases"):
            if name:labels[exact(name)].add(str(p))
    by_player=defaultdict(set)
    for label,owners in labels.items():
        if len(label)>1 and len(owners)==1:by_player[next(iter(owners))].add(label)
    return by_player


def club_identity_routes(db,inputs,fields):
    """Disclosed reports for players without a FotMob key. Never infer tenure from a lineup."""
    from .physical import catalogue,calendar_locate,clock_relation
    from .identity import exact
    from squad_pipeline.minute_policy import PLAYED
    leads=inputs['calendar_index'].get('leads',{})
    if not leads:return {}
    verified=defaultdict(set)
    for n,p in db.execute("SELECT provider_player_id,player_id FROM verified_identity_links WHERE provider='FotMob'"):
        verified[str(n)].add(str(p))
    for obj in inputs.get('snapshots',{}).values():
        for r in obj.get('profiles',()):
            if r.get('provider')=='FotMob':verified[str(r['provider_player_id'])].add(str(r['player_id']))
    bound={p for ids in verified.values() for p in ids}
    spellings=verified_labels(db)
    index=catalogue(db)
    by_day=defaultdict(list)
    for url,rows in leads.items():
        f=rows[0]['fixture']
        n=str(f['provider_match_id'])
        if not n.isdigit() or url!='https://www.fotmob.com/match/'+n:continue
        if len({digest(r['fixture']) for r in rows})!=1:continue
        for unit in {r['unit'] for r in rows}:
            by_day[unit.split(':')[0],madrid(f['kickoff'])].append((url,f))
    pending={};missing={};owners=defaultdict(set);natives=defaultdict(set)
    for mid,p,cid,day,n,role,name in db.execute("""
        SELECT a.match_id,a.player_id,a.club_id,m.local_date,a.minutes,a.participation_status,p.display_name
        FROM player_match_minutes a JOIN matches m USING(match_id) JOIN players p USING(player_id)
        WHERE m.match_state='COMPLETED' AND a.minutes>0 AND a.club_id IN(m.home_id,m.away_id)"""):
        p=str(p)
        if p in bound or role not in PLAYED or not name:continue
        links=[(url,f) for url,f in by_day[str(cid),day] if calendar_locate(f,index,inputs.get('calendar_index',{}).get('bindings',{}))==({mid},False)]
        if len(links)!=1:continue
        url,f=links[0]
        token=inputs.get('captures',{}).get(url)
        item=pending[p,mid]=dict(url=url,day=day,club=cid,player=p,match=mid,token=token)
        if not token:
            missing[p,mid]=(f,n,role,name)
            continue
        if token not in fields.paths:continue
        try:
            panel=fields.panel(token,str(f['provider_match_id']))
            g,h=panel['general'],panel['header']
            ids=[str(f[s]['id']) for s in ('home','away')]
            score='-'.join(str(s['score']) for s in h['teams'])
            if (not g.get('finished') or not h['status']['finished'] or g.get('gender')!='male'
                    or any(g.get(s+'TeamIsNationalTeam') for s in ('home','away'))
                    or str(g['matchId'])!=str(f['provider_match_id'])
                    or str(f['competition_key']) not in {str(g.get(k)) for k in ('parentLeagueId','leagueId')}
                    or ids!=[str(g[s+'Team']['id']) for s in ('home','away')]
                    or ids!=[str(s['id']) for s in h['teams']] or score!=index[mid]['score']
                    or clock_relation(g['matchTimeUTCDate'],index[mid])!='COMPATIBLE'
                    or clock_relation(h['status']['utcTime'],index[mid])!='COMPATIBLE'):continue
            candidates=[r for r in panel['players'] if str(r['club'])==str(cid)
                        and r['name'] and exact(r['name']) in spellings[p]]
            if len(candidates)!=1 or len(exact(name))<2:continue
            row,=candidates
            native=str(row['native'])
            if (not native.isdigit() or native in verified or row['state']!='EXACT_STAT'
                    or row['role']!=role or not row['minutes'] or abs(n-row['minutes'])>5
                    or sum(str(r['native'])==native for r in panel['players'])!=1):continue
            owners[native].add(p);natives[p].add(native)
            item.update(candidate=native,label=name,locator=row['path'],
                        spellings=sorted(spellings[p]))
        except (ValueError,TypeError,AttributeError,KeyError,IndexError):continue
    for (p,mid),row in pending.items():
        native=row.pop('candidate',None)
        if native and owners[native]=={p} and natives[p]=={native}:row['native']=native
    # Seed only from a unique match report. A profile cannot seed itself
    # or turn one verified appearance into an unrestricted identity link.
    seeds={(r['player'],r['club']):r for _,r in sorted(pending.items()) if r.get('native')}
    for (p,mid),(fixture,n,role,name) in missing.items():
        item=pending[p,mid]
        seed=seeds.get((p,item['club']))
        if not seed or exact(name)!=exact(seed['label']):continue
        native=seed['native']
        url='https://www.fotmob.com/players/'+native
        token=inputs.get('captures',{}).get(url)
        if not token or token not in fields.paths:continue
        try:profile=fields.read('club-games',token,profile_appearances)
        except ValueError:continue
        if str(profile.get('id'))!=native:continue
        path=corroborated_game(profile.get('rows'),fixture,index[mid],item['club'],n,role)
        if path:
            item.update(native=native,label=name,spellings=seed['spellings'],locator=path,token=token,url=url,report_url=item['url'],
                        anchor=[seed['match'],seed['token'],seed['locator']])
    return pending


def team_horizon(index):
    """Seasonless team pages may show only recent fixtures. Never exclude older games."""
    ranges=calendar_ranges(index)
    return min(a for a,b in ranges.values()) if len(ranges)>=2 else None


def calendar_ranges(index):
    """Actual observed bounds are not proof of a complete season."""
    days=defaultdict(set)
    for entries in index.values():
        for row in entries:
            if row.get('via') == 'report':continue
            if row.get('url') and row.get('day'):days[row['url']].add(row['day'])
    return {u:(min(ds),max(ds)) for u,ds in days.items()}


def window_status(bounds,day):
    if not bounds:return 'NO_DATED_ROWS'
    if day<bounds[0] or day>bounds[1]:return 'OUTSIDE_WINDOW'
    return 'IN_RANGE_ONLY'


def national_index(db,inputs,fields,removed):
    from .demand import team_fields
    bindings=senior_ids(db)
    index=defaultdict(list)
    seen=set()
    for label,items in sorted(bindings.items()):
        for native,start,end in items:
            url='https://www.fotmob.com/teams/'+native+'/fixtures'
            token=inputs.get('captures',{}).get(url)
            if not token or token in removed or token not in fields.paths:continue
            try:
                matches=fields.read('team-calendar',token,team_fields,native)['matches']
            except (ValueError,KeyError,TypeError,IndexError,AttributeError):
                continue
            for f in matches:
                try:day=madrid(f['kickoff'])
                except (ValueError,TypeError,KeyError):continue
                pair=[f['home'],f['away']]
                ids=[str(x['id']) for x in pair]
                names=[x['name'] for x in pair]
                if (not start<=day<end or ids.count(native)!=1 or
                        team(names[ids.index(native)])!=label or
                        len({n for n,a,b in items if a<=day<b})!=1):continue
                claim=dict(kind='calendar',day=day,ids=ids,teams=names,
                    competition=str(f['competition_key']),kickoff=f['kickoff'],native=str(f['provider_match_id']),
                    sha256=token,url=url,path=f['source_path'],score=f.get('score'))
                # A certified opponent calendar can also disclose our match.
                # Require its own dated ID on each side before reverse indexing.
                if len(set(ids))!=2:continue
                for name,n in zip(names,ids):
                    target=team(name)
                    if dated_id(bindings,target,day)!=n:continue
                    key=(target,digest(claim))
                    if key not in seen:
                        index[target].append(claim)
                        seen.add(key)
    from .report_links import extend_index
    games=defaultdict(list)
    if bindings and db.execute("SELECT 1 FROM sqlite_master WHERE name='international_matches'").fetchone():
        for mid,stamp,score,home,away in db.execute("""SELECT i.match_id,i.kickoff_utc,i.score,h.display_name,a.display_name
                FROM international_matches i JOIN football_teams h ON i.home_team_key=h.team_key
                JOIN football_teams a ON i.away_team_key=a.team_key
                WHERE i.match_state IN ('COMPLETED','FINISHED') AND h.level='SENIOR' AND a.level='SENIOR'
                  AND h.team_type='NATIONAL' AND a.team_type='NATIONAL'"""):
            games[team(home),team(away),re.sub(r'\s+', '',score or '').replace(':','-')].append((mid,stamp))
    extend_index(index,inputs,fields,removed,bindings,games)
    return dict(index)


def national_questions(index,ranges,x,unit,rank,result):
    """Calendar assertions deliberately contain no player ID, role or minutes."""
    for label,periods in ranges.items():
        for c in index.get(label,()):
            d=c['day']
            if not any(a<=d<b for a,b in periods):continue
            if not any(a<=d<b and cohort=='FIRST_TEAM' for a,b,cohort,*_ in x['periods']):continue
            from .view import plus
            result['lineup','fotmob:'+c['native']].append(
                [unit,x['player'],rank,x['priority'],[[d,plus(d,1)]],digest(c),c])


def official_gaps(official,leads):
    """Cross-reference observed schedule rows without inventing native report IDs."""
    from ..historical_discovery import clock_relation
    from ..historical_official import equivalent
    missing=[]
    for unit,source,fixture in official:
        own=fixture['own']
        score=fixture['score']
        expected=str(score['home_score'])+'-'+str(score['away_score'])
        hits=[]
        for url,rows in leads.items():
            for r in rows:
                if r['unit']!=unit:continue
                f=r['fixture']
                pair=[f['home'],f['away']]
                if str(pair[own]['id'])!=unit.split(':')[0]:continue
                if clock_relation(f['kickoff'],fixture['time'])!='COMPATIBLE':continue
                if str(f.get('score') or '').replace(' ','').replace(':','-')!=expected:continue
                if not equivalent(pair[1-own].get('name') or '',fixture['names'][1-own]):continue
                hits.append((url,r))
        if len({u for u,r in hits})==1:
            for url,r in hits:
                if source not in r.setdefault('official',[]):r['official'].append(source)
        else:
            missing.append(dict(unit=unit,source=source,day=madrid(fixture['time']),
                                names=fixture['names'],score=expected,candidates=sorted({u for u,r in hits})))
    return missing


def peer_offers(db,calendar,views,senior,context,add,bindings=None):
    """One hop from an evidenced match. Never recurse into the opponent's fixtures."""
    from .collect import directory_label
    from ..historical_national import routes
    ids=bindings if bindings is not None else senior_ids(db)
    # Require a verified participation anchor on the corresponding side.
    anchors=defaultdict(set)
    for row in db.execute("""SELECT a.match_id,a.represented_team_key,a.player_id
                              FROM international_appearances a WHERE a.minutes>0"""):
        m,side,p=row
        if m not in senior:continue
        anchors[m,side].add(str(p))
    eligible=defaultdict(set)
    for m,left,right in db.execute('SELECT match_id,home_team_key,away_team_key FROM international_matches'):
        day=context.get(('N',m),{}).get('day')
        if not day or m not in senior:continue
        year=int(day[:4])+int(day[5:]>'06-30')
        for i,key in enumerate((left,right)):
            label=team(senior[m][i])
            for p in anchors[m,key]:
                eligible[label,year,p].add(directory_label(senior[m][1-i]))
    for side,items in sorted(calendar.items()):
        for u,p,spans,primary,name,dep in items:
            yr=int(u.split(':')[1][:4])+1
            windows=[(max(a,lo),min(b,hi)) for a,b in spans
                     for lo,hi,c,*_ in views[u][p]['periods']
                     if c=='FIRST_TEAM' and max(a,lo)<min(b,hi)]
            if not windows:continue
            target='scope:'+side+':'+str(yr)+':'+p
            proof=[u,p,side,windows,dep]
            native={n for n,a,b in ids.get(side,()) if any(a<hi and lo<b for lo,hi in windows)}
            if len(native)==1:
                n=next(iter(native))
                add('https://www.fotmob.com/teams/'+n+'/fixtures','team',name,target,
                    90,.06,primary,proof,subject=n,explore=True)
            for label in sorted(eligible[side,yr,p]):
                if team(label)==side:continue
                for url in routes(label,yr):
                    add(url,'directory',name,target,75,.04,primary,proof,
                        subject=label,year=yr,explore=True)
