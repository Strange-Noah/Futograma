"""Bind reviewed substitution and shootout events to retained match identities."""
import json
import re

from squad_pipeline.canonical_fixture import score_fields
from squad_pipeline.cloud.quality import sha
from squad_pipeline.identity_sources import flight_objects, next_data
from squad_pipeline.international_store import digest, encoded
from .historical_calendar_review import active_windows, capture, text
from .historical_integrity import refs
from .historical_panel_review import same_time
from .historical_workload.facts import require, unpack_sky


def pair(score):
    return list(score_fields(score).values())


def exit_minute(body, fixture, teams, side, name):
    header=unpack_sky(body)
    require(header['teams']==teams and header['score']==fixture['score'] and
            same_time(header['start'],fixture['kickoff_utc']),'EVENT_FIXTURE')
    pattern=(r"(?:^| )(\d{1,3})' Substitution Substitution, "+re.escape(teams[side])+
             r"\. ([^.]+) replaces "+re.escape(name)+r"\. sub-on: \2 sub-off: "+re.escape(name)+r"(?= |$)")
    hits=re.findall(pattern,text(body.decode()))
    require(len(hits)==1 and 0<int(hits[0][0])<=fixture['duration_minutes'],'EXIT_CLOCK')
    return int(hits[0][0])


def dfb_exit(raw, fixture, teams, side, name, native, source):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from .historical_dfb import club_panel, profile, Tree, key
    root=Tree(raw.decode()).root
    canonical=[x.attrs.get('href') for x in root.all(tag='link') if x.attrs.get('rel')=='canonical']
    require(canonical==[source['url']] and source['url'].startswith('https://datencenter.dfb.de/datencenter/'),
            'DFB_BINDING')
    labels=source['labels']
    require(source['teams']==teams and len(labels)==2 and len(set(labels))==2,'DFB_ORDER')
    title,=[x.txt().strip() for x in root.all(tag='title')]
    score=fixture['score'].replace('-',':')
    kickoff=datetime.fromisoformat(fixture['kickoff_utc']).astimezone(ZoneInfo('Europe/Berlin'))
    month='Januar Februar März April Mai Juni Juli August September Oktober November Dezember'.split()[kickoff.month-1]
    require(title.startswith(' - '.join(labels)+', '+score+', ') and fixture['duration_minutes']==90
            and f"{kickoff.day}. {month} {kickoff.year}, {kickoff:%H:%M} Uhr" in text(raw.decode()),
            'DFB_EVENT')
    team=('home','away')[side]
    starters=root.all('m-MatchDetails-lineup-table')[0]
    players=[profile(a) for x in starters.all('m-MatchDetails-lineup-person--'+team) for a in x.all(tag='a')]
    require(players.count(('/profil/'+native,key(name)))==1,'DFB_PLAYER')
    row,=[x for x in club_panel(raw,team) if key(x['name'])==key(name)]
    require(row['status']=='STARTER' and 0<row['minutes']<90,'DFB_EXIT')
    return row['minutes']


def confirm_exit(db,review,body,views,active):
    unit,mid,p=review['unit'],review['match'],review['player']
    fixture=dict(db.execute('SELECT * FROM international_matches WHERE match_id=?',(mid,)).fetchone())
    old=dict(db.execute('SELECT * FROM international_appearances WHERE match_id=? AND player_id=?',(mid,p)).fetchone())
    require(digest([fixture,old])==review['before'] and fixture['match_state']=='COMPLETED' and
            old['participation_status']=='STARTER' and old['minutes'] is not None,'CLOCK_PREIMAGE')
    day=fixture['madrid_date']
    person=views[unit][p]
    lo,hi=active[unit]
    require(lo<=day<hi and [day,'N',mid,None,'STARTER'] in person['included'],'CLOCK_SCOPE')
    signal,=[x for x in person['clock_review'] if x['domain']=='N' and x['match']==mid]
    require(signal['reason']=='MATERIAL_MINUTE_SOURCE_CONFLICT' and not signal['accepted'],'CLOCK_SIGNAL')
    ids=[fixture[k+'_team_key'] for k in ('home','away')]
    teams=[db.execute('SELECT display_name FROM football_teams WHERE team_key=?',(key,)).fetchone()[0] for key in ids]
    name=db.execute('SELECT display_name FROM players WHERE player_id=?',(p,)).fetchone()[0]
    ref=review['source']
    side=ids.index(old['represented_team_key'])
    if ref['provider']=='DFB':
        native,=[r[0] for r in db.execute("SELECT provider_player_id FROM verified_identity_links WHERE provider='DFB' AND player_id=?",(p,))]
        n=dfb_exit(body(ref),fixture,teams,side,name,native,ref)
    else:
        require(ref['provider']=='Sky' and ref['url'].startswith('https://www.skysports.com/football/'),'CLOCK_SOURCE')
        n=exit_minute(body(ref),fixture,teams,side,name)
    require(n==old['minutes'] and n==review['minutes'],'CLOCK_DISAGREES')
    return dict(signal=digest(signal),minutes=n,source=ref,day=day,role='STARTER',before=review['before'])


