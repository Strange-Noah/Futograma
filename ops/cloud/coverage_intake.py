"""Cross-provider observations and bounded service from held production evidence."""
from collections import Counter,defaultdict
from datetime import date,timedelta
import json,re
from squad_pipeline import canonical_adapters as ca, canonical_fixture as cf, managed_roster
from squad_pipeline.workload import sources as S,instant,key,scope,membership
from squad_pipeline.workload.discovery import team
from squad_pipeline.workload.resolve import score,Registry

def require(test,reason):
    if not test:raise ValueError(reason)

def fixture(db,material,request):
    # Only completed directory entries, never bind from a bare competition ID.
    fetch=lambda k:material[request[k]]
    r,b=fetch('detail');s,html=fetch('sheet');u,cat=fetch('catalog');v,index=fetch('schedule')
    f=S.fot(b,r['url']);sky=S.sky(html,s['url'],{})
    g=S.payload(b)['general']
    label=S.Tree(html).root.one('sdc-site-match-header').one('sdc-site-match-header__detail-fixture').txt()
    require(label.strip().rstrip('.').endswith('. Italian Super Cup') and (g['countryCode'],g['leagueId'],g['parentLeagueId'],f['label'])==('ITA',222,222,'Super Cup'),'competition')
    require(not f['national'] and f['final'] and sky['final'] and f['duration']==sky['duration']==90 and score(f['score']) and score(f['score'])==score(sky['score']) and instant(f['kickoff'])==instant(sky['kickoff']),'result')
    require(list(map(S.canon,f['names']))==list(map(S.canon,sky['names'])),'sides')
    for a,bside in zip(f['sides'],sky['sides']):
        xi=lambda t:{x['shirt'] for x in t if x['role']=='starters'}
        require(len(xi(a))==11 and xi(a)==xi(bside),'lineups')
    i=index.index('data-match-id="'+sky['native']+'"')
    require('Italian Super Cup' in index[max(0,i-1300):i] and s['url'].split('/teams/')[0].split('.com')[-1] in index[i:i+16000],'sky directory')
    cid=int(u['url'].split('/teams/')[1].split('/')[0])
    fixtures=team(cat,cid)['fixtures']['allFixtures']
    y,=[y for y in (fixtures['fixtures'] if isinstance(fixtures,dict) else fixtures) if str(y['id'])==f['native']]
    st=y['status']
    require(y['tournament']['leagueId']==g['leagueId'] and y['tournament']['name']==f['label'] and st['finished'] and not st['cancelled'] and score(st['scoreStr'])==score(f['score']) and instant(st['utcTime'])==instant(f['kickoff']),'catalog')
    sides=('home','away')
    require([str(y[x]['id']) for x in sides]==f['ids'] and [y[x]['name'] for x in sides]==f['names'] and str(cid) in f['ids'],'ordered directory')
    aliases=Registry(db,{}).clubs
    doc=dict(match_id=f['native'],match_date=scope.match_day(f['kickoff'],cid),match_state='COMPLETED',kickoff=f['kickoff'],score=f['score'],competition_id=g['leagueId'],competition='Italian Super Cup',source_team_names=dict(zip(sides,f['names'])),provider_team_keys=dict(zip(sides,f['ids'])))
    for k,n,t in zip(sides,f['names'],f['ids']):
        c=aliases.get(S.canon(n))
        require((not c or str(c)==t) and (str(cid)!=t or cid==c),'team')
        doc[k+'_team']=n;doc[k+'_id']=c
    def proof(x):
        return {k:x[k] for k in ('url','sha256','response_timestamp')}
    first=ca.observe_fixture(db,doc,dict(proof(r),provider='FotMob',provider_match_id=f['native'],directory_team_labels={x:dict(provider_team_id=y[x]['id']) for x in sides},support=[proof(u),proof(v),proof(s)]),create=True)
    mid=first['match_id']
    home,away,edition=db.execute('select home_key,away_key,edition from canonical_fixtures where match_id=?',(mid,)).fetchone()
    second=cf.reconcile(db,dict(domain='CLUB',provider='Sky',provider_match_id=sky['native'],home_key=home,away_key=away,competition_key=str(g['leagueId']),edition=edition,fields=dict(kickoff=sky['kickoff'],match_status='COMPLETED',**cf.score_fields(sky['score'])),evidence=dict(proof(s),support=[proof(v),proof(r),proof(u)])))
    require(second['match_id']==mid and all(x['operation']!='SOURCE_CONFLICT' for x in (first,second)),'one physical match')
    return [first,second]

