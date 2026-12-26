"""Cross-provider observations and bounded service from held production evidence."""
from datetime import date,timedelta
import json,re
from squad_pipeline import managed_roster
from squad_pipeline.workload import sources as S,instant,key,membership
from squad_pipeline.workload.resolve import Registry,score

def require(test,reason):
    if not test:raise ValueError(reason)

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
    report=dict(events=[e for request in pack["absences"] for e in absence(db,run,items,request)])
    m.write(F/'service.json',report)
    m.write(F/'hits.json',{x['url']:x['sha256'] for x in records})
    result=m.execute_phase(db,run,live,((x,(F/x['path']).read_bytes()) for x in records),m.now,1,atomic=True)
    result.update(reuse_count=len(records),resumed=0,response_bytes=0,budget_exhausted=False)
    return dict(phase=result,captures=records)

def absence(db,run,items,request):
    """Positive unavailability and a bound, completed teamsheet, never inferred from totals."""
    from squad_pipeline.workload.repository import record,apply
    import html
    p,c=request['player'],request['club']
    native=str(request['native'])
    reg=Registry(db,{})
    require(c in run.clubs and reg.ids.get(('FotMob',native))=={p},'identity')
    r,raw=items[request['source']]
    require(r['url'].startswith('https://www.bundesliga.com/en/bundesliga/') and r['http_status']==200,'origin')
    body=re.sub(r'\s+',' ',html.unescape(re.sub('<[^<>]+>',' ',re.sub(r'(?is)<(script|style).*?</\1>',' ',raw))))
    require(request['locators'] and all(t and t in body for t in request['locators']),'reviewed passage')
    matches=request['matches']
    if request.get('span'):
        first,last,total=request['span']
        series=[mid for mid, in db.execute("""SELECT match_id FROM matches WHERE local_date>? AND local_date<?
            AND (home_id=? OR away_id=?) AND match_state='COMPLETED'""",(first,last,c,c))]
        require(len(series)==total and set(matches)<=set(series),'series')
        for mid in set(series)-set(matches):
            require(db.execute("""SELECT 1 FROM player_match_minutes WHERE player_id=? AND club_id=? AND match_id=?
                AND participation_status='NOT_IN_MATCHDAY_SQUAD' AND minutes=0""",(p,c,mid)).fetchone(),'existing')
    else:require(len(matches)==1,'single match')
    result=[]
    for mid in matches:
        game=db.execute("select * from matches where match_id=? and match_state='COMPLETED'",(mid,)).fetchone()
        day=game['local_date']
        require(run.start<=day<=run.end and membership.classify(db,p,day)[0]=='resolved','date')
        require(not db.execute('select 1 from squad_observations where match_id=? and player_id=?',(mid,p)).fetchone(),'squad')
        require(not db.execute('select 1 from player_match_minutes where match_id=? and player_id=?',(mid,p)).fetchone(),'fact')
        sheets=[]
        for uid,raw in db.execute("""select c.id,c.payload from wl_binding b join wl_claim c on b.claim=c.id
              where b.mid=? and b.domain='CLUB' and b.source='FotMob' order by c.id""",(mid,)):
            f=json.loads(raw)
            require(all(str(row.get('native'))!=native for side in f['sides'] for row in side),'listed')
            if f.get('personal') or not f.get('final'):continue
            if (instant(f['kickoff'])!=instant(game['kickoff']) or score(f['score'])!=score(game['result'])
                or str(f['comp'])!=str(game['competition_id'])):continue
            if game['home_id']!=c and game['away_id']!=c:continue
            if str(c)!=str(f['ids'][int(game['away_id']==c)]):continue
            if len(f['sides'])==2 and all(sum(x['role']=='starters' for x in s)==11 and len(s)>11 for s in f['sides']):
                sheets.append(uid)
        require(sheets,'complete sheet')
        at=r['response_timestamp']
        rid=key(r['url'],r['sha256'],at)
        from squad_pipeline.workload import ENGINE
        import mac_daily as m
        db.execute('INSERT OR IGNORE INTO wl_response VALUES(?,?,?,?,?,?)',(rid,r['url'],r['sha256'],at,m.TAG,ENGINE))
        uid=record(db,dict(id=rid),'review/'+mid+'/'+native,dict(request=request,match=mid,source=rid,sheets=sheets))
        apply(db,'CLUB',mid,c,p,'NOT_IN_MATCHDAY_SQUAD',0,'explicit_unavailability',[uid],day,run.stamp)
        result.append([mid,p,uid])
    return result
