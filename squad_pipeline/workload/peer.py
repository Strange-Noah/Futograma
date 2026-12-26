"""One fixture, one confirmed peer. Keep both identities and the original fact."""
from datetime import date
import json,re
from . import key,dump,repository,instant,membership
from .bounded import require
from .documents import academy
from .duplicate import pair
from .sources import sky,norm,article
from .resolve import score

REASON='CONFIRMED_QUARANTINED_PEER'


def card(flow,data,club,day,shirt):
    year=int(day[:4])-(day[5:7]<'07')
    season=f'{year}/{str(year+1)[-2:]}'
    birth=date.fromisoformat(data['birthDate']['utcTime'][:10])
    hits=[]
    for url,(r,raw) in flow.bodies.items():
        found=re.fullmatch(r'https://www.uefa.com/uefachampionsleague/clubs/players/(\d+)--[a-z0-9-]+/',url)
        if not found or not day<=r['acquired_at'][:10]<=flow.scope.end:continue
        text=article(raw)
        if not text.startswith(data['name']+' | '+club+' | UEFA Champions League '+season+' |'):continue
        if ('Club number '+shirt+' ' not in text or
                f'Date of birth {birth.day}/{birth.month}/{birth.year} ' not in text):continue
        if url not in raw:continue
        hits.append(dict(source=r,uefa=found[1],birth=str(birth),shirt=shirt))
    require(len(hits)==1,'official_card')
    return hits[0]


def event_list(sheet,side):
    return sorted((str(x['shirt']),event,n) for x in sheet['sides'][side]
                  for event,n in x['events'] if event in ('in','out','red'))


def role(row,status,n,shirt):
    if str(row['shirt'])!=shirt or row['issues'] or row['events']:return False
    if status=='STARTER':return n==90 and row['role']=='starters'
    return status=='UNUSED_SUBSTITUTE' and n==0 and row['role']=='bench'


def confirm(flow,g,c,p,profile,hold):
    db=flow.db
    data,source=profile
    m=g['match_id'];day=g['local_date']
    require(g['match_state']=='COMPLETED' and c in (g['home_id'],g['away_id']) and
            day<=source['acquired_at'][:10]<=flow.scope.end and not pair(db,m,c,p),'fixture')
    side=int(c==g['away_id'])
    native,=db.execute("select provider_match_id from canonical_fixture_sources where domain='CLUB' and match_id=? and provider='FotMob'",(m,))
    entries=[x for x in data['recentMatches']+(data.get('initialMatchesPage') or {}).get('matches',[]) if str(x['id'])==native[0]]
    require(entries and norm(data['name'])==norm(flow.names[p]),'profile')
    words=data['name'].split()
    candidates=[r for r in db.execute("""select a.*,s.source_name,s.shirt_number,s.json_path from player_match_minutes a
         join squad_observations s using(match_id,club_id,player_id)
         where a.club_id=? and a.match_id=? and a.player_id<>?""",(c,m,p))
         if norm(flow.names[r['player_id']].split()[0])==norm(words[0]) and norm(flow.names[r['player_id']].split()[-1])==norm(words[-1])]
    keep,=candidates
    local=keep['player_id'];shirt=str(keep['shirt_number'])
    status,n=keep['participation_status'],keep['minutes']
    require(not db.execute("select 1 from wl_gap where state='OPEN' and id=?",(key('identity_review',[m,c,local]),)).fetchone(),'local_hold')
    for x in entries:
        require(x['teamId']==c and x['opponentTeamId']==g['home_id' if side else 'away_id']
              and x['isHomeTeam']==(not side) and instant(x['matchDate']['utcTime'])==instant(g['kickoff'])
              and str(x['leagueId'])==str(g['competition_id']) and f"{x['homeScore']}-{x['awayScore']}"==score(g['result'])
              and x['minutesPlayed']==n and x['playedInMatch']==(n>0) and x['onBench']==(n==0),'history')
    ref,=json.loads(keep['evidence_json'])['evidence']
    link=ref['source']['url']
    require(ref['provider']=='Sky' and ref['player_id']==local and ref['status']==status and
            ref['shirt']==shirt and ref['entry'] is None and ref['exit'] is None and
            keep['json_path']==ref['json_path'] and ref['provider_key']=='sky:'+str(c)+':'+norm(keep['source_name']),'legacy')
    aliases=dict(db.execute('select provider_key,identity_json from validation_player_aliases where player_id=?',(local,)))
    registered,=[k for k in aliases if k.startswith('pl-registered:'+str(c)+':')]
    require(flow.names[local] in json.loads(aliases[registered])['names'] and
            keep['source_name'] in json.loads(aliases[ref['provider_key']])['names'],'aliases')
    club=flow.clubs[c]['name']
    register,=[dict(source=r,registration=claim) for url,(r,b) in flow.bodies.items()
               if url.startswith('https://www.premierleague.com/en/news/') and 'squad-list' in url
               and (claim:=academy(b,club,flow.names[local],day)) and claim['legal']==flow.names[local]]
    uefa=card(flow,data,club,day,shirt)
    require(link in flow.bodies and link not in flow.live.routes.network,'sheet')
    rec,raw=flow.bodies[link]
    old=sky(raw,link,{})
    require(old['duration']==90 and old['final'] and str(old['comp'])==str(g['competition_id'])
            and instant(old['kickoff'])==instant(g['kickoff']) and score(old['score'])==score(g['result'])
            and norm(old['names'][side])==norm(club),'sheet_match')
    for rows in old['sides']:require(sum(x['role']=='starters' for x in rows)==11,'starters')
    actor,=[x for x in old['sides'][side] if str(x['shirt'])==shirt or norm(x['name'])==norm(data['name'])]
    require(norm(actor['name'])==norm(data['name']) and role(actor,status,n,shirt)
            and not flow.live.routes.protected(dict(source=rec),actor),'sheet_actor')
    changes=event_list(old,side)
    require(sum(e=='in' for _,e,_ in changes)==sum(e=='out' for _,e,_ in changes),'substitutions')
    personal=[];other=[]
    for uid,body in db.execute("""select claim,payload from wl_binding join wl_claim on claim=id where domain='CLUB'
           and mid=? and source='FotMob' and not exists(select 1 from wl_superseded where old=claim) order by claim""",(m,)):
        f=json.loads(body)
        if str(f['native'])!=native[0] or not flow.live.routes.admissible(dict(f,claim=uid)):continue
        target=[x for x in f['sides'][side] if str(x['native'])==str(data['id'])]
        if not target:continue
        r,=target
        require(not flow.live.routes.protected(f,r) and not r['issues'] and f['final'] and str(f['ids'][side])==str(c)
                and str(f['comp'])==str(g['competition_id']) and instant(f['kickoff'])==instant(g['kickoff'])
                and score(f['score'])==score(g['result']) and norm(r['name'])==norm(data['name']),'binding')
        if f.get('personal'):
            require(r['reported']==n,'minutes')
            if f['source']['sha256']==source['sha256']:personal.append(uid)
        else:
            require(role(r,status,n,shirt) and event_list(f,side)==changes,'second_sheet')
            other.append(uid)
    require(personal and (n or other),'independent_actor')
    proof=dict(survivor=local,profile=source,uefa=uefa,registration=register,legacy=rec,aliases=[registered,ref['provider_key']],
               personal=personal,other=other,events=changes,shirt=shirt,status=status,minutes=n,provider=data['id'],name=data['name'])
    if membership.classify(db,local,day)[0]=='insufficient':
        from .service_day import accept
        accept(db,flow.scope,local,c,day,m,[dict(register,match=m),uefa,dict(source=rec),dict(source=source)])
    require(membership.classify(db,local,day)[0]=='resolved' and membership.classify(db,local,day)[1][str(c)][0]=='managed','management')
    before=dump(dict(hold))
    after=dump(dict(status='CLOSED',evidence=proof))
    db.execute("insert into validation_fact_revisions values(?,?,?,?,?,?,?,?)",
               (key(before,after),c,m,p,day,REASON,before,after))
    for uid in [hold['id'],key('field',['CLUB',m,c,p,'management'])]:
        db.execute("update wl_gap set state='CLOSED',last_seen=? where id=?",(flow.scope.stamp,uid))


