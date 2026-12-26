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