def outcome(score,pens,aggregate=None):
    for values in (score,pens,aggregate):
        if values is not None:
            require(len(values)==2 and all(type(n) is int and n>=0 for n in values),'SCORE_FIELDS')
    tied=aggregate if aggregate is not None else score
    require(tied[0]==tied[1] and pens[0]!=pens[1],'SHOOTOUT_RESULT')
    if aggregate is not None:
        require(all(a>=b for a,b in zip(aggregate,score)),'AGGREGATE')
    return dict(score=score,penalties=pens,aggregate=aggregate,minutes=0)


def read_score(row,src,body):
    provider=src['provider']
    native=str(src.get('provider_match_id'))
    stored=pair(row['result'])
    meta=json.loads(row['metadata_json'])
    if provider=='PSG':
        data,=[v['initialMatchData'] for _,_,_,v in flight_objects(body.decode())
               if v.get('matchId')==native and isinstance(v.get('initialMatchData'),dict)]
        require(data['id']==native and data['matchStatus']=='Played' and
                same_time(data['matchStartDateTime'].removeprefix('$D'),row['kickoff']),'SCORE_ID')
        from .historical_official_minutes import paris_scores
        regular,pens,total=paris_scores(data)
        require(pens and stored in (regular,total),'SCORE_PREIMAGE')
        agg=[data['teams'][k]['scores'].get('total_aggregate') for k in ('home','away')]
        return outcome(regular,pens,None if agg==[None,None] else agg)
    if provider=='FotMob':
        data=next_data(body.decode())
        header=data['header']
        status=header['status']
        require(str(data['general']['matchId'])==native and status['finished'] and
                same_time(status['utcTime'],row['kickoff']) and
                [int(t['id']) for t in header['teams']]==[row['home_id'],row['away_id']] and
                [t['score'] for t in header['teams']]==stored,'SCORE_HEADER')
        return outcome(stored,status['reason']['penalties'])
    if provider=='Sky':
        header=unpack_sky(body)
        require(header['teams']==[meta['home_team'],meta['away_team']] and
                same_time(header['start'],row['kickoff']) and pair(header['score'])==stored,'SKY_MATCH')
        visible=text(body.decode())
        pens,=[([int(a),int(b)] if i==0 else [int(b),int(a)]) for i,team in enumerate(header['teams'])
               for a,b in re.findall(re.escape(team)+r' win (\d+)-(\d+) on penalties\.',visible)]
        return outcome(stored,pens)
    require(provider=='PlayerStats' and meta['reviewed_sheet']['timeline']['sha256']==src['sha256'],
            'TIMELINE_BINDING')
    (a,b),=re.findall(r" penalties (\d+) - (\d+) ",text(body.decode()))
    return outcome(stored,[int(a),int(b)])


def bind_scope(db, entry, views, active):
    """Apply a reviewed non-first-team classification only to named national match days."""
    unit,p=entry['unit'],entry['player']
    person=views[unit][p]
    lo,hi=active[unit]
    validate_scope(db,entry,person,lo,hi)
    return scope_days(entry,person['unattributed'])


