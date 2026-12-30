"""Join a signed-off calendar excerpt to an independent player-linked report.
No club, player, tournament year or scheduled fixture is hard-coded here.
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json
import re
import sqlite3

from ops.cloud.historical_workload import facts, identity
from ops.cloud.historical_workload.view import plus
from .intake import read, data, previous, require
from .periods import clean
from .tenure import text
from .rosters import canonical, same_score


def source(work, ref):
    require(re.fullmatch('[a-z0-9.-]+',ref['bucket']) and not ref['bucket'].startswith('.'),'BUCKET')
    folder=work/ref['bucket']
    rec=previous(folder)[ref['url']]
    require(rec['sha256']==ref['sha256'],'ARCHIVE_HASH')
    return data(rec,folder)


def kickoff(day, clock, zone=None):
    if zone:
        local=datetime.strptime(day+' '+clock,'%Y-%m-%d %I.%M%p').replace(tzinfo=ZoneInfo(zone))
    else:
        stamp=clock.replace('−','-')
        offsets=re.findall(r'UTC([+-]\d{1,2})(?![:\d])',stamp)
        require(len(offsets)==1 and abs(int(offsets[0]))<=14,'OFFSET')
        times=re.findall(r'(\d{1,2}:\d\d)(?:\s*([ap]m))?',stamp.split('UTC')[0])
        require(times,'MISSING_CLOCK')
        time,ap=times[-1]
        local=datetime.strptime(day+' '+time+ap,'%Y-%m-%d %I:%M%p' if ap else '%Y-%m-%d %H:%M')
        local=local.replace(tzinfo=timezone(timedelta(hours=int(offsets[0]))))
    return local.astimezone(timezone.utc).isoformat()


def calendar(db,work,entry,rec,line):
    from .registersheets import fixture
    day=entry['day']
    parts=re.findall(r'Match report: (.+?) vs[.] (.+?) (\d+)[–-](\d+)(?: |$)',line)
    require(len(parts)==1,'PAIR')
    h,a,x,y=parts[0]
    require(sorted(map(canonical,(h,a)))==entry['parties'],'PARTIES')
    snippet=entry['excerpt']
    ref=entry['source']
    raw=source(work,ref)
    require(snippet in text(clean(raw.decode())) and entry['clock'] in snippet,'CALENDAR_WITNESS')
    if entry.get('zone'):
        require(datetime.fromisoformat(day).strftime('-%d-%B-%Y-').lower() in ref['url'],'MATCH_DAY')
        panel=facts.eleven(raw)
        require(list(map(canonical,panel['teams']))==[canonical(h),canonical(a)] and
                all(n+' '+label in panel['headings'] for n,label in zip((x,y),panel['teams'])),'HEADER')
        require('Friendly' in line and entry['competition']=='SENIOR_FRIENDLY','CUP')
    else:
        require(day in snippet and canonical(h+' '+x+'–'+y+' '+a) in
                canonical(snippet.replace('( a.e.t. )','')),'SCORE')
    utc=kickoff(day,entry['clock'],entry.get('zone'))
    for home,away,score in db.execute("""select h.display_name,a.display_name,m.score
             from international_matches m join football_teams h on h.team_key=m.home_team_key
             join football_teams a on a.team_key=m.away_team_key
             where h.level='SENIOR' and a.level='SENIOR' and abs(julianday(m.madrid_date)-julianday(?))<=1""",(day,)):
        require(not same_score(h,a,x,y,home,away,score),'EXISTING')
    url=rec['url']
    f=dict(provider='National Football Teams',native=url.split('/')[-2],level='SENIOR',
           day=identity.madrid(utc),kickoff=utc,duration=120 if '( a.e.t. )' in snippet else 90,
           competition='OFFICIAL_COMPETITION:'+entry['competition'],teams=[h,a],score=x+'-'+y,
           source=dict(url=url,sha256=rec['sha256'],acquired_at=rec['response_timestamp'],calendar=entry))
    mid,_=facts.nt.fixture(db,f)
    db.execute("update international_matches set identity_status='VERIFIED_PROVIDER_RECORD' where match_id=?",(mid,))
    require(fixture(db,data(rec,work/'register-national-football-teams').decode(),day,line)[0]==mid,'BACKLINK')
    return mid


def prepare(db,job):
    db.execute('create table intake_calendar(url text primary key, result text, proof text)')
    if not (job.work/'second-pass.json').exists():
        return
    obj=read(job.work/'second-pass.json')
    refs=previous(job.work/'register-national-football-teams')
    for item in obj.get('duplicates',[]):
        facts.atomic(db,lambda:reconcile_day(db,job.work,item))
    for item in obj.get('verified_sides',[]):
        facts.atomic(db,lambda:independent_side(db,job.work,item))
    for entry in obj['fixtures']:
        for url,line in db.execute('select distinct report,entry from intake_caps where day=? order by report,pid',
                                   (entry['day'],)).fetchall():
            if url not in refs or db.execute('select 1 from intake_calendar where url=?',(url,)).fetchone():
                continue
            try:
                result=facts.atomic(db,lambda:calendar(db,job.work,entry,refs[url],line))
            except (ValueError,KeyError,sqlite3.IntegrityError) as exc:
                if str(exc)=='PARTIES':
                    continue
                result='REVIEW:'+str(exc)
            db.execute('insert into intake_calendar values(?,?,?)',(url,result,json.dumps(entry)))
    print('calendar',[(r[0].split('/')[-1],r[1]) for r in db.execute("select * from intake_calendar where result like 'REVIEW:%'")])


def adjudicate(db,job,events):
    """Record reviewed playing status only for matched signals. Never extrapolate across loans."""
    db.execute('create table intake_decisions(cid integer,pid integer,day text,status text,proof text,primary key(cid,pid,day))')
    if not (job.work/'adjudication.json').exists():
        return
    from .official import evidence
    cache={}
    for check in read(job.work/'second-pass.json').get('reserves',[]):
        require(check['status']=='YOUTH' and check['text'] in text(clean(source(job.work,check['source']).decode())),
                'RESERVE_ROSTER')
        for day, in db.execute('''select m.madrid_date from international_matches m join international_appearances
                 using(match_id) where player_id=? and madrid_date>=? and madrid_date<?''',
                  (check['pid'],check['start'],check['end'])):
            db.execute('insert into intake_decisions values(?,?,?,?,?)',
                       (check['cid'],check['pid'],day,check['status'],json.dumps(check)))
    for correction in read(job.work/'second-pass.json').get('roster_changes',[]):
        cid,pid=correction['cid'],correction['pid']
        row,=db.execute('select * from club_management_events where player_id=? and club_id=?',(pid,cid)).fetchall()
        prior=json.loads(row['source_json'])
        require(prior['sha256']==correction['original'] and row['reason']=='DATED_TRANSFER_AND_PANEL_AGE',
                'CAREER_CHANGED')
        for doc in correction['documents']:
            source(job.work,doc)
        start=correction['promoted']
        boundary=start or row['end_exclusive']
        for day, in db.execute('''select m.local_date from player_match_minutes join matches m using(match_id)
                where player_id=? and club_id=? and local_date<?''',(pid,cid,boundary)):
            proof=dict(correction,status='YOUTH',day=day)
            db.execute('insert into intake_decisions values(?,?,?,?,?)',(cid,pid,day,'YOUTH',json.dumps(proof)))
        db.execute('create table if not exists intake_previous_period(event_id text primary key, original text, decision text)')
        db.execute('insert into intake_previous_period values(?,?,?)',(row['event_id'],json.dumps(dict(row)),json.dumps(correction)))
        span,=[v for v in events[str(pid)] if v[0]==cid and v[4]==prior['sha256']]
        if start:
            require(row['effective_from']<start<row['end_exclusive'],'UPGRADE_DATE')
            span[1]=start
            db.execute('update club_management_events set effective_from=?,source_json=? where event_id=?',
                 (start,json.dumps(dict(prior,correction=correction)),row['event_id']))
        else:
            events[str(pid)].remove(span)
            db.execute('delete from club_management_events where event_id=?',(row['event_id'],))
    for adjust in read(job.work/'second-pass.json').get('ends',[]):
        cid,pid=adjust['cid'],adjust['pid']
        end=adjust['end']
        row,=db.execute('select * from club_management_events where player_id=? and club_id=? and end_exclusive>?',
                        (pid,cid,end)).fetchall()
        prior=json.loads(row['source_json'])
        require(prior['sha256']==adjust['original'] and row['effective_from']<end<row['end_exclusive'],'OPEN_HISTORY_CHANGED')
        proof=json.loads(db.execute('select body from intake_intervals where cid=? and pid=?',(cid,pid)).fetchone()[0])
        out,=[a for a in proof['seasons'] if a.get('section')=='Out' and a.get('day')==plus(end,-1)]
        require(out['sha256']==adjust['transfer']['sha256'] and any(
            a==int(end[:4]) and label==adjust['destination'] and not loan for a,b,label,loan in proof['history']),'NO_TRANSFER')
        for ref in (adjust['transfer'],adjust['biography']):
            source(job.work,ref)
        require(not db.execute('''select 1 from player_match_minutes join matches using(match_id)
                   where player_id=? and club_id=? and local_date>=?''',(pid,cid,end)).fetchone(),'LATER_SQUAD')
        record=dict(prior,prior_end=row['end_exclusive'],correction=adjust)
        db.execute('update club_management_events set end_exclusive=?,source_json=? where event_id=?',
                   (end,json.dumps(record,sort_keys=True),row['event_id']))
        span,=[v for v in events[str(pid)] if v[0]==cid and v[2]==row['end_exclusive'] and v[4]==prior['sha256']]
        span[2]=end
    for row in read(job.work/'adjudication.json'):
        pid,cid=row['pid'],row['cid']
        require(row['status'] in ('FIRST_TEAM','YOUTH','TRANSFERRED_OUT','MANAGEMENT_ENDED') and row['basis'],'DECISION')
        require(len(row['documents'])>=1 and row['name']==db.execute(
             'select display_name from players where player_id=?',(pid,)).fetchone()[0],'IDENTITY')
        for doc in row['documents']:
            if doc['url'] not in cache:
                source(job.work,doc)
                cache[doc['url']]=doc['sha256']
            require(cache[doc['url']]==doc['sha256'],'WITNESS')
        for day,domain,mid,mins in row['signals']:
            if domain=='C':
                check=db.execute("""select p.minutes from player_match_minutes p join matches m using(match_id)
                    where p.club_id=? and p.player_id=? and m.local_date=? and p.match_id=?""",(cid,pid,day,mid)).fetchone()
            else:
                require(domain=='N','SIGNAL')
                check=db.execute("""select a.minutes from international_appearances a join international_matches m using(match_id)
                    where a.player_id=? and m.madrid_date=? and a.match_id=?""",(pid,day,mid)).fetchone()
            require(check and check[0]==mins,'SIGNAL_CHANGED')
            proof=dict(row['documents'][0],documents=row['documents'],basis=row['basis'],status=row['status'],
                       player_id=pid,club_id=cid,match_id=mid,day=day,location='reviewed registration and dated signal')
            db.execute('insert into intake_decisions values(?,?,?,?,?)',(cid,pid,day,row['status'],json.dumps(proof)))
            if row['status']=='FIRST_TEAM':
                require(evidence(db,events,pid,cid,day,plus(day,1),'FIRST_TEAM',row['observed'],proof,
                                 'DAY','DATED_REGISTRATION_REVIEW'),'OVERLAPPING_REGISTRATION')

def reconcile_day(db,work,item):
    """Preserve both headers. Move only an empty calendar stub onto the played fixture."""
    stub,played=item['stub'],item['played']
    a,b=[db.execute('select * from international_matches where match_id=?',(v,)).fetchone() for v in (stub,played)]
    require(all(a[k]==b[k] for k in ('home_team_key','away_team_key','competition_key','score','duration_minutes'))
            and a['score'] and plus(a['madrid_date'],1)==b['madrid_date'],'PHYSICAL_MATCH')
    require(not db.execute('select 1 from international_appearances where match_id=?',(stub,)).fetchone()
            and db.execute('select 1 from international_appearances where match_id=?',(played,)).fetchone(),'STUB')
    raw=source(work,item['report'])
    require(json.loads(b['metadata_json'])['source']['sha256']==item['report']['sha256']
            and json.loads(a['metadata_json'])['source']['sha256']==item['header_sha256']
            and item['witness'] in text(raw.decode()),'ALIAS_SOURCE')
    instant=datetime.fromisoformat(a['kickoff_utc'])
    local=datetime.strptime(item['civil_time'],'%Y-%m-%d %H:%M').replace(tzinfo=ZoneInfo(item['zone']))
    require(instant==local and identity.madrid(instant.isoformat())==a['madrid_date'],'DATE')
    db.execute('create table if not exists intake_alias(stub text primary key,played text,proof text)')
    db.execute('insert into intake_alias values(?,?,?)',(stub,played,json.dumps(dict(originals=[dict(a),dict(b)],decision=item))))
    db.execute('update international_match_provider_ids set match_id=? where match_id=?',(played,stub))
    db.execute('delete from international_matches where match_id=?',(stub,))
    meta=json.loads(b['metadata_json'])
    meta.update(calendar_reconciliation=item,original_source=json.loads(a['metadata_json'])['source'])
    db.execute('update international_matches set kickoff_utc=?,madrid_date=?,metadata_json=? where match_id=?',
               (a['kickoff_utc'],a['madrid_date'],json.dumps(meta,sort_keys=True),played))


def independent_side(db,work,item):
    from .registersheets import fixture
    pid,day,ref=item['pid'],item['day'],item['report']
    link=item['history']
    native=link['url'].rstrip('/').split('/')[-1]
    history=source(work,link)
    raw=source(work,ref)
    other=source(work,item['crosscheck'])
    entry=db.execute('select entry from intake_caps where pid=? and day=? and report=?',
                     (pid,day,item['crosscheck']['url'])).fetchone()
    game=fixture(db,other.decode(),day,entry[0])
    matches=facts.nt.match_links(history,item['side'],day,plus(day,1),personal=True)
    require(any(x['url']==ref['url'] and x['score']==game[7] and x['day']==day and
                list(map(canonical,x['teams']))==list(map(canonical,game[5:7])) for x in matches),'DIRECTORY')
    header=item['side']
    panel=facts.eleven(raw)
    row=dict(duration=game[2],timelines=panel['tables'])
    indices,players=facts.sheet_side(row,header,panel['teams'][header])
    require(row['ledger_verified'][header] and indices[native]==[(item['label'],'Starting lineup')],'CLOSED_LEDGER')
    role,minutes,changes=players[native]
    team,=[game[i+3] for i in range(2) if canonical(header)==canonical(game[5+i])]
    profile,proof=db.execute('select profile,proof from intake_register where pid=?',(pid,)).fetchone()
    require(json.loads(proof)['name']==item['full_name'] and
            item['label'].split()[-1]==item['full_name'].split()[-1] and
            profile.split('.com')[-1] in other.decode() and item['full_name'] in text(other.decode()),'CROSS_ID')
    proof=dict(ref,provider='11v11',player_key=native,provider_match_id=ref['url'].rstrip('/').rsplit('-',1)[-1],
               label=item['label'],location=header+'/Starting lineup',events=changes,closed_side=True,link=item)
    require(facts.promote(db,game[0],pid,team,game[1],role,minutes,proof)=='ADD','CONFLICT')
