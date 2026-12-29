"""Completed individual intervals in interrupted senior friendlies.

Replay both federation bulletins, the independent team sheets and the event
feed. Never use the feed's terminal flag to infer that regulation was played.
"""
from datetime import datetime, timezone
import json
import re
from zoneinfo import ZoneInfo

from . import historical_national as nt
from . import historical_secondary as sec
from .historical_national_window import content, full_side
from .historical_workload import facts, engine
from .historical_workload.identity import team
from .historical_uefa_sheet import require


def halftime(row, rows, commentary, name, label, stops):
    """Both sides of the change must agree, between the two half markers."""
    require(row['starter'] and not row['subbedIn'] and row['subbedOut']
            and all(45 < v <= 90 for v in stops) and len(stops)>=2,'OPEN_INTERVAL')
    replacement=row['subbedOutFor']['athlete']
    incoming,=[v for v in rows if v['athlete']['id']==replacement['id']]
    other=incoming['athlete']['displayName']
    require(not incoming['starter'] and incoming['subbedIn'] and
            incoming['subbedInFor']['athlete']['id']==row['athlete']['id'] and
            replacement['displayName']==other,'INTERVAL_PAIR')
    for player in (row,incoming):
        changes=[p['clock']['displayValue'] for p in player['plays'] if p['substitution']]
        require(changes==["45'"] and not any(p['redCard'] for p in player['plays']),'INTERVAL_CLOCK')
    before,=[i for i,x in enumerate(commentary) if x['text'].startswith('First Half ends,')]
    after,=[i for i,x in enumerate(commentary) if x['text'].startswith('Second Half begins ')]
    event,=[i for i,x in enumerate(commentary) if x['text']==f'Substitution, {label}. {other} replaces {name}.']
    require(before<event<after and commentary[event]['time']['displayValue']=="45'",'INTERVAL_SEQUENCE')
    return other,45


