"""Day-specific, documented membership of another club before a transfer."""
from .visibility import visible
from . import key,dump,instant,repository
from .sources import norm
from .membership import classify
import json

PARSER='prior_club/1'


def relation(data,c,day,observed):
    # A missing interval, a loan gap or an estimated date cannot prove this.
    spells=data['careerHistory']['careerItems']['senior']['teamEntries']
    previous=[x for x in spells if x['startDate'][:10]<=day<(x.get('endDate') or '9999')[:10]]
    if len(previous)!=1:return
    old=previous[0]
    end=(old.get('endDate') or '')[:10]
    if not day<end<=observed or not old['teamId'] or old['teamId']==c:return
    new=[x for x in spells if x['teamId']==c and x['startDate'][:10]==end]
    if len(new)!=1:return
    if any(x.get('hasUncertainData') is not False or x['teamGender']!='male' or
           x['participantId']!=data['id'] for x in (old,new[0])):return
    changes=[x for x in data.get('transfers') or [] if not x.get('isRumour')
             and day<x.get('transferDate','')<=end]
    if len(changes)!=1:return
    move=changes[0]
    if move.get('onLoan') is not False or move.get('hasUncertainData') or move.get('playerId',data['id'])!=data['id']:return
    if (move['fromClubId'],move['toClubId'],move['transferDate'])!=(old['teamId'],c,end):return
    return dict(previous=old,registration=new[0],transfer=move)


def observe(flow,g,c,p,ids,profile):
    if not profile:return
    data,r=profile
    day=g['local_date'];m=g['match_id']
    if ids!={str(data['id'])} or norm(data['name'])!=norm(flow.names[p]) or not data['name']:return
    if not flow.scope.start<=day<=flow.scope.end or not visible(flow.scope,r.get('acquired_at')):return
    if r['url'] in flow.live.routes.held or g['match_state']!='COMPLETED':return
    fact=repository.fact(flow.db,'CLUB',m,c,p)
    if not fact or fact['participation_status']!='NOT_IN_MATCHDAY_SQUAD' or fact['minutes']!=0:return
    if flow.db.execute('select 1 from squad_observations where club_id=? and match_id=? and player_id=?',(c,m,p)).fetchone():return
    if flow.db.execute("select 1 from wl_gap where state='OPEN' and id=?",(key('identity_review',[m,c,p]),)).fetchone():return
    result=relation(data,c,day,r['acquired_at'][:10])
    if not result:return
    state,proof=classify(flow.db,p,day)
    if state=='date_conflict' or state=='resolved' and any(t!=str(result['previous']['teamId'])
            and status=='managed' for t,(status,_) in proof.items()):return
    target=[c,m,p,day]
    uid=repository.record(flow.db,r,PARSER+'/'+m,dict(target=target,native=data['id'],**result))
    return flow.db.execute('insert or ignore into wl_observed values(?,?,?,?,?)',
        (r['url'],r['sha256'],PARSER,key(target),uid)).rowcount


def status(db,c,m,p,day,state):
    if state!='pending':return state
    if not db.execute("select 1 from sqlite_master where name='wl_observed'").fetchone():return state
    target=[int(c),m,int(p),day]
    evidence=[]
    for (raw,) in db.execute("""select f.payload from wl_observed a join wl_claim f on f.id=a.detail
        join wl_response r on r.id=f.response and r.digest=a.digest and r.url=a.url
        where a.parser=? and a.dependency=? and not exists(select 1 from wl_superseded where old=f.id)""",(PARSER,key(target))):
        x=json.loads(raw)
        if x['target']==target:evidence.append(x['previous']['teamId'])
    if len(set(evidence))!=1:return state
    result,proof=classify(db,int(p),day)
    if result=='date_conflict' or any(t!=str(evidence[0]) and st=='managed' for t,(st,_) in proof.items()):return state
    return 'outside'
