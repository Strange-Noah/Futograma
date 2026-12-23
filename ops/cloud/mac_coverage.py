"""Plan from actual coverage. Accept only source-bound, bounded primary senior intervals."""
import hashlib,json,re
from datetime import date,timedelta
from collections import Counter,defaultdict
from pathlib import Path
from squad_pipeline.workload import key,dump
from squad_pipeline.workload.resolve import Registry
from squad_pipeline.workload.scope import opportunities
from squad_pipeline.workload.membership import IN, OUT, classify
from squad_pipeline.managed_roster import add_event
from squad_pipeline.international_discovery import payload
from squad_pipeline.workload.gaps import proved,calendar

def profiles(db,objects):
    ids=Registry(db,{}).ids
    out={}
    for rid,url,h,stamp,asset in db.execute("SELECT id,url,digest,acquired,asset FROM wl_response WHERE url LIKE 'https://www.fotmob.com/players/%' ORDER BY acquired"):
        m=re.fullmatch(r'https://www.fotmob.com/players/(\d+)(?:/[^?#/]*)?',url)
        if not m or not re.fullmatch('[a-f0-9]{64}',h) or not stamp:continue
        bound=ids['FotMob',m[1]]
        if len(bound)!=1:continue
        path=objects/h
        if not path.is_file():continue
        body=path.read_bytes()
        if hashlib.sha256(body).hexdigest()!=h:raise ValueError('profile digest')
        d=payload(body.decode())
        if str(d.get('id'))!=m[1] or d.get('isCoach') or d.get('gender') not in ('male','Male',None):continue
        out[next(iter(bound))]=d,dict(id=rid,url=url,sha256=h,acquired=stamp,asset=asset)
    return out

def boundary(d,c,observed,first,stop):
    def iso(x):return date.fromisoformat(x[:10]).isoformat()
    hist=d['careerHistory']['careerItems']['senior']['teamEntries']
    rows=[t for t in hist if t.get('teamId')==c and t.get('participantId')==d['id'] and t.get('teamGender')=='male'
          and t.get('hasUncertainData') is False and t.get('startDate') and iso(t['startDate'])<stop
          and (not t.get('endDate') or iso(t['endDate'])>=first)]
    if len(rows)!=1:raise ValueError('ambiguous_or_missing_senior')
    row=rows[0]
    primary=d.get('primaryTeam') or {}
    if not row.get('active') or row.get('endDate') or (primary.get('teamId') or primary.get('id'))!=c:
        raise ValueError('noncurrent_or_closed')
    when=iso(row['startDate'])
    if when>observed:raise ValueError('future')
    for t in hist:
        if t.get('teamId')!=c and t.get('participantId')==d['id'] and t.get('startDate') and iso(t['startDate'])<=observed and (
                not t.get('endDate') or iso(t['endDate'])>max(first,when)):
            raise ValueError('team_overlap')
    entries=d.get('transfers') or []
    incoming=[]
    for a in entries:
        if a.get('isRumour') or a.get('hasUncertainData') or str(a.get('playerId',d['id']))!=str(d['id']):continue
        if not a.get('transferDate'):continue
        day=iso(a['transferDate'])
        if day>observed:continue
        if a.get('fromClubId')==c and day>=when:raise ValueError('outbound')
        if a.get('toClubId')==c and a.get('fromClubId') not in (c,None):incoming.append((day,a))
    incoming.sort(key=lambda x:x[0])
    transfer=incoming[-1][1] if incoming else None
    # An explicit senior interval and an independent verified first-team anchor
    # bound this retrospective segment. Never manufacture a registration date.
    start=max(when,incoming[-1][0]) if incoming else when
    status='LOAN_IN' if transfer and transfer.get('onLoan') and incoming[-1][0]>=when else 'FIRST_TEAM'
    return start,status,row,transfer

