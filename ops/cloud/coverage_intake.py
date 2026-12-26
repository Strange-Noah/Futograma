"""Cross-provider observations and bounded service from held production evidence."""
from datetime import date,timedelta
import json,re
from squad_pipeline import managed_roster
from squad_pipeline.workload import sources as S,instant,key,membership
from squad_pipeline.workload.resolve import Registry

def require(test,reason):
    if not test:raise ValueError(reason)

def duty(db,run,items,request):
    """Owner-authorized review of club duty reports. Only observed national match days."""
    import html
    p,c=request['player'],request['club']
    native=str(request['native'])
    reg=Registry(db,{})
    require(c in run.clubs and reg.ids.get(('FotMob',native))=={p},'stable identity')
    rec,raw=items[request['profile']]
    d=S.payload(raw)
    require((rec['url']+'/').startswith('https://www.fotmob.com/players/'+native+'/') and str(d['id'])==native,'profile')
    name=db.execute('select display_name from players where player_id=?',(p,)).fetchone()[0]
    require(S.norm(d['name'])==S.norm(name),'profile name')
    proof=[]
    for k,loc in [('summary','locators'),('match','cross_check')]:
        r,raw=items[request['reports'][k]]
        require(r['url'].startswith('https://'+request['host']+'/') and r['http_status']==200,'origin')
        body=re.sub(r'\s+',' ',html.unescape(re.sub('<[^<>]+>',' ',re.sub(r'(?is)<(script|style).*?</\1>',' ',raw))))
        require(request[loc] and all(v and v in body for v in request[loc]),'report text')
        proof.append(dict(source=r,locators=request[loc]))
        if k=='summary':
            summary=body.lower()
            require(name.lower() in summary,'subject')
    observed=max(x['source']['response_timestamp'] for x in proof)[:10]
    events=[]
    for mid in request['matches']:
        row=db.execute("""select madrid_date,minutes,b.duration_minutes,b.metadata_json,f.display_name,g.display_name
          from international_appearances a join international_matches b using(match_id)
          join football_teams f on f.team_key in (home_team_key,away_team_key) and f.team_key<>a.represented_team_key
          join football_teams g on g.team_key in (home_team_key,away_team_key) and g.team_key=a.represented_team_key
          where match_id=? and player_id=? and match_state='FINISHED' and f.level='SENIOR' and g.level='SENIOR'""",(mid,p)).fetchone()
        day,n,duration,meta,opp,side=row
        require(run.start<=day<=observed<=run.end and n==duration and n in (90,120),'duration')
        require(json.loads(meta)['competition']==request['competition'] and
            all(x.lower() in summary for x in (side,opp,request['competition'])),'opponents')
        moves=[x for x in d['transfers'] if x['transferDate']<=day and not x.get('isRumour')]
        move=max(moves,key=lambda x:x['transferDate'])
        require(move['toClubId']==c and move['onLoan'] is False and not move.get('hasUncertainData')
                and sum(x['transferDate']==move['transferDate'] for x in moves)==1,'transfer')
        require(not any(x.get('teamId')!=c and x['startDate'][:10]<=day<(x.get('endDate') or '9999')[:10]
                    for x in d['careerHistory']['careerItems']['senior']['teamEntries']),'other service')
        anchor=db.execute("""select event_id from club_management_events where club_id=? and player_id=? and status='FIRST_TEAM'
            and verification_status='VERIFIED' and coalesce(effective_from,observed_on)>? and observed_on<=?
            order by coalesce(effective_from,observed_on),event_id limit 1""",(c,p,day,observed)).fetchone()
        require(anchor and membership.classify(db,p,day)[0]=='insufficient','prior')
        stop=(date.fromisoformat(day)+timedelta(days=1)).isoformat()
        ev=managed_roster.add_event(db,c,p,'FIRST_TEAM',day,observed,
            proof+[dict(profile=rec,move=move,anchor=anchor[0],match=mid,minutes=n,side=side,opponent=opp)],
            'Reviewed club international duty summary and match report corroborate permanent transfer on match day only',
            end_exclusive=stop,precision='MATCH_DAY')
        require(membership.classify(db,p,day)[0]=='resolved','conflict')
        events.append([mid,p,n,ev])
    return events

def intake(db,ctx,p,run):
    import mac_daily as m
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
    report=dict(events=[e for request in pack["duty"] for e in duty(db,run,items,request)])
    m.write(F/'service.json',report)
    m.write(F/'hits.json',{x['url']:x['sha256'] for x in records})
    result=m.execute_phase(db,run,live,((x,(F/x['path']).read_bytes()) for x in records),m.now,1,atomic=True)
    result.update(reuse_count=len(records),resumed=0,response_bytes=0,budget_exhausted=False)
    return dict(phase=result,captures=records)