def service(db,run,profiles,frozen):
    """Join dated senior service to verified transfers or an independent club card."""
    out=[];pending=[];events=[]
    for k in ('national','pending'):
        for _,mid,p,d,n,*rest in frozen[k]:
            if k=='national' or n:pending.append((p,d))
    for p in sorted({p for p,d in pending} & profiles.keys()):
        data,proof=profiles[p];observed=proof['acquired'][:10]
        require(observed<=run.end,'future evidence')
        hist=data['careerHistory']['careerItems']['senior']['teamEntries']
        dates={d for pid,d in pending if pid==p}
        transfers=[x for x in data.get('transfers',[]) if not x.get('isRumour') and not x.get('hasUncertainData') and x.get('playerId',data['id'])==data['id']]
        for t in hist:
            c=t.get('teamId')
            if not (c and t.get('participantId')==data['id'] and t.get('teamGender')=='male' and t.get('hasUncertainData') is False and t.get('startDate')):continue
            start=max(run.start,t['startDate'][:10]);stop=(t.get('endDate') or '9999-12-31')[:10]
            if not any(start<=d<stop for d in dates):continue
            if any(u!=t and u.get('startDate','')[:10]<min(stop,observed) and (u.get('endDate') or '9999')[:10]>start for u in hist):continue
            anchor=None
            evidence=dict(proof,senior=t)
            if stop<=observed:
                moves=[x for x in transfers if x.get('fromClubId')==c and x.get('transferDate')==stop and x.get('toClubId') in run.clubs and x.get('toClubId')!=c]
                if len(moves)!=1:continue
                new=moves[0]['toClubId']
                if not any(x.get('teamId')==new and x.get('startDate','')[:10]==stop and x.get('hasUncertainData') is False for x in hist):continue
                anchor=db.execute("select event_id from club_management_events where player_id=? and club_id=? and status in ('FIRST_TEAM','LOAN_IN') and verification_status='VERIFIED' and coalesce(effective_from,observed_on)>=? order by coalesce(effective_from,observed_on) limit 1",(p,new,stop)).fetchone()
                if not anchor:continue
                evidence.update(move=moves[0],anchor=anchor[0])
                if c not in run.clubs:
                    out.append(dict(pid=p,start=start,stop=stop,proof=evidence))
                    continue
                status='FIRST_TEAM'
                reason='Closed senior interval confirmed by dated transfer to independently verified club'
            elif c in run.clubs and t.get('active') and not t.get('endDate'):
                # An academy label alone cannot establish first team membership.
                base=db.execute("""select b.snapshot_id,o.provenance from verified_baseline_membership b join official_membership o using(snapshot_id)
                    join periods s using(period_id) where b.club_id=? and b.player_id=? and o.fotmob_player_id=? and s.start_date<=? and s.end_exclusive>?""",(c,p,data['id'],start,start)).fetchall()
                cards=list(db.execute("""select event_id,coalesce(effective_from,observed_on),source_json from club_management_events
                     where player_id=? and club_id=? and verification_status='VERIFIED' and status='FIRST_TEAM' order by 2""",(p,c)))
                if len(base)!=1 or not cards or not data.get('birthDate') or transfers:continue
                birth=data['birthDate']['utcTime'][:10]
                if not any(x.get('scope')=='FIRST_TEAM_CARD' and x.get('authority')=='OFFICIAL' and x.get('birth_date')==birth and x.get('source_sha256') for x in json.loads(cards[0][2])):continue
                if not any(start<=d<cards[0][1] for d in dates):continue
                evidence.update(snapshot=base[0][0],reference=json.loads(base[0][1]),anchor=cards[0][0])
                stop=cards[0][1];status='CLUB_MANAGED_DEVELOPMENT'
                reason='Verified reference squad and dated senior service through first official card with matching birth date'
            else:continue
            if db.execute("""select 1 from club_management_events where player_id=? and verification_status='VERIFIED'
                 and coalesce(effective_from,observed_on)<? and coalesce(end_exclusive,'9999')>?""",(p,stop,start)).fetchone():continue
            event=managed_roster.add_event(db,c,p,status,start,observed,[evidence],reason,end_exclusive=stop,precision='BOUNDED_SENIOR_INTERVAL')
            require(membership.classify(db,p,start)[0]=='resolved','ambiguous service')
            events.append(dict(event=event,club=c,pid=p,start=start,stop=stop))
    return dict(events=events,external=out)

def intake(db,ctx,p,run):
    import mac_daily as m,mac_coverage as cover
    from squad_pipeline.workload.gaps import scan
    from types import SimpleNamespace
    F=ctx.root
    pack=m.read(F/'intake.json')
    require(key(pack)==p['intake'],'intake digest')
    items={};records=[]
    for r in pack['records']:
        h=r['sha256'];path=F/'objects'/h
        if not path.exists():path.hardlink_to(m.W/'inputs/objects'/h)
        b=path.read_bytes()
        require(m.digest(b)==h and r['status']=='SUCCESS' and instant(r['response_timestamp'])<=run.until,'capture')
        records.append(dict(r,path='objects/'+h,asset=m.TAG))
        items[h]=(r,b.decode())
    ctx.objects.capture(records,F)
    calendar={};national=[]
    for kind,subject,stamp,start,stop,h,rows,ok in list(db.execute("""select * from wl_scan where stamp=(select max(stamp) from wl_scan where kind='club')""")):
        if h not in items or start>run.start or stop<run.end:continue
        scan(db,kind,subject,run,h,json.loads(rows),bool(ok))
        if kind=='club':calendar[subject]=h
        else:national.append([subject,h])
    require(len(calendar)==len(run.clubs),'directory coverage')
    live=SimpleNamespace(directory=calendar,national=national,health={},calendar=calendar,client=SimpleNamespace(calls=0))
    accepted=[fixture(db,items,x) for x in pack['fixtures']]
    frozen=pack['frozen'];objects=F/'objects'
    report=service(db,run,cover.profiles(db,objects),frozen)
    plan=cover.plan(db,run,objects)
    report['bounded']=cover.accept(db,plan)
    report['absences']=cover.absences(db,run,objects,objects,[x[:3] for x in frozen['priority']])
    report['fixtures']=accepted
    m.write(F/'service.json',report)
    m.write(F/'hits.json',{x['url']:x['sha256'] for x in records})
    result=m.execute_phase(db,run,live,((x,(F/x['path']).read_bytes()) for x in records),m.now,1,atomic=True)
    result.update(reuse_count=len(records),resumed=0,response_bytes=0,budget_exhausted=False)
    return dict(phase=result,captures=records)