def plan(db,scope,objects):
    candidates=profiles(db,objects)
    tasks=[];refused=[]
    for period,first,end,c,pool,games,rows,ranks,br,ex,delta in opportunities(db,scope):
        for p in pool:
            missing=[(games[m],n) for m,q,k,n in ex if int(q)==p and k=='pending' and m in games]
            national=[day for day, in db.execute("""SELECT madrid_date FROM international_appearances
                JOIN international_matches USING(match_id) WHERE player_id=? AND madrid_date>=? AND madrid_date<?""",(p,first,end))]
            if not missing and not national:continue
            starts,mins=ranks.get((c,p),(0,0))
            item=dict(team=c,player=p,minutes=sum(n or 0 for _,n in missing),count=len(missing),regular=starts>=2 or mins>=180)
            try:
                if p not in candidates:raise ValueError('no_bound_profile')
                d,proof=candidates[p]
                observed=proof['acquired'][:10]
                if observed>scope.end:raise ValueError('future')
                group=db.execute('SELECT cohort FROM roster_cohort_current WHERE club_id=? AND player_id=?',(c,p)).fetchone()
                if not group or group[0]!='FIRST_TEAM':
                    if not group or group[0]!='EXCLUDED' or not missing:raise ValueError('cohort')
                    history=[t for t in d['careerHistory']['careerItems']['senior']['teamEntries']
                        if t.get('teamId')==c and t.get('participantId')==d['id'] and t.get('teamGender')=='male' and t.get('hasUncertainData') is False
                        and t.get('endDate') and first<t['endDate'][:10]<=observed and t.get('startDate') and t['startDate']<t['endDate']]
                    if len(history)!=1:raise ValueError('closed_history')
                    row=history[0]
                    start=max(first,row['startDate'][:10]);stop=row['endDate'][:10]
                    exits=[t for t in d.get('transfers',[]) if t.get('fromClubId')==c and t.get('toClubId') not in (None,c)
                        and not t.get('isRumour') and not t.get('hasUncertainData') and start<=t.get('transferDate','')<=stop]
                    if len(exits)!=1 or exits[0]['transferDate']!=stop:raise ValueError('closed_exit')
                    anchor=db.execute("SELECT event_id FROM club_management_events WHERE club_id=? AND player_id=? AND verification_status='VERIFIED' AND status in ('TRANSFERRED_OUT','LOAN_OUT','MANAGEMENT_ENDED') AND effective_from BETWEEN ? AND ? ORDER BY effective_from LIMIT 1",(c,p,stop,observed)).fetchone()
                    if not anchor or not any(start<=day<stop for day,n in missing):raise ValueError('closed_anchor')
                    if db.execute("SELECT 1 FROM club_management_events WHERE player_id=? AND verification_status='VERIFIED' AND ((club_id=? AND status IN ('LOAN_OUT','TRANSFERRED_OUT','MANAGEMENT_ENDED')) OR (club_id<>? AND status IN ('FIRST_TEAM','LOAN_IN'))) AND coalesce(effective_from,observed_on)<? AND coalesce(end_exclusive,'9999')>?",(p,c,c,stop,start)).fetchone():raise ValueError('closed_conflict')
                    tasks.append(dict(item,start=start,stop=stop,status='FIRST_TEAM',observed=observed,proof=dict(proof,senior=row,transfer=exits[0],anchor=anchor[0])))
                    continue
                events=list(db.execute("SELECT * FROM club_management_events WHERE club_id=? AND player_id=? AND verification_status='VERIFIED'",(c,p)))
                early,status,row,transfer=boundary(d,c,observed,first,end)
                anchors=[(x['effective_from'] or x['observed_on'],x['event_id']) for x in events if x['status'] in IN and x['observed_on']<=observed]
                if not anchors:raise ValueError('no_anchor')
                stop,anchor=min(anchors)
                if max(first,early)>=stop or not any(early<=day<stop for day in [x[0] for x in missing]+national):continue
                if any(x['status'] in OUT and (x['effective_from'] or x['observed_on'])<=stop for x in events):
                    raise ValueError('prior_exit')
                if any(db.execute("""SELECT 1 FROM club_management_events WHERE player_id=? AND club_id<>?
                    AND status IN ('FIRST_TEAM','FIRST_TEAM_INJURED','LOAN_IN','CLUB_MANAGED_DEVELOPMENT')
                    AND verification_status='VERIFIED' AND coalesce(effective_from,observed_on)<? AND coalesce(end_exclusive,'9999')>?""",(p,c,stop,max(first,early)))):
                    raise ValueError('other_managed_team')
                tasks.append(dict(item,start=max(first,early),stop=stop,status=status,observed=observed,proof=dict(proof,senior=row,transfer=transfer,anchor=anchor)))
            except (ValueError,KeyError,TypeError) as e:
                refused.append(dict(item,reason=str(e)))
    return dict(tasks=sorted(tasks,key=lambda x:(not x['regular'],-x['minutes'],-x['count'])),refused=refused)

def accept(db,actions):
    ids=[]
    for x in actions['tasks']:
        ids.append(add_event(db,x['team'],x['player'],x['status'],x['start'],x['observed'],[x['proof']],
            'Verified dated senior team interval up to independently verified first-team membership',
            end_exclusive=x['stop'],precision='BOUNDED_SENIOR_INTERVAL'))
    return ids

