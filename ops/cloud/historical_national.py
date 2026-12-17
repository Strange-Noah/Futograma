"""Historical-only national observation policy and source adapters."""
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from squad_pipeline.international_store import digest
from ops.cloud.historical_uefa_sheet import normalized,require

VERSION='national-graded-v2'
CLOSED={'COMPLETE','NOT_APPLICABLE','VERIFIED_FACTS_PARTIAL_COVERAGE','NO_RECORD_FOUND'}


def totals(db):
    return db.execute('SELECT (SELECT count(*) FROM international_matches),count(*),'
                      'coalesce(sum(minutes),0) FROM international_appearances').fetchone()


def increment(db,before):
    return [a-b for a,b in zip(totals(db),before)]


def participation(role,minutes,sheet):
    require(type(minutes) is int and 0<=minutes<=150,'MINUTES_REQUIRED')
    if role in ('STARTER','SUBSTITUTE_USED','PLAYED_ROLE_UNKNOWN'):
        require(minutes>0,'POSITIVE_MINUTES_REQUIRED')
    else:
        require(minutes==0 and (role=='UNUSED_SUBSTITUTE' or
                (role=='NOT_IN_MATCHDAY_SQUAD' and sheet)),'NO_EXPLICIT_NONPARTICIPATION')
    return role


def resolve(items,verify):
    matches={}
    reasons=[]
    for row in items:
        try:verify(row)
        except (KeyError,TypeError,ValueError) as exc:reasons.append(str(exc)[:64])
        else:matches[digest(row)]=row
    require(matches,'NO_REPORT_BINDING:'+','.join(sorted(set(reasons))))
    require(len({digest(r.get('selection',r)) for r in matches.values()})==1,'REPORT_CONFLICT')
    return list(matches.values())


def identity(label,players,bound_id):
    ids={pid for pid,name in players if normalized(name)==normalized(label)}
    if bound_id is not None:
        require(bound_id in ids,'IDENTITY_CONFLICT')
        return bound_id
    require(len(label.split())>=2 and len(ids)==1,'IDENTITY_REVIEW')
    return ids.pop()


def compare(want,got):
    from collections import Counter
    return dict(missing=sorted((Counter(want)-Counter(got)).elements()),
                unexpected=sorted((Counter(got)-Counter(want)).elements()))


def madrid(value):
    stamp=datetime.fromisoformat(value)
    require(stamp.tzinfo,'TIMEZONE_REQUIRED')
    return stamp.astimezone(ZoneInfo('Europe/Madrid')).date().isoformat()


def cache_key(team,level,start,end,token,provider):
    return digest([VERSION,provider,team,level,start,end,token])


def overlaps(begin,until,start,end):
    return not ((begin and begin[:10]>=end) or (until and until[:10]<=start))


def uncovered(start,end,periods):
    result=[]
    cursor=start
    for lo,hi in sorted(periods):
        if hi<=cursor or lo>=end:continue
        if cursor<lo:result.append([cursor,lo])
        cursor=max(cursor,hi)
    if cursor<end:result.append([cursor,end])
    return result


def classify(level,ran,complete,facts,missing,conflict):
    if conflict:return 'UNRESOLVED_CONFLICT'
    if missing:return 'MISSING_FACT'
    if not ran:return 'UNINVESTIGATED'
    if complete:return 'COMPLETE'
    if not re.fullmatch(r'U(?:1[5-9]|2[0-3])',level):return 'WINDOW_REQUIRED'
    return 'VERIFIED_FACTS_PARTIAL_COVERAGE' if facts else 'NO_RECORD_FOUND'


def routes(label,year):
    slug=label.lower().replace(' ','-')
    if not re.fullmatch('[a-z]+(-[a-z]+)*',slug) or not 1900<=year<=2100:return []
    return [f'https://www.11v11.com/teams/{slug}/tab/matches/season/{year}/']


# INGEST
from datetime import timezone
import json
import sqlite3
from squad_pipeline.international_store import evidence,team,put_match,put_appearance,encoded
from squad_pipeline.roster_policy import dated_roster_decision,latest
from squad_pipeline.quality_pipeline import verify_participation
from squad_pipeline.minute_policy import select

CUPS={'UNL':'OFFICIAL_COMPETITION:UEFA_NATIONS_LEAGUE','EURO':'OFFICIAL_COMPETITION:EUROPEAN_QUALIFIERS'}


