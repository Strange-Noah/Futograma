"""Historical-only national observation policy and source adapters."""
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from squad_pipeline.international_store import digest
from ops.cloud.historical_uefa_sheet import normalized,require

VERSION='national-graded-v4'
CLOSED={'SUPPLEMENTARY_OBSERVATION','COMPLETE','NOT_APPLICABLE','VERIFIED_FACTS_PARTIAL_COVERAGE','NO_RECORD_FOUND'}


def totals(db):
    return db.execute('SELECT (SELECT count(*) FROM international_matches),count(*),'
                      'coalesce(sum(minutes),0) FROM international_appearances').fetchone()


def increment(db,before):
    return [a-b for a,b in zip(totals(db),before)]


def participation(role,minutes,sheet,*,entered=False):
    require(type(minutes) is int and 0<=minutes<=150,'MINUTES_REQUIRED')
    if role in ('STARTER','SUBSTITUTE_USED','PLAYED_ROLE_UNKNOWN'):
        require(minutes>0 or (role=='SUBSTITUTE_USED' and entered),'POSITIVE_MINUTES_REQUIRED')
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


def match_tuple(day,home,away,score):
    return (day,home.casefold(),away.casefold(),(score or '').replace(' ','').replace(':','-'))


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
    if missing:return 'MATERIAL_FACT_MISSING'
    if not ran:return 'UNINVESTIGATED'
    if complete:return 'COMPLETE'
    if level!='SENIOR' and not re.fullmatch(r'U(?:1[5-9]|2[0-3])',level):return 'WINDOW_REQUIRED'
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


def exclusion_check(name,roster):
    if len(name.split())<2:return 'NAME_PRECISION_REQUIRED'
    if any(normalized(name)==normalized(x['name']) for x in roster):return 'CONFLICT_LISTED'
    if any(normalized(name.split()[-1]) in normalized(x['name']) for x in roster):return 'POSSIBLE_ALIAS'
    return 'NO_NAME_HIT'


def check_frozen(db,groups,reports):
    """Challenge past exclusions without updating their assets or classifications."""
    rows=[]
    for unit,g in groups.items():
        for item in g['items']:
            pid,mid=item['player'],item['match']
            out=dict(unit=unit,player=str(pid),match=mid,prior=item['classification'],sheets=[])
            rows.append(out)
            name=db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()
            if not name or not name[0]:continue
            for claim in item.get('evidence',[]):
                meta=json.loads(claim['claim'].get('metadata_json') or '{}')
                c=meta.get('source',{}).get('verified_fixture_context',{})
                if c.get('level')!='SENIOR' or not c.get('kickoff'):continue
                for r in reports:
                    f=itinerary(r)
                    if f['teams']!=[c.get('home'),c.get('away')] or datetime.fromisoformat(f['kickoff'])!=datetime.fromisoformat(c['kickoff']):continue
                    if f['score']!=(c.get('score') or '').replace(' ',''):continue
                    side=db.execute("SELECT display_name FROM football_teams WHERE team_key=? AND level='SENIOR'",(claim['team'],)).fetchone()
                    labels=list(map(normalized,f['teams']))
                    if not side or normalized(side[0]) not in labels:continue
                    panel=r['selection']['sides'][('home','away')[labels.index(normalized(side[0]))]]
                    out['sheets'].append(dict(source=r['source'],assessment=exclusion_check(name[0],panel.values())))
    return rows


WCQ_UEFA = 'OFFICIAL_COMPETITION:FIFA_WCQ_UEFA'


def european_group_day(day):
    # UEFA 2026 group windows (not play-offs or finals).
    # https://www.uefa.com/european-qualifiers/news/0294-1c916a81655d-47c1bac26fb9-1000--/
    windows = {3: (21, 25), 6: (6, 10), 9: (4, 9), 10: (9, 14), 11: (13, 18)}
    if day.year != 2025 or day.month not in windows:
        return False
    first, last = windows[day.month]
    return first <= day.day <= last and (day.month, day.day) not in {(3, 23), (6, 8)}


def group_competition(cup, day):
    """Use the local match date for edition checks on both 11v11 routes."""
    stage=re.fullmatch(r'(UEFA Nations League|CONCACAF Nations League|CONCACAF Gold Cup|Africa Cup of Nations|UEFA European Championship|FIFA World Cup)(?: [Ff]inals -)? (Round of (?:16|32)|Quarter-final|Semi-final|Final|Play-off|Group [A-L])(?: (?:1st|2nd) leg)?',cup)
    if stage:
        return {'UEFA Nations League':CUPS['UNL'],'CONCACAF Nations League':'OFFICIAL_COMPETITION:CONCACAF_NATIONS_LEAGUE',
                'CONCACAF Gold Cup':'OFFICIAL_COMPETITION:CONCACAF_GOLD_CUP',
                'Africa Cup of Nations':'OFFICIAL_COMPETITION:AFCON',
                'UEFA European Championship':'OFFICIAL_COMPETITION:UEFA_EURO',
                'FIFA World Cup':'OFFICIAL_COMPETITION:FIFA_WORLD_CUP'}[stage[1]]
    if re.fullmatch(r'FIFA World Cup Play-off (?:semi-final|final) Path [A-D]',cup):
        return WCQ_UEFA
    for pattern,code in (
        (r'Kirin Challenge Cup','KIRIN_CHALLENGE_CUP'),
        (r'CAFA Nations Cup Final','CAFA_NATIONS_CUP'),
        (r'EAFF East Asian Cup Final round','EAFF_EAST_ASIAN_CUP'),
        (r'Al Ain International Cup (?:Semi-final|Final|3rd place play-off)','AL_AIN_INTERNATIONAL_CUP'),
        (r'(?:CONCACAF|UEFA) Nations League 3rd place play-off',cup.split(' ')[0]+'_NATIONS_LEAGUE'),
        (r'FIFA Arab Cup (?:Quarter-final|Semi-final|Final)','FIFA_ARAB_CUP')):
        if re.fullmatch(pattern,cup):
            return 'OFFICIAL_COMPETITION:'+code
    if cup == 'International Friendly':
        return 'INTERNATIONAL_FRIENDLY'
    if re.fullmatch(r'FIFA World Cup Europe group [A-L]', cup) and european_group_day(day):
        return WCQ_UEFA
    if re.fullmatch(r'FIFA World Cup (?:[A-Za-z ]+ \d+(?:st|nd|rd|th) round group [A-Z]|South America qualifying)', cup):
        return 'FIFA_WORLD_CUP_QUALIFYING:' + cup
    return None


def euro_competition(year,day,heading):
    """EURO is also used for European qualifiers. Require dated PDF stage evidence."""
    stamp=datetime.strptime(day,'%Y-%m-%d')
    label,sep,reported=heading.rpartition(' - ')
    expected=stamp.strftime('%A %d %B %Y')
    require(sep and reported in {expected,expected.replace(' 0',' ')},'REPORT_STAGE_DATE')
    stage=normalized(label)
    if stage=='qualifyinground' and stamp.year==year-1:
        if year == 2026:
            require(european_group_day(stamp), 'UNVERIFIED_EURO_STAGE')
            return WCQ_UEFA
        return CUPS['EURO']
    # Only the independently checked championship edition and knockout stages.
    if (year==2024 and '2024-06-29'<=day<='2024-07-14'
            and stage in {'roundof16','quarterfinals','semifinals','final'}):
        return 'OFFICIAL_COMPETITION:UEFA_EURO'
    raise ValueError('UNVERIFIED_EURO_STAGE')


def itinerary(record):
    link=record['source']['url']
    m=re.fullmatch(r'https://www\.uefa\.com/newsfiles/(UNL|EURO)/(\d{4})/(\d+)_FR\.pdf',link)
    require(m,'REPORT_ROUTE')
    v=record['selection']
    day=record['date']
    stamp=datetime.fromisoformat(day+'T'+v['time']).replace(tzinfo=ZoneInfo('Europe/Paris'))
    cup=(euro_competition(int(m[2]),day,record.get('report_heading',''))
         if m[1]=='EURO' else CUPS['UNL'])
    return dict(provider='UEFA',native=m[3],teams=v['teams'],level='SENIOR',day=day,
                kickoff=stamp.astimezone(timezone.utc).isoformat(),competition=cup,duration=v['duration'],
                score='-'.join(map(str,v['score'])),source=record['source'],shootout=v.get('shootout'))


def check_fixture_columns(row,keys,f,compatible):
    """Expose exact column disagreements without changing the identity gate."""
    fields=[]
    if row['home_team_key']!=keys[0]:fields.append('home_team_key')
    if row['away_team_key']!=keys[1]:fields.append('away_team_key')
    if not compatible:fields.append('competition_key')
    states=('INTERRUPTED',) if f.get('interruption') else ('FINISHED','COMPLETED')
    if row['match_state'] not in states:fields.append('match_state')
    if re.sub(r'\s+','',row['score'] or '').replace(':','-')!=f['score']:fields.append('score')
    physical=bool(fields)
    if f['kickoff']:
        try:
            recorded=datetime.fromisoformat(row['kickoff_utc'])
            actual=datetime.fromisoformat(f['kickoff'])
            from .historical_discovery import clock_relation
            if clock_relation(recorded,actual)!='COMPATIBLE' and not (f.get('delay_minutes') and
                    (actual-recorded).total_seconds()==60*f['delay_minutes']):
                fields.append('kickoff_utc')
        except (ValueError,TypeError):
            fields.append('kickoff_utc')
        if row['duration_minutes'] not in (None,f['duration']):fields.append('duration_minutes')
    if fields:
        error=ValueError('PHYSICAL_MATCH_CONFLICT' if physical else 'TIME_OR_DURATION_CONFLICT')
        error.differences=dict(match=row['match_id'],fields=fields,
            existing_keys=[row['home_team_key'],row['away_team_key']],incoming_keys=list(keys),
            existing_competition=row['competition_key'],incoming_competition=f['competition'])
        raise error


def competition_agrees(existing,f):
    incoming=f['competition']
    if existing==incoming:return True
    if f.get('level')=='SENIOR' and competition_class(existing,f.get('day'))==competition_class(incoming,f.get('day')):return True
    if f['provider']!='11v11' or f.get('level')!='SENIOR':return False
    if incoming=='OFFICIAL_COMPETITION:AFCON':
        return existing=='OFFICIAL_COMPETITION:CAF_AFCON' and '2025-12-21'<=f.get('day','')<='2025-12-31'
    if incoming=='INTERNATIONAL_FRIENDLY':
        return existing=='OFFICIAL_COMPETITION:SENIOR_FRIENDLY'
    if not incoming.startswith('FIFA_WORLD_CUP_QUALIFYING:'):return False
    if existing=='OFFICIAL_COMPETITION:FIFA_WCQ_CONMEBOL':
        return (incoming=='FIFA_WORLD_CUP_QUALIFYING:FIFA World Cup South America qualifying'
                and '2023-09-01'<=f.get('day','')<'2025-10-01')
    if existing=='OFFICIAL_COMPETITION:FIFA_WCQ_CAF':
        return bool(re.fullmatch(r'FIFA_WORLD_CUP_QUALIFYING:FIFA World Cup Africa 1st round group [A-I]',incoming)
                    and '2023-11-01'<=f['day']<'2025-11-01')
    return bool(re.fullmatch(r'(?:OFFICIAL_COMPETITION:)?(?:FIFA_)?WORLD_CUP_QUALIF(?:YING|IERS)(?::[A-Z_]+)?',existing or ''))


from .historical_workload.identity import GROUPS as TEAM_LABEL_GROUPS,labels as team_labels,competition as competition_class,key as party_key


def ordered_occurrence(db,f):
    """Bind an already recorded fixture, never coalesce team entities or move provider IDs."""
    if f.get('level')!='SENIOR' or not f.get('kickoff'):return
    labels=[team_labels(x) for x in f['teams']]
    if not all(labels):return
    hits=[]
    for row in db.execute("""SELECT m.*,h.display_name AS home_name,a.display_name AS away_name
        FROM international_matches m JOIN football_teams h ON h.team_key=m.home_team_key
        JOIN football_teams a ON a.team_key=m.away_team_key
        WHERE m.madrid_date=? AND h.level='SENIOR' AND a.level='SENIOR'
        AND h.team_type='NATIONAL' AND a.team_type='NATIONAL'""",(f['day'],)):
        if any(party_key(row[k]) not in names for k,names in zip(('home_name','away_name'),labels)):continue
        keys=[row['home_team_key'],row['away_team_key']]
        check_fixture_columns(row,keys,f,competition_agrees(row['competition_key'],f))
        require(keys[0]!=keys[1],'TEAM_IDENTITY_CONFLICT')
        hits.append(keys)
    require(len(hits)<=1,'MULTIPLE_SAME_TEAM_FIXTURES')
    return hits[0] if hits else None