def metric(db,scope):
    out=[];missing=[]
    for period,first,end,c,pool,games,rows,ranks,br,ex,delta in opportunities(db,scope):
        main={p for p,sp in pool.items() if sp and (ranks.get((c,p),(0,0))[0]>=2 or ranks.get((c,p),(0,0))[1]>=180)}
        for p in main:
            for m,day in games.items():
                if any(a['start']<=day<a['end'] for a in pool[p]) and not proved(*rows.get((m,p),(None,None))):
                    missing.append([c,m,p])
        out.append(dict(team=c,regulars=len(main),bridge=br,regular_pending=sum(n or 0 for m,q,k,n in ex if k=='pending' and int(q) in main)))
    return dict(clubs=out,pending=missing)

def fixture_review(db,scope,objects,base):
    """Reconcile finished catalog and accepted sides without relabelling a conflict."""
    from squad_pipeline.workload.discovery import team
    from squad_pipeline.workload.resolve import score
    from squad_pipeline.workload.sources import canon,norm,competition
    from squad_pipeline.workload import instant
    from squad_pipeline.workload.scope import match_day
    clubs={x[0] for x in db.execute('select club_id from clubs')}
    out=[]
    for period,first,end,c,pool,games,rows,ranks,br,ex,delta in opportunities(db,scope):
        state,items,proof=calendar(db,'club',c,first,scope.end,scope.stamp)
        linked={str(n):m for n,m in db.execute("select provider_match_id,match_id from canonical_fixture_sources where domain='CLUB' and provider='FotMob'")}
        reverse=set(games)-{linked.get(str(x['native'])) for x in items}
        entries={}
        for loc in [objects/proof,base/proof] if proof else []:
            if not loc.is_file() or hashlib.sha256(loc.read_bytes()).hexdigest()!=proof:continue
            data=team(loc.read_text(),c)['fixtures']['allFixtures']
            for y in (data['fixtures'] if isinstance(data,dict) else data):
                entries[str(y['id'])]=y
            break
        for x in items:
            n=str(x['native'])
            if n in linked:continue
            y=entries.get(n)
            item=dict(team=c,native=n,proof=proof,observed=x,classification='unavailable',matches=[])
            out.append(item)
            if not y:continue
            item['detail']=y
            st=y['status']
            if not st.get('finished') or st.get('cancelled') or not st.get('utcTime'):continue
            day=match_day(st['utcTime'],c)
            league=y['tournament']
            conflict=[]
            for mid in reverse:
                row=db.execute('SELECT * FROM matches WHERE match_id=?',(mid,)).fetchone()
                if games[mid]!=day or not row['kickoff'] or not score(row['result']) or score(row['result'])!=score(st.get('scoreStr')):continue
                meta=json.loads(row['metadata_json'])
                comp=competition(league.get('leagueId'),league.get('name'))
                if str(comp)!=str(row['competition_id']):
                    if str(competition(league.get('leagueId'),meta.get('competition')))!=str(row['competition_id']):continue
                slugs=y.get('pageUrl','').split('/')[2].split('-vs-') if y.get('pageUrl','').startswith('/matches/') else []
                if not all(y[k]['id']==row[k+'_id'] if row[k+'_id'] is not None else (
                    norm(canon(meta.get(k+'_team',''))) in {norm(canon(y[k]['name'])), norm(canon(slugs[i])) if len(slugs)==2 else None})
                    for i,k in enumerate(('home','away'))):continue
                if instant(row['kickoff'])!=instant(st['utcTime']):
                    conflict.append([mid,row['kickoff'],st['utcTime']]);continue
                item['matches'].append(mid)
            if conflict:item.update(classification='time_conflict',conflict=conflict)
            elif len(item['matches'])==1:item['classification']='same_fixture'
            elif item['matches']:item['classification']='ambiguous'
            elif league.get('name')=='Club Friendlies':item['classification']='friendly_not_in_installed_competition_map'
            else:item['classification']='unresolved'
        out.append(dict(team=c,state=state,reverse=sorted(reverse),physical_games=len(games),source_rows=len(items)))
    return out

