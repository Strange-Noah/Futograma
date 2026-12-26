"""Reversible, single fixture correction. Keep both raw identities and all sources."""
from collections import Counter
import json
from . import key,dump,repository,instant
from .documents import academy
from .sources import sky,norm
from .resolve import score
from .bounded import require

RETIRED='SUPERSEDED_DUPLICATE'


def pair(db,mid,c,p):
    return db.execute('select * from player_match_minutes where match_id=? and club_id=? and player_id=?',(mid,c,p)).fetchone()


def resolve_overlap(flow,g,c,local,native,profile,registration):
    db=flow.db
    mid=g['match_id'];side=int(g['away_id']==c)
    keep,extra=pair(db,mid,c,local),pair(db,mid,c,native)
    require(not any(db.execute("select 1 from wl_gap where id=? and state='OPEN'",(key('identity_review',[mid,c,p]),)).fetchone()
                    for p in [local,native]),'identity_hold')
    require(keep['participation_status']==extra['participation_status']=='STARTER' and
            keep['minutes']==extra['minutes'] and keep['minutes'] and extra['method']=='reported','actor_state')
    left=json.loads(keep['evidence_json'])['evidence']
    right=json.loads(extra['evidence_json'])['claims']
    require(len(left)==len(right)==1,'sources')
    ref=left[0]
    require(ref['provider']=='Sky' and ref['player_id']==local and ref['status']=='STARTER'
            and ref['exit']==keep['minutes'] and ref['entry'] is None,'legacy')
    require(db.execute('select 1 from validation_player_aliases where provider_key=? and player_id=?',
                       (ref['provider_key'],local)).fetchone(),'alias')
    require(db.execute("select 1 from validation_player_aliases where provider_key like ? and player_id=?",
                       ('pl-registered:'+str(c)+':%',local)).fetchone(),'register')
    link=ref['source']['url']
    require(link in flow.bodies and link not in flow.live.routes.network,'original')
    rec,raw=flow.bodies[link]
    old=sky(raw,link,{})
    payload=db.execute("""select payload from wl_binding join wl_claim on id=claim where claim=? and mid=?
        and domain='CLUB' and source='FotMob' and not exists(select 1 from wl_superseded where old=claim)""",(right[0],mid)).fetchone()
    require(payload,'claim')
    f=json.loads(payload[0])
    require(flow.live.routes.admissible(dict(f,claim=right[0])) and not f.get('personal') and str(f['ids'][side])==str(c),'route')
    require([norm(x) for x in f['names']]==[norm(x) for x in old['names']],'teams')
    rows=[]
    for obj in [old,f]:
        require(obj['final'] and str(obj['comp'])==str(g['competition_id']) and instant(obj['kickoff'])==instant(g['kickoff'])
                and score(obj['score'])==score(g['result']) and score(g['result']),'fixture')
        team=obj['sides'][side]
        start=[r for r in team if r['role']=='starters']
        require(len(start)==len(set(r['shirt'] for r in start))==11,'lineup')
        actor,=[r for r in start if str(r['shirt'])==str(ref['shirt'])]
        require(not actor['issues'] and not flow.live.routes.protected(dict(obj,source={'url':link}) if obj is old else f,actor),'held')
        rows.append(actor)
    a,b=rows
    require(norm(a['name'])==norm(b['name'])==norm(profile[0]['name'])==norm(flow.names[native])
            and str(b['native'])==str(profile[0]['id']) and b['reported']==extra['minutes'],'binding')
    require(len(a['events'])==len(b['events'])==1 and list(a['events'][0])==b['events'][0]
            and b['events'][0][0]=='out' and ref['exit']<=b['events'][0][1]<=ref['exit']+1,'boundary')
    require(Counter((x['shirt'],n) for x in old['sides'][side] for k,n in x['events'] if k=='in')==
            Counter((x['shirt'],n) for x in f['sides'][side] for k,n in x['events'] if k=='in'),'substitution')
    sheet=old['sides'][side]
    red=[(r['shirt'],n) for r in sheet for k,n in r['events'] if k=='red']
    require(old['duration']==90 and len(red)<=1 and all(0<n<=90 for _,n in red),'clock')
    starters,total=db.execute("select sum(participation_status='STARTER'),sum(minutes) from player_match_minutes where match_id=? and club_id=?",(mid,c)).fetchone()
    require(starters==12 and total-extra['minutes']==990-sum(90-n for _,n in red),'checksum')
    proof=dict(survivor=local,legacy=link,legacy_digest=rec['sha256'],native=right[0],register=registration,
               profile=profile[1],events=b['events'],red=red,prior_total=total)
    before=dump(dict(extra))
    after=dump(dict(status=RETIRED,revision=extra['revision']+1,evidence=proof))
    db.execute('insert into validation_fact_revisions values(?,?,?,?,?,?,?,?)',
               (key(before,after),c,mid,native,g['local_date'],RETIRED,before,after))
    db.execute('delete from player_match_minutes where club_id=? and match_id=? and player_id=?',(c,mid,native))
    require(retired(db,c,mid,native)==json.loads(before),'retirement')