def review(flow,profiles,natives,games,reasons):
    for hold in list(flow.db.execute("select * from wl_gap where kind='identity_review' and reason='overlapping_team_identity' and state='OPEN'")):
        m,c,p=json.loads(hold['subject'])
        if c not in flow.clubs or m not in games or p not in profiles or natives[p]!={str(profiles[p][0]['id'])}:continue
        if not flow.scope.start<=games[m]['local_date']<=flow.scope.end:continue
        try:
            with repository.group(flow.db):confirm(flow,games[m],c,p,profiles[p],hold)
            reasons['duplicate_revision']+=1
        except (TypeError,KeyError,ValueError,IndexError,AttributeError) as exc:reasons['peer:'+str(exc)[:38]]+=1


def confirmed(db,c,m,p,items):
    if not db.execute("select 1 from sqlite_master where name='validation_fact_revisions'").fetchone():return False
    rows=list(db.execute("select revision_id,before_json,after_json from validation_fact_revisions where club_id=? and match_id=? and player_id=? and reason=?",(c,m,p,REASON)))
    if not rows:return False
    (uid,before,after),=rows
    data=json.loads(after)['evidence']
    require(uid==key(before,after) and json.loads(before)['id']==key('identity_review',[m,c,p]),'peer_integrity')
    keep=pair(db,m,c,data['survivor'])
    require(keep and keep['minutes']==data['minutes'] and keep['participation_status']==data['status'],'peer_change')
    for team,f,r,_ in items:
        require(team==c and norm(r['name'])==norm(data['name']) and
                (f['provider']!='FotMob' or str(r['native'])==str(data['provider'])) and
                (r.get('reported') in (None,data['minutes'])) and not r['issues'] and not r['events'],'peer_conflict')
        if f.get('personal'):require(r['reported']==data['minutes'],'peer_minutes')
        else:require(role(r,data['status'],data['minutes'],data['shirt']),'peer_role')
    return True