def inspect(db,refs):
    removed=set(engine.resume(db,'withdrawn-proofs') or [])
    home,away,ledger,report=[refs[k] for k in ('host','visitor','ledger','report')]
    for ref in (home,away,ledger):
        require(ref['url']==ref['final'] and ref['status']==200,'INTERRUPTION_SOURCE')
    native=re.fullmatch(r'https://www[.]dbu[.]dk/landshold/landsholdsdatabasen/MatchInfo/([1-9]\d*)',home['url'])
    require(native and re.fullmatch(r'https://uaf[.]ua/en/news/[a-z0-9-]+',away['url']),'INTERRUPTION_FEDERATIONS')
    host=nt.flatten(content(home,removed))
    visitor=nt.flatten(content(away,removed))
    packet=content(ledger,removed)
    data=sec.response(ledger,packet)
    comp,=data['header']['competitions']
    stamp,_,names,score=sec.game(comp)
    require(names==['denmark','ukraine'] and data['header']['league']['slug']=='fifa.friendly','INTERRUPTION_ORDER')
    zone='Europe/Copenhagen'
    local=stamp.astimezone(ZoneInfo(zone))
    day=local.date().isoformat()
    month='jan feb mar apr maj jun jul aug sep okt nov dec'.split()[local.month-1]
    expected=local.strftime(f'%d. {month}.. %Y Tidspunkt (Dansk tid) %H.%M')
    require(re.search(r'Danmark - Ukraine Landskampnr: \d+ Kamp A-Landshold \(Herrer\) - Testkamp Dato '+
                      re.escape(expected)+' Sted ',host) and local.strftime('%d %B %Y, ') in visitor,'INTERRUPTION_DATE')
    result='%d-%d'%score
    stop,=re.findall(r'Kampen blev afbrudt i det (\d+)[.] minut ved stillingen '+result+r' ',host)
    cut,=re.findall(r'Friendly Match \(Interrupted at (\d+) minutes\)[.] Denmark — Ukraine — '+('%d:%d'%score)+r' ',visitor)
    stops=[int(stop),int(cut)]
    sides=['Denmark','Ukraine']
    article=content(report,removed)
    entry=dict(teams=sides,day=day,score=result,url=report['url'])
    fields=nt.detail_fields(article)
    require(nt.detail_context(fields,entry)[2]=='INTERNATIONAL_FRIENDLY' and
            f'abandoned after the {stop}th minute' in fields['text'],'INTERRUPTION_REPORT')
    xi=full_side(article,entry,sides[0])
    full_side(article,entry,sides[1])
    kickoff=stamp.astimezone(timezone.utc).isoformat()
    require(nt.madrid(kickoff)==day,'INTERRUPTION_DAY')
    rows=sec.national_ledger((*names,kickoff,result),names,ledger,packet)[names[0]]
    pid=refs['player']
    label,=db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()
    nt.identity(label,db.execute('SELECT player_id,display_name FROM players'),None)
    first,last=label.split()
    handle,=[native for native,n,role in xi if n==label and role=='STARTER']
    require(host.split('Startopstilling Danmark ')[-1].count(' '+last+' '+first+' ')==1
            and 'Startopstilling Danmark ' in host,'INTERRUPTION_STARTER')
    player,=[r for r in rows if r['athlete']['displayName']==label]
    other,minutes=halftime(player,rows,data['commentary'],label,sides[0],stops)
    # The visitor's line sheet records the first minute of the second half.
    sheet,=re.findall(r'Denmark: (.*?) Substitutes:',visitor)
    require(len(re.findall(r'(?<!\w)'+re.escape(last)+r' \([^,()]+, 46\)',sheet))==1 and
            sheet.count(' '+last+' (')==1,'INTERVAL_VISITOR')
    swaps=facts.eleven(article)['tables'][sides[0]]['Substitutions']
    clocks,=[x.rsplit(' ',1)[1] for x in swaps if x.rsplit(' ',1)[0]==other+' for '+label]
    require(clocks.isdigit(),'INTERVAL_DIRECTORY')
    prior={team(n) for n, in db.execute("""SELECT t.display_name FROM international_appearances a
         JOIN football_teams t ON t.team_key=a.represented_team_key JOIN international_matches m USING(match_id)
         WHERE a.player_id=? AND m.madrid_date<? AND t.level='SENIOR' AND a.minutes>0""",(pid,day))}
    require(prior=={names[0]},'INTERRUPTION_IDENTITY')
    review=dict(stops=stops,player=pid,handle=handle,other=other,directory_clock=int(clocks),
                judgment='FEDERATION_SECOND_HALF_AND_LINKED_HALFTIME_EVENTS',
                evidence={k:refs[k]['sha256'] for k in ('host','visitor','ledger','report')})
    fixture=dict(provider='DBU',source={k:home[k] for k in ('url','sha256','observed')},
             native=native[1],day=day,teams=sides,level='SENIOR',kickoff=kickoff,local_zone=zone,
             competition='OFFICIAL_COMPETITION:SENIOR_FRIENDLY',score=result,duration=None,interruption=review)
    native_id=player['athlete']['id']
    proof=dict(provider='ESPN',url=ledger['url'],sha256=ledger['sha256'],observed=ledger['observed'],
               location='rosters/home/'+native_id,interval=review)
    return fixture,proof,native_id,minutes


def replay(db,mid,sources):
    fixture,proof,_,minutes=inspect(db,sources['interruptions'][mid])
    row=db.execute("""SELECT m.*,h.display_name AS host,a.display_name AS visitor FROM international_matches m
        JOIN football_teams h ON h.team_key=m.home_team_key JOIN football_teams a ON a.team_key=m.away_team_key
        WHERE m.match_id=? AND h.level='SENIOR' AND a.level='SENIOR'""",(mid,)).fetchone()
    review=fixture['interruption']
    require(row and row['match_state']=='INTERRUPTED' and row['duration_minutes'] is None
            and row['extra_time_status'] is None and row['score']==fixture['score']
            and row['competition_key']==fixture['competition'] and row['kickoff_utc']==fixture['kickoff']
            and row['madrid_date']==fixture['day'] and [team(row[k]) for k in ('host','visitor')]==list(map(team,fixture['teams']))
            and json.loads(row['metadata_json'])['interruption']==review,'INTERRUPTION_REPLAY')
    stored=list(db.execute("""SELECT player_id,represented_team_key,participation_status,minutes,metadata_json
        FROM international_appearances WHERE match_id=?""",(mid,)))
    require(len(stored)==1 and stored[0][:4]==(review['player'],row['home_team_key'],'STARTER',minutes)
            and json.loads(stored[0][4])['source']==proof,'INTERVAL_REPLAY')
    return review
