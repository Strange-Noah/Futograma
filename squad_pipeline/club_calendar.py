"""Season directory and canonical side audit. No mutation of football data."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
import hashlib
import html
import json
import re
import sqlite3

from .live_parse import catalogs, canon, COMP, CLUBS
from .live_sources import CLUB_FEEDS
from .canonical_fixture import metadata


# These aliases apply only to the catalog comparison, not to event admission.
SKY_LABELS={**COMP,'FA Community Shield':COMP['Community Shield'],
            'Franz Beckenbauer Super Cup':COMP['DFL Supercup'],
            'French Ligue 1':COMP['Ligue 1'],'France - Super Cup':COMP['Trophée des Champions']}


def listed_times(page):
    result={}
    for text in re.findall(r'data-state="([^"<>]*&quot;matchURL&quot;[^"<>]*)"',page):
        obj=json.loads(html.unescape(text))
        key=str(obj['id'])
        local=obj['start'].get('time')
        if key in result and result[key]!=local:local=None
        result[key]=local
    return result


# Directional catalog spellings confirmed against ordered, timed fixtures.
# Used only in the read-only directory comparison. Never rewrite team keys.
DIRECTORY_SPELLINGS={
    'brightonandhovealbion':'brightonhovealbion','schalke':'schalke04',
    'skslovanbratislava':'slovanbratislava','rclens':'lens','alaves':'deportivoalaves',
}


def ordered_names(source,target):
    return len(source)==len(target)==2 and all(
        a and b and (a==b or DIRECTORY_SPELLINGS.get(a)==b)
        for a,b in zip(source,target))


def verified_calendar_match(reg,day,competition,pair,clock,dates):
    if not re.fullmatch(r'[0-2]?[0-9]:[0-5][0-9]',clock or ''):return None
    try:
        uk=datetime.strptime(day+' '+clock,'%Y-%m-%d %H:%M').replace(tzinfo=ZoneInfo('Europe/London'))
    except ValueError:return None
    found=[mid for mid,row in reg.items() if row[1:3]==[day,competition] and ordered_names(pair,row[3])
           and dates.get(mid) and datetime.fromisoformat(dates[mid])==uk.astimezone(timezone.utc)]
    return found[0] if len(found)==1 else None


def months(day):
    year=day.year-int(day.month<7)
    return [date(y,m,1) for y in (year,year+1) for m in range(1,13)
            if date(year,7,1)<=date(y,m,1)<=day]



def checked_result(item,record,body):
    """Verify only the final header, without admitting a squad or editing canonical dates."""
    from .live_parse import Tree, uk_datetime, sky_competition
    key=item['catalog_provider_id']
    url=item['url']
    if not (key.isdigit() and re.fullmatch(
            r'https://www[.]skysports[.]com/football/[\w-]+/teams/'+key,url)
            and record.get('status')=='SUCCESS' and record.get('url')==url
            and hashlib.sha256(body).hexdigest()==record.get('sha256')):
        raise ValueError('DETAIL_SCOPE')
    [header]=Tree(body.decode()).root.all('sdc-site-match-header')
    if header.attrs.get('data-status')!='4':raise ValueError('NO_FINAL_HEADER')
    label=header.one('sdc-site-match-header__detail-fixture').txt()
    competition=item['catalog_competition']
    if competition not in COMP:
        if (competition not in SKY_LABELS or
                not re.search(r'\.\s*'+re.escape(competition)+r'(?: Final)?\.?\s*$',label)):
            raise ValueError('UNVERIFIED_LABEL')
    elif sky_competition(label,competition) is None:
        raise ValueError('UNVERIFIED_LABEL')
    teams=[canon(x.txt()) for x in header.all('sdc-site-match-header__team-name-block-target')]
    scores=[x.txt().strip() for x in header.all('sdc-site-match-header__team-score-block')]
    if (teams!=[item['catalog_home'],item['catalog_away']] or
            len(scores)!=2 or not all(re.fullmatch('[0-9]{1,2}',x) for x in scores)):
        raise ValueError('DETAIL_PAIR_OR_SCORE')
    utc=uk_datetime(header.one('sdc-site-match-header__detail-time').txt())
    return dict(status='FT' if utc[:10]==item['date'] else 'DISPUTED',kickoff=utc,
                sha256=record['sha256'],score=scores)


def confirm_pending(client,clubs,pending,day,previous=None):
    """Use remaining read budget after all six catalogs. Cache only exact scoped observations."""
    queue=[]
    for cid,items in pending.items():
        source=clubs[cid]
        proofs=source['details']={}
        old=(previous or {}).get(cid,{}).get('details',{})
        for row in source['items']:
            native,observed,_,_,state=row
            if state!='STATUS_PENDING' or observed>=day.isoformat() or native not in items:continue
            item=items[native]
            data=[row,item['url'],item['catalog_competition'],source['times'].get(native)]
            dependency=hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()
            prior=old.get(native,{})
            if (prior.get('input')==dependency and prior.get('status') in ('FT','DISPUTED')
                    and re.fullmatch('[0-9a-f]{64}',prior.get('sha256',''))
                    and re.fullmatch(r'\d{4}-\d{2}-\d{2}T.+',prior.get('kickoff',''))
                    and (prior['kickoff'][:10]==observed)==(prior['status']=='FT')):
                proofs[native]=prior
                row[-1]=prior['status']
                continue
            queue.append((prior.get('checked',''),observed,cid,native,item,dependency,row))
    # Oldest check first. Within each cohort prefer unresolved fixtures and
    # interleave clubs so a large directory cannot consume every available slot.
    positions=Counter()
    def priority(entry):
        checked,observed,cid,native=entry[:4]
        rank=positions[checked,cid]
        positions[checked,cid]+=1
        return checked,rank,observed,cid,native
    def unresolved(entry):
        checked,observed,cid,native=entry[:4]
        previous_states=(previous or {}).get(cid,{}).get('review_next',[])
        return checked,native not in previous_states,observed,cid,native
    ordered=sorted(sorted(queue,key=unresolved),key=priority)
    for index,(checked,_,cid,native,item,dependency,row) in enumerate(ordered):
        target=clubs[cid]
        record=dict(input=dependency,checked=checked,status='DEFERRED')
        target['details'][native]=record
        if index>=4 or client.calls>=client.budget:continue
        if not re.fullmatch(r'https://www[.]skysports[.]com/football/[\w-]+/teams/'+native,item['url']):
            record['status']='BAD_LINK'
            continue
        before=client.calls
        try:
            rec,raw=client.fetch(item['url'],'season_directory',conditional=False)
            result=checked_result(item,rec,raw)
            record.update(result)
            row[-1]=result['status']
        except (ValueError,KeyError,TypeError,AttributeError,OSError,RuntimeError,IndexError,StopIteration) as exc:
            record.update(status='PENDING',reason=type(exc).__name__)
        finally:
            record['checked']=day.isoformat()
            target['requests']+=client.calls-before


def collect(client, primary, day,previous=None,*,entries=None):
    """Reuse monthly responses. Only follow observed, exact same-club archive links."""
    before=client.calls
    result={}
    pending={}
    for club,(_,slug) in CLUB_FEEDS.items():
        start_calls=client.calls
        pending[str(club)]={}
        base='https://www.skysports.com/'+slug+'-scores-fixtures'
        problem=[]
        items={}
        links=set()
        digests=[]
        times={}
        empty=[]
        unbound_labels=set()
        for idx,month in enumerate(reversed(months(day))):
            path='/'+slug+'-scores-fixtures/'+month.isoformat()
            try:
                if idx==0:
                    rec=next(x['source'] for x in primary if x.get('club_id')==club and
                             x.get('provider')=='Sky' and x.get('status')=='SUCCESS')
                    from .core import ROOT
                    dest=(ROOT/rec['path']).resolve()
                    if rec['url']!=base or not dest.is_relative_to(ROOT):
                        raise ValueError('SCOPE')
                    raw=dest.read_bytes()
                else:
                    if path not in links or client.calls>=client.budget:
                        raise ValueError('LINK_OR_BUDGET')
                    rec,raw=client.fetch('https://www.skysports.com'+path,'season_directory',conditional=False)
                    if rec.get('status')!='SUCCESS' or rec['url']!='https://www.skysports.com'+path:
                        raise ValueError('UNAVAILABLE')
                if hashlib.sha256(raw).hexdigest()!=rec['sha256']:
                    raise ValueError('DIGEST')
                page=raw.decode()
                links.update(html.unescape(x) for x in re.findall('href="([^"]+)"',page))
                if idx==0 and path in links and month.isoformat()[:7] not in {
                        x['date'][:7] for x in catalogs(page,'Sky',club,month.isoformat())}:
                    rec,raw=client.fetch('https://www.skysports.com'+path,'season_directory',conditional=False)
                    if (rec.get('status')!='SUCCESS' or rec.get('url')!='https://www.skysports.com'+path
                            or hashlib.sha256(raw).hexdigest()!=rec['sha256']):raise ValueError('BAD_MONTH_RESPONSE')
                    page=raw.decode()
                times_in_page=listed_times(page)
                if (idx and not times_in_page and 'There are no matches available on this date' in page
                        and 'matchURL' not in page):
                    empty.append(month.isoformat())
                    digests.append([month.isoformat(),rec['sha256']])
                    continue
                batch=catalogs(page,'Sky',club,month.isoformat())
                digests.append([month.isoformat(),rec['sha256']])
                valid=0
                for item in batch:
                    if item['date'][:7]!=month.isoformat()[:7]:
                        continue
                    valid+=1
                    if item['date']>day.isoformat():
                        continue
                    key=item['catalog_provider_id']
                    pair=[item['catalog_home'],item['catalog_away']]
                    label=item['catalog_competition']
                    times[key]=times_in_page.get(key)
                    if 'friendly' in label.lower():
                        continue
                    completed=item['catalog_completed']
                    state='FT' if completed else 'STATUS_PENDING'
                    if pair.count(CLUBS[club][1])!=1 or label not in SKY_LABELS or not key.isdigit():
                        state='UNBOUND'
                        unbound_labels.add(label)
                    row=[key,item['date'],pair,str(SKY_LABELS.get(label,'')),state]
                    if key in items and items[key]!=row:
                        row[-1]='DISPUTED'
                    if entries is not None:
                        entries[club,key]=(item,dict(url=rec['url'],sha256=rec['sha256']))
                    items[key]=row
                    if row[-1]=='STATUS_PENDING':pending[str(club)][key]=item
                if not valid:raise ValueError('MONTH_NOT_VERIFIED')
            except (OSError, ValueError, TypeError, KeyError, StopIteration, RuntimeError) as exc:
                problem.append([month.isoformat(),str(exc)[:65] or 'NO_CAPTURE'])
        result[str(club)]=dict(explicit_empty=empty,times=times,requests=client.calls-start_calls,items=list(items.values()),unverified_months=problem,captures=digests,unbound_labels=sorted(unbound_labels))
    confirm_pending(client,result,pending,day,previous)
    return dict(as_of=day.isoformat(),first=months(day)[0].isoformat(),clubs=result,requests=client.calls-before)


def effective_sheets(records):
    """Order within a verified provider stream by acquisition, never insertion."""
    from datetime import datetime, timezone
    groups={}
    for row in records:
        sheet=json.loads(row[-1])
        source=sheet.get('source') or {}
        stamp=source.get('acquired_at') or source.get('response_timestamp')
        try:
            t=datetime.fromisoformat(stamp)
            if not t.tzinfo:raise ValueError
            t=t.astimezone(timezone.utc)
        except (TypeError,ValueError):
            t=None
        stream=(sheet.get('provider'),source.get('url'))
        if not all(stream) or not t or not source.get('sha256'):
            yield row
        else:
            groups.setdefault(stream,[]).append((t,row))
    for versions in groups.values():
        newest=max(t for t,_ in versions)
        for t,row in versions:
            if t==newest:yield row


def agrees(db,mid,club,sheet,p,fact):
    minutes,status=fact
    if status!=p.get('status') or minutes is None:return False
    from .minute_policy import active
    try:decisions=active(db,'CLUB',mid,p['player_id'],minutes,club)
    except ValueError:return False
    if minutes==p.get('derived_minutes'):return True
    url=sheet.get('source',{}).get('url')
    return bool(url and any(d.get('accepted') and any(
        o.get('source_url')==url and o.get('status')==status and o.get('minutes')==p.get('derived_minutes')
        and o.get('minutes') is not None for o in d.get('observations',())) for d in decisions))


def roster(db,mid,club):
    facts={x[0]:x[1:] for x in db.execute('select player_id,minutes,participation_status from player_match_minutes where match_id=? and club_id=?',(mid,club))}
    if not facts:return 'ZERO'
    sheets=list(db.execute('select payload_json from live_sheets where match_id=? and club_id=?',(mid,club)))
    if not sheets:
        from .canonical_fixture import exists
        if exists(db,'club_source_checks') and db.execute(
                "SELECT 1 FROM club_source_checks WHERE scope='club-partial-v1' AND unit=?",
                (str(club)+'/'+mid,)).fetchone():return 'PARTIAL'
        return 'UNVERIFIED_SHEET'
    for raw, in effective_sheets(sheets):
        players=json.loads(raw)['players']
        ids=[x.get('player_id') for x in players]
        if None in ids or len(ids)!=len(set(ids)):return 'IDENTITY_CONFLICT'
        if len(ids)<11 or sum(x.get('status')=='STARTER' for x in players)!=11 or set(ids)-facts.keys():
            return 'PARTIAL'
        if any(x.get('status') not in ('STARTER','SUBSTITUTE_USED','SUBSTITUTE_UNUSED','UNUSED_SUBSTITUTE') for x in players):
            return 'UNVERIFIED_STATUS'
        if any(not agrees(db,mid,club,json.loads(raw),x,facts[x['player_id']]) for x in players):
            return 'MINUTE_OR_STATUS_CONFLICT'
        if any(facts[k][0] or facts[k][1] not in ('NOT_IN_SQUAD','NOT_IN_MATCHDAY_SQUAD','NOT_SELECTED','ABSENT') for k in facts.keys()-set(ids)):
            return 'UNVERIFIED_EXTRA_ROWS'
    return 'COMPLETE'


def compare(db,calendar):
    reg=defaultdict(dict)
    dates={}
    for mid,home,away in db.execute("select match_id,home_key,away_key from canonical_fixtures where domain='CLUB'"):
        data=metadata(db,mid)
        fields=data['fields']
        kickoff=fields.get('kickoff',{}).get('value') or ''
        local=db.execute('select local_date from matches where match_id=?',(mid,)).fetchone() if not kickoff else None
        if fields.get('kickoff',{}).get('state')=='VERIFIED':dates[mid]=kickoff
        observed=kickoff[:10] or (local[0] if local else '')
        if observed and not calendar['first']<=observed<=calendar['as_of']:continue
        status=fields.get('match_status',{})
        if status.get('value') in ('CANCELLED','POSTPONED'):continue
        for team in {home,away}:
            cid=team.removeprefix('club:')
            if cid not in calendar['clubs']:continue
            state='STATUS_PENDING'
            if (status.get('state')=='VERIFIED' and status.get('value') in ('COMPLETED','FINISHED') and kickoff and fields['kickoff'].get('state')=='VERIFIED'):
                state=roster(db,mid,int(cid))
            reg[cid][mid]=[state,observed,str(data['competition_id']),[canon(data[x] or '') for x in ('home_team','away_team')]]
    result={}
    links=defaultdict(set)
    for key,mid in db.execute("select provider_match_id,match_id from canonical_fixture_sources where domain='CLUB' and provider='Sky'"):
        links[key].add(mid)
    for cid,source in calendar['clubs'].items():
        seen=set()
        compared={}
        today=[]
        verdicts={}
        for key,day,pair,competition,state in source['items']:
            proof=source.get('details',{}).get(key,{})
            reviewed=proof.get('reviewed_match')
            aligned_external=bool(reviewed and reviewed in reg[cid] and proof.get('secondary') and
                dates.get(reviewed) and dates[reviewed]==proof.get('kickoff') and
                proof.get('catalog_date')==day and reg[cid][reviewed][2]==competition and
                not links.get(key,set())-{reviewed} and proof.get('score'))
            if aligned_external and state in ('FT','DISPUTED','STATUS_PENDING'):
                day=dates[reviewed][:10]
                state='FT'
            if state=='DISPUTED':
                verdicts['Sky:'+key]=state
                continue
            bound=links.get(key,set())
            mid=next(iter(bound)) if len(bound)==1 else None
            if len(bound)>1:state='BINDING_CONFLICT'
            if not bound and state in ('FT','STATUS_PENDING'):
                mid=verified_calendar_match(reg[cid],day,competition,pair,source.get('times',{}).get(key),dates)
                if mid:compared[key]=mid
            if aligned_external:
                mid=compared[key]=reviewed
            target=reg[cid].get(mid)
            aligned=target and (aligned_external or target[1:]==[day,competition,pair] or
                      verified_calendar_match(reg[cid],day,competition,pair,source.get('times',{}).get(key),dates)==mid)
            detail=source.get('details',{}).get(key,{})
            if aligned and (aligned_external or detail.get('status')=='FT'):
                if detail.get('kickoff')!=dates.get(mid):
                    state='BINDING_CONFLICT'
                elif detail.get('score'):
                    fields=metadata(db,mid)['fields']
                    scores=[fields.get(k,{}) for k in ('home_score','away_score')]
                    if any(v.get('state')!='VERIFIED' for v in scores) or [str(v['value']) for v in scores]!=detail['score']:
                        state='BINDING_CONFLICT'
            if state=='STATUS_PENDING' and aligned and target[0]!='STATUS_PENDING':
                state=target[0]
            elif state=='STATUS_PENDING' and day==calendar['as_of']:
                today.append(key)
            if state=='FT':
                if target:
                    state=target[0] if aligned else 'BINDING_CONFLICT'
                elif mid:state='BINDING_CONFLICT'
                elif any(v[1]==day for v in reg[cid].values()):state='UNBOUND'
                else:state='UNREGISTERED_CANDIDATE'
            if aligned and state!='BINDING_CONFLICT':seen.add(mid)
            if state=='UNVERIFIED_SHEET' and aligned:
                from ops.cloud.independent_sheet import certified
                if certified(db,cid,key,mid):
                    state='COMPLETE'
            verdicts['Sky:'+key]=state
        extra={mid:row[0] for mid,row in reg[cid].items() if mid not in seen}
        complete=bool(verdicts) and not extra and not source.get('unbound_labels') and not source['unverified_months'] and not any(x in ('UNBOUND','STATUS_PENDING','DISPUTED','BINDING_CONFLICT') for x in verdicts.values())
        result[cid]=dict(details=source.get('details',{}),matched_by_scope=compared,today_pending=today,explicit_empty=source.get('explicit_empty',[]),
            requests=source.get('requests',0),denominator=len(verdicts) if complete else None,observed=len(verdicts),
            unbound_labels=source.get('unbound_labels',[]),counts=dict(Counter(verdicts.values())),unresolved={k:v for k,v in verdicts.items() if v!='COMPLETE'},
            complete_keys=sorted(k for k,v in verdicts.items() if v=='COMPLETE'),db_only_candidates=extra,
            unverified_months=source['unverified_months'])
    return dict(status='MEASURED' if all(v['denominator'] is not None for v in result.values()) else 'PARTIAL',
                by_club=result,requests=calendar['requests'],as_of=calendar['as_of'],first=calendar['first'])


def audit(path,verified,calendar):
    if not calendar or verified.get('status')!='MEASURED':
        return dict(status='UNAVAILABLE',reason='NO_VERIFIED_SNAPSHOT_OR_CALENDAR')
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            db.row_factory=sqlite3.Row
            return compare(db,calendar)
    except (OSError,sqlite3.Error,TypeError,ValueError,KeyError,AttributeError) as e:
        return dict(status='UNAVAILABLE',reason=type(e).__name__)


def changes(now,prior):
    for cid,current in now.get('by_club',{}).items():
        old=prior.get('by_club',{}).get(cid)
        if not old:
            current['delta_status']='NO_BASELINE'
            continue
        current['delta_status']='OBSERVED'
        extras=set(current['db_only_candidates']) if 'db_only_candidates' in current else set()
        previous=set(old.get('db_only_candidates',{}))
        current['new_db_only']=sorted(extras-previous)
        current['no_longer_db_only']=sorted(previous-extras)
        current['new_unresolved']=sorted(set(current['unresolved'])-set(old['unresolved']))
        current['resolved']=sorted(set(old['unresolved']) & set(current['complete_keys']))
        current['no_longer_observed']=sorted(set(old['unresolved'])-set(current['unresolved'])-set(current['complete_keys']))
