"""Dated club bulletins corroborated by identity-bound provider records."""
import base64
from datetime import datetime
import gzip
import hashlib
import json
import re

from squad_pipeline.identity_sources import next_data
from squad_pipeline.international_store import digest
from .historical_national_window import content
from .historical_workload import engine
from .historical_workload.identity import team
from .historical_uefa_sheet import require
from . import historical_national as nt
from . import historical_secondary as sec


def bulletin(db,cid,pid,profile,ref,language):
    withdrawn=set(engine.resume(db,'withdrawn-proofs') or [])
    text=json.loads(content(ref,withdrawn))
    require(ref['method']==text['method']=='PUBLIC_RENDERED_FACT_LINES_V1' and text['url']==ref['url']
            and all(re.fullmatch('L[1-9][0-9]*',line) and value for line,value in text['items']),'CLUB_LINES')
    values=[value for line,value in text['items']]
    parsed=datetime.strptime(values[0],'%d.%m.%Y' if language=='de' else '%d/%m/%Y')
    day=parsed.date().isoformat()
    require(re.fullmatch('https://fcbayern[.]com/'+language+parsed.strftime('/news/%Y/%m/')+'[a-z0-9-]+',ref['url'])
            and ref['observed'][:10]>=day and cid==9823,'CLUB_PUBLICATION')
    native=profile['task']['native']
    raw=gzip.decompress(base64.b64decode(profile['body'],validate=True))
    require(hashlib.sha256(raw).hexdigest()==profile['sha256'] and profile['sha256'] not in withdrawn
            and profile['task']['player']==pid and profile['observed'][:10]>day and native.isdigit()
            and profile['url']=='https://www.fotmob.com/players/'+native,'CLUB_PROFILE')
    obj=next_data(raw.decode())['data']
    name=obj['name']
    require(str(obj['id'])==native and not obj.get('isCoach') and
            [tuple(x) for x in db.execute("""SELECT player_id,provider_player_id FROM verified_identity_links
             WHERE provider='FotMob' AND (player_id=? OR provider_player_id=?)""",(pid,native))]==[(pid,native)]
            and nt.identity(name,db.execute('SELECT player_id,display_name FROM players'),None)==pid,'CLUB_PERSON')
    career=obj['careerHistory']['careerItems']
    rows=career['senior']['teamEntries']
    require(all(r.get('startDate') and str(r['participantId'])==native and r.get('hasUncertainData') is False
                for r in rows),'CLUB_SPELL')
    return day,values[1:],name,rows,career


def before_departure(db,cid,pid,profile,ref,start,end,parties,calendars):
    """Only a proved transfer followed by uninterrupted tenure elsewhere.
    Check the transition date itself, both calendars and contrary club evidence.
    """
    from .historical_membership import senior_periods
    day,values,name,rows,_=bulletin(db,cid,pid,profile,ref,'en')
    require(start<day<end<=profile['observed'][:10],'TRANSFER_RANGE')
    previous,=[r for r in rows if r['teamId']==cid and (r.get('endDate') or '')[:10]==day]
    following,=[r for r in rows if r['teamId']!=cid and r['startDate'][:10]==day]
    require(values==[name+' is moving from FC Bayern to English Premier League club '+following['team']+'.']
          and not any(following.get(x) for x in ('isLoan','onLoan','transferType'))
          and (following.get('endDate') or '')[:10]>=end and int(following['appearances'])>0
          and any(p.effective_from<=start and p.end_exclusive==day for p in senior_periods(db,profile,cid,[start]))
          and not any(r['teamId']==cid and r is not previous and r['startDate'][:10]<end
                      and (r.get('endDate') or '9999')[:10]>=day for r in rows),'TRANSFER_UNPROVEN')
    require(not db.execute("""SELECT 1 FROM club_management_events WHERE player_id=? AND club_id=?
          AND verification_status='VERIFIED' AND coalesce(effective_from,observed_on)<?
          AND coalesce(end_exclusive,'9999')>? AND status IN
          ('FIRST_TEAM','FIRST_TEAM_INJURED','CLUB_MANAGED_DEVELOPMENT','LOAN_IN')""",(pid,cid,end,day)).fetchone(),
          'TRANSFER_CONFLICT')
    require(not db.execute("""SELECT 1 FROM player_match_minutes p JOIN matches m USING(match_id)
           WHERE p.club_id=? AND p.player_id=? AND m.local_date>=? AND m.local_date<?""",
           (cid,pid,day,end)).fetchone(),'TRANSFER_OBSERVATION')
    withdrawn=set(engine.resume(db,'withdrawn-proofs') or [])
    proof=[]
    for party in sorted(parties):
        pages=calendars[party+'/'+start]
        require(len(pages)==1,'TRANSFER_DIRECTORY')
        page,=pages
        require(team(page['label'])==party and page['year']==int(end[:4]) and
                page['url'] in nt.routes(page['label'],page['year']),'TRANSFER_TEAM')
        games=nt.season_rows(content(page,withdrawn),page['label'],page['year'],start,end)
        require(games and all(g[0]>day for g in games),'TRANSFER_FIXTURE')
        proof.append([party,page['sha256'],digest(games)])
    for h,a in db.execute("""SELECT h.display_name,a.display_name FROM international_matches m
           JOIN football_teams h ON h.team_key=m.home_team_key JOIN football_teams a ON a.team_key=m.away_team_key
           WHERE h.level='SENIOR' AND a.level='SENIOR' AND m.madrid_date BETWEEN ? AND ?""",(start,day)):
        require(not parties.intersection({team(h),team(a)}),'TRANSFER_DATABASE')
    return dict(player=pid,profile=profile['sha256'],scope='NO_FIXTURE_BEFORE_VERIFIED_TRANSFER',
                date=day,bulletin=ref['sha256'],calendars=proof,listings=[])


