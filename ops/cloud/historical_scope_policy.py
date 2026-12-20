"""Bounded exceptions for historical coverage. These routines never create football facts."""
import hashlib
import json
import re
from datetime import date, timedelta

from ops.cloud.historical_uefa_sheet import normalized, require
from squad_pipeline.managed_roster import decision

PARTIAL = 'VERIFIED_FACTS_PARTIAL_COVERAGE'


def youth_level(level):
    return bool(re.fullmatch(r'U(?:1[5-9]|2[0-3])',level or ''))


def loan_scope(db,cid,pid,day,value):
    """Effective receiving club takes precedence over an ownership profile."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='club_management_events'").fetchone():
        return value
    loans = db.execute("""SELECT club_id,effective_from,end_exclusive,source_json
        FROM club_management_events WHERE player_id=? AND status='LOAN_IN'
        AND verification_status='VERIFIED' AND effective_from<=?
        AND date_precision IN ('DAY','EXPLICIT_SIGNING_DAY','EXPLICIT_RETURN_DAY')
        ORDER BY effective_from,club_id,end_exclusive,source_json""",(pid,day))
    active = {}
    ended = []
    for club,begin,end,sources in loans:
        if end and end<=day:
            if club!=cid:ended.append((begin,end))
            continue
        ruling = decision(db,club,pid,day)
        if (ruling.get('included') and json.loads(sources) and
                not (ruling.get('status')!='LOAN_IN' and
                     ruling.get('date_precision') in ('EXPLICIT_SIGNING_DAY','EXPLICIT_RETURN_DAY')
                     and (ruling.get('effective_from') or '')>begin)):
            active[club] = dict(ruling,effective_from=begin,end_exclusive=end,
                                date_precision='DAY',sources=json.loads(sources))
    if not active:
        # An owner's older contract cannot resume automatically on a scheduled end.
        if (ended and value.get('cohort')!='EXCLUDED' and (value.get('effective_from') or '')<max(ended)[1]
                and not (value.get('date_precision') in ('EXPLICIT_RETURN_DAY','EXPLICIT_SIGNING_DAY')
                         and (value.get('effective_from') or '')>max(ended)[0])):
            return dict(state='UNKNOWN',cohort='UNKNOWN',included=False,status='RETURN_UNVERIFIED',
                        sources=value.get('sources',[]))
        return value
    if len(active)>1 or (cid not in active and value.get('included') and
            value.get('date_precision') in ('EXPLICIT_RETURN_DAY','EXPLICIT_SIGNING_DAY')
            and (value.get('effective_from') or '')>=next(iter(active.values()))['effective_from']):
        return dict(state='UNKNOWN',cohort='UNKNOWN',included=False,status='LOAN_CONFLICT',
                    sources=[active[c] for c in sorted(active)])
    if cid in active:return value
    club,ruling = next(iter(active.items()))
    return dict(ruling,cohort='EXCLUDED',included=False,state='EXCLUDED',status='LOAN_OUT',
                playing_club=club,collect_internationals=False)


def review_index(source,folder,work):
    """Reuse the existing private rendered-fact archive and content-addressed inputs."""
    result = {}
    for token in source.get('scope_reviews',[]):
        require(re.fullmatch('[a-f0-9]{64}',token),'REVIEW_ID')
        path = (folder/(token+'.json')).resolve()
        require(path.is_relative_to(folder.resolve()),'REVIEW_PATH')
        raw = path.read_bytes()
        require(hashlib.sha256(raw).hexdigest()==token,'REVIEW_DIGEST')
        row = json.loads(raw)
        require(row['method']=='PUBLIC_RENDERED_FACT_LINES_V1','REVIEW_METHOD')
        dest = work/(token+'.scope-review')
        dest.write_bytes(raw)
        result.setdefault(row['unit'],[]).append(dict(asset=str(dest),sha256=token))
    return result


def reviews(refs,unit,people):
    from ops.cloud.historical_batch import local_path
    result = {}
    for ref in refs:
        raw = local_path(ref['asset']).read_bytes()
        require(hashlib.sha256(raw).hexdigest()==ref['sha256'],'REVIEW_CHANGED')
        r = json.loads(raw)
        if r['kind']=='TEAM_LEVEL':
            require(r['method']=='PUBLIC_RENDERED_FACT_LINES_V1' and r['unit']==unit and
                    re.fullmatch('[1-9][0-9]*',r['team_id']),'TEAM_REVIEW_BINDING')
            key = (r['provider'],r['team_id'])
            require(key not in result,'DUPLICATE_TEAM_REVIEW')
            result[key] = dict(r,sha256=ref['sha256'])
            continue
        pid = int(r['player'])
        require(r['method']=='PUBLIC_RENDERED_FACT_LINES_V1' and pid in people and str(pid)==r['player']
                and r['unit']==unit and r['kind'] in ('FRIENDLY_MATCHDAY','YOUTH_SCOPE'),'REVIEW_BINDING')
        key = (pid,r['target_match'] if r['kind']=='FRIENDLY_MATCHDAY' else None)
        require(key not in result,'DUPLICATE_REVIEW')
        result[key] = dict(r,sha256=ref['sha256'])
    return result


def youth_review(row,name,start,end):
    """An age-level lead establishes scope only, never a new provider identity."""
    if not row:return False
    return (row['kind']=='YOUTH_SCOPE' and youth_level(row['level']) and
            row['start']==start and row['end_exclusive']==end and
            date.fromisoformat(row['observed'])>=date.fromisoformat(end) and
            name and normalized(name)==normalized(row['canonical']) and
            len(name.split())>=2 and normalized(row['level']) in normalized(row['excerpt']) and
            normalized(name) in normalized(row['excerpt']) and
            re.fullmatch(r'https://[a-z0-9.-]+/[^\s]+',row['source']) is not None)


def _youth_binding(db,row,team,entry,lo,hi):
    """Require an archived provider team heading covering the entire clipped spell."""
    if not row or row['provider']!='FotMob' or row['team_id']!=team:return False
    level,title = row['level'],row['display']
    if not (youth_level(level) and re.fullmatch(r'[^\r\n]+ '+level,title)
            and title in row['excerpt'].splitlines()
            and re.fullmatch(r'https://www[.]fotmob[.]com/teams/'+team+r'/overview(?:/[a-z0-9-]+)?/?',row['source'])
            and (not entry.get('teamName') or normalized(entry['teamName'])==normalized(title))
            and date.fromisoformat(row['valid_from'])<=lo<hi<=date.fromisoformat(row['end_exclusive'])
            and date.fromisoformat(row['observed'])>=hi):return False
    # A scope extract cannot overrule a different applicable canonical binding.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='football_team_provider_ids'").fetchone():
        bindings = db.execute("""SELECT t.team_type,t.level FROM football_team_provider_ids i
            LEFT JOIN football_teams t USING(team_key)
            WHERE i.provider='FotMob' AND i.provider_team_id=?
              AND (i.valid_from IS NULL OR i.valid_from<?)
              AND (i.end_exclusive IS NULL OR i.end_exclusive>?)""",(team,hi.isoformat(),lo.isoformat()))
        if any(kind!='NATIONAL' or bound!=level for kind,bound in bindings):return False
    return True


def senior_signal(record,start,end,*,db=None,levels=None,proofs=None):
    """Unknown overlaps stay open. Only survey() supplies a FotMob career section."""
    if not record:return False
    if record.get('reason')=='SENIOR_SIGNAL_REVIEW':return True
    used = []
    if senior_signal(record.get('provider_review'),start,end,db=db,levels=levels,proofs=used):return True
    begin,stop = date.fromisoformat(start),date.fromisoformat(end)
    try:
        for entry in record.get('national') or []:
            lo = date.fromisoformat(entry['startDate'][:10])
            last = entry.get('endDate')
            through = date.fromisoformat(last[:10]) if last is not None else date.max
            if through<lo:return True
            if lo>=stop or through<begin:continue
            # Provider end day is inclusive. A unit and a team binding are half open.
            lo = max(begin,lo)
            hi = stop if through>=stop else through+timedelta(days=1)
            team = str(entry['teamId'])
            row = (levels or {}).get(('FotMob',team))
            if (db is None or entry.get('hasUncertainData') is not False
                    or str(entry['participantId'])!=record['provider_id']
                    or record.get('provider','FotMob')!='FotMob'
                    or not _youth_binding(db,row,team,entry,lo,hi)):return True
            used.append([record['player'],'FotMob',team,row['level'],lo.isoformat(),hi.isoformat(),
                         row['sha256'],record['sha256']])
    except (AttributeError,KeyError,TypeError,ValueError):return True
    if proofs is not None:proofs.extend(used)
    return False


def friendly_review(db,row,key):
    """One reviewed match report can bound an investigation, never supply a zero."""
    pid,team,mid,day = key
    if not row:return None
    match = db.execute("""SELECT m.madrid_date,m.competition_key,m.match_state,m.score,
        m.home_team_key,m.away_team_key,h.display_name,a.display_name,h.level,a.level
        FROM international_matches m JOIN football_teams h ON m.home_team_key=h.team_key
        JOIN football_teams a ON m.away_team_key=a.team_key WHERE m.match_id=?""",(mid,)).fetchone()
    require(match and match[0]==day and match[1] in ('INTERNATIONAL_FRIENDLY','OFFICIAL_COMPETITION:INTERNATIONAL_FRIENDLY',
            'OFFICIAL_COMPETITION:SENIOR_FRIENDLY')
            and match[2] in ('FINISHED','COMPLETED') and list(match[8:])==['SENIOR','SENIOR']
            and row['date']==day and row['target_match']==mid and str(pid)==row['player']
            and row['team_key']==team and team in match[4:6] and row['side']==('home' if team==match[4] else 'away')
            and [normalized(row[k]) for k in ('home','away')]==list(map(normalized,match[6:8]))
            and re.fullmatch(r'\d+-\d+',row['score']) and row['score']==re.sub(r'\s+','',match[3]).replace(':','-'),
            'FRIENDLY_MATCH_BINDING')
    require(row['kind']=='FRIENDLY_MATCHDAY' and row['provider']=='WorldFootball' and
            re.fullmatch(r'https://(?:www--worldfootball--net\.c\.hs-data\.com|www\.worldfootball\.net)/match-report/co\d+/friendlies/ma\d+/[a-z0-9_-]+/',row['source']) and
            date.fromisoformat(row['observed'])>=date.fromisoformat(day) and
            row['official_gap'].strip() and row['scope']=='FINAL_MATCHDAY','FRIENDLY_SOURCE')
    for group in (row['xi'],row['bench']):
        require(group and sorted(v['source_position'] for v in group)==list(range(1,len(group)+1)),
                'FRIENDLY_POSITIONS')
    panel = row['xi']+row['bench']
    names = [normalized(x['name']) for x in panel]
    require(len(row['xi'])==11 and len(names)==len(set(names)) and all(names),'FRIENDLY_PANEL')
    person = db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()
    linked = list(db.execute("""SELECT DISTINCT player_id FROM verified_identity_links
        WHERE provider='FotMob' AND provider_player_id=?""",(row['native'],)))
    require(person and len(linked)==1 and linked[0][0]==pid and str(row['native']).isdigit()
            and len(person[0].split())>=2 and normalized(person[0])==normalized(row['canonical']),
            'FRIENDLY_PERSON')
    aliases = {normalized(person[0]),normalized(person[0].split()[-1])}
    aliases.update(normalized(x) for x in row.get('aliases',[]))
    require(all(aliases) and not any(a in n or n in a for a in aliases for n in names),
            'FRIENDLY_POSSIBLE_PARTICIPATION')
    return [key,PARTIAL,row['sha256'],len(names)]