def fixture(db,f,registry=None):
    source=dict(f['source'],provider=f['provider'],location='match/'+f['native'])
    eid=evidence(db,source,'OFFICIAL_FIXTURE','RENDERED_FACT_LINES_VERIFIED' if source.get('method') else 'RAW_RESPONSE_VERIFIED')
    keys=ordered_occurrence(db,f) or []
    for label in ([] if keys else f['teams']):
        aliases=team_labels(label)
        if registry:
            from .historical_workload.identity import team as canonical
            teams=registry['index']['teams']
            found=sorted({r[0] for r in teams.get(canonical(label),[]) if len(r)==3 and r[2]==f['level']})
            ids=f.get('team_ids') or {}
            supplied=ids.get(label) if isinstance(ids,dict) else ids[f['teams'].index(label)]
            valid=set()
            for bucket,entries in teams.items():
                if not bucket.startswith('provider:'+f['provider']+':'):continue
                for proof in entries:
                    if not proof.get('evidence_id'):continue
                    if supplied is None and proof['team_key'] not in found:continue
                    if (proof.get('valid_from') or '')<=f['day']<(proof.get('end_exclusive') or '9999-12-31'):
                        if supplied is None or str(supplied)==str(proof['provider_team_id']):
                            valid.add(proof['team_key'])
            if supplied is not None and valid:
                require(len(valid)==1 and (not found or valid<=set(found)),'TEAM_IDENTITY_CONFLICT')
                require(db.execute("SELECT 1 FROM football_teams WHERE team_key=? AND team_type='NATIONAL' AND level=?",
                                   (next(iter(valid)),f['level'])).fetchone(),'TEAM_IDENTITY_CONFLICT')
            if len(valid)==1:found=list(valid)
        else:found=[]
        if not found:
            found=[k for k,name in db.execute("SELECT team_key,display_name FROM football_teams WHERE team_type='NATIONAL' AND level=?",
                                         (f['level'],)) if party_key(name) in aliases]
        if len(found)>1:
            # Resolve this occurrence only. Never merge team keys. Prefer an
            # independently evidenced provider mapping valid on this date.
            same_day={key for key in found if db.execute(
                "SELECT 1 FROM international_matches WHERE madrid_date=? AND ? IN (home_team_key,away_team_key)",
                (f['day'],key)).fetchone()}
            bound={key for key in found if db.execute("""SELECT 1 FROM football_team_provider_ids
                WHERE team_key=? AND evidence_id IS NOT NULL AND (valid_from IS NULL OR valid_from<=?)
                AND (end_exclusive IS NULL OR end_exclusive>?)""",(key,f['day'],f['day'])).fetchone()}
            candidate=same_day or bound
            if len(candidate)==1 and (not same_day or not bound or same_day<=bound):found=list(candidate)
            elif not same_day and f['provider']=='11v11':
                exact=[key for key in found if db.execute("""SELECT 1 FROM football_teams t JOIN international_matches m
                    ON t.team_key IN (m.home_team_key,m.away_team_key) WHERE t.team_key=? AND t.display_name=? COLLATE NOCASE
                    AND m.match_state IN ('FINISHED','COMPLETED')""",(key,label)).fetchone()]
                if len(exact)==1 and (not bound or exact[0] in bound):found=exact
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
        competition=row['competition_key']
        compatible=competition_agrees(competition,f)
        check_fixture_columns(row,keys,f,compatible)
        mid=row['match_id']
        require(not prior or prior[0]==mid,'PROVIDER_CONFLICT')
        if not prior:
            db.execute('INSERT INTO international_match_provider_ids VALUES(?,?,?,?)',(f['provider'],f['native'],mid,eid))
        return mid,keys
    require(not prior,'PROVIDER_MATCH_DATE_CONFLICT')
    day_only=not f['kickoff']
    require((day_only and f['provider']=='FFF_PROFILE' and re.fullmatch('U[12][0-9]',f['level']))
             or (not day_only and madrid(f['kickoff'])==f['day']),'MATCH_DATE_PRECISION')
    interruption=f.get('interruption')
    if interruption:
        require(not day_only and f['duration'] is None and not f.get('shootout')
                and f['level']=='SENIOR','INTERRUPTED_DURATION')
    match=dict(match_id='nt_'+digest([f['day'],keys,f['competition'],f['level']])[:24],
        home_team_key=home,away_team_key=away,kickoff_utc=f['kickoff'],madrid_date=f['day'],
        competition_key=f['competition'],match_state='INTERRUPTED' if interruption else 'COMPLETED',score=f['score'],duration_minutes=f['duration'],
        extra_time_status=None if day_only or interruption else ('EXTRA_TIME' if f['duration']==120 else 'REGULATION'),
        identity_status='OFFICIAL_PROFILE_DATE_ONLY' if day_only else 'VERIFIED_PROVIDER_RECORD' if f['provider'] in ('11v11','ESPN') else 'VERIFIED_OFFICIAL_REPORT',
        metadata_json=encoded(dict(policy=VERSION,source=source,shootout=f.get('shootout'),
                        precision='FEDERATION_DATE' if day_only else 'UTC',level=f['level'],local_zone=f.get('local_zone'))))
    if interruption:
        match['metadata_json']=encoded(dict(json.loads(match['metadata_json']),interruption=interruption))
    return put_match(db,match,f['provider'],f['native'],eid),keys


def repair_match_date(db,mid,event):
    """Recompute the Madrid date only for an exact, independently timed Sky header.
    Call inside the same savepoint as the evidence write. Never replace the original source.
    """
    from .historical_workload.identity import team as canonical
    row=db.execute("""SELECT m.madrid_date,m.kickoff_utc,m.score,m.competition_key,
          h.display_name,a.display_name,m.home_team_key,m.away_team_key,m.metadata_json
          FROM international_matches m JOIN football_teams h ON h.team_key=m.home_team_key
          JOIN football_teams a ON a.team_key=m.away_team_key WHERE m.match_id=?
          AND m.match_state IN ('FINISHED','COMPLETED') AND h.level='SENIOR' AND a.level='SENIOR'""",(mid,)).fetchone()
    require(row and mid.startswith('nt_sky_header:') and event['provider']=='11v11'
            and event['level']=='SENIOR' and row[1] and row[1]==event['kickoff'],'DATE_CLOCK')
    day=madrid(row[1])
    require(event['day']==day and row[0]!=day and row[0]==row[1][:10],'DATE_LOCAL')
    require(list(map(canonical,row[4:6]))==list(map(canonical,event['teams']))
            and normal_score(row[2])==normal_score(event['score']) and
            (row[3]==event['competition'] or (row[3],event['competition'])==
             ('OFFICIAL_COMPETITION:SENIOR_FRIENDLY','INTERNATIONAL_FRIENDLY')),'DATE_PAIR')
    require(not db.execute("""SELECT 1 FROM international_matches WHERE match_id<>? AND madrid_date=?
          AND (home_team_key IN (?,?) OR away_team_key IN (?,?))""",(mid,day,*row[6:8],*row[6:8])).fetchone(),
            'DATE_COLLISION')
    require(not db.execute("""SELECT 1 FROM international_match_provider_ids WHERE provider='11v11'
          AND provider_match_id=? AND match_id<>?""",(event['native'],mid)).fetchone(),'DATE_PROVIDER')
    source=dict(event['source'],provider=event['provider'],location='match/'+event['native'])
    require(re.fullmatch(r'[a-f0-9]{64}',source['sha256']) and source['url'].endswith('-'+event['native']+'/'),
            'DATE_EVIDENCE')
    token=evidence(db,source,'OFFICIAL_FIXTURE','RAW_RESPONSE_VERIFIED')
    meta=json.loads(row[8] or '{}')
    require('date_review' not in meta,'DATE_DUPLICATE')
    meta['date_review']=dict(evidence_id=token,previous=row[0],zone='Europe/Madrid',utc=row[1])
    db.execute('UPDATE international_matches SET madrid_date=?,metadata_json=? WHERE match_id=? AND madrid_date=?',
               (day,encoded(meta),mid,row[0]))


def zero_entry(role,minutes,source):
    clock=source.get('entry_clock')
    return (role=='SUBSTITUTE_USED' and type(minutes) is int and minutes==0
            and source.get('provider')=='UEFA' and bool(re.fullmatch('[a-f0-9]{64}',source.get('sha256') or ''))
            and isinstance(clock,list) and len(clock)==2 and all(type(i) is int for i in clock)
            and 0<clock[0]==clock[1]<=120)


def write_fact(db,mid,pid,own,day,native,role,minutes,proof,scope):
    entered=zero_entry(role,minutes,proof)
    participation(role,minutes,scope=='COMPLETE_MATCHDAY_SQUAD',entered=entered)
    old=db.execute('SELECT represented_team_key,participation_status,minutes FROM international_appearances '
                   'WHERE match_id=? AND player_id=?',(mid,pid)).fetchone()
    if old:
        require(old[0]==own and old[1]==role and old[2] is not None and bool(old[2])==bool(minutes)
                and abs(old[2]-minutes)<=5,'EXISTING_FACT_CONFLICT')
        if not proof.get('sha256') or not proof.get('url'):
            return None
        require(re.fullmatch('[a-f0-9]{64}',proof['sha256']) and proof['url'].startswith('https://')
                and proof.get('provider') and proof.get('location'),'SOURCE_BINDING')
        # Retain the original fact, including its revision. A second observation
        # may supply a missing clock even when the numeric value did not change.
        if db.execute('''SELECT 1 FROM international_fact_evidence f JOIN persistent_source_evidence e USING(evidence_id)
                WHERE f.match_id=? AND f.player_id=? AND f.accepted=1 AND e.body_sha256=?
                AND e.source_url=? AND f.field_name='lineup_and_minutes' ''',(mid,pid,proof['sha256'],proof['url'])).fetchone():
            return None
    direct=scope=='OFFICIAL_PLAYER_HISTORY'
    claim=dict(match_id=mid,player_id=pid,represented_team_key=own,minutes=minutes,
        participation_status=role,evidence_scope=scope,minutes_precision=('DERIVED_CLOCK' if entered else 'EXPLICIT_NONPARTICIPATION' if minutes==0
                else 'OFFICIAL_REPORTED' if direct else 'DERIVED_CLOCK'),
        verification_status='VERIFIED_PROVIDER_RECORD' if proof.get('provider') in ('11v11','Sky','ESPN') else 'VERIFIED_OFFICIAL_RECORD',revision=1,metadata_json=encoded(dict(source=proof,policy=VERSION)))
    if minutes or entered:claim['reported_minutes' if direct else 'derived_minutes']=minutes
    if not old and role!='PLAYED_ROLE_UNKNOWN':
        require(select([dict(status=role,minutes=minutes,provider='OFFICIAL_REPORTED' if direct else 'DERIVED_CLOCK')])['accepted'],
                'MINUTE_POLICY')
        result=verify_participation(db,mid,dict(claim,provider_player_id=native),proof,day,'BACKFILL')
        require(result['decision']=='ACCEPT','PARTICIPATION_QUALITY')
    elif not old:
        require(direct and proof.get('player_url') and native,'OFFICIAL_MINUTE_SOURCE_REQUIRED')
    eid=evidence(db,proof,scope,'RENDERED_FACT_LINES_VERIFIED' if proof.get('method') else 'RAW_RESPONSE_VERIFIED')
    if not old:require(put_appearance(db,claim),'WRITE_CONFLICT')
    db.execute('INSERT INTO international_fact_evidence VALUES(?,?,?,?,?,?,?)',
               (mid,pid,eid,'lineup_and_minutes',encoded(claim),1,claim['verification_status']))
    if old:return None
    require(not put_appearance(db,claim),'NON_IDEMPOTENT_FACT')
    return [mid,pid,eid,role,minutes]


def single_name(label,players,history,role,minutes):
    require(len(label.split())==1 and len(normalized(label))>=3 and minutes>0,'SINGLE_NAME_SCOPE')
    people={pid for pid,name in players if name and normalized(name)==normalized(label)}
    require(len(people)==1 and len(history)==1,'SINGLE_NAME_REVIEW')
    pid,old,mins=history[0]
    require(people=={pid} and old==role and mins and abs(mins-minutes)<=5,'SINGLE_NAME_CONFLICT')
    return pid


