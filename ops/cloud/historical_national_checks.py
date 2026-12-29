"""Independent schedule, roster and eligibility checks for historical senior windows."""
from datetime import datetime, timedelta
import json
import re
from zoneinfo import ZoneInfo
from io import BytesIO

from squad_pipeline.identity_sources import next_data
from squad_pipeline.international_store import digest
from . import historical_national as nt
from . import historical_secondary as sec
from .historical_workload.identity import team
from .historical_uefa_sheet import normalized,require
from .historical_national_window import content, possible_person, ZONES


def independent_clock(raw,item,fixture,event):
    """A second local bulletin has to corroborate the independently ordered match.
    Never reinterpret the original timezone to force a match.
    """
    row=json.loads(raw)
    if row['method']!='PUBLIC_RENDERED_FACT_LINES_V1' or row['observed']<item['day']:return False
    lines=row['excerpt'].splitlines()
    pair=list(map(team,item['teams']))
    if row['source'].startswith('https://al-ain.platinumlist.net/event-tickets/'):
        if (event['competition']!='OFFICIAL_COMPETITION:AL_AIN_INTERNATIONAL_CUP' or
                event.get('local_zone',event.get('zone'))!='Asia/Dubai' or len(lines)!=4):return False
        parties,title,day,clock=lines
        local=fixture.astimezone(ZoneInfo('Asia/Dubai'))
        if (sorted(map(team,parties.split(' vs ')))!=sorted(pair) or
                title!=local.strftime('Al Ain International Cup %Y') or
                day!=local.strftime('%a %d %b') or not clock.startswith('Start:')):return False
        stamp=datetime.strptime(clock,'Start:%H:%M')
    elif row['source'].startswith('https://www.ussoccer.com/stories/'):
        if len(lines)!=4 or event['competition']!='INTERNATIONAL_FRIENDLY' or event.get('local_zone',event.get('zone'))!='America/Chicago':return False
        parties,day,place,clock=lines
        local=fixture.astimezone(ZoneInfo('America/Chicago'))
        if (list(map(team,parties.replace(' Men’s National Team','').split(' vs. ')))!=pair or
                place!='GEODIS Park; Nashville, TN' or day!=local.strftime('%B %d, %Y')):return False
        stamp=datetime.strptime(clock.replace('.','').upper(),'KICKOFF: %I:%M %p CT')
    else:return False
    return (item['day']==local.date().isoformat() and
            abs((local.replace(hour=stamp.hour,minute=stamp.minute,second=0)-local).total_seconds())<=1800)


def in_window(db,events,links,evidence,lo,hi):
    """A local last-day fixture can belong to tomorrow in Madrid.
    Require matching primary and independent clocks and the same ordered final.
    """
    from .historical_workload.engine import resume
    removed=set(resume(db,'withdrawn-proofs') or [])
    result=list(events)
    for e in links:
        extra=evidence['boundary'].get(e['url'])
        if not extra or datetime.fromisoformat(e['day'])+timedelta(days=1)!=datetime.fromisoformat(hi):continue
        ref=evidence['reports'][e['url']]
        require(ref['url']==e['url'],'BOUNDARY_DETAIL')
        f=nt.historical_detail(content(ref,removed),e,nt.fixture_zones(e,ZONES,(),directory=True))
        if f['day']!=hi:continue
        head=sec.response(extra,content(extra,removed))['header']
        game,=head['competitions']
        stamp,_,_,scores=sec.game(game)
        sides=sorted(game['competitors'],key=lambda x:x['homeAway']!='home')
        require(head['league']['slug']=='fifa.world' and f['competition']=='OFFICIAL_COMPETITION:FIFA_WORLD_CUP'
                and game['id']==head['id'] and head['id'].isdigit()
                and extra['url']==sec.BASE+'fifa.world/summary?event='+head['id']
                and [team(x['team']['displayName']) for x in sides]==list(map(team,e['teams']))
                and scores==tuple(map(int,f['score'].split('-'))) and nt.madrid(stamp.isoformat())==hi
                and abs((datetime.fromisoformat(f['kickoff'])-stamp).total_seconds())<=1800,'BOUNDARY_MISMATCH')
        row=[e['day'],*e['teams'],e['score']]
        require(result.count(row)==1 and len([x for x in links if x['day']==e['day']])==1,'BOUNDARY_DUPLICATE')
        result.remove(row)
    return result


def person_profile(review,pid):
    ref=review.refs.get('person_profiles',{}).get(str(pid))
    if not ref:return None
    obj=next_data(content(ref,review.withdrawn).decode())['data']
    native=str(obj['id'])
    ids=[r[0] for r in review.db.execute(
        "SELECT player_id FROM verified_identity_links WHERE provider='FotMob' AND provider_player_id=?",(native,))]
    require(ids==[pid] and ref['url'].rstrip('/')=='https://www.fotmob.com/players/'+native,'PERSON_ID')
    return obj,ref['sha256']


def birthday(review,native,name):
    ref=review.refs['directory_people'][native]
    require(re.fullmatch('[a-z0-9-]+-[1-9][0-9]*',native) and ref['url']==ref['final']==
            'https://www.11v11.com/players/'+native+'/' and ref['status']==200,'PERSON_DIRECTORY')
    text=nt.flatten(content(ref,review.withdrawn))
    hit=re.search(r'^(.*?) Football Player Statistics .*?head to head: [^|]*?Date of birth (\d+ \w+ \d{4}) ',text)
    require(hit and normalized(hit[1])==normalized(name),'PERSON_TITLE')
    day=hit[2]
    return datetime.strptime(day,'%d %B %Y').date().isoformat(),ref['sha256']