def itinerary(record):
    link=record['source']['url']
    m=re.fullmatch(r'https://www\.uefa\.com/newsfiles/(UNL|EURO)/\d{4}/(\d+)_FR\.pdf',link)
    require(m,'REPORT_ROUTE')
    v=record['selection']
    day=record['date']
    stamp=datetime.fromisoformat(day+'T'+v['time']).replace(tzinfo=ZoneInfo('Europe/Paris'))
    return dict(provider='UEFA',native=m[2],teams=v['teams'],level='SENIOR',day=day,
                kickoff=stamp.astimezone(timezone.utc).isoformat(),competition=CUPS[m[1]],duration=v['duration'],
                score='-'.join(map(str,v['score'])),source=record['source'],shootout=v.get('shootout'))


def fixture(db,f):
    source=dict(f['source'],provider=f['provider'],location='match/'+f['native'])
    eid=evidence(db,source,'OFFICIAL_FIXTURE','RAW_RESPONSE_VERIFIED')
    keys=[]
    for label in f['teams']:
        found=[k for k,name in db.execute("SELECT team_key,display_name FROM football_teams WHERE team_type='NATIONAL' AND level=?",
                                     (f['level'],)) if normalized(label)==normalized(name)]
        require(len(found)<=1,'TEAM_IDENTITY_CONFLICT')
        keys.append(found[0] if found else team(db,label,f['level'],eid))
    home,away=keys
    existing=list(db.execute("""SELECT * FROM international_matches WHERE madrid_date=?
                AND (home_team_key IN (?,?) OR away_team_key IN (?,?))""",(f['day'],*keys,*keys)))
    prior=db.execute('SELECT match_id FROM international_match_provider_ids WHERE provider=? AND provider_match_id=?',
                    (f['provider'],f['native'])).fetchone()
    require(len(existing)<=1,'MULTIPLE_SAME_TEAM_FIXTURES')
    if existing:
        row=existing[0]
        require([row['home_team_key'],row['away_team_key']]==keys and row['competition_key']==f['competition']
            and row['match_state'] in ('FINISHED','COMPLETED') and
            re.sub(r'\s+','',row['score'] or '').replace(':','-')==f['score'],'PHYSICAL_MATCH_CONFLICT')
        if f['kickoff']:
            require(datetime.fromisoformat(row['kickoff_utc'])==datetime.fromisoformat(f['kickoff'])
                    and row['duration_minutes'] in (None,f['duration']),'TIME_OR_DURATION_CONFLICT')
        mid=row['match_id']
        require(not prior or prior[0]==mid,'PROVIDER_CONFLICT')
        if not prior:
            db.execute('INSERT INTO international_match_provider_ids VALUES(?,?,?,?)',(f['provider'],f['native'],mid,eid))
        return mid,keys
    require(not prior,'PROVIDER_MATCH_DATE_CONFLICT')
    day_only=not f['kickoff']
    require((day_only and f['provider']=='FFF_PROFILE' and re.fullmatch('U[12][0-9]',f['level']))
             or (not day_only and madrid(f['kickoff'])==f['day']),'MATCH_DATE_PRECISION')
    match=dict(match_id='nt_'+digest([f['day'],keys,f['competition'],f['level']])[:24],
        home_team_key=home,away_team_key=away,kickoff_utc=f['kickoff'],madrid_date=f['day'],
        competition_key=f['competition'],match_state='COMPLETED',score=f['score'],duration_minutes=f['duration'],
        extra_time_status=None if day_only else ('EXTRA_TIME' if f['duration']==120 else 'REGULATION'),
        identity_status='OFFICIAL_PROFILE_DATE_ONLY' if day_only else 'VERIFIED_OFFICIAL_REPORT',
        metadata_json=encoded(dict(policy=VERSION,source=source,shootout=f.get('shootout'),
                        precision='FEDERATION_DATE' if day_only else 'UTC',level=f['level'])))
    return put_match(db,match,f['provider'],f['native'],eid),keys