def retired(db,c,m,p):
    if not db.execute("select 1 from sqlite_master where type='table' and name='validation_fact_revisions'").fetchone():return None
    rows=list(db.execute("""select revision_id,before_json,after_json from validation_fact_revisions
             where club_id=? and match_id=? and player_id=? and reason=?""",(c,m,p,RETIRED)))
    if not rows:return None
    (rid,before,after),=rows
    old,new=json.loads(before),json.loads(after)
    require(key(before,after)==rid and new['revision']==old['revision']+1 and new['status']==RETIRED,'revision')
    require([old[x] for x in ('club_id','match_id','player_id')]==[c,m,p],'key')
    proof=new['evidence']
    keep=proof['survivor']
    require(keep!=p and not pair(db,m,c,p) and proof['native'] in json.loads(old['evidence_json'])['claims'],'duplicate')
    sibling=db.execute("select participation_status,minutes,evidence_json from player_match_minutes where match_id=? and club_id=? and player_id=?",(m,c,keep)).fetchone()
    if proof.get('kind')=='dated_register':
        require(sibling and list(sibling[:2])==[old['participation_status'],old['minutes']] and
                json.loads(sibling[2])['evidence'][0]['source']['sha256']==proof['legacy_digest'],'registered_survivor')
        require(db.execute("select 1 from wl_binding where mid=? and claim=? and source='FotMob'",(m,proof['native'])).fetchone(),'binding')
        return old
    require(sibling and sibling[0]==old['participation_status']=='STARTER' and sibling[1]==old['minutes'] and
            json.loads(sibling[2])['evidence'][0]['source']['url']==proof['legacy'],'survivor')
    require(db.execute("select 1 from wl_binding where mid=? and claim=? and source='FotMob'",(m,proof['native'])).fetchone(),'binding')
    require(db.execute("select 1 from wl_response where digest=? and url=?",(proof['legacy_digest'],proof['legacy'])).fetchone(),'original')
    return old


def revisions(db):
    if not db.execute("select 1 from sqlite_master where type='table' and name='validation_fact_revisions'").fetchone():return
    for c,m,p in db.execute("select club_id,match_id,player_id from validation_fact_revisions where reason=?",(RETIRED,)):
        retired(db,c,m,p)
        yield dump(['CLUB',m,str(c),str(p)]),[RETIRED,None]


def overlaps(flow,profiles,natives,games,reasons):
    db=flow.db
    from .peer import registered_peer
    for m,c,p in list(db.execute('''select match_id,club_id,player_id from player_match_minutes
          where participation_status in ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE','APPEARED')''')):
        if p not in profiles or m not in games or c not in flow.clubs or natives[p]!={str(profiles[p][0]['id'])}:continue
        if not getattr(flow,'homonyms',None):flow.homonyms=Counter(norm(x) for x in flow.names.values())
        if flow.homonyms[norm(flow.names[p])]!=2:continue
        try:
            with repository.group(db):
                if registered_peer(flow,games[m],c,p,profiles[p]):reasons['duplicate_revision']+=1
        except (TypeError,KeyError,ValueError,IndexError,AttributeError) as exc:reasons['register:'+str(exc)[:35]]+=1
    for m,c, in list(db.execute("""select match_id,club_id from player_match_minutes where participation_status='STARTER'
            group by match_id,club_id having count(*)>11""")):
        if m not in games or c not in flow.clubs or not flow.scope.start<=games[m]['local_date']<=flow.scope.end:continue
        players=[p for p, in db.execute("select player_id from player_match_minutes where match_id=? and club_id=? and participation_status='STARTER'",(m,c))]
        for native in players:
            if native not in profiles or natives[native]!={str(profiles[native][0]['id'])}:continue
            words=flow.names[native].split()
            candidates=[p for p in players if p!=native and norm(flow.names[p].split()[0])==norm(words[0]) and norm(flow.names[p].split()[-1])==norm(words[-1])]
            if len(candidates)!=1:continue
            local=candidates[0]
            flow.disputed.update([(m,c,native),(m,c,local)])
            for u,(rec,b) in flow.bodies.items():
                if not u.startswith('https://www.premierleague.com/en/news/') or 'squad-list' not in u:continue
                reg=academy(b,flow.clubs[c]['name'],flow.names[local],games[m]['local_date'])
                if not reg:continue
                try:
                    with repository.group(db):resolve_overlap(flow,games[m],c,local,native,profiles[native],dict(reg,source=rec))
                    flow.disputed.discard((m,c,local))
                    reasons['duplicate_revision']+=1
                    break
                except (ValueError,KeyError,TypeError,IndexError,AttributeError) as exc:reasons['duplicate:'+str(exc)[:35]]+=1
