"""Bind a full all-competitions result list to a dated provider schedule and official reports."""
from datetime import datetime, timezone
import hashlib
import re
from zoneinfo import ZoneInfo

from . import historical_national as nt
from . import historical_secondary as sec
from .historical_scope_replay import check
from .historical_workload.identity import team


def season(ref,raw,results,qualifying=None,*,tournaments=None):
    """The friendly feed alone cannot establish calendar completeness."""
    data=sec.response(ref,raw)
    year=data['requestedSeason']['year']
    native=data['team']['id']
    label=data['team']['displayName']
    page=ref['results']
    check(data['status']=='success' and native.isdigit() and
          data['requestedSeason']['name']==f'{year} International Friendly'
          and ref['url']==sec.BASE+f'fifa.friendly/teams/{native}/schedule?season={year}'
          and hashlib.sha256(results).hexdigest()==page['sha256']
          and page['status']==200 and page['url']==page['final']==
          f'https://www.espn.com/soccer/team/results/_/id/{native}/season/{year}'
          and page['observed'][:10]>=ref['end_exclusive'] and ref['observed'][:10]>=ref['end_exclusive']
          and ref['start'][:4]==str(year) and ref['end_exclusive']<=f'{year+1}-01-01','RESULTS_SEASON')
    text=nt.flatten(results)
    check(text.startswith(f'{label} {year} Results - ESPN ') and
          label+' Results All Competitions ' in text,'RESULTS_TEAM')
    matches={}
    for month,yr,body in re.findall(rb'<div class="Table__Title">([A-Za-z]+), (\d{4})</div>(.*?)</table>',results,re.S):
        if int(yr)!=year:continue
        before=set(matches)
        for tr in re.findall(rb'<tr\b.*?</tr>',body,re.S):
            if b'<td' not in tr:continue
            ids=set(re.findall(rb'/gameId/([0-9]+)',tr))
            check(len(ids)==1,'RESULTS_ROW')
            key=ids.pop().decode()
            check(key not in matches,'RESULTS_DUPLICATE')
            matches[key]=month.decode(),nt.flatten(tr)
        if tournaments:
            links={i.decode() for i in re.findall(rb'/gameId/([0-9]+)',body)}
            check(links==matches.keys()-before,'RESULTS_DETAIL_LINKS')
    if tournaments:
        check(not qualifying and ref['start']==f'{year}-01-01'
              and ref['end_exclusive']==f'{year}-07-01','RESULTS_INTERVAL')
        # No unexamined spillover from a previous civil year. A match on
        # June 30 near local midnight is left open unless both dates agree.
        check(not re.search(r'Dec 31 ',text),'RESULTS_BOUNDARY')
        matches={i:r for i,r in matches.items() if datetime.strptime(r[0],'%B').month<=6}
    games={}
    zones={'UTC','America/New_York'}
    feeds=[(data,'International Friendly',year)]
    if qualifying is not None:
        feed=ref['qualifying']
        qualifiers=sec.response(feed,qualifying)
        edition=qualifiers['requestedSeason']
        start=edition['year']
        check(qualifiers['status']=='success' and qualifiers['team']['id']==native
              and qualifiers['team']['displayName']==label and feed['observed'][:10]>=ref['end_exclusive']
              and feed['url']==sec.BASE+f'fifa.worldq.conmebol/teams/{native}/schedule?season={start}'
              and re.fullmatch(r'[0-9]{4} World Cup Qualifying - CONMEBOL',edition['name'])
              and start<=year<=int(edition['name'][:4]),'QUALIFYING_SEASON')
        feeds.append((qualifiers,'FIFA World Cup Qualifying - CONMEBOL',start))
    check(set(tournaments or {})==set(ref.get('tournaments',{})),'TOURNAMENT_CHANNELS')
    for slug,body in (tournaments or {}).items():
        source=ref['tournaments'][slug]
        other=sec.response(source,body)
        edition=other['requestedSeason']
        title={'fifa.world':'FIFA World Cup','caf.nations':'Africa Cup of Nations'}.get(slug)
        first=edition['year']
        check(title and edition['displayName']==f'{first} {title}' and first in (year-1,year)
              and source['url']==sec.BASE+f'{slug}/teams/{native}/schedule?season={first}'
              and source['observed'][:10]>=ref['end_exclusive'] and other['status']=='success'
              and other['team']['id']==native and other['team']['displayName']==label,'TOURNAMENT_OWNER')
        feeds.append((other,title,first))
    for event,title,edition in ((ev,t,y) for source,t,y in feeds for ev in source['events']):
        comp,=event['competitions']
        sides=sorted(comp['competitors'],key=lambda x:x['homeAway']!='home')
        stamp,ids,_,score=sec.game(dict(comp,competitors=[dict(s,score=s['score']['displayValue']) for s in sides]))
        key=event['id']
        if tournaments:
            day=nt.madrid(comp['date'])
            if not ref['start']<=day<ref['end_exclusive']:
                check(key not in matches,'RESULTS_BOUNDARY')
                continue
            check(event['season']['displayName']==f'{edition} {title}','TOURNAMENT_EDITION')
        if stamp.year!=year:
            check(title!='International Friendly' and key not in matches,'RESULTS_YEAR')
            continue
        names=[s['team']['displayName'] for s in sides]
        day=nt.madrid(comp['date'])
        duration=90
        state='FT'
        if tournaments and title=='Africa Cup of Nations' and comp['status']['type']['name']=='STATUS_FINAL_AET':
            duration,state=120,'AET'
        # One consistent display zone across every row. Madrid allocation
        # always uses the feed timestamp, including local midnight crossings.
        for zone in list(zones):
            shown=stamp.astimezone(ZoneInfo(zone))
            if matches.get(key)!=(shown.strftime('%B'),shown.strftime('%a, %b ')+str(shown.day)+
                    f' {names[0]} {score[0]} - {score[1]} {names[1]} {state} {title}'):
                zones.remove(zone)
        check(zones and key==comp['id'] and key.isdigit() and key not in games and event['date']==comp['date']
              and event['season']['year']==edition and native in ids and names[ids.index(native)]==label
              and comp['status']['type']['name']==('STATUS_FULL_TIME' if duration==90 else 'STATUS_FINAL_AET')
              and comp['status']['clock']==duration*60,'RESULTS_EVENT')
        games[key]=(stamp,names,score,day)+((title,duration) if tournaments else ())
    check(games and games.keys()==matches.keys(),'RESULTS_COVERAGE')
    return label,{i:g for i,g in games.items() if ref['start']<=g[3]<ref['end_exclusive']}