def distinct_people(review,pid,name,candidates):
    """A shared mononym is unresolved unless both biographies are independently bound."""
    own=review.refs.get('directory_subjects',{}).get(str(pid))
    if not own or not candidates:return None
    profile,token=person_profile(review,pid)
    day,authority=birthday(review,own,name)
    require(profile['birthDate']['utcTime'][:10]==day and normalized(profile['name'])==normalized(name),
            'PERSON_BIRTH')
    proofs=[]
    for native,label,_ in candidates:
        if (native.rsplit('-',1)[-1]==own.rsplit('-',1)[-1] or normalized(label)==normalized(name)
                or (review.anchors and str(pid) in review.anchors.owners.get(native,()))):return None
        if native not in review.refs['directory_people']:return None
        other,other_token=birthday(review,native,label)
        if day==other:return None
        proofs.append([native,other_token])
    return [token,own,authority,proofs]


def foreign_registration(obj,cid,day):
    active=[]
    for row in obj['careerHistory']['careerItems']['senior']['teamEntries']:
        if not row.get('startDate'):return False
        start=row['startDate'][:10]
        end=(row.get('endDate') or '9999-12-31')[:10]
        if start>end:return False
        if start<=day<=end:
            if (day in (start,end) or row.get('hasUncertainData') is not False
                    or not str(row.get('appearances')).isdigit() or int(row['appearances'])<1):return False
            active.append(row['teamId'])
    return active==[cid]


def tournament_panel(raw,party,day,name):
    from pypdf import PdfReader
    pages=[p.extract_text() for p in PdfReader(BytesIO(raw)).pages]
    page,=[p for p in pages if team(p.partition(' (')[0])==party]
    require('FIFA Arab Cup Qatar 2025' in page and 'SQUAD LIST' in page and
            '2025-12-01'<=day<='2025-12-18' and '9 December 2025' in page,'FINALS_EDITION')
    rows=re.findall(r'^(?:GK|DF|MF|FW) (.+?) \d\d/\d\d/\d{4}',page,re.M)
    require(len(set(rows))==len(rows)==23 and '\n'+'\n'.join(map(str,range(1,24)))+'\n' in page,'FINALS_PANEL')
    if any(possible_person([name],x) or any(normalized(v) in normalized(x)
           for v in re.split('[- ]',name)[1:] if len(normalized(v))>=4) for x in rows):return None
    return digest(rows)


def competition_scope(review,cid,key,competition,prior):
    """No new appearances. Never let rules or a squad list suppress a positive signal."""
    pid,own,mid,day=key
    ref=review.refs.get('competition_proofs',{}).get(mid)
    if not ref:return None
    name,=review.db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()
    if sec.compatible_listings(key,prior,name)!=[]:return None
    row=review.db.execute("""SELECT h.display_name,a.display_name,m.home_team_key,m.away_team_key,m.score
        FROM international_matches m JOIN football_teams h ON h.team_key=m.home_team_key
        JOIN football_teams a ON a.team_key=m.away_team_key WHERE match_id=? AND madrid_date=?
        AND competition_key=? AND h.level='SENIOR' AND a.level='SENIOR'
        AND match_state IN ('FINISHED','COMPLETED')""",(mid,day,competition)).fetchone()
    require(row and own in row[2:4] and len(name.split())>=2,'COMPETITION_TEAM')
    party=team(row[row[2:4].index(own)])
    entry=ref['entry']
    report=review.refs['reports'][entry['url']]
    require(report['url']==entry['url'] and day==entry['day'] and
            list(map(team,entry['teams']))==list(map(team,row[:2])) and
            nt.normal_score(row[4])==entry['score'],'COMPETITION_FIXTURE')
    fields=nt.detail_fields(content(report,review.withdrawn))
    cup=nt.detail_context(fields,entry)[2]
    surname=normalized(re.split(r'[- ]',name)[-1])
    if len(surname)<4 or surname in normalized(fields['text']):return None
    rule=ref['source']
    raw=content(rule,review.withdrawn)
    if cup in ('OFFICIAL_COMPETITION:CAF_CHAN','OFFICIAL_COMPETITION:CAF_CHAN_QUALIFYING'):
        require(competition==cup or (competition=='9428' and cup.endswith(':CAF_CHAN')),'CHAN_GROUP')
        require(rule['sha256']==nt.CHAN_REGULATIONS,'CHAN_EDITION')
        # CAF Art. 38.2. Only domestic registrations can qualify. The six
        # tracked clubs belong to UEFA associations. Check the individual spell.
        from squad_pipeline.six_club_validation import CLUBS
        profile,token=person_profile(review,pid)
        if (cid not in CLUBS or normalized(profile['name'])!=normalized(name)
                or not foreign_registration(profile,cid,day)):return None
        reason='CHAN_LOCAL_REGISTRATION_ONLY'
    elif cup==competition=='OFFICIAL_COMPETITION:FIFA_ARAB_CUP':
        require(rule['url']=='https://fdp.fifa.org/assetspublic/ce252/pdf/SquadLists-English.pdf' and
                rule['sha256']=='dbb1e355fc3fb1204e1cb5cfbbc2fd199ac24547faffd1191e222523497e6a35','FINALS_EDITION')
        token=tournament_panel(raw,party,day,name)
        if not token:return None
        reason='VERIFIED_FINAL_SQUAD_NOT_LISTED'
    else:return None
    return [key,reason,token,rule['sha256'],report['sha256']]