def write_fact(db,mid,pid,own,day,native,role,minutes,proof,scope):
    participation(role,minutes,scope=='COMPLETE_MATCHDAY_SQUAD')
    old=db.execute('SELECT represented_team_key,participation_status,minutes FROM international_appearances '
                   'WHERE match_id=? AND player_id=?',(mid,pid)).fetchone()
    if old:
        require(old[0]==own and old[1]==role and old[2] is not None and abs(old[2]-minutes)<=5,'EXISTING_FACT_CONFLICT')
        return None
    direct=scope=='OFFICIAL_PLAYER_HISTORY'
    claim=dict(match_id=mid,player_id=pid,represented_team_key=own,minutes=minutes,
        participation_status=role,evidence_scope=scope,minutes_precision=('EXPLICIT_NONPARTICIPATION' if minutes==0
                else 'OFFICIAL_REPORTED' if direct else 'DERIVED_CLOCK'),
        verification_status='VERIFIED_OFFICIAL_RECORD',revision=1,metadata_json=encoded(dict(source=proof,policy=VERSION)))
    if minutes:claim['reported_minutes' if direct else 'derived_minutes']=minutes
    if role!='PLAYED_ROLE_UNKNOWN':
        require(select([dict(status=role,minutes=minutes,provider='OFFICIAL_REPORTED' if direct else 'DERIVED_CLOCK')])['accepted'],
                'MINUTE_POLICY')
        result=verify_participation(db,mid,dict(claim,provider_player_id=native),proof,day,'BACKFILL')
        require(result['decision']=='ACCEPT','PARTICIPATION_QUALITY')
    else:
        require(direct and proof.get('player_url') and native,'OFFICIAL_MINUTE_SOURCE_REQUIRED')
    eid=evidence(db,proof,scope,'RAW_RESPONSE_VERIFIED')
    require(put_appearance(db,claim),'WRITE_CONFLICT')
    db.execute('INSERT INTO international_fact_evidence VALUES(?,?,?,?,?,?,?)',
               (mid,pid,eid,'lineup_and_minutes',encoded(claim),1,'OFFICIAL_RECORD'))
    require(not put_appearance(db,claim),'NON_IDEMPOTENT_FACT')
    return [mid,pid,eid,role,minutes]


def produce(db,checked,freezes,profiles):
    out=dict(accepted=[],held=[],verified=[],profiles=[],units={},fixtures=[],policy=VERSION)
    players=list(db.execute('SELECT player_id,display_name FROM players WHERE display_name IS NOT NULL'))
    dossiers=latest(db)
    def windows(day,pid):
        return {k:x['unit']['club_id'] for k,x in freezes.items() if x['unit']['start']<=day<x['unit']['end_exclusive']
                and pid in map(int,x['player_ids'])}
    def register(f,entries):
        day=f['day']
        target=[]
        for side,label,role,minutes,binding in entries:
            if not any(normalized(name)==normalized(label) for _,name in players):continue
            try:
                pid=identity(label,players,binding)
                require(len({p for p,x in players if normalized(x)==normalized(label)})==1,'AMBIGUOUS_CROSS_PROVIDER_NAME')
                eligible=windows(day,pid)
                if not eligible:continue
                ids={str(x[0]) for x in db.execute("SELECT DISTINCT provider_player_id FROM verified_identity_links "
                     "WHERE player_id=? AND provider='FotMob' AND provider_player_id IS NOT NULL",(pid,))}
                require(len(ids)==1,'UNVERIFIED_PLAYER')
                native=ids.pop()
                require(db.execute("SELECT count(DISTINCT player_id) FROM verified_identity_links WHERE provider='FotMob' "
                        "AND provider_player_id=?",(native,)).fetchone()[0]==1,'AMBIGUOUS_PROVIDER')
                if binding is not None:require(native==str(f['provider_id']),'PROVIDER_PLAYER_ID')
                if f['level']=='SENIOR':
                    # Team history is one route for a sheet with no provider player ID.
                    links={normalized(x[0]) for x in db.execute("""SELECT DISTINCT t.display_name FROM football_teams t
                        WHERE t.level='SENIOR' AND t.team_key IN (
                        SELECT represented_team_key FROM international_appearances WHERE player_id=?
                        UNION SELECT team_key FROM national_affiliation_events WHERE player_id=? AND evidence_id IS NOT NULL
                        AND (effective_from IS NULL OR substr(effective_from,1,10)<=?)
                        AND (end_exclusive IS NULL OR substr(end_exclusive,1,10)>?))""",(pid,pid,day,day))}
                    require(links=={normalized(f['teams'][side])},'REPRESENTATIVE_LINK_REQUIRED')
                participation(role,minutes,True)
                target.append((pid,side,native,role,minutes,eligible))
            except (ValueError,TypeError) as exc:out['held'].append([day,label,str(exc)])
        if not target:return
        db.execute('SAVEPOINT national_fixture')
        try:
            mid,keys=fixture(db,f)
            for pid,side,native,role,minutes,eligible in target:
                # National selection is a fact independent of a club's right to
                # manage the player. Coverage adjudicates that right separately.
                proof=dict(f['source'],provider=f['provider'],location=f['native']+'/'+str(pid),
                           player=pid,team=keys[side],day=day,units=sorted(eligible),
                           management={k:dated_roster_decision(db,c,pid,day,dossiers)['cohort'] for k,c in eligible.items()})
                if f.get('player_url'):proof.update(player_url=f['player_url'],club_interval=f['club_interval'],
                        profile=f['profile'],athlete_id=native)
                db.execute('SAVEPOINT national_person')
                try:
                    change=write_fact(db,mid,pid,keys[side],day,native,role,minutes,proof,
                                    'COMPLETE_MATCHDAY_SQUAD' if f['level']=='SENIOR' else 'OFFICIAL_PLAYER_HISTORY')
                except (ValueError,sqlite3.IntegrityError) as exc:
                    db.execute('ROLLBACK TO national_person')
                    out['held'].append([mid,pid,str(exc)])
                else:
                    if change:out['accepted'].append(change)
                    else:out['verified'].append([mid,pid,role,minutes])
                    for unit in eligible:out['units'][unit]=out['units'].get(unit,0)+1
                finally:db.execute('RELEASE national_person')
            out['fixtures'].append([mid,f['native'],day,f['level']])
        except (ValueError,sqlite3.IntegrityError) as exc:
            db.execute('ROLLBACK TO national_fixture')
            out['held'].append([day,f['native'],str(exc)])
        finally:db.execute('RELEASE national_fixture')
    groups={}
    for r in checked:
        f=itinerary(r)
        groups.setdefault((f['day'],tuple(f['teams']),f['competition']),[]).append(r)
    for k,items in groups.items():
        try:records=resolve(items,lambda r:None)
        except ValueError as exc:
            out['held'].append([k,str(exc)])
            continue
        r=records[0]
        f=itinerary(r)
        entries=[]
        for i,side in enumerate(('home','away')):
            panel=list(r['selection']['sides'][side].values())
            for v in panel:
                if sum(normalized(t['name'])==normalized(v['name']) for t in panel)!=1:
                    out['held'].append([f['day'],v['name'],'DUPLICATE_NAME'])
                    continue
                entries.append((i,v['name'],v['status'],v['minutes'],None))
        register(f,entries)
    for row in profiles:
        try:
            person,events=profile(row)
            pid=int(row['player'])
            require(any(normalized(row['club'])==normalized(name) for cid,name in db.execute('SELECT club_id,name FROM clubs')
                        if any(x['unit']['club_id']==cid and pid in map(int,x['player_ids']) for x in freezes.values())),
                        'UNBOUND_PROFILE_CLUB')
            out['profiles'].append(dict(player=row['player'],matches=len(events),source=row['source']))
            for event in events:
                require(row['unit'] in windows(event['day'],pid),'PROFILE_OUTSIDE_FREEZE')
                register(event,[(event['teams'].index('France'),person,event['role'],event['minutes'],int(row['player']))])
        except (ValueError,KeyError,IndexError,TypeError) as exc:out['held'].append([row['player'],str(exc)])
    return out