def reserve_entry(db,cid,pid,profile,ref,mid,ledger):
    """A reserve assignment is valid only on the day of this documented cap."""
    from .historical_membership import internal_spell,reserve_name
    day,values,name,rows,career=bulletin(db,cid,pid,profile,ref,'de')
    person,club,opposition,swap,end=values
    require(person==name and club=='FC Bayern Amateure' and end=='bis zum Schlusspfiff','RESERVE_REPORT')
    spells=[r for r in rows if r['startDate'][:10]<day<(r.get('endDate') or '')[:10]]
    senior,=[r for r in spells if r['teamId']==cid]
    other,=[r for r in spells if r['teamId']!=cid]
    require(internal_spell(senior,other,cid) and reserve_name(senior,other,cid) and int(other['appearances'])>0,
            'RESERVE_PAIR')
    country,=[r for r in career['national team']['teamEntries']
              if r['startDate'][:10]<=day<(r.get('endDate') or '')[:10] and int(r['appearances'])==1]
    sides,duration=sec.national_panels(db,mid,ledger,content(ledger,set(engine.resume(db,'withdrawn-proofs') or [])))
    require(duration==90 and db.execute("""SELECT 1 FROM international_matches WHERE match_id=? AND madrid_date=?
            AND competition_key IN ('INTERNATIONAL_FRIENDLY','OFFICIAL_COMPETITION:SENIOR_FRIENDLY')""",(mid,day)).fetchone(),
            'RESERVE_DAY')
    labels={k:db.execute('SELECT display_name FROM football_teams WHERE team_key=?',(k,)).fetchone()[0] for k in sides}
    own,=[k for k in sides if team(labels[k])==team(country['team'])]
    opponent,=[n for k,n in labels.items() if k!=own]
    player,=[r for r in sides[own] if r['athlete']['displayName']==name]
    before=player['subbedInFor']['athlete']
    out,=[r for r in sides[own] if r['athlete']['id']==before['id']]
    minutes=sec.verified_minutes(player,duration)
    require(opposition=='gegen '+opponent and sec.role(player)=='SUBSTITUTE_USED' and not player['subbedOut']
            and out['subbedOutFor']['athlete']['id']==player['athlete']['id'] and out['starter']
            and sec.verified_minutes(out,duration)==duration-minutes and minutes>0
            and swap==f"in der {duration-minutes}. Minute für "+before['displayName']+' eingewechselt','RESERVE_SWAP')
    return dict(day=day,club=cid,player=pid,match=mid,team=own,minutes=minutes,native=player['athlete']['id'],
                bulletin=ref['sha256'],profile=profile['sha256'],ledger=ledger['sha256'])


def reserve_day(db,cid,pid,day,withdrawn=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='historical_workload_state'").fetchone():return None
    key=f'reserve/{cid}/{pid}/{day}'
    if not db.execute('SELECT 1 FROM historical_workload_state WHERE name=?',(key,)).fetchone():return None
    r=engine.resume(db,key)
    if withdrawn is None:withdrawn=engine.resume(db,'withdrawn-proofs') or []
    if (r['day'],r['club'],r['player'])!=(day,cid,pid) or set(withdrawn).intersection(
            {r['profile'],r['bulletin'],r['ledger']}):return None
    if db.execute("""SELECT 1 FROM club_management_events WHERE player_id=? AND verification_status='VERIFIED'
          AND coalesce(effective_from,observed_on)<=? AND coalesce(end_exclusive,'9999')>?""",(pid,day,day)).fetchone():
        return None
    if not db.execute("""SELECT 1 FROM international_appearances a JOIN international_matches m USING(match_id)
        WHERE a.match_id=? AND a.player_id=? AND m.madrid_date=? AND a.represented_team_key=? AND a.minutes=?
        AND participation_status='SUBSTITUTE_USED'""",(r['match'],pid,day,r['team'],r['minutes'])).fetchone():return None
    return r