def directory(db,own,window,ref,raw):
    from .historical_national_window import content
    from .historical_workload.engine import resume
    removed=set(resume(db,'withdrawn-proofs') or [])
    extra={slug:content(t,removed) for slug,t in ref.get('tournaments',{}).items()}
    label,games=season(ref,raw,content(ref['results'],removed),
                       content(ref['qualifying'],removed) if ref.get('qualifying') else None,tournaments=extra)
    lo,hi=window['start'],window['end_exclusive']
    check(ref['sha256'] not in removed and games and (ref['start'],ref['end_exclusive'])==(lo,hi)
          and {k for k,n in db.execute("""SELECT team_key,display_name FROM football_teams
             WHERE team_type='NATIONAL' AND level='SENIOR'""") if team(n)==team(label)}=={own},'RESULTS_OWNER')
    if ref.get('qualifying'):
        check(set(games)==set(ref['ledgers']),'RESULTS_LEDGER_COVERAGE')
        for code,event in games.items():
            ledger=ref['ledgers'][code]
            parsed=result_fixture(event,ledger,content(ledger,removed))
            check(parsed['native']==code and ledger['observed'][:10]>=hi,'RESULTS_LEDGER_ID')
    found=[]
    codes={'FIFA World Cup':{'OFFICIAL_COMPETITION:FIFA_WORLD_CUP'},
           'Africa Cup of Nations':{'OFFICIAL_COMPETITION:CAF_AFCON','OFFICIAL_COMPETITION:AFCON'},
           'International Friendly':{'114','INTERNATIONAL_FRIENDLY','OFFICIAL_COMPETITION:SENIOR_FRIENDLY'}}
    for mid,d,utc,h,a,score,state,dur,cup in db.execute("""SELECT m.match_id,m.madrid_date,m.kickoff_utc,
        h.display_name,a.display_name,m.score,m.match_state,m.duration_minutes,m.competition_key FROM international_matches m
        JOIN football_teams h ON h.team_key=m.home_team_key JOIN football_teams a ON a.team_key=m.away_team_key
        WHERE ? IN (m.home_team_key,m.away_team_key) AND m.madrid_date>=? AND m.madrid_date<?""",(own,lo,hi)):
        hits=[key for key,(stamp,names,result,day,*_) in games.items()
              if day==d==nt.madrid(utc) and abs((stamp-datetime.fromisoformat(utc)).total_seconds())<=1800
              and [team(h),team(a)]==list(map(team,names)) and nt.normal_score(score)=='%d-%d'%result]
        check(len(hits)==1 and state in ('FINISHED','COMPLETED') and dur==(games[hits[0]][5] if extra else 90),'RESULTS_BINDING')
        if extra:check(cup in codes[games[hits[0]][4]],'TOURNAMENT_COMPETITION')
        games.pop(hits[0])
        found.append(mid)
    check(found and not games,'RESULTS_GAP')
    return sorted(found)