def validate_scope(db,entry,person,lo,hi):
    from urllib.parse import urlsplit
    p=entry['player']
    cid=int(entry['unit'].split(':')[0])
    reason=entry['status']
    require(reason in ('YOUTH','LOAN_OUT','BEFORE_JOIN') and person['name']==entry['name'],
            'SCOPE_PLAYER')
    provider,native=entry['identity']
    ids=list(db.execute('SELECT player_id FROM verified_identity_links WHERE provider=? AND provider_player_id=?',
                        (provider,native)))
    require(len(ids)==1 and str(ids[0][0])==p,'SCOPE_IDENTITY')
    sources=entry['sources']
    require(sources and len(set(sources))==len(sources) and all(
        urlsplit(url).scheme=='https' and urlsplit(url).hostname for url in sources),'SCOPE_EVIDENCE')
    start,end=entry['interval']
    require(lo<=start<end<=hi and entry['matches'],'SCOPE_RANGE')
    if reason=='LOAN_OUT':
        require(any(owner==entry['borrower'] and owner!=cid and kind=='LOAN_IN' and a<=start and b and end<=b
                    and token==entry['registration'] for owner,a,b,kind,token in person['management']),
                'SCOPE_BORROWER')
    if reason=='YOUTH':
        require(entry.get('academy')==cid and entry.get('level') in ('U18','U19','U21','ACADEMY')
                and entry.get('basis')=='REVIEWED_ACADEMY_AND_NATIONAL_ROSTER','SCOPE_ACADEMY')
    if reason=='BEFORE_JOIN':
        require(end==entry['joined'] and any(owner==cid and kind=='FIRST_TEAM' and a>=end
                for owner,a,b,kind,token in person['management']),'SCOPE_SIGNING')


def scope_days(entry,rows):
    start,end=entry['interval']
    days={}
    for mid,signal in entry['matches'].items():
        row,=[x for x in rows if x[1:3]==['N',mid]]
        require(start<=row[0]<end and digest(row)==signal,'SCOPE_DAY')
        days.setdefault(row[0],[]).append(row)
    return days


def apply_events(db,folder,inputs,removed):
    from .historical_workload.engine import resume,persist
    pack=inputs.get('_reviewed_calendar') or {}
    state=resume(db,'event-reviews') or dict(clocks={},scores={})
    if pack.get('kind')=='event_review':
        inputs.pop('_reviewed_calendar')
        capture(folder,pack)
        if state.get('last')!=digest(pack):
            def body(ref):
                key=ref['sha256']
                path=folder/(key+'.response')
                require(key in pack['bodies'] and sha(path)==key and key not in removed,'EVENT_BODY')
                return path.read_bytes()
            views=resume(db,'views')
            active=active_windows(inputs)
            for x in pack['clocks']:
                entry=confirm_exit(db,x,body,views,active)
                state['clocks'].setdefault(x['unit'],{}).setdefault(x['player'],{})[x['match']]=entry
            for entry in pack.get('scope',()):
                days=bind_scope(db,entry,views,active)
                book=state.setdefault('scope',{}).setdefault(entry['unit'],{}).setdefault(entry['player'],{})
                for day,signals in days.items():
                    previous=book.get(day)
                    if previous:
                        require(entry.get('supersedes')==previous['token'],'SCOPE_DUPLICATE')
                    book[day]=dict(review=entry,signals=signals,token=digest(entry))
            for x in pack['scores']:
                mid=x['match']
                row=dict(db.execute('SELECT * FROM matches WHERE match_id=?',(mid,)).fetchone())
                require(digest(row)==x['before'] and row['match_state']=='COMPLETED','SCORE_DRIFT')
                src=x['source']
                registered=dict(refs(db,mid,row))[src['sha256']]
                require(all(registered[k]==v for k,v in src.items()),'SCORE_SOURCE')
                result=read_score(row,src,body(src))
                require(result['score']==x['score'] and result['penalties']==x['penalties'],'SCORE_CHECK')
                scope=[u for u,(lo,hi) in active.items() if int(u.split(':')[0]) in
                       (row['home_id'],row['away_id']) and lo<=row['local_date']<hi]
                record=dict(result,source=src,original=row['result'],units=scope)
                state['scores'][mid]=record
                if scope:
                    meta=json.loads(row['metadata_json'])
                    meta['shootout']=record
                    canonical=' - '.join(map(str,result['score']))
                    db.execute('UPDATE matches SET result=?,metadata_json=? WHERE match_id=?',
                               (canonical,encoded(meta),mid))
                else:
                    require(pair(row['result'])==result['score'],'FROZEN_RESULT')
            state['last']=digest(pack)
            persist(db,'event-reviews',state)
    for item in state['scores'].values():
        require(item['source']['sha256'] not in removed,'WITHDRAWN_SCORE')


