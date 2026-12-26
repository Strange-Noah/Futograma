"""Bounded senior intervals from evidence shared by incremental and replay runs."""
from .. import managed_roster
from . import membership,dump
from .repository import group as membership_group
import json


def extend(db,run,profiles):
    if not profiles:return []
    from .scope import opportunities
    required={"verified_baseline_membership","official_membership","club_management_events","periods"}
    if not required.issubset({x[0] for x in db.execute("SELECT name FROM sqlite_master")}):return []
    dates=set()
    for mid,pid in (json.loads(x[0]) for x in db.execute("select subject from wl_gap where reason='match_day' and state='OPEN'")):
        for d, in db.execute("SELECT madrid_date FROM international_matches WHERE match_id=?",(mid,)):
            dates.add((pid,d))
    for _,_,_,_,_,games,_,_,_,ex,_ in opportunities(db,run):
        dates.update((int(pid),games[mid]) for mid,pid,k,n in ex if n and k=="pending" and mid in games)
    result=[]
    for pid in sorted({p for p,d in dates}):
        if pid not in profiles:continue
        try:
            with membership_group(db):
                accepted=service(db,run,profiles,[(p,d) for p,d in dates if p==pid])
            result.extend(accepted)
        except (KeyError,TypeError,ValueError,IndexError):
            continue
    return result


def require(ok,reason):
    if not ok:raise ValueError(reason)

def service(db,run,profiles,pending):
    events=[]
    for p in sorted({p for p,d in pending} & profiles.keys()):
        data,proof=profiles[p];observed=proof['acquired'][:10]
        require(observed<=run.end,'future evidence')
        require(not data.get('isCoach') and data.get('gender') in (None,'male','Male') and str(data['id'])==proof['url'].split('/')[4],'profile')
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
                    if db.execute("SELECT 1 FROM club_management_events WHERE player_id=? AND verification_status='VERIFIED' AND coalesce(effective_from,observed_on)<? AND coalesce(end_exclusive,'9999')>?",(p,stop,start)).fetchone():continue
                    db.execute("INSERT OR IGNORE INTO wl_external_service VALUES(?,?,?,?,?)",(p,c,start,stop,dump(evidence)))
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
                if len(birth)!=10:continue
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
    return events


def development_day(db,scope,club,pid,game,profile,card,story,routes):
    """Corroborate senior service on a specific day without promoting a youth cohort."""
    from datetime import date,datetime,timedelta
    import re
    from . import instant,key
    from .sources import norm,article
    from .resolve import score
    data,source=profile
    native=str(data['id'])
    c,day,mid=club['club_id'],game['local_date'],game['match_id']
    name=data['name']
    require(source['url'].split('/')[4]==native and not data.get('isCoach'),'native')
    observed=min(source['acquired'][:10],card[0]['acquired_at'][:10],story[0]['acquired_at'][:10])
    require(scope.start<=day<=observed<=scope.end and game['match_state']=='COMPLETED','day')
    require(membership.classify(db,pid,day)[0]=='insufficient','prior')
    require(not db.execute("""select 1 from club_management_events where player_id=? and verification_status='VERIFIED'
        and coalesce(effective_from,observed_on)<=? and (end_exclusive is null or end_exclusive>?)""",(pid,day,day)).fetchone(),'term')
    require(not db.execute("select 1 from wl_gap where state='OPEN' and id=?",
        (key('identity_review',[mid,c,pid]),)).fetchone(),'identity_hold')
    start=scope.start[:4]
    text=card[1]
    first,team,kind=text.split(' | ')[:3]
    require(norm(first)==norm(name) and norm(team)==norm('FC '+club['name']) and kind=='Player Profile','card')
    born=date.fromisoformat(data['birthDate']['utcTime'][:10])
    info=re.search(r'Shirt number (\d+) [^|]{1,55}Stats season '+start+'/'+str(int(start)+1)+r'.{0,130}?Nationality [^|]{1,45}?(\d\d\.\d\d\.\d{4})',text)
    require(info and info[2]==born.strftime('%d.%m.%Y'),'card_dob')
    shirt=info[1]
    require(not data.get('transfers'),'movement_review')
    current=[t for t in data['careerHistory']['careerItems']['senior']['teamEntries']
        if t['startDate'][:10]<=day<(t.get('endDate') or '9999')[:10]]
    require(any(t.get('teamId')==c for t in current) and all(t.get('teamGender')=='male' and
        t.get('hasUncertainData') is False and str(t.get('participantId'))==native and
        (t['teamId']==c or norm(t['team']) in {norm(club['name']+s) for s in (' II',' U19',' U21',' U23')})
        for t in current),'service_overlap')
    report,body,published=story
    require(scope.start<=published<=observed and norm(name) in norm(body.split('|')[0]) and
            norm(club['sky_slug']) in norm(body.split('|')[0]),'subject')
    contract=re.search(r'\b(?:signing a professional contract|signed a contract extension)[^.]{0,110}?until (?:\d+ )?(\w+) (\d{4})',body,re.I)
    require(contract and int(contract[2])>int(day[:4]) and re.search(r'first[- ]team',body,re.I),'development')
    first_day=published
    # A retrospective can identify an earlier exact renewal date.
    dated=re.search(r'\b(January|February|March|April|May|June|July|August|September|October|November|December)\b'
                    r'[^0-9]{0,85}signed a contract extension on the (\w+) of the month',body)
    if dated:
        words='first second third fourth fifth sixth seventh eighth ninth tenth'.split()
        if dated[2] in words:
            first_day=date(int(published[:4]),datetime.strptime(dated[1],'%B').month,words.index(dated[2])+1).isoformat()
            require(first_day<=published,'publication')
    require(first_day<=day,'undated_contract')
    side=int(game['away_id']==c)
    require(c in (game['home_id'],game['away_id']) and score(game['result']),'side')
    claims=[]
    for uid,payload in db.execute("""select b.claim,f.payload from wl_binding b join wl_claim f on f.id=b.claim
        where b.mid=? and b.domain='CLUB' and b.source='FotMob'
        and not exists(select 1 from wl_superseded where old=b.claim)""",(mid,)):
        f=json.loads(payload)
        if f.get('personal') or not f.get('final') or not routes.admissible(dict(f,claim=uid)):continue
        if instant(f['kickoff'])!=instant(game['kickoff']) or score(f['score'])!=score(game['result']):continue
        if str(f['comp'])!=str(game['competition_id']) or str(f['ids'][side])!=str(c):continue
        actors=[(i,r) for i,rows in enumerate(f['sides']) for r in rows if str(r.get('native'))==native]
        if not actors:continue
        require(len(actors)==1 and actors[0][0]==side and str(actors[0][1]['shirt'])==shirt
            and norm(actors[0][1]['name'])==norm(name),'actor')
        claims.append(uid)
    require(claims,'match_link')
    stop=(date.fromisoformat(day)+timedelta(days=1)).isoformat()
    proof=[dict(source=card[0],locator=info.span(),birth=born.isoformat(),shirt=shirt),
           dict(source=report,locator=contract.span(),published=published,confirmed_by=first_day),
           dict(profile=source,senior=current,native=native,match=mid,sheets=sorted(claims))]
    managed_roster.add_event(db,c,pid,'CLUB_MANAGED_DEVELOPMENT',day,max(observed,published),proof,
        'Senior league card, professional development terms and dated senior service',end_exclusive=stop,precision='MATCH_DAY')
    require(membership.classify(db,pid,day)[0]=='resolved','ambiguous')