def historical_name(db,players,checked,f,label,side):
    # A mononym needs a unique provider identity, the same national side
    # and a second sheet consistent with an existing dated positive appearance.
    hits=set()
    for entry in checked:
        event=itinerary(entry)
        country=f['teams'][side]
        if country not in event['teams'] or event['day']==f['day']:continue
        if abs((datetime.fromisoformat(event['day'])-datetime.fromisoformat(f['day'])).days)>120:continue
        s=event['teams'].index(country)
        panel=entry['selection']['sides'][('home','away')[s]]
        selected=[v for v in panel.values() if normalized(v['name'])==normalized(label)]
        if len(selected)!=1 or not selected[0]['minutes']:continue
        rows=[(pid,role,mins) for pid,role,mins,name,utc,score,team in db.execute("""
          SELECT a.player_id,a.participation_status,a.minutes,p.display_name,m.kickoff_utc,m.score,t.display_name
          FROM international_appearances a JOIN international_matches m USING(match_id) JOIN players p USING(player_id)
          JOIN football_teams t ON t.team_key=a.represented_team_key
          JOIN football_teams h ON h.team_key=m.home_team_key JOIN football_teams v ON v.team_key=m.away_team_key
          WHERE t.level='SENIOR' AND h.display_name=? COLLATE NOCASE AND v.display_name=? COLLATE NOCASE AND m.madrid_date=? AND m.competition_key=?
          AND EXISTS (SELECT 1 FROM international_fact_evidence z WHERE z.match_id=a.match_id
                      AND z.player_id=a.player_id AND z.accepted=1)""",(*event['teams'],event['day'],event['competition']))
          if normalized(team)==normalized(country) and normalized(name or '')==normalized(label) and score and
          score.replace(' ','').replace(':','-')==event['score'] and datetime.fromisoformat(utc)==datetime.fromisoformat(event['kickoff'])]
        if rows:
            pid=single_name(label,players,rows,selected[0]['status'],selected[0]['minutes'])
            hits.add((pid,entry['source']['sha256']))
    require(len({x[0] for x in hits})==1,'MONONYM_BRIDGE_REQUIRED')
    return sorted(hits)[0]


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
            witness=None
            if binding is None and not any(normalized(name)==normalized(label) for _,name in players):
                # Short forms require positive, evidence-bound same-team history plus
                # a unique ID and an independently recorded club name.
                candidates={p for p,n in players if n and len(n.split())>2 and normalized(n.split()[0]+' '+n.split()[-1])==normalized(label)}
                linked={pid for pid in candidates if windows(day,pid) and db.execute("""
                    SELECT 1 FROM international_appearances a JOIN football_teams t ON t.team_key=a.represented_team_key
                    JOIN international_fact_evidence e ON e.match_id=a.match_id AND e.player_id=a.player_id
                    WHERE a.player_id=? AND t.level=? AND t.display_name=? COLLATE NOCASE AND a.minutes>0 AND e.accepted=1""",
                    (pid,f['level'],f['teams'][side])).fetchone() and any(normalized(x[0] or '')==normalized(label)
                    for x in db.execute('SELECT DISTINCT source_name FROM squad_observations WHERE player_id=?',(pid,)))}
                binding=short_name(label,players,linked)
                if binding is None:
                    out.setdefault('unassigned',[]).append([day,f['teams'][side],label,f['native'],f['source']['sha256']])
                    continue
                witness='CLUB_AND_NATIONAL_HISTORY'
            try:
                if binding is None and len(label.split())==1:
                    binding,witness=historical_name(db,players,checked,f,label,side)
                if binding is not None and not witness and f.get('provider_id'):
                    pid=binding
                    require(any(p==pid for p,x in players),'UNKNOWN_PERSON')
                elif witness=='CLUB_AND_NATIONAL_HISTORY':
                    pid=binding
                else:
                    pid=identity(label,players,binding)
                    require(len({p for p,x in players if normalized(x)==normalized(label)})==1,'AMBIGUOUS_CROSS_PROVIDER_NAME')
                eligible=windows(day,pid)
                if not eligible:continue
                ids={str(x[0]) for x in db.execute("SELECT DISTINCT provider_player_id FROM verified_identity_links "
                     "WHERE player_id=? AND provider='FotMob' AND provider_player_id IS NOT NULL",(pid,))}
                if binding is not None and not witness:ids.intersection_update({str(f['provider_id'])})
                require(len(ids)==1,'UNVERIFIED_PLAYER')
                native=ids.pop()
                require(db.execute("SELECT count(DISTINCT player_id) FROM verified_identity_links WHERE provider='FotMob' "
                        "AND provider_player_id=?",(native,)).fetchone()[0]==1,'AMBIGUOUS_PROVIDER')
                if binding is not None and not witness:require(native==str(f['provider_id']),'PROVIDER_PLAYER_ID')
                if f['level']=='SENIOR' and f['provider']!='11v11':
                    # Team history is one route for a sheet with no provider player ID.
                    links={normalized(x[0]) for x in db.execute("""SELECT DISTINCT t.display_name FROM football_teams t
                        WHERE t.level='SENIOR' AND t.team_key IN (
                        SELECT represented_team_key FROM international_appearances WHERE player_id=?
                        UNION SELECT team_key FROM national_affiliation_events WHERE player_id=? AND evidence_id IS NOT NULL
                        AND (effective_from IS NULL OR substr(effective_from,1,10)<=?)
                        AND (end_exclusive IS NULL OR substr(end_exclusive,1,10)>?))""",(pid,pid,day,day))}
                    require(links=={normalized(f['teams'][side])},'REPRESENTATIVE_LINK_REQUIRED')
                clock=f.get('entries',{}).get((side,label))
                participation(role,minutes,True,entered=zero_entry(role,minutes,dict(f['source'],provider=f['provider'],entry_clock=clock)))
                target.append((pid,side,native,role,minutes,eligible,witness,clock))
            except (ValueError,TypeError) as exc:out['held'].append([day,label,str(exc)])
        if not target:
            out.setdefault('unassigned_fixtures',[]).append([day,f['teams'],f['native']])
            return
        db.execute('SAVEPOINT national_fixture')
        try:
            mid,keys=fixture(db,f)
            for pid,side,native,role,minutes,eligible,witness,clock in target:
                # National selection is a fact independent of a club's right to
                # manage the player. Coverage adjudicates that right separately.
                proof=dict(f['source'],provider=f['provider'],location=f['native']+'/'+str(pid),
                           player=pid,team=keys[side],day=day,units=sorted(eligible),second_sheet=witness,
                           management={k:management(db,c,pid,day,dossiers,None)['cohort'] for k,c in eligible.items()})
                if clock:proof['entry_clock']=clock
                if f.get('player_url'):proof.update(player_url=f['player_url'],club_interval=f['club_interval'],
                        profile=f['profile'],athlete_id=native)
                db.execute('SAVEPOINT national_person')
                try:
                    change=write_fact(db,mid,pid,keys[side],day,native,role,minutes,proof,
                                    'PLAYER_EVENT_TIMELINE' if f['provider'] in ('11v11','RFS') and role!='NOT_IN_MATCHDAY_SQUAD' else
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
            if str(exc) in ('TEAM_IDENTITY_CONFLICT','PHYSICAL_MATCH_CONFLICT','MULTIPLE_SAME_TEAM_FIXTURES','TIME_OR_DURATION_CONFLICT'):
                out.setdefault('identity_review',[]).append(dict(day=day,teams=f['teams'],source=f['native'],reason=str(exc),
                   differences=getattr(exc,'differences',None),
                   candidates=[list(x) for x in db.execute("""SELECT t.display_name,t.team_key,i.provider,i.provider_team_id,
                   m.match_id,m.kickoff_utc,m.competition_key,m.score FROM football_teams t
                   LEFT JOIN football_team_provider_ids i ON t.team_key=i.team_key
                   LEFT JOIN international_matches m ON t.team_key IN (m.home_team_key,m.away_team_key)
                   AND m.madrid_date=? WHERE t.level=?""",(day,f['level']))
                   if normalized(x[0]) in set().union(*(team_labels(n) for n in f['teams']))]))
            for pid,side,*_ in target:
                out['held'].append(dict(date=day,player_id=pid,provider=f['provider'],provider_match_id=f['native'],
                    level=f['level'],reason=str(exc),evidence_refs=[f['source']['sha256']]))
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
                if v.get('entry_clock'):f.setdefault('entries',{})[i,v['name']]=v['entry_clock']
                entries.append((i,v['name'],v['status'],v['minutes'],None))
        register(f,entries)
    for row in profiles:
        try:
            if row.get('kind')=='career':
                events,holds=career(row)
                out['profiles'].append(dict(player=row['player'],matches=len(events),extract=row['extract']))
                out['held'].extend(holds)
                for event in events:
                    require(row['unit'] in windows(event['day'],int(row['player'])),'CAREER_OUTSIDE_SCOPE')
                    register(event,[(event['side'],row['name'],event['role'],event['minutes'],int(row['player']))])
                continue
            person,events=profile(row)
            profile_identity(db,row,person)
            pid=int(row['player'])
            require(any(normalized(row['club'])==normalized(name) for cid,name in db.execute('SELECT club_id,name FROM clubs')
                        if any(x['unit']['club_id']==cid and pid in map(int,x['player_ids']) for x in freezes.values())),
                        'UNBOUND_PROFILE_CLUB')
            out['profiles'].append(dict(player=row['player'],matches=len(events),source=row['source']))
            for event in events:
                require(row['unit'] in windows(event['day'],pid),'PROFILE_OUTSIDE_FREEZE')
                register(event,[(event['side'],person,event['role'],event['minutes'],int(row['player']))])
        except (ValueError,KeyError,IndexError,TypeError) as exc:out['held'].append([row['player'],str(exc)])
    return out


def flatten(raw):
    import html
    s=re.sub(r'(?is)<(script|style)\b[^>]*>.*?</\1>',' ',raw.decode('utf-8-sig'))
    return ' '.join(html.unescape(re.sub('<[^>]+>',' ',s)).split())


def playing_time(name,starter,swaps):
    ins=[minute for incoming,_,minute in swaps if incoming==name]
    outs=[minute for _,outgoing,minute in swaps if outgoing==name]
    require(len(ins)==int(not starter) and len(outs)<=1,'APPEARANCE_NOT_ESTABLISHED')
    start=0 if starter else ins[0]
    end=outs[0] if outs else 90
    require(0<=start<end<=90,'SUBSTITUTION_ORDER')
    return ('STARTER' if starter else 'SUBSTITUTE_USED'),end-start


def bounded_caps(records,start,end):
    days=[datetime.fromisoformat(d).date().isoformat() for d,_ in records]
    numbers=[i for _,i in records if i is not None]
    require(days and days==sorted(set(days)) and days[0]<start<end<=days[-1] and numbers
            and all(type(n) is int and n>0 for n in numbers)
            and numbers==list(range(numbers[0],numbers[-1]+1)),'UNPROVEN_CAP_WINDOW')
    return [d for d,n in records if start<=d<end and n is not None]


def federation_caps(row,record):
    dates=bounded_caps(record['caps'],row['start'],row['end_exclusive'])
    link=record['identity']
    require(re.fullmatch(r'https://www\.100bombardirov\.ru/intl/ru/player/[a-z_]+\.\d+\.htm',record['archive'])
            and re.fullmatch(r'https://www\.fotmob\.com/players/'+str(int(row['provider_id']))+r'/[a-z0-9-]+',link['url'])
            and normalized(link['name'])==normalized(row['name']),'CROSS_PROVIDER_PLAYER')
    require(dates and dates==[g['date'] for g in record['games']],'UNVERIFIED_CAP')
    result=[]
    for g in record['games']:
        game=re.fullmatch(r'https://www\.rfs\.ru/match/(\d+)',g['source'])
        d=datetime.fromisoformat(g['date'])
        names=g['name'].lower().translate(str.maketrans('абвгдежзийклмнопрстуфыэ','abvgdejziyklmnoprstufye'))
        require(game and g['teams'][0]==row['team']=='Russia' and g['teams'][1]!='Russia'
               and g['role']=='Стартовый состав' and g['first']==1 and g['last']==90
               and [g['date'],g['cap']] in record['caps'] and g['competition']=='International friendly'
               and g['position']=='к/вр' and link['position']=='keeper' and normalized(names)==normalized(link['name'])
               and re.fullmatch(r'\d+-[а-яё]+-\d{4}',g['birth']),'FEDERATION_IDENTITY')
        day,month,year=g['birth'].split('-')
        require(datetime(int(year),'янв фев мар апр май июн июл авг сен окт ноя дек'.split().index(month)+1,int(day))
                ==datetime.strptime(link['birth'],'%b %d, %Y'),'PLAYER_BIRTH')
        require(g['details']=='https://www.100bombardirov.ru/intl/friend/'+d.strftime('%Y/match/%Y.%m.%d.')+
                '__'.join(x.lower().replace(' ','_') for x in g['teams'])+'.htm'
                and re.fullmatch(r'\d+:\d+',g['score']) and g['local_date']==str(d.day)+' '+
                'января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()[d.month-1]+' '+str(d.year),
                'CAP_FIXTURE')
        stamp=datetime.strptime(g['date']+' '+g['time'],'%Y-%m-%d %H:%M мск').replace(tzinfo=ZoneInfo('Europe/Moscow'))
        kickoff=stamp.astimezone(timezone.utc).isoformat()
        result.append(dict(provider='RFS',native=game[1],teams=g['teams'],level='SENIOR',day=madrid(kickoff),
             kickoff=kickoff,competition='INTERNATIONAL_FRIENDLY',duration=90,score=g['score'].replace(':','-'),
             source=dict(row['source'],url=g['source'],asset=row['asset'],identity=link['url'],career=record['archive'],
                     appearance=g['details'],career_spec={k:row[k] for k in ('extract','name','team','player','provider_id','start','end_exclusive')}),
             provider_id=row['provider_id'],role='STARTER',minutes=90,side=0,local_zone='Europe/Moscow'))
    return result,[]


def career(row):
    """Link a player page and dated match details for group qualifiers only."""
    import hashlib
    require(hashlib.sha256(row['raw']).hexdigest()==row['extract'],'CAREER_HASH')
    record=json.loads(row['raw'])
    if record.get('schema')=='FEDERATION_AND_CAPS_V1':return federation_caps(row,record)
    who,link=record['person'],record['identity']
    require(re.fullmatch(r'https://www\.11v11\.com/players/[a-z0-9-]+-\d+/',who['url'])
            and re.fullmatch('https://www[.]fotmob[.]com/players/'+str(int(row['provider_id']))+'/[a-z0-9-]+',link['url']),
            'CAREER_IDENTITY_ROUTE')
    label=who['name'].split('】 ')[-1]
    native_name=normalized(link['name'].split('# ')[-1])
    verified_variant=False
    if record.get('schema')=='STRUCTURED_MATCH_OBSERVATIONS_V2' and native_name!=normalized(label):
        anchor=record['club']
        a,b=who['full'].split(),anchor['full'].split()
        verified_variant=(len(a)>=4 and len(a)==len(b) and a[1:]==b[1:]
             and who['city']==anchor['city'] and bool(who['city']) and who['birth']==anchor['birth']
             and a[0]==label.split()[0] and b[0]==row['name'].split()[0] and label.split()[1:]==row['name'].split()[1:]
             and native_name==normalized(row['name']) and all(x in a for x in label.split()) and all(x in b for x in row['name'].split())
             and anchor['url']=='https://www.psg.fr/en/players/'+row['name'].lower().replace(' ','-'))
    require((verified_variant or native_name==normalized(label) or (record.get('schema')=='STRUCTURED_MATCH_OBSERVATIONS_V1'
             and native_name==normalized(label.split()[-1]) and len(label.split())>=2)) and
            (verified_variant or sorted(map(normalized,label.split()))==sorted(map(normalized,row['name'].split()))) and
            datetime.strptime(who['birth'].split('| ')[-1],'%d %B %Y')==datetime.strptime(
            link['birth'].split(': ')[-1],'%b %d, %Y'),'CAREER_PERSON')
    events=[]
    holds=[]
    for page in record['matches']:
        lines=page['lines']
        try:
            match=re.fullmatch(r'https://www\.11v11\.com/matches/[a-z0-9-]+-(\d+)/',page['url'])
            require(match,'CAREER_DETAIL_ROUTE')
            def field(prefix):
                vals=[v[len(prefix):].lstrip(' |') for v in lines.values() if v.startswith(prefix)]
                require(len(vals)==1,'DETAIL_FIELD:'+prefix)
                return vals[0]
            pair,date=field('# ').rsplit(', ',1)
            day=datetime.strptime(date,'%d %B %Y')
            teams=pair.split(' v ')
            require(len(teams)==2 and teams.count(row['team'])==1 and record['index'] in routes(row['team'],day.year),'CALENDAR_SIDE')
            side=teams.index(row['team'])
            if record.get('schema')=='STRUCTURED_MATCH_OBSERVATIONS_V2':
                expected=[r for r in record['calendar'] if r['day']==day.date().isoformat()
                       and r['teams']==teams and r['url']==page['url'] and r['provider']=='11v11']
                require(len(expected)==1,'DATE_OR_TEAM_PAIR')
                score=expected[0]['score']
            else:
                expected=[r for r in record['calendar'] if day.strftime('%d %b %Y') in r and '†'+pair+'】' in r]
                require(len(expected)==1,'DATE_OR_TEAM_PAIR')
                score=expected[0].split('|')[3].strip()
            values=field('Score ').split(' to ')
            if len(values)==2:
                require(values[1] in teams,'WINNER')
                if values[1]==teams[1]:values[0]='-'.join(reversed(values[0].split('-')))
            require(values[0]==score and re.fullmatch(r'\d+-\d+',score),'SCORE')
            cup=field('Competition ').rstrip(' -')
            if cup=='UEFA Nations League Play-off 2nd leg':
                legs=[v for v in record['calendar'] if isinstance(v,dict) and v['teams']==teams[::-1]
                      and 0<(day-datetime.fromisoformat(v['day'])).days<=10]
                require(len(legs)==1 and record['schema']=='STRUCTURED_MATCH_OBSERVATIONS_V2','FIRST_LEG_REQUIRED')
                a,b=map(int,legs[0]['score'].split('-'))
                u,v=map(int,score.split('-'))
                # Even if the trailing side had scored all its goals in regulation
                # the aggregate could not have been level at the end of 90.
                require((b-a>v or a-b>u) and 'on aggregate' in field('Kick-off: ')
                        and 'extra time' not in field('Kick-off: ').lower(),'DURATION_NOT_ESTABLISHED')
                competition=CUPS['UNL']
            else:
                competition=group_competition(cup,day)
                require(competition,'REGULATION_GROUP_REQUIRED')
                if competition==WCQ_UEFA:
                    require(re.fullmatch(r'\d\d?[.]\d\d[ap]m local',field('Kick-off: ')), 'DETAIL_CLOCK')
            venue=field('Venue ').split(', ')[-1]
            clock=datetime.strptime(field('Kick-off: ').split(' . ')[0],'%I.%M%p local')
            kickoff=local_kickoff(day.replace(hour=clock.hour,minute=clock.minute),row['zones'][venue])
            sections={}
            key=None
            for i in sorted(map(int,lines)):
                line=lines[str(i)]
                if line.startswith('#### '):
                    key=line[5:]
                    sections.setdefault(key,[]).append([])
                elif key:sections[key][-1].append(line)
            if 'Cards:' not in sections and record.get('schema') in ('STRUCTURED_MATCH_OBSERVATIONS_V1','STRUCTURED_MATCH_OBSERVATIONS_V2'):
                require(not any(' | R' in v or ' | YR' in v for v in lines.values()),'CARD_REVIEW')
                sections['Cards:']=[[],[]]
            require(all(len(sections[k])==2 for k in ('Starting lineup:','Substitutions:','Cards:','On the bench:')),'MATCH_LAYOUT')
            xi=sections['Starting lineup:'][side]
            bench=sections['On the bench:'][side]
            exclude=page.get('exclusion')
            require(len(xi)==11 and sum('†'+label+'】' in x for x in xi+bench)==int(not exclude),'UNBOUND_MATCHDAY')
            if exclude:
                require(len(bench)==12 and len({x.split('†')[-1].split('】')[0] for x in xi+bench if '†' in x})==23
                    and exclude['name']==label and exclude['opponent']==teams[1-side] and exclude['date']==day.date().isoformat()
                    and ((exclude['reason']=='SUSPENSION' and re.fullmatch(r'https://snrtnews[.]com/fr/article/[a-z0-9-]+',exclude['url'])
                    and any('ne participera pas' in x and 'cartons jaunes' in x for x in exclude['refs'])) or
                    (exclude['reason']=='WITHDRAWN' and re.fullmatch(r'https://www[.]koreatimes[.]co[.]kr/(?:amp/)?sports/'+day.strftime('%Y%m%d')+r'/[a-z0-9-]+',exclude['url'])
                    and any(normalized(label) in normalized(x) and 'sent home' in x for x in exclude['refs']))),'ABSENCE_NOT_CONFIRMED')
            require(not any(label in x and not x.rstrip().endswith('| Y') for x in sections['Cards:'][side]),'CARD_REVIEW')
            swaps=[]
            for x in sections['Substitutions:'][side]:
                m=re.fullmatch(r'(.+?)\s+for\s+(.+?)(?:\s*\|\s*|\s{2,})(\d+)(?:\+\d+)?',x)
                require(m,'SUBSTITUTION_FORMAT')
                swaps.append((m[1],m[2],int(m[3])))
            role,minutes=('NOT_IN_MATCHDAY_SQUAD',0) if exclude else ledger_time(label,any('†'+label+'】' in x for x in xi),swaps,len(bench)>=7 and 0<len(swaps)<=5)
            events.append(dict(provider='11v11',native=match[1],teams=teams,level='SENIOR',day=madrid(kickoff),
                 kickoff=kickoff,competition=competition,duration=90,score=score,
                 source=dict(row['source'],url=page['url'],asset=row['asset'],identity=who['url']),
                 provider_id=row['provider_id'],role=role,minutes=minutes,side=side,local_zone=row['zones'][venue]))
        except (ValueError,KeyError,IndexError) as exc:holds.append([page['url'],str(exc)])
    return events,holds


def bridge(record,name,native):
    """Reconcile a federation full name with an independently ID-bound birth date."""
    ref=record['identity']
    require(record['method']=='PUBLIC_RENDERED_FACT_LINES_V1' and str(native).isdigit()
            and re.fullmatch(r'https://www\.fotmob\.com/players/'+str(native)+r'/[a-z0-9-]+',ref['url']),'ID_ROUTE')
    title=ref['name'].split(': # ')[-1]
    require(normalized(title)==normalized(name) and len(title.split())>=2,'ID_NAME')
    tokens=[normalized(x) for x in record['title'].split()]
    names=[normalized(x) for x in title.split()]
    require(tokens[:len(names)]==names,'FEDERATION_SURNAME')
    months='janvier février mars avril mai juin juillet août septembre octobre novembre décembre'.split()
    day,month,year=record['bio'].split(' : ')[-1].split()
    require(datetime(int(year),months.index(month)+1,int(day))==
            datetime.strptime(ref['birth'].split(': ')[-1],'%b %d, %Y'),'BIRTH_DATE')
    return name


def extract_profiles(folder,work,requests):
    import hashlib
    from squad_pipeline.core import ROOT
    profiles=[]
    for url,item in requests.items():
        token=item.get('extract')
        if not token:continue
        require(item['kind'] in ('history','career') and re.fullmatch('[a-f0-9]{64}',token),'EXTRACT_KEY')
        path=(folder/(token+'.json')).resolve()
        require(path.is_relative_to(folder.resolve()),'EXTRACT_BOUNDARY')
        raw=path.read_bytes()
        require(hashlib.sha256(raw).hexdigest()==token,'EXTRACT_DIGEST')
        if item['kind']=='career':
            data=json.loads(raw)
            if data.get('schema')=='STRUCTURED_MATCH_OBSERVATIONS_V2':
                calendar=data['calendar_sha256']
                require(re.fullmatch('[a-f0-9]{64}',calendar),'HISTORY_DIRECTORY_TOKEN')
                page=next((ROOT/'.cloud').rglob(calendar+'.response'),None)
                if not page or hashlib.sha256(page.read_bytes()).hexdigest()!=calendar:
                    raise ValueError('HISTORY_DIRECTORY_CHANGED')
                actual=match_links(page.read_bytes(),item['team'],'1900-01-01','2100-01-01')
                require(all(x in actual for x in data['calendar']),'HISTORY_LINK_CHANGED')
        dest=work/(token+'.fact-lines')
        with dest.open('xb') as target:target.write(raw)
        profiles.append(dict(item,source=dict(url=item.get('url',url),sha256=token,method='PUBLIC_RENDERED_FACT_LINES_V1'),
                             raw=raw,asset=str(dest.relative_to(ROOT))))
    return profiles


def profile_identity(db,row,person):
    """Same proof at ingestion and audit. A prefix match alone is never an alias."""
    pid,native=int(row['player']),str(row['provider_id'])
    links={tuple(v) for v in db.execute("""SELECT i.player_id,i.provider_player_id,p.display_name
        FROM verified_identity_links i JOIN players p USING(player_id) WHERE i.provider='FotMob'
        AND i.provider_player_id IS NOT NULL AND (i.player_id=? OR i.provider_player_id=?)""",(pid,native))}
    require(len(links)==1,'PROFILE_ID_CONFLICT')
    player,external,label=links.pop()
    require(player==pid and str(external)==native and label and person,'PROFILE_ID_CONFLICT')
    if label==person:return True
    require(row['source'].get('method')=='PUBLIC_RENDERED_FACT_LINES_V1','PROFILE_DISPLAY_NAME')
    record=json.loads(row['raw'])
    require(bridge(record,person,native)==person,'PROFILE_FEDERATION_NAME_CONFLICT')
    if normalized(record['title']) != normalized(label):
        # An exact matchday name, unique to the verified player, can also
        # bind a shorter federation name after ID and birth-date validation.
        require(normalized(record['title']) == normalized(person)
                and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='squad_observations'").fetchone()
                and {r[0] for r in db.execute('SELECT DISTINCT player_id FROM squad_observations WHERE source_name=?',
                                             (person,))} == {pid}, 'PROFILE_FEDERATION_NAME_CONFLICT')
    return True


def profile(row):
    from ops.cloud.historical_reviewed_sources import approved_url
    ref=row['source']
    require(approved_url(ref['url'])=='www.fff.fr','PROFILE_HOST')
    raw=row['raw']
    import hashlib
    require(hashlib.sha256(raw).hexdigest()==ref['sha256'],'PROFILE_DIGEST')
    if ref.get('method')=='PUBLIC_RENDERED_FACT_LINES_V1':
        record=json.loads(raw)
        require(record['url']==ref['url'] and ref['sha256']==row['extract'],'PROFILE_EXTRACT_SOURCE')
        name=bridge(record,row['name'],row['provider_id'])
        lines=[v.split(': ',1)[1] for v in record['events']]
        require(lines and all(len(x.split('|'))==8 and re.match(r'^\d\d/\d\d/\d{4}',x) for x in lines),'PROFILE_COLUMNS')
        body=' '.join((record['spell']+' '+' '.join(lines)).replace('|',' ').split())
    else:
        title=re.search(rb'(?is)<h1\b[^>]*>(.*?)</h1>',raw) or re.search(rb'(?is)<title>(.*?)</title>',raw)
        require(title,'PROFILE_HEADER')
        name=flatten(title[1]).split('|')[0].strip()
        require(normalized(name)==normalized(row['name']),'PROFILE_NAME')
        body=flatten(raw)
    body=body.replace('’',"'").replace('′',"'")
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
        require(len(level)==1 and [home,away].count(row.get('team','France'))==1,'PROFILE_SCOPE')
        require(start<day[:7] and (not end or day[:7]<end),'CLUB_BOUNDARY_MONTH')
        teams=[row.get('translations',{}).get(x,x) for x in (home,away)]
        token=digest([day,level[0],teams,cup])
        result.append(dict(provider='FFF_PROFILE',native=token,day=day,teams=teams,level=level[0],side=[home,away].index(row.get('team','France')),
            kickoff='',duration=None,score=score.replace(' ',''),competition='FFF:'+cup,
            minutes=int(minutes),role=roles[role],source=ref,player_url=ref['url'],
            provider_id=row['provider_id'],club_interval=[club,start,end],
            profile={k:v for k,v in row.items() if k!='raw'}))
    if ref.get('method')=='PUBLIC_RENDERED_FACT_LINES_V1':require(len(result)==len(lines),'UNPARSED_PROFILE_ROW')
    require(result and len({x['native'] for x in result})==len(result),'EMPTY_OR_DUPLICATE_HISTORY')
    return name,result


def calendar_side(pair,label):
    """Keep provider spelling and order. Only case can differ within one directory."""
    indices=[i for i,name in enumerate(pair) if name.casefold()==label.casefold()]
    if len(pair)==2 and len(indices)==1:return indices[0]


def _season_table(raw,label,year,lo,hi):
    # The season headline alone does not establish a date range.
    heading=re.findall(rb'(?is)<h1\b[^>]*>(.*?)</h1>',raw)
    require(len(heading)==1 and flatten(heading[0]).lower()==
            f"{label} national football team 'A' international record: {year}".lower(),'SEASON_HEADING')
    require(not re.search(rb'(?i)rel=["\x27]next|[?&]page=\d',raw),'PAGINATION_REQUIRED')
    records=[]
    for tr in re.findall(rb'(?is)<tr\b[^>]*>(.*?)</tr>',raw):
        cells=[flatten(td) for td in re.findall(rb'(?is)<td\b[^>]*>(.*?)</td>',tr)]
        if not cells or not re.match(r'\d{1,2} [A-Z][a-z]{2} \d{4}',cells[0]):continue
        day=datetime.strptime(cells[0],'%d %b %Y').date().isoformat()
        require(len(cells)>=4 and cells[2] in ('W','D','L'),'UNRESOLVED_RESULT')
        pair=cells[1].split(' v ')
        side=calendar_side(pair,label)
        require(side is not None,'TEAM_PAIR')
        score=re.match(r'^(\d+)-(\d+)(?:\s|$)',cells[3])
        require(score,'MATCH_SCORE')
        diff=(int(score[1])-int(score[2]))*(1 if side==0 else -1)
        require(not diff or cells[2]==('W' if diff>0 else 'L'),'RESULT_CONFLICT')
        records.append([day,*pair,score[1]+'-'+score[2]])
    days=[r[0] for r in records]
    require(days and days==sorted(set(days)),'SEASON_COVERAGE_UNPROVEN')
    inside=[r for r in records if lo<=r[0]<hi]
    require(inside and len(inside)==sum(lo<=r[0]<hi for r in annual(raw,label,year)),'UNPARSED_CALENDAR_ROWS')
    return days,inside


def season_rows(raw,label,year,lo,hi):
    days,inside=_season_table(raw,label,year,lo,hi)
    require((days[0]<lo and days[-1]>=hi) or
            (f'{year-1}-07-01'<=lo<hi<=f'{year}-07-01' and days[0]<f'{year}-01-01'<=days[-1]),
            'SEASON_COVERAGE_UNPROVEN')
    return inside


def calendar_keys(db,label,links,start,end):
    """Partition a split provider calendar. Never infer a merge from names alone."""
    from .historical_workload.identity import team as canonical
    aliases=team_labels(label)
    candidates={k for k,name in db.execute("SELECT team_key,display_name FROM football_teams WHERE level='SENIOR' AND team_type='NATIONAL'")
                if normalized(name) in aliases and canonical(name)==canonical(label)}
    if len(candidates)<2:return set()
    supported=set()
    for event in links:
        side=calendar_side(event['teams'],label)
        if side is None or not start<=event['day']<end:continue
        native=event['url'].rstrip('/').split('-')[-1]
        matches=list(db.execute("""SELECT m.home_team_key,m.away_team_key FROM international_matches m
                JOIN international_match_provider_ids i USING(match_id)
                WHERE i.provider='11v11' AND i.provider_match_id=? AND i.evidence_id IS NOT NULL""",(native,)))
        if len(matches)>1:return set()
        if matches:supported.add(matches[0][side])
    if supported!=candidates:return set()
    # A player must be independently attached to every key in this window.
    people=[{p for p, in db.execute("""SELECT DISTINCT a.player_id FROM international_appearances a
        JOIN international_matches m USING(match_id) JOIN international_fact_evidence e USING(match_id,player_id)
        WHERE a.represented_team_key=? AND m.madrid_date>=? AND m.madrid_date<?
        AND a.minutes>0 AND e.accepted=1""",(k,start,end))} for k in candidates]
    return supported if set.intersection(*people) else set()


def calendar_aliases(db, start, end):
    """Bind two independent headers to one Madrid fixture, never move a fact.

    Only index a date rollover within the same window. Conflicting appearances,
    reused provider identities and three-way matches remain open for review.
    """
    from collections import defaultdict
    from .historical_workload.identity import team
    from .historical_workload.physical import friendly_orientation
    from .historical_discovery import physical
    columns={r[1] for r in db.execute('PRAGMA table_info(international_matches)')}
    if not {'duration_minutes','stage','kickoff_utc','madrid_date'}<=columns:
        return {}
    pairs=defaultdict(list)
    for mid,day,utc,home,away,score,comp,duration,stage,h,a in db.execute("""
            SELECT m.match_id,m.madrid_date,m.kickoff_utc,h.display_name,a.display_name,
                   m.score,m.competition_key,m.duration_minutes,m.stage,m.home_team_key,m.away_team_key
              FROM international_matches m JOIN football_teams h ON h.team_key=m.home_team_key
              JOIN football_teams a ON a.team_key=m.away_team_key
             WHERE m.madrid_date>=? AND m.madrid_date<? AND m.kickoff_utc<>''
               AND m.match_state IN ('FINISHED','COMPLETED') AND h.level='SENIOR' AND a.level='SENIOR'
               AND h.team_type='NATIONAL' AND a.team_type='NATIONAL'""",(start,end)):
        try:
            stamp=datetime.fromisoformat(utc)
            if stamp.tzinfo is None:continue
            local=madrid(utc)
        except (ValueError,TypeError):
            continue
        sides=[team(home),team(away)]
        record=dict(id=mid,day=day,local=local,teams=sides,sides=sides,source_keys=[h,a],
                    score=re.sub(r'\s+','',score or '').replace(':','-'),kickoff=utc,
                    domain='N',level='SENIOR',competition=comp,duration=duration,round=stage)
        pairs[stamp,tuple(sorted(sides))].append(record)
    result={}
    for (stamp,sides),pair in pairs.items():
        if len(pair)!=2 or not all(sides) or sides[0]==sides[1]:
            continue
        src,dst=sorted(pair,key=lambda r:r['day']==r['local'])
        if (src['local']!=dst['day'] or dst['day']!=dst['local'] or src['day']==dst['day']
                or src['day']!=stamp.astimezone(ZoneInfo('UTC')).date().isoformat()
                or not src['duration'] or src['duration']!=dst['duration'] or
                src['round']!=dst['round'] or not re.fullmatch(r'\d+-\d+',src['score'])):
            continue
        owners=set(src['source_keys'])&set(dst['source_keys'])
        if not owners or not (friendly_orientation(src,dst) or physical(src,dst)=='ALIAS'):
            continue
        ids=[r['id'] for r in (src,dst)]
        providers=[{a for a, in db.execute("""SELECT provider FROM international_match_provider_ids
            WHERE match_id=? AND evidence_id IS NOT NULL""",(mid,))} for mid in ids]
        if not all(providers) or not providers[0].isdisjoint(providers[1]):
            continue
        def facts(mid):
            return {p:(t,r,n) for p,t,r,n in db.execute("""SELECT player_id,represented_team_key,
                participation_status,minutes FROM international_appearances WHERE match_id=?""",(mid,))}
        left,right=map(facts,ids)
        if any(t not in owners for t,_,_ in [*left.values(),*right.values()]):
            continue
        if any(left[p][:2]!=right[p][:2] or left[p][2] is None or right[p][2] is None
               or abs(left[p][2]-right[p][2])>5 for p in left.keys()&right.keys()):
            continue
        result[ids[0]]=ids[1]
    return result


def annual_binding(db,team,window,ref,raw):
    label,level=db.execute('SELECT display_name,level FROM football_teams WHERE team_key=?',(team,)).fetchone()
    require(level=='SENIOR' and ref['url'] in routes(ref['label'],ref['year']),'SEASON_TEAM')
    links=match_links(raw,ref['label'],window['start'],window['end_exclusive'])
    keys=calendar_keys(db,ref['label'],links,window['start'],window['end_exclusive'])
    require(not keys or team in keys,'ANNUAL_PARTITION')
    if not keys and label.casefold()!=ref['label'].casefold():
        require(calendar_team(db,ref['label'],links,window['start'],window['end_exclusive'])==team,'ANNUAL_ALIAS_ID')
    lo,hi=window['start'],window['end_exclusive']
    adjacent=ref.get('adjacent',[])
    if adjacent:
        require(len(adjacent)==1 and lo==f"{ref['year']-1}-07-01" and hi==f"{ref['year']}-01-01",
                'SEASON_ADJACENT')
        days,current=_season_table(raw,ref['label'],ref['year'],lo,hi)
        require(days[0]<hi<=days[-1],'SEASON_COVERAGE_UNPROVEN')
        pages=[current]
    else:
        pages=[season_rows(raw,ref['label'],ref['year'],lo,hi)]
    for page in adjacent:
        from ops.cloud.historical_batch import local_path
        from squad_pipeline.cloud.quality import sha
        path=local_path(page['path'])
        require(page['year']==ref['year']-1 and page['label']==ref['label']
                and (page['start'],page['end_exclusive'])==(lo,hi)
                and page['url'] in routes(ref['label'],page['year'])
                and sha(path)==page['sha256'],'SEASON_ADJACENT')
        prior=path.read_bytes()
        links=match_links(prior,ref['label'],lo,hi)
        member=calendar_team(db,ref['label'],links,lo,hi)
        require(member in (keys or {team}),'SEASON_ADJACENT_TEAM')
        earlier,overlap=_season_table(prior,ref['label'],page['year'],lo,hi)
        require(earlier[0]<lo<=earlier[-1],'SEASON_COVERAGE_UNPROVEN')
        pages.append(overlap)
    events=combine_pages(pages)
    evidence=ref.get('clock_evidence',{})
    if evidence.get('boundary'):
        from .historical_national_checks import in_window
        events=in_window(db,events,match_links(raw,ref['label'],lo,hi),evidence,lo,hi)
    members=sorted(keys or {team})
    rows=[row for member in members for row in db.execute("""SELECT m.match_id,m.madrid_date,h.display_name,a.display_name,m.score,m.kickoff_utc,m.match_state
             FROM international_matches m JOIN football_teams h ON h.team_key=m.home_team_key
             JOIN football_teams a ON a.team_key=m.away_team_key WHERE ? IN (m.home_team_key,m.away_team_key)
             AND m.madrid_date>=? AND m.madrid_date<? AND h.level='SENIOR' AND a.level='SENIOR'""",(member,lo,hi))]
    mapped={}
    owned=set()
    aliases=calendar_aliases(db,lo,hi)
    existing={r[0] for r in rows}
    for mid,day,home,away,score,utc,status in rows:
        if aliases.get(mid) in existing:
            continue
        if status=='INTERRUPTED':
            from .historical_interrupted import replay
            replay(db,mid,ref.get('clock_evidence',{}))
        else:
            require(status in ('FINISHED','COMPLETED'),'UNVERIFIED_LOCAL_DATE')
        require(madrid(utc)==day,'UNVERIFIED_LOCAL_DATE')
        zone=None
        row=db.execute('SELECT metadata_json FROM international_matches WHERE match_id=?',(mid,)).fetchone()
        if row:zone=json.loads(row[0] or '{}').get('local_zone')
        ordered=db.execute('SELECT home_team_key,away_team_key FROM international_matches WHERE match_id=?',(mid,)).fetchone()
        require(sum(v in members for v in ordered)==1,'ANNUAL_PARTITION')
        if team in ordered:owned.add(mid)
        home,away=[ref['label'] if value in members else name for value,name in zip(ordered,(home,away))]
        pairs=[e for e in events if local_pair(e,[day,home,away,score,utc],zone)]
        if not pairs and ref.get('clock_evidence'):
            from .historical_national_window import calendar_matches
            pairs=calendar_matches(db,mid,(day,home,away,score,utc),events,ref,raw,lo,hi)
        require(len(pairs)==1,'SEASON_PAIR_OR_TIME:'+str(mid))
        key=match_tuple(*pairs[0])
        require(key not in mapped,'AMBIGUOUS_ANNUAL_BINDING')
        mapped[key]=mid
    delta=compare([match_tuple(*x) for x in events],mapped.keys())
    require(not any(delta.values()),'UNBOUND_ANNUAL_FIXTURES:'+str(delta))
    return sorted(owned)


def evidenced_team(candidates,hits):
    unique=set(hits)
    if len(unique)==1 and unique<=set(candidates):return next(iter(unique))


def annual_refs(db,requests,by_url,capture):
    groups={}
    for url,item in requests.items():
        ref=by_url.get(url)
        if item['kind']!='annual' or not ref or not ref.get('sha256'):continue
        path=str(capture(ref['sha256']))
        links=match_links(capture(ref['sha256']).read_bytes(),item['label'],'1900-01-01','2100-01-01')
        for lo,hi in item.get('windows',[[item['start'],item['end_exclusive']]]):
            keys=calendar_keys(db,item['label'],links,lo,hi)
            if not keys:
                key=calendar_team(db,item['label'],links,lo,hi)
                if not key:continue
                keys={key}
            for key in sorted(keys):
                group=groups.setdefault((key,item['label'],lo,hi),{})
                group[item['year']]=(dict(ref,path=path,year=item['year'],start=lo,
                           end_exclusive=hi,provider='11v11',label=item['label']),
                           any(lo<=link['day']<hi for link in links))
    # July games can appear only in the preceding season's page. All verified
    # members of a split calendar must use the same union, without losing that page.
    for (key,label,lo,hi),choices in groups.items():
        year=int(lo[:4])
        if lo.endswith('-07-01') and year+1 in choices and year not in choices:
            adjacent=[entry[year] for (other,l,start,end),entry in groups.items()
                      if (l,start,end)==(label,lo,hi) and year in entry and entry[year][1]]
            if adjacent and all(row==adjacent[0]for row in adjacent):
                choices[year]=adjacent[0]
    refs={}
    for (key,label,lo,hi),choices in groups.items():
        year=int(lo[:4])
        # A previous season can include July tournament matches. Once observed,
        # never retry the later page alone to bypass a failed two-page check.
        if (lo==f'{year}-07-01' and hi==f'{year+1}-01-01' and year in choices
                and year+1 in choices and choices[year][1]):
            refs.setdefault(key,[]).append(dict(choices[year+1][0],adjacent=[choices[year][0]]))
        else:
            refs.setdefault(key,[]).extend(page for page,_ in choices.values())
    return refs


def annual(raw,label,year):
    body=flatten(raw)
    require(label.lower() in body.lower() and str(year) in body,'ANNUAL_HEADER')
    entries=[]
    for part in re.split(r'(?=\b\d{1,2} [A-Z][a-z]{2} \d{4}\s)',body)[1:]:
        m=re.match(r'^(\d{1,2} [A-Z][a-z]{2} \d{4}) (.+?) v (.+?) [WDL] (\d+-\d+)',part)
        if not m:continue
        day=datetime.strptime(m[1],'%d %b %Y').date().isoformat()
        if calendar_side((m[2],m[3]),label) is not None:entries.append([day,m[2],m[3],m[4]])
    require(entries,'NO_APPLICABLE_YEAR')
    return entries


def children(item,raw):
    """Match a seasonal results hub to ordered discovery rows, not the database."""
    from urllib.parse import urljoin
    from html.parser import HTMLParser
    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.target=None
            self.links=[]
        def handle_starttag(self,tag,attrs):
            if tag=='a':
                self.target=dict(attrs).get('href')
                self.words=[]
        def handle_data(self,data):
            if self.target:self.words.append(data)
        def handle_endtag(self,tag):
            if tag=='a' and self.target:
                self.links.append((urljoin(item['url'],self.target),' '.join(self.words)))
                self.target=None
    parser=Links()
    parser.feed(raw.decode('utf-8-sig'))
    output={}
    for url,label in parser.links:
        match=re.fullmatch(r'https://www\.uefa\.com/uefanationsleague/match/(\d+)--[a-z0-9-]+/',url)
        if not match:continue
        label=normalized(label.split('(')[0])
        targets={x[0] for x in item['rows'] if normalized(x[1]+x[3]+x[2])==label and
                datetime.fromisoformat(x[0]).year in (item['year']-1,item['year'])}
        if len(targets)!=1:continue
        day=targets.pop()
        child=f"https://www.uefa.com/newsfiles/UNL/{item['year']}/{match[1]}_FR.pdf"
        output[child]=dict(day=day,url=child)
    return list(output.values())


def confirmed_empty(players,exclusions):
    return bool(players) and set(players)=={r[0] for r in exclusions if r[3]=='NOT_APPLICABLE'
            and re.fullmatch('[a-f0-9]{64}',r[4])}


def discover(config,sources):
    routes_seen={}
    for item in config.get('careers',[]):
        routes_seen['extract:'+item['extract']]=dict(item,kind='career')
    for item in config.get('hubs',[]):
        routes_seen[item['url']]=dict(item,kind='hub')
    for item in config.get('profiles',[]):
        routes_seen[item['url']]=dict(item,kind='history')
        if item.get('extract'):
            routes_seen['extract:'+item['extract']]=routes_seen[item['url']]
            routes_seen[item['url']]={k:v for k,v in routes_seen[item['url']].items() if k!='extract'}
    for item in config.get('seasons',[]):
        for url in routes(item['label'],item['year']):
            route=routes_seen.setdefault(url,dict(item,kind='annual',windows=[]))
            span=[item['start'],item['end_exclusive']]
            if span not in route['windows']:route['windows'].append(span)
    sources['discovery']=[url for url,item in routes_seen.items() if not item.get('extract')]
    return routes_seen


def inspect_routes(requests,by_url,capture,db):
    from squad_pipeline.cloud.quality import sha
    profiles=[]
    reports=[]
    for url,item in requests.items():
        if item.get('extract'):continue
        ref=by_url.get(url)
        report=dict(url=url,status=(ref or {}).get('status','DEFERRED'))
        reports.append(report)
        if not ref or not ref.get('sha256'):continue
        path=capture(ref['sha256'])
        require(path and sha(path)==ref['sha256'],'HISTORY_RAW_CHANGED')
        raw=path.read_bytes()
        if item['kind']=='hub':
            report['children']=children(item,raw)
            continue
        if item['kind']=='history':
            from squad_pipeline.core import ROOT
            profiles.append(dict(item,source=ref,raw=raw,asset=str(path.relative_to(ROOT))))
            continue
        try:
            events=annual(raw,item['label'],item['year'])
            windows=item.get('windows',[[item['start'],item['end_exclusive']]])
            lo,hi=min(a for a,b in windows),max(b for a,b in windows)
            report['windows']=windows
            def included(day):
                return any(start<=day<end for start,end in windows)
            report['key']=digest([cache_key(item['label'],'SENIOR',lo,hi,ref['sha256'],'11v11'),sorted(windows)])
            events=[x for x in events if included(x[0])]
            report['external']=events
            report['match_links']=[x for x in match_links(raw,item['label'],lo,hi) if included(x['day'])]
            existing=[list(x) for x in db.execute("""SELECT m.madrid_date,h.display_name,a.display_name,m.score
                FROM international_matches m JOIN football_teams h ON h.team_key=m.home_team_key
                JOIN football_teams a ON a.team_key=m.away_team_key WHERE h.level='SENIOR' AND a.level='SENIOR'
                AND ? COLLATE NOCASE IN (h.display_name,a.display_name) AND m.madrid_date>=? AND m.madrid_date<?""",(item['label'],lo,hi)) if included(x[0])]
            report.update(status='LOCAL_DATE_DISCOVERY_ONLY',difference=compare(
                [match_tuple(*x) for x in events],[match_tuple(*x) for x in existing]))
        except (ValueError,UnicodeError) as exc:report.update(status=str(exc)[:120])
    return profiles,reports


def opportunity_gaps(days,periods):
    return sorted({d for d in days if not any(a<=d<b for a,b in periods)})


def load_class(level,cohort,minutes):
    if cohort=='EXCLUDED':return 'NOT_APPLICABLE'
    if re.fullmatch(r'U(?:1[5-9]|2[0-3])',level or '') and (cohort!='FIRST_TEAM' or minutes is None):
        return 'SUPPLEMENTARY_OBSERVATION'
    if cohort=='YOUTH':return 'SUPPLEMENTARY_OBSERVATION'
    if cohort!='FIRST_TEAM':return 'UNINVESTIGATED'
    return 'MATERIAL_FACT_MISSING' if minutes is None else 'FORMAL'


def management(db,cid,pid,day,dossiers,registrations):
    value=dated_roster_decision(db,cid,pid,day,dossiers)
    if value.get('date_precision')=='OBSERVED_SNAPSHOT' and not db.execute("""
        SELECT 1 FROM club_management_events WHERE club_id=? AND player_id=? AND observed_on=?
        AND verification_status='VERIFIED'""",(cid,pid,day)).fetchone():
        value=dict(value,cohort='UNKNOWN')
    from ops.cloud.historical_scope_policy import loan_scope
    value=loan_scope(db,cid,pid,day,value)
    role=(registrations or {}).get(pid)
    if (value['cohort']=='UNKNOWN' and value.get('status') not in ('RETURN_UNVERIFIED','LOAN_CONFLICT') and role
        and role['effective_from']<=day<role['end_exclusive']):
        return dict(role,cohort='FIRST_TEAM')
    if value.get('cohort')=='UNKNOWN' and value.get('status') not in ('RETURN_UNVERIFIED','LOAN_CONFLICT'):
        from .historical_membership import confirm_outside
        from .historical_event_review import before_join
        evidence=before_join(db,cid,pid,day)
        if evidence:
            return dict(cohort='EXCLUDED',state='EXCLUDED',included=False,status='BEFORE_JOIN',
                        sources=[evidence],date_precision='VERIFIED_DAY_ONLY',effective_from=day)
        from .historical_event_review import reviewed_day
        dated=reviewed_day(db,cid,pid,day,'YOUTH')
        if dated:
            return dict(cohort='YOUTH',state='YOUTH',included=False,status='REVIEWED_ACADEMY_DAY',
                        sources=[dated],date_precision='VERIFIED_DAY_ONLY',effective_from=day)
        from .historical_club_bulletin import reserve_day
        note=reserve_day(db,cid,pid,day)
        if note:
            return dict(cohort='YOUTH',state='YOUTH',included=False,status='RESERVE_ON_DAY',
                        sources=[note],date_precision='VERIFIED_DAY_ONLY',effective_from=day)
        evidence=confirm_outside(db,cid,pid,day)
        if evidence:
            from datetime import date,timedelta
            return dict(cohort='EXCLUDED',state='EXCLUDED',included=False,status='OTHER_CLUB_ON_DAY',
                        sources=[evidence],date_precision='VERIFIED_DAY_ONLY',effective_from=day,
                        end_exclusive=(date.fromisoformat(day)+timedelta(days=1)).isoformat())
    return value


def calendar_work(label,level,lo,hi):
    if level!='SENIOR':return []
    return [dict(label=label,year=y,start=lo,end_exclusive=hi) for y in
            range(int(lo[:4]),int(hi[:4])+1) if routes(label,y)]


def severity(reason):
    if reason.startswith(('NO_REPORT_BINDING','UNBOUND_MATCHDAY','NO_MATCH','PROFILE_HEADER','PROFILE_ROW','CLUB_SPELL')):
        return 'SOURCE_GAP'
    if any(k in reason for k in ('IDENTITY','AMBIGUOUS','MONONYM','DUPLICATE_NAME','UNVERIFIED_PLAYER','POSSIBLE_SHEET_PLAYER')):
        return 'IDENTITY'
    if 'CONFLICT' in reason or 'MISMATCH' in reason:return 'CONFLICT'
    return 'REVIEW'


def superseded(issue,observed):
    if issue.get('reason') not in ('POSSIBLE_SHEET_PLAYER','NO_REPORT_BINDING:'):return None
    row=observed.get((issue.get('match_id'),issue.get('player_id')))
    if row and row[0] in ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE') and row[1] is not None:return row[2]


def issues(db,freezes,items,observed=None):
    roster={}
    for pid,name in db.execute('SELECT player_id,display_name FROM players WHERE display_name IS NOT NULL'):
        roster.setdefault(normalized(name),set()).add(pid)
    records={}
    for raw in items:
        data=dict(raw) if isinstance(raw,dict) else dict(reason=raw[-1])
        if not isinstance(raw,dict):
            if len(raw)==3 and isinstance(raw[1],int):
                data.update(player_id=raw[1],match_id=raw[0])
            elif len(raw)==3:
                data.update(date=raw[0],label=raw[1])
            elif isinstance(raw[0],(tuple,list)):
                data.update(date=raw[0][0],teams=raw[0][1])
            elif str(raw[0]).lstrip('-').isdigit():data.update(player_id=int(raw[0]))
            else:data.update(evidence_refs=[str(raw[0])])
        if data.get('match_id'):
            result=db.execute('SELECT madrid_date,home_team_key,away_team_key FROM international_matches WHERE match_id=?',
                              (data['match_id'],)).fetchone()
            if result:data.update(date=result[0],teams=list(result[1:]))
        ids=roster.get(normalized(data.get('label','')),set()) if data.get('player_id') is None else {int(data['player_id'])}
        if len(ids)==1:data.update(player_id=next(iter(ids)))
        day=data.get('date')
        units=sorted(k for k,x in freezes.items() if (not day or x['unit']['start']<=day<x['unit']['end_exclusive'])
                     and ids.intersection(map(int,x['player_ids'])))
        if data.get('teams') and not ids:
            units=sorted(k for k,x in freezes.items() if x['unit']['start']<=day<x['unit']['end_exclusive'] and
                any(db.execute("""SELECT 1 FROM national_affiliation_events a JOIN football_teams t USING(team_key)
                    WHERE player_id=? AND t.display_name IN (?,?)""",(int(pid),*data['teams'])).fetchone()
                    for pid in x['player_ids']))
        value=dict(player_id=None,team_key=None,match_id=None,provider=None,provider_match_id=None,
                   date=None,level=None,evidence_refs=[],resolution='OPEN')
        value.update(data)
        value.update(unit_keys=units,severity=severity(data['reason']))
        closure=superseded(value,observed or {})
        if closure:
            value.update(resolution='REPLAYED_EXACT_PLAYER',evidence_refs=[closure])
        token=digest(value)
        value.update(issue_id=token,dependency_fingerprint=digest([VERSION,value]))
        records[token]=value
    return [records[k] for k in sorted(records)]


def reviewed_history(entries,native,start,end):
    """A positive, bounded historical span wholly outside the target. No inference from a missing section."""
    from datetime import date
    if not isinstance(entries,list) or not entries:return False
    try:
        for item in entries:
            lo=date.fromisoformat(item['startDate'][:10]).isoformat()
            hi=date.fromisoformat(item['endDate'][:10]).isoformat()
            if (str(item['participantId'])!=native or not item.get('teamId') or item.get('hasUncertainData')
                or item.get('active') or not str(item.get('appearances','')).isdigit()
                or int(item['appearances'])<=0 or lo>hi or not (hi<start or lo>=end)):return False
    except (KeyError,TypeError,ValueError,AttributeError):return False
    return True


def survey_alias(db,pid,native,data,canonical):
    """A separately verified native identity and date of birth bind the short label."""
    label=data['name']
    parts=label.split()
    if len(parts)<2 or canonical.split()[:len(parts)]!=parts or len(canonical.split())<=len(parts):
        return False
    rows=list(db.execute("""SELECT provider_player_id,evidence_json FROM verified_identity_links
             WHERE provider='FotMob' AND player_id=?""",(pid,)))
    if len(rows)!=1 or str(rows[0][0])!=native:return False
    source=json.loads(rows[0][1])['source_record']
    return (source['provider_ids']['FotMob']==native and source['names']==[label]
            and source['birth_date'] and source['birth_date']==data['birthDate']['utcTime'][:10]
            and not db.execute("SELECT 1 FROM players WHERE display_name=? AND player_id<>?",
                               (label,pid)).fetchone())


def survey(db,pid,record,start,end):
    """Replay a provider's dated career section. Empty/malformed payloads carry no weight."""
    import gzip,base64,hashlib
    from squad_pipeline.identity_sources import next_data
    from ops.cloud.historical_membership import profile_label
    if not record or record.get('status')!='FOUND':return None
    try:
        native=str(record['task']['native'])
        if not native.isdigit() or not re.fullmatch('https://www[.]fotmob[.]com/players/'+native+'(?:/[A-Za-z0-9-]+)?/?',record['url']):return None
        raw=gzip.decompress(base64.b64decode(record['body'],validate=True))
        if hashlib.sha256(raw).hexdigest()!=record['sha256']:return None
        data=next_data(raw.decode())['data']
        rows=list(db.execute("""SELECT DISTINCT p.player_id,p.display_name FROM players p JOIN verified_identity_links i USING(player_id)
                    WHERE i.provider='FotMob' AND provider_player_id=?""",(native,)))
        if (len(rows)!=1 or rows[0][0]!=pid or str(data['id'])!=native or data.get('isCoach') or data.get('gender') not in ('male',None)
                or str(record['observed'])[:10]<end or not (
                    profile_label(db,pid,native,data['name'],rows[0][1])
                    or survey_alias(db,pid,native,data,rows[0][1]))):return None
        history=data['careerHistory']['careerItems']
        if not history['senior']['teamEntries']:return None
        international=next((history[k] for k in ('national team','nationalTeam','national','international') if k in history),None)
        entries=international.get('teamEntries') if isinstance(international,dict) else None
        summary=[{k:v.get(k) for k in ('participantId','teamId','teamName','startDate','endDate','active','appearances','hasUncertainData')}
                 for v in entries] if isinstance(entries,list) else None
        return dict(player=pid,sha256=record['sha256'],provider_id=native,sections=sorted(history),
                    national=summary,reviewed_empty=reviewed_history(entries,native,start,end))
    except (KeyError,IndexError,TypeError,ValueError,OSError,AttributeError):return None

def ledger_time(label,starter,swaps,complete):
    if not starter and not any(label in x[:2] for x in swaps):
        require(complete,'SUBSTITUTIONS_UNVERIFIED')
        return 'UNUSED_SUBSTITUTE',0
    return playing_time(label,starter,swaps)


def local_pair(external,official,zone):
    day,home,away,score,utc=official
    if utc and madrid(utc)!=day:return False
    bound=day
    if zone and utc:bound=datetime.fromisoformat(utc).astimezone(ZoneInfo(zone)).date().isoformat()
    event=match_tuple(*external)
    official=match_tuple(bound,home,away,score)
    return (event[0]==official[0] and event[3]==official[3] and
            all(team_labels(a)&team_labels(b) for a,b in zip(event[1:3],official[1:3])))


def combine_pages(pages):
    dated={}
    for page in pages:
        for row in page:
            require(dated.setdefault(row[0],row)==row,'SEASON_CONFLICT')
    return [dated[k] for k in sorted(dated)]

def short_name(label,players,linked):
    names=label.split()
    if len(names)!=2 or min(map(len,names))<3:return None
    candidates={pid for pid,name in players if name and len(name.split())>=2
                and [normalized(name.split()[i]) for i in (0,-1)]==list(map(normalized,names))}
    if len(candidates)==1 and candidates<=linked:return next(iter(candidates))


def match_links(raw,label,start,end,*,personal=False):
    from urllib.parse import urljoin
    result={}
    for row in re.findall(rb'(?is)<tr\b[^>]*>(.*?)</tr>',raw):
        cells=re.findall(rb'(?is)<td\b[^>]*>(.*?)</td>',row)
        if personal:
            # A season table fixes the columns. A player page need not. Require
            # one unambiguous dated pairing, score and disclosed report link.
            text=[flatten(c) for c in cells]
            dates=[c for c in text if re.fullmatch(r'\d{1,2} [A-Z][a-z]{2} \d{4}',c)]
            games=[c for c,v in zip(cells,text) if calendar_side(v.split(' v '),label) is not None]
            # A shootout suffix describes the tie-break, never the match score.
            scores=[m[1] for v in text if (m:=re.fullmatch(
                r'(\d+-\d+)(?:\s+\(\d+-\d+\))?',normal_score(v)))]
            if not len(dates)==len(games)==len(scores)==1:continue
            when,game,score=dates[0],games[0],scores[0]
        else:
            if len(cells)<4:continue
            when,game,score=flatten(cells[0]),cells[1],normal_score(flatten(cells[3]))
        pair=flatten(game).split(' v ')
        if calendar_side(pair,label) is None or not score:continue
        if not re.fullmatch(r'\d{1,2} [A-Z][a-z]{2} \d{4}',when):continue
        try:stamp=datetime.strptime(when,'%d %b %Y')
        except ValueError:continue
        day=stamp.date().isoformat()
        if not start<=day<end:continue
        hrefs=re.findall(rb'(?i)href=["\x27]([^"\x27]+)',game)
        if personal and len(set(hrefs))!=1:continue
        for href in hrefs:
            url=urljoin('https://www.11v11.com/',href.decode())
            if not re.fullmatch(r'https://www\.11v11\.com/matches/[a-z0-9-]+-\d+/',url):continue
            if personal and not re.search(stamp.strftime('-%d-%B-%Y-').lower()+r'\d+/$',url):continue
            result[url]=dict(day=day,teams=pair,score=score.split()[0],provider='11v11',url=url)
    return list(result.values())


def outside_window(item,start,end):
    """Nonempty bounded observations. No negative lineup or non-selection is inferred."""
    try:
        kind,source,url=item['kind'],item['provider'],item['url']
        parse=lambda x,fmt:datetime.strptime(x,fmt).date().isoformat()
        if start>=end:return False
        if source=='11v11' and kind=='CAP_TABLE':
            if not re.fullmatch(r'https://www\.11v11\.com/players/[a-z0-9-]+-\d+/',url):return False
            days=[parse(d,'%d %b %Y') for d in item['lines']]
            if days!=sorted(set(days)) or len(days)!=item['total']:return False
        elif source=='FFF':
            if not re.fullmatch(r'https://www\.fff\.fr/equipe-nationale/joueur/\d+-[a-z0-9-]+/fiche\.html',url):return False
            days=[parse(d,'%d/%m/%Y') for d in item['lines']]
            if kind=='LATEST_CAP':
                return item['heading']=='Dernière sélection' and item['total']>0 and len(days)==1 and days[0]<start
            if kind=='FIRST_YOUTH_CALL':
                return (len(days)==1 and days[0]>=end and item['prior']=='Jamais appelé en équipe de France de jeunes avant ce Mondial U20'
                        and item['level']=='U20' and item['competition']=='Coupe du monde U20'
                        and re.fullmatch(r'https://ligue1\.com/fr/articles/[a-z0-9_-]+',item['article']) is not None
                        and end<=item['tournament_start']<=days[0])
            if (kind!='YOUTH_TABLE' or days!=sorted(set(days),reverse=True) or len(item['played'])!=len(days)
                    or not all(type(x) is bool for x in item['played']) or not sum(item['played'])
                    or sum(item['played'])!=item['total']):return False
        elif source=='BeSoccer' and kind=='YOUTH_HISTORY':
            if not re.fullmatch(r'https://www\.besoccer\.com/player/[a-z0-9-]+-\d+',url):return False
            sums={}
            seen=set()
            for level,year,caps in item['lines']:
                if (not re.fullmatch('U(1[5-9]|2[0-3])',level) or (level,year) in seen or
                        type(caps) is not int or caps<1 or type(year) is not int or year<1900):return False
                seen.add((level,year))
                sums[level]=sums.get(level,0)+caps
                if str(year)+'-12-31'<start or str(year)+'-01-01'>=end:continue
                debut,day=item.get('debut',[None,None])
                if level!=debut or not day or parse(day,'%Y-%m-%d')<end or int(day[:4])!=year:return False
            return bool(sums) and sums==item['totals']
        elif source=='RFEF' and kind=='U21_TABLE':
            if not re.fullmatch(r'https://rfef\.es/es/selecciones/jugadores/[a-z-]+-sub-21',url):return False
            days=[parse(d,'%d/%m/%Y') for d in item['lines']]
            if len(days)!=item['total'] or days!=sorted(set(days)):return False
        else:return False
        return bool(days) and all(d<start or d>=end for d in days)
    except (ValueError,TypeError,AttributeError,KeyError):return False


def survey_archive(source,folder,work):
    import hashlib
    indexed={}
    for token in source.get('surveys',[]):
        require(re.fullmatch('[a-f0-9]{64}',token),'SURVEY_ID')
        path=(folder/(token+'.json')).resolve()
        require(path.is_relative_to(folder.resolve()),'SURVEY_PATH')
        raw=path.read_bytes()
        require(hashlib.sha256(raw).hexdigest()==token,'SURVEY_DIGEST')
        body=json.loads(raw)
        require(body['method']=='PUBLIC_RENDERED_FACT_LINES_V1','SURVEY_METHOD')
        key=body['unit']
        people=indexed.setdefault(key,{})
        require(body['player'] not in people,'AMBIGUOUS_SURVEY')
        dest=work/(token+'.investigation')
        with dest.open('xb') as out:out.write(raw)
        people[body['player']]=dict(asset=str(dest),sha256=token)
    return indexed


def targeted_survey(db,ref,pid,unit,windows):
    from ops.cloud.historical_batch import local_path
    import hashlib
    raw=local_path(ref['asset']).read_bytes()
    require(hashlib.sha256(raw).hexdigest()==ref['sha256'],'SURVEY_CHANGED')
    entry=json.loads(raw)
    native=entry['native']
    start,end=unit['start'],unit['end_exclusive']
    def blocked(reason):
        return dict(player=pid,sha256=ref['sha256'],provider_id=native,reason=reason,reviewed_empty=False)
    if (str(pid)!=entry['player'] or entry['start']!=start or entry['end_exclusive']!=end
        or entry['observed']<end or not windows or entry['method']!='PUBLIC_RENDERED_FACT_LINES_V1'
        or not outside_window(entry,start,end)):return blocked('BOUNDARY_OR_SOURCE')
    ident=entry['identity']
    label=ident['name'].split(': # ')[-1]
    if not native.isdigit() or not re.fullmatch(r'https://www\.fotmob\.com/players/'+native+r'/[a-z0-9-]+',ident['url']):
        return blocked('SURVEY_NATIVE')
    names=list(db.execute("""SELECT DISTINCT p.player_id,p.display_name FROM players p JOIN verified_identity_links i USING(player_id)
                  WHERE i.provider='FotMob' AND i.provider_player_id=?""",(native,)))
    if (len(names)!=1 or names[0][0]!=pid or not names[0][1] or len(label.split())<2
        or normalized(names[0][1])!=normalized(entry['canonical'])):return blocked('SURVEY_IDENTITY')
    tokens=lambda text:set(normalized(x) for x in re.findall(r'[^\W_]+',text))
    if not tokens(label)<=tokens(names[0][1]):return blocked('SURVEY_NAME')
    if entry['provider']=='FFF':
        bridge(entry,label,native)
    elif entry['provider']=='BeSoccer':
        if (not tokens(label)<=tokens(entry['title']) or
            datetime.strptime(ident['birth'].split(': ')[-1],'%b %d, %Y')!=datetime.strptime(entry['birth'],'%d %B %Y')):
            return blocked('YOUTH_IDENTITY')
        if entry.get('debut'):
            if (not re.fullmatch(r'https://www[.]psg[.]fr/en/players/[a-z0-9-]+',entry['club'])
                or normalized(entry['title'])!=normalized(entry['club_name'])
                or datetime.strptime(entry['club_birth'].replace('Sept ','Sep '),'%d %b %Y')!=datetime.strptime(entry['birth'],'%d %B %Y')):
                return blocked('YOUTH_DEBUT_IDENTITY')
        elif (not re.fullmatch(r'https://www[.]padovacalcio[.]it/[a-z-]+/',entry['club'])
              or entry['totals']!=entry['club_totals'] or normalized(entry['title'])!=normalized(entry['canonical'])):
            return blocked('YOUTH_CAP_SUMMARY')
    elif entry['provider'] in ('RFEF','11v11'):
        if not tokens(label)<=tokens(entry['title']):return blocked('SURVEY_TITLE')
        if entry['provider']=='11v11':
            if datetime.strptime(ident['birth'].split(': ')[-1],'%b %d, %Y')!=datetime.strptime(entry['birth'],'%d %B %Y'):
                return blocked('SURVEY_BIRTH')
        elif normalized(entry['title'])!=normalized(entry['canonical']):return blocked('SURVEY_FULL_NAME')
        if not window_squads(entry,windows,start,end):return blocked('WINDOW_SQUAD_REVIEW')
    else:return blocked('SURVEY_SOURCE')
    return dict(player=pid,sha256=ref['sha256'],provider_id=native,source=entry['url'],kind=entry['kind'],
                start=start,end_exclusive=end,observed=entry['observed'],reviewed_empty=True,
                scope='PLAYER_HISTORY_ONLY',method=entry['method'])


def window_squads(entry,windows,start,end):
    """Compare against independently identified senior fixtures, including games outside R5."""
    if not windows:return False
    fixtures=entry.get('senior_fixtures',[])
    if not fixtures or not re.fullmatch(r'https://www\.11v11\.com/teams/[a-z-]+/tab/matches/season/\d{4}/',entry.get('directory','')):return False
    import hashlib
    from squad_pipeline.core import ROOT
    token=entry.get('directory_sha256','')
    if not re.fullmatch('[0-9a-f]{64}',token):return False
    year=int(entry['directory'].split('/')[-2])
    if entry['directory'] not in routes(entry['team'],year):return False
    page=next((ROOT/'.cloud').rglob(token+'.response'),None)
    if not page:return False
    raw=page.read_bytes()
    require(hashlib.sha256(raw).hexdigest()==token,'SURVEY_DIRECTORY_CHANGED')
    if [d for d,*_ in season_rows(raw,entry['team'],year,start,end)]!=fixtures:return False
    if not entry.get('aliases') or not all(normalized(x) for x in entry['aliases']):return False
    if not {normalized(x) for x in entry['identity']['name'].split(': # ')[-1].split()}<=set(map(normalized,entry['aliases'])):return False
    covered=set()
    for row in entry.get('panels',[]):
        if not re.fullmatch(r'https://rfef\.es/es/noticias/[a-z0-9-]+',row['url']):return False
        players=row['players']
        if len(players) not in (23,26) or [x[0] for x in players]!=list(range(1,len(players)+1)):return False
        roster=[normalized(x[1]) for x in players]
        if not all(roster) or len(set(roster))!=len(players):return False
        if any(normalized(alias) in v for alias in entry['aliases'] for v in roster):return False
        if not row['days'] or any(not start<=d<end or not any(lo<=d<=hi for lo,hi in windows) for d in row['days']):return False
        covered.update(row['days'])
    return set(fixtures)==covered


def calendar_team(db,label,links,start,end):
    names=team_labels(label)
    candidates={key:name for key,name in db.execute(
        "SELECT team_key,display_name FROM football_teams WHERE level='SENIOR' AND team_type='NATIONAL'")
        if normalized(name) in names}
    if not candidates:return None
    hits=[]
    for event in links:
        side=calendar_side(event['teams'],label)
        if not start<=event['day']<end or side is None:continue
        native=event['url'].rstrip('/').split('-')[-1]
        rows=db.execute("""SELECT m.home_team_key,m.away_team_key FROM international_matches m
            JOIN international_match_provider_ids i USING(match_id)
            WHERE i.provider='11v11' AND i.provider_match_id=? AND i.evidence_id IS NOT NULL""",(native,))
        hits.extend(x[side] for x in rows)
    if hits:return evidenced_team(candidates,hits)
    if len(candidates)==1 and next(iter(candidates.values())).casefold()==label.casefold():return next(iter(candidates))


def due_profiles(work, previous, now):
    """Use one retry policy for management requests and history-only investigations."""
    def due(pid):
        old = previous.get(pid)
        return old is None or (old.get('status') == 'RETRY'
                               and old.get('retry_after', 0) <= now and old.get('attempts', 0) < 3)
    return {pid: items for pid, items in work.items() if due(pid)}


def prioritize_children(db, children, scope, freezes, preferred):
    """Rank pending discovery only. Team labels can never authorize a fixture."""
    if not children or not scope:return children
    rank={}
    for unit in preferred if isinstance(preferred,list) else []:
        if isinstance(unit,str) and unit in scope:rank.setdefault(unit,len(rank))
    targets={}
    for unit,record in scope.items():
        if unit not in freezes:continue
        window=freezes[unit]['unit']
        for gap in record.get('missing',[]):
            if not gap or gap[0]!='INDEPENDENT_TEAM_CALENDAR':continue
            row=db.execute("""SELECT display_name FROM football_teams WHERE team_key=?
                AND level='SENIOR' AND team_type='NATIONAL'""",(gap[1],)).fetchone()
            if not row:continue
            names=team_labels(row[0])
            for name in names:
                targets.setdefault(name,[]).append((window['start'],window['end_exclusive'],unit))
    def priority(child):
        hits={unit for team in child.get('teams',[]) for lo,hi,unit in targets.get(normalized(team),[])
              if lo<=child.get('day','')<hi}
        return -len(hits),min((rank.get(k,len(rank)) for k in hits),default=len(rank)+1)
    return sorted(children,key=priority)


def calendar_children(directories, reviewed, fixtures):
    """Preserve pending retries across checkpoints, including JSON round trips."""
    bound = {str(row[1]) for row in fixtures}
    work = {}
    for calendar in directories:
        missing = {tuple(row) for row in calendar.get('difference', {}).get('missing', [])}
        for detail in calendar.get('match_links', []):
            if match_tuple(detail['day'], *detail['teams'], detail['score']) not in missing:
                continue
            url = detail['url']
            if url.rstrip('/').split('-')[-1] in bound:
                continue
            old = reviewed.get(url)
            if old and not (old.get('status') == 'TEMPORARILY_FAILED' and 0 < old.get('attempts', 0) < 3):
                continue
            work[url] = dict(detail, parent=calendar['url'])
    return list(work.values())


# Exact published venue labels and IANA tzdb keys, never inferred from a team's nationality.
# https://data.iana.org/time-zones/tzdb/zone.tab
VENUE_ZONES={
    # Exact venue labels from retained directories. IANA zone.tab, GA/EE/AZ/SK.
    'Franceville':'Africa/Libreville','Tallinn':'Europe/Tallinn','Baku':'Asia/Baku',
    'Košice':'Europe/Bratislava','Trnava':'Europe/Bratislava',
    'Montevideo':'America/Montevideo','Barranquilla':'America/Bogota',
    'Yongin':'Asia/Seoul','Kuwait City':'Asia/Kuwait','Copenhagen':'Europe/Copenhagen',
    'Leskovac':'Europe/Belgrade','Rio de Janeiro':'America/Sao_Paulo','El Alto':'America/La_Paz',
    'Tórshavn':'Atlantic/Faroe','Zagreb':'Europe/Zagreb','Tashkent':'Asia/Tashkent',
    'Tehran':'Asia/Tehran','Abu Dhabi':'Asia/Dubai','Malacca City':'Asia/Kuala_Lumpur',
    'Kansas City':'America/Chicago','Arlington TX':'America/Chicago','Mexico City':'America/Mexico_City',
    'Zapopan':'America/Mexico_City','Santa Clara CA':'America/Los_Angeles','Kansas City MO':'America/Chicago',
    'Bir El Djir':'Africa/Algiers','Jeddah':'Asia/Riyadh','Doha':'Asia/Qatar',
    'Al Rayyan':'Asia/Qatar','Al Khor':'Asia/Qatar','Lusail':'Asia/Qatar','Al Wakrah':'Asia/Qatar',
    'Agadir':'Africa/Casablanca','Oujda':'Africa/Casablanca','Rabat':'Africa/Casablanca',
    'Accra':'Africa/Accra','Luanda':'Africa/Luanda','Libreville':'Africa/Libreville',
    'Kumasi':'Africa/Accra','Benghazi':'Africa/Tripoli','San Jose CA':'America/Los_Angeles',
}
WORLD_CUP_2026_ZONES={'Guadalupe':'America/Monterrey','Vancouver':'America/Vancouver'}


def directory_group(cup,day):
    """Only regulation group stages, by local edition. No CHAN or knockout inference."""
    for start,end,pattern,key in (
        ('2024-09-01','2024-11-20',r'Africa Cup of Nations Qualifying group [A-L]','AFCON_QUALIFYING'),
        ('2025-12-21','2025-12-31',r'Africa Cup of Nations Group [A-F]','AFCON'),
        ('2024-06-20','2024-07-02',r'Copa America Group [A-D]','COPA_AMERICA'),
        ('2025-08-29','2025-09-05',r'CAFA Nations Cup Group [AB]','CAFA_NATIONS_CUP'),
        ('2025-12-01','2025-12-09',r'FIFA Arab Cup Group [A-D]','FIFA_ARAB_CUP')):
        if start<=day<=end and re.fullmatch(pattern,cup,re.I):
            return 'OFFICIAL_COMPETITION:'+key


def fixture_zones(item, explicit, careers, *, directory=False):
    """Reuse exact venue keys from retained histories for the participating teams only."""
    candidates = {}
    for mapping in [VENUE_ZONES if directory else {},explicit,
                    *(x.get('zones') for x in careers if x.get('team') in item['teams'])]:
        for venue, zone in (mapping or {}).items():
            candidates.setdefault(venue, set()).add(zone)
    return {venue: next(iter(values)) if len(values)==1 else None for venue,values in candidates.items()
            if len(values)==1 or (directory and venue in WORLD_CUP_2026_ZONES)}


def local_kickoff(wall, zone):
    """Reject ambiguous or nonexistent local clocks instead of assuming fold=0."""
    try:
        tz = ZoneInfo(zone)
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError('VENUE_ZONE_INVALID') from exc
    instants = {wall.replace(tzinfo=tz, fold=fold).astimezone(timezone.utc) for fold in (0, 1)}
    valid = [t for t in instants if t.astimezone(tz).replace(tzinfo=None) == wall]
    require(len(valid) == 1, 'DETAIL_CLOCK_AMBIGUOUS_OR_MISSING')
    return valid[0].isoformat()


def normal_score(text):
    return re.sub(r'(?<=\d)\s*[:–—-]\s*(?=\d)','-',str(text).strip())


def detail_fields(raw):
    """Extract source fields once. Date, competition and duration are decided later."""
    from collections import defaultdict
    labels=defaultdict(list)
    for tr in re.findall(rb'(?is)<tr\b[^>]*>(.*?)</tr>',raw):
        cols=[flatten(x) for x in re.findall(rb'(?is)<t[dh]\b[^>]*>(.*?)</t[dh]>',tr)]
        if len(cols)>=2 and cols[0] in ('Venue','Score','Competition'):
            labels[cols[0]].append(' '.join(cols[1:]))
    return dict(headings=[flatten(x) for x in re.findall(rb'(?is)<h1\b[^>]*>(.*?)</h1>',raw)],
                labels=dict(labels),text=flatten(raw))


def detail_context(fields,item,*,roster_only=False):
    """Check the ordered match, date, competition and score independently of the clock."""
    item=dict(item,score=normal_score(item['score']))
    native=re.fullmatch(r'https://www\.11v11\.com/matches/[a-z0-9-]+-(\d+)/',item['url'])
    day=datetime.fromisoformat(item['day'])
    expected=' v '.join(item['teams'])+day.strftime(', %d %B %Y')
    require(native and fields['headings']==[expected],'DETAIL_ORDER_OR_DATE')
    require(all(len(v)==1 for v in fields['labels'].values()),'DETAIL_DUPLICATE')
    rows={k:v[0] for k,v in fields['labels'].items()}
    cup=rows.get('Competition','').rstrip(' -')
    if (cup == 'UEFA Nations League Play-off 1st leg' or
        (cup=='UEFA Nations League Play-off 2nd leg' and item['day']=='2025-03-23') or re.fullmatch(
            r'UEFA Nations League (?:League )?([A-D]) [Gg]roup (?:\1)?[1-9]\d*', cup)):
        competition = CUPS['UNL']
    else:
        competition = group_competition(cup, day) or directory_group(cup,item['day'])
        # Explicit group matches only. Knockout duration must be independently proved.
        if ('2026-06-11'<=item['day']<='2026-06-27' and
                re.fullmatch(r'FIFA World Cup (?:finals )?[Gg]roup [A-L]',cup)):
            competition='OFFICIAL_COMPETITION:FIFA_WORLD_CUP'
        if ('2024-06-20'<=item['day']<='2024-07-14' and
                re.fullmatch(r'Copa America (?:Quarter-final|Semi-final|Final|3rd place|Group [A-D])',cup)):
            competition='OFFICIAL_COMPETITION:COPA_AMERICA'
        if '2024-12-01'<=item['day']<'2025-09-01':
            if re.fullmatch(r'African Nations Championship (?:Group [A-D]|Quarter-final|Semi-final|3rd place|Final)',cup):
                competition='OFFICIAL_COMPETITION:CAF_CHAN'
            if re.fullmatch(r'African Nations Championship (?:Zone West B – 2nd round|Play off round, (?:1st|2nd) round) (?:1st|2nd) leg',cup):
                competition='OFFICIAL_COMPETITION:CAF_CHAN_QUALIFYING'
        if '2025-05-26'<=item['day']<='2025-05-31' and re.fullmatch(r'Unity Cup (?:Semi-final|3rd place play-off|Final)',cup):
            competition='OFFICIAL_COMPETITION:UNITY_CUP'
        if '2025-06-07'<=item['day']<='2025-06-10' and cup=='Canadian Shield':
            competition='OFFICIAL_COMPETITION:CANADIAN_SHIELD'
        if '2024-09-01'<=item['day']<'2024-11-01' and re.fullmatch(
                r'CONCACAF Nations League League [A-C] Group [A-D]',cup):
            competition='OFFICIAL_COMPETITION:CONCACAF_NATIONS_LEAGUE'
        if (roster_only and '2025-11-13'<=item['day']<='2025-11-16'
                and re.fullmatch(r'FIFA World Cup Africa 2nd round (?:semi-final|final)',cup)):
            competition='OFFICIAL_COMPETITION:FIFA_WCQ_CAF'
        if not competition:
            exc=ValueError('DETAIL_CUP')
            exc.cup=cup[:160]
            raise exc
    score=normal_score(rows.get('Score',''))
    a,b=map(int,item['score'].split('-'))
    shootout=None
    shoot=re.fullmatch(r'(\d+-\d+) :: penalties (\d+)-(\d+) to (.+)',score)
    if shoot:
        require(shoot[4] in item['teams'] and int(shoot[2])>int(shoot[3]),'PENALTY_SCORE')
        shootout=dict(winner=shoot[4],score=shoot[2]+'-'+shoot[3])
        require(shoot[1]==item['score'],'DETAIL_SCORE')
    elif a==b:
        require(score==item['score'],'DETAIL_DRAW')
    else:
        require(score==str(max(a,b))+'-'+str(min(a,b))+' to '+item['teams'][int(b>a)],'DETAIL_SCORE')
    return native[1],day,competition,item['score'],shootout


def historical_detail(raw,item,zones):
    fields=detail_fields(raw) if isinstance(raw,bytes) else raw
    native,day,competition,score,shootout=detail_context(fields,item)
    venue=fields['labels']['Venue'][0].split(', ')[-1]
    zone=zones.get(venue)
    if competition=='OFFICIAL_COMPETITION:FIFA_WORLD_CUP' and venue in WORLD_CUP_2026_ZONES:
        official=WORLD_CUP_2026_ZONES[venue]
        require(venue not in zones or zone==official,'VENUE_ZONE_CONFLICT:'+venue)
        zone=official
    require(zone,'VENUE_ZONE:'+venue)
    text=fields['text']
    stamp=r'(\d{1,2}[:.]\d{2}\s*(?:[ap]\.?m\.?)?)\s+local\b'
    actual=re.findall(r'\b(?:actual kick[- ]?off|kick[- ]?off (?:was )?delayed[^.;]{0,80}?\b(?:to|until|at))\s*[:–-]?\s*'+stamp,text,re.I)
    planned=re.findall(r'\bkick[- ]?off\s*[:–-]?\s*'+stamp,text,re.I)
    times=actual or planned
    if re.search(r'kick[- ]?off (?:was )?delayed',text,re.I) and not actual:
        raise ValueError('DETAIL_CLOCK')
    require(len(times)==1 and not re.search(r'\b(?:abandoned|postponed)\b',text,re.I),'DETAIL_CLOCK')
    extra=bool(re.search(r'\bafter extra time\s*[-–]\s*\d+\s*-\s*\d+ at 90 minutes',text,re.I))
    # Some final reports say only 'After extra time' on a separate line.
    if not shootout and score.split('-')[0]!=score.split('-')[1] and re.search(
            r'\.\s+After extra time\s+\d+\s+',text):
        extra=True
    regulation=bool(re.search(r'extra time not played',text,re.I))
    # A penalty shootout alone says nothing about the duration.
    # If the archive has no duration statement, only the verified fixture
    # may supply one. Preserve the parsed local kickoff for that join.
    needs_duration=bool(shootout and not extra and not regulation)
    require(not (extra and regulation),'DETAIL_CLOCK')
    require(extra or regulation or not re.search(r'(?<!excluding )\bextra time\b|\baet\b',text,re.I),'DETAIL_CLOCK')
    local=re.sub(r'[.\s]','',times[0].replace(':','.')).upper()
    when=datetime.strptime(local,'%I%M%p' if local.endswith('M') else '%H%M')
    kick=local_kickoff(day.replace(hour=when.hour,minute=when.minute),zone)
    if needs_duration:
        exc=ValueError('DETAIL_CLOCK')
        exc.witness=dict(kickoff=kick,day=madrid(kick),competition=competition,zone=zone)
        raise exc
    return dict(native=native,provider='11v11',teams=item['teams'],level='SENIOR',day=madrid(kick),
                kickoff=kick,competition=competition,
                duration=120 if extra else 90,score=score,local_zone=zone,shootout=shootout,clock=dict(planned=planned,actual=actual,local=times[0]))


def frozen_witness(db,candidates,keys,day):
    """Check the exact team keys resolved inside the per-fixture savepoint."""
    return any(p in candidates for p, in db.execute("""
        SELECT DISTINCT a.player_id FROM international_appearances a
        JOIN international_matches m USING(match_id)
        WHERE a.represented_team_key IN (?,?) AND a.minutes>0
        AND abs(julianday(m.madrid_date)-julianday(?))<=100""",(*keys,day)))


def unit_team_witness(db,freezes,keys,day):
    """A verified selection in this half-season establishes calendar relevance only."""
    windows={k:f for k,f in freezes.items() if f['unit']['start']<=day<f['unit']['end_exclusive']}
    if not windows or not db.execute("SELECT 1 FROM sqlite_master WHERE name='international_fact_evidence'").fetchone():
        return []
    result=[]
    for unit,f in sorted(windows.items()):
        w=f['unit']
        members=set(map(int,f['player_ids']))
        if not members:continue
        for match,team,pid,eid in db.execute("""SELECT a.match_id,a.represented_team_key,a.player_id,e.evidence_id
            FROM international_appearances a JOIN international_matches m USING(match_id)
            JOIN international_fact_evidence e USING(match_id,player_id)
            WHERE a.represented_team_key IN (?,?) AND a.represented_team_key IN (m.home_team_key,m.away_team_key)
            AND m.madrid_date>=? AND m.madrid_date<? AND m.match_state IN ('COMPLETED','FINISHED')
            AND a.participation_status IN ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE','PLAYED_ROLE_UNKNOWN')
            AND e.evidence_id IS NOT NULL AND e.accepted=1
            ORDER BY m.madrid_date,a.match_id,a.player_id,e.evidence_id""",(*keys,w['start'],w['end_exclusive'])):
            if pid in members:
                result.append(dict(unit=unit,match=match,team=team,player=str(pid),evidence=eid))
                break
    return result


def calendar_witnesses(required,freezes,keys,day):
    """An existing calendar gap warrants fixture work only, never an individual appearance."""
    hits=[]
    for unit,freeze in freezes.items():
        window=freeze['unit']
        if not (window['start']<=day<window['end_exclusive'] and freeze['player_ids']):continue
        for gap in (required or {}).get(unit,{}).get('missing',[]):
            if len(gap)==2 and gap[0]=='INDEPENDENT_TEAM_CALENDAR' and gap[1] in keys:
                hits.append([unit,gap[1]])
    return hits


def consume_children(db,directories,refs,capture,zones,freezes,careers=(),required=None):
    from squad_pipeline.cloud.quality import sha
    outcomes=[]
    seen=set()
    for directory in directories:
        for item in directory.get('match_links',[]):
            signature=digest(item)
            if signature in seen:continue
            seen.add(signature)
            url=item['url']
            ref=refs.get(url)
            if not ref or ref.get('status')!='FOUND' or not ref.get('sha256'):continue
            if db.execute("SELECT 1 FROM international_match_provider_ids WHERE provider='11v11' AND provider_match_id=?",
                    (url.rstrip('/').split('-')[-1],)).fetchone():continue
            path=capture(ref['sha256'])
            require(path and sha(path)==ref['sha256'] and ref['url']==url,'CHILD_CAPTURE_CHANGED')
            db.execute('SAVEPOINT calendar_child')
            try:
                event=historical_detail(path.read_bytes(),item,fixture_zones(item,zones,careers,directory=True))
                candidates={int(pid) for unit in freezes.values() if unit['unit']['start']<=event['day']<unit['unit']['end_exclusive']
                            for pid in unit['player_ids']}
                event['source']=dict(ref,directory=directory['url'],directory_sha256=refs[directory['url']]['sha256'],
                                     scope='FIXTURE_ONLY')
                mid,keys=fixture(db,event)
                calendar=calendar_witnesses(required,freezes,keys,event['day'])
                witnessed=calendar or frozen_witness(db,candidates,keys,event['day'])
                selections=[] if witnessed else unit_team_witness(db,freezes,keys,event['day'])
                require(witnessed or selections,'NO_FROZEN_TEAM_LINK')
                outcomes.append(dict(url=url,status='BOUND',match=mid,calendar=calendar))
                if selections:outcomes[-1]['unit_selections']=selections
            except (KeyError,ValueError,TypeError,sqlite3.IntegrityError) as exc:
                db.execute('ROLLBACK TO calendar_child')
                hold=dict(url=url,status='HELD',reason=str(exc)[:120])
                if hasattr(exc,'cup'):hold['competition_label']=exc.cup
                if hasattr(exc,'differences'):hold['differences']=exc.differences
                outcomes.append(hold)
            finally:db.execute('RELEASE calendar_child')
    return outcomes


def chan_return_leg(db, item, raw, zones, rules, ref, report):
    """Article 15, CAF CHAN. Only the qualifying tie goes straight to penalties."""
    import hashlib
    from . import historical_secondary as secondary
    from .historical_workload.identity import team as national
    rule_hash=hashlib.sha256(rules).hexdigest()
    # Reviewed English edition of the CAF tournament regulations (articles 12 and 15).
    require(rule_hash==CHAN_REGULATIONS,'CHAN_EDITION')
    fields=detail_fields(raw)
    native,_,competition,score,shootout=detail_context(fields,item)
    require(competition=='OFFICIAL_COMPETITION:CAF_CHAN_QUALIFYING'
            and fields['labels']['Competition'][0].endswith('2nd leg') and shootout,'CHAN_TIE')
    try:
        historical_detail(fields,item,zones)
    except ValueError as exc:
        observed=getattr(exc,'witness',None)
        require(str(exc)=='DETAIL_CLOCK' and observed,'CHAN_CLOCK')
    else:
        raise ValueError('CHAN_UNNECESSARY')
    data=secondary.response(ref,report)['header']
    match,=data['competitions']
    stamp,_,_,result=secondary.game(match)
    ordered=sorted(match['competitors'],key=lambda x:x['homeAway']!='home')
    names=list(map(national,item['teams']))
    require(data['id']==match['id'] and data['league']['slug']=='caf.championship_qual'
            and ref['url']==secondary.BASE+data['league']['slug']+'/summary?event='+data['id']
            and [national(r['team']['displayName']) for r in ordered]==names
            and match['status']['type']['name']=='STATUS_FINAL_PEN' and list(map(int,score.split('-')))==list(result)
            and stamp==datetime.fromisoformat(observed['kickoff']),'CHAN_RETURN')
    pens=[int(r['shootoutScore']) for r in ordered]
    require(sorted(pens,reverse=True)==list(map(int,shootout['score'].split('-')))
            and item['teams'][int(pens[0]<pens[1])]==shootout['winner'],'CHAN_PENALTIES')
    ties=[(m,normal_score(s)) for m,h,a,s in db.execute("""
        SELECT m.match_id,h.display_name,a.display_name,m.score FROM international_matches m
        JOIN football_teams h ON h.team_key=m.home_team_key JOIN football_teams a ON a.team_key=m.away_team_key
        WHERE m.competition_key=? AND julianday(?)-julianday(m.madrid_date) BETWEEN 1 AND 21
        AND m.match_state IN ('COMPLETED','FINISHED') AND m.duration_minutes=90
        AND h.level='SENIOR' AND a.level='SENIOR'""",(competition,observed['day']))
        if [national(a),national(h)]==names]
    require(len(ties)==1 and ties[0][1]==score,'CHAN_FIRST_LEG')
    return dict(native=native,provider='11v11',teams=item['teams'],level='SENIOR',day=observed['day'],
                kickoff=observed['kickoff'],competition=competition,duration=90,local_zone=observed['zone'],
                score=score,shootout=shootout,source=dict(url=item['url'],sha256=hashlib.sha256(raw).hexdigest(),
                first_leg=ties[0][0],scope='FIXTURE_ONLY',rule=rule_hash,article=15,
                independent=dict(url=ref['url'],sha256=ref['sha256'])))


CHAN_REGULATIONS='c1b2f04856751f1baa436e04d9bc82c55b2ca87063d2bd4e11ea84771eec2e2e'