def before_join(db,cid,pid,day):
    return reviewed_day(db,cid,pid,day,'BEFORE_JOIN')


def reviewed_day(db,cid,pid,day,status):
    """Replay only a reviewed national match day whose signal set still matches."""
    from .historical_workload.engine import resume
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='historical_workload_state'").fetchone():
        return None
    if not db.execute("SELECT 1 FROM historical_workload_state WHERE name='event-reviews' AND instr(value,?)",
                      (day,)).fetchone():
        return None
    p=str(pid)
    book=resume(db,'event-reviews').get('scope',{})
    matches=[(unit,group[p][day]) for unit,group in book.items() if unit.startswith(str(cid)+':')
             and day in group.get(p,{})]
    if len(matches)!=1:return None
    unit,note=matches[0]
    entry=note['review']
    if status not in ('BEFORE_JOIN','YOUTH') or entry['status']!=status:return None
    withdrawn=set(resume(db,'withdrawn-proofs') or [])
    require(note['token']==digest(entry) and entry['unit']==unit and entry['player']==p,'ARRIVAL_BINDING')
    if note['token'] in withdrawn:return None
    person=resume(db,'views')[unit][p]
    periods=person['periods']
    lo,hi=periods[0][0],periods[-1][1]
    require(lo<=day<hi and person['player']==p and db.execute(
        'SELECT 1 FROM players WHERE player_id=? AND display_name=?',(pid,entry['name'])).fetchone(),'ARRIVAL_PLAYER')
    validate_scope(db,entry,person,lo,hi)
    if status=='BEFORE_JOIN' and not any(owner==cid and kind=='FIRST_TEAM' and joined>=entry['joined'] and ref and ref not in withdrawn
               for owner,joined,end,kind,ref in person['management']):return None
    if any(owner==cid and start<=day and (not end or end>day)
           for owner,start,end,kind,ref in person['management']):return None
    if db.execute("""SELECT 1 FROM club_management_events WHERE club_id=? AND player_id=?
           AND verification_status='VERIFIED' AND coalesce(effective_from,observed_on)<=?
           AND coalesce(end_exclusive,'9999')>?""",(cid,pid,day,day)).fetchone():return None
    if db.execute("""SELECT 1 FROM player_match_minutes p JOIN matches m USING(match_id)
          WHERE p.club_id=? AND p.player_id=? AND m.local_date=?""",(cid,pid,day)).fetchone():return None
    raw=[[d,'N',m,n,r] for d,m,n,r in db.execute("""SELECT madrid_date,match_id,minutes,participation_status
          FROM international_appearances JOIN international_matches USING(match_id)
          WHERE player_id=? AND madrid_date>=? AND madrid_date<?""",(pid,*entry['interval']))]
    days=scope_days(entry,raw)
    actual=[r for r in raw if r[0]==day]
    if not actual or sorted(actual)!=sorted(days.get(day,[])) or sorted(actual)!=sorted(note['signals']):return None
    if any(r[0]==day for bucket in ('included','unattributed') for r in person[bucket]):return None
    if sorted(r for r in person['supplementary'] if r[0]==day)!=sorted(actual):return None
    if status=='YOUTH':
        if len(set(entry['sources']))<2 or set(entry.get('evidence',[])) & withdrawn:return None
        return dict(token=note['token'],day=day,level=entry['level'],signals=digest(sorted(actual)))
    return dict(token=note['token'],day=day,joined=entry['joined'],signals=digest(sorted(actual)))