def absences(db,scope,objects,base,missing):
    """Positive match-specific unavailability plus a completed teamsheet and a stable ID."""
    from squad_pipeline.workload.sources import fot
    from squad_pipeline.workload.repository import record,apply,group
    from squad_pipeline.workload.resolve import score
    from squad_pipeline.workload import instant
    from squad_pipeline.workload.membership import roster
    reg=Registry(db,roster(db,scope.start,scope.end))
    pending=set(map(tuple,missing));added=[]
    for rid,url,h,at in db.execute("SELECT id,url,digest,acquired FROM wl_response WHERE url LIKE 'https://www.fotmob.com/matches/%' ORDER BY acquired DESC"):
        native=url.partition('#')[2]
        if not native.isdigit():continue
        row=db.execute("""select m.* from matches m join canonical_fixture_sources s using(match_id)
            where s.domain='CLUB' and s.provider='FotMob' and s.provider_match_id=?""",(native,)).fetchone()
        if not row or not any(r[1]==row['match_id'] for r in pending):continue
        loc=next((p/h for p in [objects,base] if (p/h).is_file()),None)
        if not loc:continue
        if hashlib.sha256(loc.read_bytes()).hexdigest()!=h:raise ValueError('lineup digest')
        try:
            raw=loc.read_text();f=fot(raw,url);data=payload(raw)
        except (KeyError,ValueError,TypeError):continue
        if not f['final'] or f['national'] or not score(f['score']) or score(f['score'])!=score(row['result']) or instant(f['kickoff'])!=instant(row['kickoff']):continue
        mid=row['match_id']
        sheet=data['content']['lineup']
        if str(sheet.get('matchId'))!=native:continue
        registered={p['native'] for side in f['sides'] for p in side}
        if any(sum(r['role']=='starters' for r in side)!=11 for side in f['sides']):continue
        for i,k in enumerate(('homeTeam','awayTeam')):
            team=sheet.get(k) or {};c=team.get('id')
            if c!=row[('home_id','away_id')[i]] or str(c)!=f['ids'][i] or not team.get('subs'):continue
            for a in team.get('unavailable') or []:
                identity=str(a.get('id'));reason=a.get('unavailability') or {}
                if reason.get('type')!='suspension' or identity in registered or identity in (data['content'].get('playerStats') or {}):continue
                if not reason.get('expectedReturnDate') or instant(reason['expectedReturnDate'])<instant(f['kickoff']):continue
                if len(reg.ids['FotMob',identity])!=1:continue
                pid=next(iter(reg.ids['FotMob',identity]))
                if (c,mid,pid) not in pending:continue
                if db.execute('select 1 from player_match_minutes where match_id=? and player_id=?',(mid,pid)).fetchone():continue
                if db.execute('select 1 from squad_observations where match_id=? and player_id=?',(mid,pid)).fetchone():continue
                if any(str(identity) in {str(r.get('native')) for side in json.loads(body).get('sides',[]) for r in side}
                    for body, in db.execute("""select payload from wl_claim join wl_binding on wl_claim.id=wl_binding.claim
                      where wl_binding.mid=? and json_extract(payload,'$.provider')='FotMob'""",(mid,))):continue
                with group(db):
                    uid=record(db,dict(id=rid),'lineup/'+k+'/unavailable/'+identity,dict(actor=a,team=c,native=native,source=rid))
                    apply(db,'CLUB',mid,c,pid,'NOT_IN_MATCHDAY_SQUAD',0,'explicit_suspension',[uid],row['local_date'],scope.stamp)
                    added.append([c,mid,pid,uid])
    return added

def apply_catalog(db,review):
    from squad_pipeline.workload.repository import record
    accepted=[]
    for item in review:
        if item.get('classification')!='same_fixture':continue
        mid,=item['matches'];n=item['native']
        if db.execute("select 1 from canonical_fixture_sources where provider='FotMob' and domain='CLUB' and (match_id=? or provider_match_id=?)",(mid,n)).fetchone():continue
        if db.execute("select 1 from wl_fixture where source='FotMob' and domain='CLUB' and native=? and mid<>?",(n,mid)).fetchone():continue
        source=db.execute("select id from wl_response where digest=? and url like 'https://www.fotmob.com/teams/%/fixtures%' order by acquired desc limit 1",(item['proof'],)).fetchone()
        if not source:continue
        claim=record(db,dict(id=source[0]),'fixtures/allFixtures/'+n,item)
        db.execute('INSERT INTO canonical_fixture_sources VALUES(?,?,?,?,?)',('CLUB','FotMob',n,mid,dump(dict(claim=claim,sha256=item['proof'],basis='ordered fixture, kickoff, competition and score'))))
        accepted.append([mid,n,claim])
    return accepted