def flatten(raw):
    import html
    s=re.sub(r'(?is)<(script|style)\b[^>]*>.*?</\1>',' ',raw.decode('utf-8-sig'))
    return ' '.join(html.unescape(re.sub('<[^>]+>',' ',s)).split())


def profile(row):
    from ops.cloud.historical_reviewed_sources import approved_url
    ref=row['source']
    require(approved_url(ref['url'])=='www.fff.fr','PROFILE_HOST')
    raw=row['raw']
    import hashlib
    require(hashlib.sha256(raw).hexdigest()==ref['sha256'],'PROFILE_DIGEST')
    title=re.search(rb'(?is)<h1\b[^>]*>(.*?)</h1>',raw) or re.search(rb'(?is)<title>(.*?)</title>',raw)
    require(title,'PROFILE_HEADER')
    name=flatten(title[1]).split('|')[0].strip()
    require(normalized(name)==normalized(row['name']),'PROFILE_NAME')
    body=flatten(raw).replace('’',"'").replace('′',"'")
    club=row['club']
    spell=re.search(re.escape(club)+r"\s+de\s+(\d\d/\d{4})\s+à\s+(\d\d/\d{4}|aujourd'hui)",body,re.I)
    require(spell,'CLUB_SPELL')
    start=datetime.strptime(spell[1],'%m/%Y').strftime('%Y-%m')
    end=datetime.strptime(spell[2],'%m/%Y').strftime('%Y-%m') if spell[2][0].isdigit() else None
    roles={'Titulaire':'STARTER','Entré en jeu':'SUBSTITUTE_USED','Non entré en jeu':'UNUSED_SUBSTITUTE'}
    result=[]
    chunks=re.split(r'(?=\d{2}/\d{2}/\d{4}\s)',body)
    for block in chunks[1:]:
        day=datetime.strptime(block[:10],'%d/%m/%Y').date().isoformat()
        if not row['start']<=day<row['end_exclusive']:continue
        match=re.match(r"^\S+\s+(.+?)\s+-\s+(.+?)\s+(\d+\s*-\s*\d+)\s+(.+?)\s+(\d+)\s*'\s*.{0,50}?(Non entré en jeu|Entré en jeu|Titulaire)",block)
        require(match,'PROFILE_ROW:'+day)
        home,away,score,cup,minutes,role=match.groups()
        level=re.findall(r'\bU(?:1[5-9]|2[0-3])\b',cup)
        require(len(level)==1 and [home,away].count('France')==1,'PROFILE_SCOPE')
        require(start<day[:7] and (not end or day[:7]<end),'CLUB_BOUNDARY_MONTH')
        teams=[row.get('translations',{}).get(x,x) for x in (home,away)]
        token=digest([day,level[0],teams,cup])
        result.append(dict(provider='FFF_PROFILE',native=token,day=day,teams=teams,level=level[0],
            kickoff='',duration=None,score=score.replace(' ',''),competition='FFF:'+cup,
            minutes=int(minutes),role=roles[role],source=ref,player_url=ref['url'],
            provider_id=row['provider_id'],club_interval=[club,start,end],
            profile={k:v for k,v in row.items() if k!='raw'}))
    require(result and len({x['native'] for x in result})==len(result),'EMPTY_OR_DUPLICATE_HISTORY')
    return name,result