def federation_report(ref,raw,game,panel,ledger):
    """Check both ordered sides, Moscow local time, final score, and an independent final clock."""
    stamp,names,score,day=game
    label={'Vietnam':'Вьетнам','Russia':'Россия','Brunei Darussalam':'Бруней','Syria':'Сирия',
           'Qatar':'Катар','Jordan':'Иордания','Mali':'Мали'}
    title=[label[n] for n in names]
    match=re.fullmatch(r'https://www[.]rfs[.]ru/match/([1-9][0-9]*)',ref['url'])
    check(match and ref['url']==ref['final'] and ref['status']==200 and ref['sha256']==hashlib.sha256(raw).hexdigest(),
          'FEDERATION_REPORT')
    local=stamp.astimezone(ZoneInfo('Europe/Moscow'))
    month='января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()[local.month-1]
    date=f'{local.day} {month} {local.year}, '
    signature=f'{title[0]} {score[0]} : {score[1]} Матч окончен {title[1]} Стадион:'
    text=nt.flatten(raw)
    check(text.count(signature)==1 and re.search(r'(?<!\d)'+date+'[а-я]+[.] '+local.strftime('%H:%M')+
          r' мск [^.]{1,60}[.] (?:Мужчины|1-й тур) '+signature,text),'FEDERATION_RESULT')
    header=sec.response(panel,ledger)['header']
    comp,=header['competitions']
    fresh,_,teams,result=sec.game(comp)
    check(header['league']['slug']=='fifa.friendly' and header['id']==comp['id'] and header['id'].isdigit()
          and panel['url']==sec.BASE+'fifa.friendly/summary?event='+header['id']
          and fresh==stamp and teams==list(map(sec.team,names)) and result==score,'FEDERATION_PANEL')
    return dict(provider='RFS',native=match[1],teams=names,level='SENIOR',day=day,
                kickoff=stamp.astimezone(timezone.utc).isoformat(),competition='INTERNATIONAL_FRIENDLY',
                duration=90,score='%d-%d'%score,local_zone='Europe/Moscow',
                source=dict(url=ref['url'],sha256=ref['sha256'],acquired_at=ref['observed'],
                            secondary=panel['sha256']))