def annual(raw,label,year):
    body=flatten(raw)
    require(label.lower() in body.lower() and str(year) in body,'ANNUAL_HEADER')
    entries=[]
    for part in re.split(r'(?=\b\d{2} [A-Z][a-z]{2} \d{4}\s)',body)[1:]:
        m=re.match(r'^(\d{2} [A-Z][a-z]{2} \d{4}) (.+?) v (.+?) [WDL] (\d+-\d+)',part)
        if not m:continue
        day=datetime.strptime(m[1],'%d %b %Y').date().isoformat()
        if int(day[:4])==year and label in (m[2],m[3]):entries.append([day,m[2],m[3],m[4]])
    require(entries,'NO_APPLICABLE_YEAR')
    return entries


def discover(config,sources):
    routes_seen={}
    for item in config.get('profiles',[]):
        routes_seen[item['url']]=dict(item,kind='history')
    for item in config.get('seasons',[]):
        for url in routes(item['label'],item['year']):
            routes_seen[url]=dict(item,kind='annual')
    sources['discovery']=list(routes_seen)
    return routes_seen


def inspect_routes(requests,by_url,capture,db):
    from squad_pipeline.cloud.quality import sha
    profiles=[]
    reports=[]
    for url,item in requests.items():
        ref=by_url.get(url)
        report=dict(url=url,status=(ref or {}).get('status','DEFERRED'))
        reports.append(report)
        if not ref or not ref.get('sha256'):continue
        path=capture(ref['sha256'])
        require(path and sha(path)==ref['sha256'],'HISTORY_RAW_CHANGED')
        raw=path.read_bytes()
        if item['kind']=='history':
            from squad_pipeline.core import ROOT
            profiles.append(dict(item,source=ref,raw=raw,asset=str(path.relative_to(ROOT))))
            continue
        try:
            events=annual(raw,item['label'],item['year'])
            lo,hi=item['start'],item['end_exclusive']
            report['key']=cache_key(item['label'],'SENIOR',lo,hi,ref['sha256'],'11v11')
            events=[x for x in events if lo<=x[0]<hi]
            report['external']=events
            existing=[list(x) for x in db.execute("""SELECT m.madrid_date,h.display_name,a.display_name,m.score
                FROM international_matches m JOIN football_teams h ON h.team_key=m.home_team_key
                JOIN football_teams a ON a.team_key=m.away_team_key WHERE h.level='SENIOR' AND a.level='SENIOR'
                AND ? IN (h.display_name,a.display_name) AND m.madrid_date>=? AND m.madrid_date<?""",(item['label'],lo,hi))]
            report.update(status='LOCAL_DATE_DISCOVERY_ONLY',difference=compare(
                [encoded(x) for x in events],[encoded(x) for x in existing]))
        except (ValueError,UnicodeError) as exc:report.update(status=str(exc)[:120])
    return profiles,reports