def result_fixture(game,ref,raw):
    """Only verified regulation results with full linked team sheets."""
    stamp,names,score,day=game
    data=sec.response(ref,raw)
    head=data['header']
    comp,=head['competitions']
    title=head['league']['slug']
    when,ids,_,result=sec.game(comp)
    check(when==stamp and result==score and day==nt.madrid(comp['date']) and
          comp['status']['type']['name']=='STATUS_FULL_TIME' and
          [s['team']['displayName'] for s in sorted(comp['competitors'],key=lambda x:x['homeAway']!='home')]==names,
          'RESULTS_REPORT')
    line='%d-%d'%score
    labels=list(map(team,names))
    sec.national_ledger((*labels,stamp.isoformat(),line),labels,ref,raw)
    cup={'fifa.worldq.conmebol':'OFFICIAL_COMPETITION:FIFA_WCQ_CONMEBOL',
         'fifa.friendly':'OFFICIAL_COMPETITION:SENIOR_FRIENDLY'}[title]
    return dict(provider='ESPN',native=head['id'],teams=names,day=day,kickoff=stamp.isoformat(),
                competition=cup,level='SENIOR',duration=90,score=line,
                source={k:ref[k] for k in ('url','sha256','observed')})


def regulation_shootout(events):
    """Require the second-half whistle and the start of kicks, in that order."""
    selected=[r for r in events if r['text'].startswith(('Second Half ends','Penalty Shootout begins'))
              or 'extra time' in r['text'].lower()]
    check(len(selected)==2 and selected[0]['text'].startswith('Second Half ends')
          and selected[1]['text'].startswith('Penalty Shootout begins')
          and all(re.fullmatch(r"90'(?:[+]\d+')?",x['time']['displayValue']) for x in selected),
          'SHOOTOUT_DURATION')
    return 90


def tournament_shootout(entry,report,ref,raw,zones):
    """Keep the match draw separate from the shootout. Never infer 120 minutes."""
    fields=nt.detail_fields(report)
    _,_,cup,score,shootout=nt.detail_context(fields,entry)
    obj=sec.response(ref,raw)
    header=obj['header']
    game,=header['competitions']
    stamp,_,names,scores=sec.game(game)
    check(shootout and cup=='OFFICIAL_COMPETITION:CANADIAN_SHIELD' and
          header['league']['slug']=='fifa.friendly' and game['status']['type']['name']=='STATUS_FINAL_PEN'
          and list(map(sec.team,entry['teams']))==names and '%d-%d'%scores==score and scores[0]==scores[1],
          'SHOOTOUT_FIXTURE')
    venue=fields['labels']['Venue'][0].split(', ')[-1]
    zone=zones[venue]
    clock=stamp.astimezone(ZoneInfo(zone))
    expected=clock.strftime('%I.%M%p').lower().lstrip('0')
    check(clock.date().isoformat()==entry['day'] and
          re.findall(r'kick-off: (\d+[.]\d+[ap]m)\b',fields['text'].lower())==[expected],'SHOOTOUT_TIME')
    ordered=sorted(game['competitors'],key=lambda v:v['homeAway']!='home')
    tally=[s['shootoutScore'] for s in ordered]
    check(all(int(v)==v and v>=0 for v in tally) and tally[0]!=tally[1]
          and sorted(map(int,shootout['score'].split('-')))==sorted(tally)
          and sec.team(shootout['winner'])==names[tally.index(max(tally))],'SHOOTOUT_RESULT')
    duration=regulation_shootout(obj['commentary'])
    sec.national_ledger((*names,stamp.isoformat(),score),list(map(team,entry['teams'])),ref,raw)
    return dict(day=nt.madrid(game['date']),competition=cup,level='SENIOR',teams=entry['teams'],
                provider='ESPN',native=header['id'],score=score,kickoff=stamp.isoformat(),
                local_zone=zone,duration=duration,shootout=shootout,source=dict(
                    url=ref['url'],sha256=ref['sha256'],observed=ref['observed'],
                    report=hashlib.sha256(report).hexdigest(),directory=entry['url']))
