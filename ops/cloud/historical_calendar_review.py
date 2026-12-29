"""Compare a reviewed independent fixture list with actual fixtures, then verify missing sheets."""
import base64
from collections import defaultdict
from datetime import datetime
import gzip
import hashlib
import html
import io
import json
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .historical_batch import unit_window
from .historical_local_state import safe
from .historical_uefa_sheet import normalized
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_store import digest


def check(value, reason):
    if not value:
        raise ValueError('CALENDAR_'+reason)


def edition_count(edition, days):
    """Annual editions may straddle a club season. Never discard a dated lead."""
    year = int(edition[:4])
    left, right = (f'{year}-01-01', f'{year+1}-01-01') if len(edition)==4 else (
        f'{year}-07-01', f'{year+1}-07-01')
    return sum(left <= d < right for d in days)


def text(body):
    visible = re.sub(r'(?is)<(script|style)\b[^>]*>.*?</\1>', ' ', body)
    return ' '.join(html.unescape(re.sub('<[^>]+>', ' ', visible)).split())


def timeline(body, side):
    """Decode the side column and substitution glyph, not every parenthesized name."""
    chunks = re.split(r'<div class="text-xs text-gray-900 dark:text-zinc-200 flex items-center justify-start leading-none gap-1[.]5 px-3 ',body)
    check(len(chunks)>1, 'NO_TIMELINE')
    events=[]
    for raw in chunks[1:]:
        layout,_,part=raw.partition('">')
        if int('flex-row-reverse' in layout)!=side:
            continue
        clock=re.match(r"\s*(\d+)(?:\s*\+\s*\d+\s*)?'",text(part[:700]))
        if not clock:
            check('fill="green"' not in part[:1650] and 'bg-red-' not in part[:780],'EVENT_TIME')
            continue
        minute=int(clock[1])
        if 'fill="green"' in part[:1650]:
            match=re.search(r'</svg></div>\s*<span>([^<]+)</span>\s*<span[^>]*>\(([^<]+)\)</span>',part)
            check(match,'SWAP')
            events.append((minute,normalized(html.unescape(match[2])),normalized(html.unescape(match[1]))))
        elif 'bg-red-' in part[:780]:
            match=re.search(r'</div></div>\s*<span>([^<]+)</span>',part)
            check(match,'RED')
            events.append((minute,normalized(html.unescape(match[1])),None))
    return events


def intervals(xi, bench, events, duration):
    """Return nominal intervals. Half-time restarts use the half boundary."""
    check(len(xi)==11 and len(set(xi+bench))==len(xi+bench) and bench,'LINEUP')
    on=dict.fromkeys(xi,0)
    off={}
    last=0
    for stamp,out,sub in events:
        check(last<=stamp<=duration and out in on and out not in off,'EXIT')
        last=stamp
        minute=stamp-1 if sub and (stamp==46 or duration==120 and stamp in (91,106)) else stamp
        check(minute>=on[out],'ORDER')
        off[out]=minute
        if sub:
            check(sub in bench and sub not in on,'ENTRY')
            on[sub]=minute
    return {p:(on[p],off.get(p,duration)) if p in on else None for p in xi+bench}


def extract(game, sheet, report):
    stamp=datetime.fromisoformat(game['kickoff'])
    home,away=game['names']
    title=home+' v '+away+' Player Stats '+stamp.strftime('%d %b %H:%M').lstrip('0')
    header=text(report)
    check(title+' - '+game['tournament'] in header,'EVENT_HEADER')
    score=re.search(re.escape(title+' - '+game['tournament']+' '+home)+
                    r' (\d+) : (\d+)(?: [0-9]+ - [0-9]+ AET [0-9]+ - [0-9]+ PEN)? '+re.escape(away),header)
    check(score,'SCORE')
    duration=120 if 'extra-time' in header else 90
    check(' AET ' not in score[0] or duration==120,'DURATION')
    section=text(sheet).split(game['start'])
    check(len(section)==2,'OFFICIAL_LINEUP')
    pair=section[1].split(game['bench'],1)
    check(len(pair)==2,'BENCH')
    roster=game['players']
    for chunk,group in zip(pair,[roster[:11],roster[11:]]):
        cursor=0
        for row in group:
            hit=re.search(r'(?<!\w)'+re.escape(row['official'])+r'(?!\w)',chunk[cursor:])
            check(hit and hit.start()<20,'NAME_ORDER')
            cursor+=hit.end()
    events=timeline(report,game['side'])
    check(sum(bool(e[2]) for e in events)==game['substitutions'] and
          sum(not e[2] for e in events)==game['reds'],'INCOMPLETE_EVENTS')
    keys=[normalized(x['short']) for x in roster]
    spans=intervals(keys[:11],keys[11:],events,duration)
    return [int(score[1]),int(score[2])],duration,events,[spans[k] for k in keys]


def directory_diff(db, entries, active):
    """A review key can group work. It cannot create or merge a fixture."""
    problems=[]
    index=defaultdict(list)
    for mid,h,a,d,s,meta in db.execute(
            "SELECT match_id,home_id,away_id,local_date,result,metadata_json FROM matches WHERE match_state='COMPLETED'"):
        for side,c in enumerate((h,a)):
            index[str(c),d].append((mid,side,re.sub(r'\s','',s or ''),json.loads(meta or '{}')))
    used=set()
    for x in entries:
        u=x['unit']
        if u not in active:
            continue
        c=u.split(':')[0]
        key=c,x['day']
        check(active[u][0]<=x['day']<active[u][1] and x['side'] in (0,1),'DIRECTORY_SCOPE')
        candidates=index[key]
        labels=x['labels'] or x['teams']
        matches=[m for m in candidates if m[1]==x['side'] and
                 [m[3].get(k) for k in ('home_team','away_team')]==labels]
        if key in used:
            reason='DIRECTORY_DUPLICATE'
        elif not candidates:
            reason='MISSING_FIXTURE'
        elif not matches:
            reason='CHECK_TEAMS'
        elif not any(m[2]==x['score'] for m in matches):
            reason='CHECK_RESULT'
        else:
            reason=None
        used.add(key)
        if reason:
            problems.append(dict(x,reason=reason,matches=[r[0] for r in candidates]))
    for u,(lo,hi) in active.items():
        club=u.split(':')[0]
        for (c,d),items in index.items():
            if c==club and lo<=d<hi and (c,d) not in used:
                problems.append(dict(unit=u,day=d,reason='OUTSIDE_DIRECTORY',matches=[r[0] for r in items]))
    return problems


def capture(folder, pack):
    for token,encoded in pack['bodies'].items():
        with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode(encoded,validate=True))) as stream:
            raw=stream.read(6000001)
        check(len(raw)<=6000000 and hashlib.sha256(raw).hexdigest()==token,'CAPTURE')
        target=safe(folder,folder/(token+'.response'))
        if not target.exists():
            with target.open('xb') as out:
                out.write(raw)
        check(sha(target)==token,'EXISTING_BODY')


def admit(db,folder,game,gap):
    from .coldstart_acceptance import persist_fixture_row,apply_appearance
    from squad_pipeline.quality_pipeline import process_fixture
    from squad_pipeline import canonical_fixture as cf
    def body(item):
        path=safe(folder,folder/(item['sha256']+'.response'))
        check(path.stat().st_size==item['bytes'] and sha(path)==item['sha256'],'SOURCE')
        return path.read_text(encoding='utf-8')
    event=game['timeline']
    url=urlsplit(event['url'])
    native=url.path.rstrip('/')
    check(url.scheme=='https' and url.netloc=='playerstats.football' and
          native.startswith('/fixture/') and native.endswith('/'+gap['day']),'FIXTURE_URL')
    sheet=game['sheet']
    check(urlsplit(sheet['url']).scheme=='https' and urlsplit(sheet['url']).netloc
          and urlsplit(sheet['url']).netloc!=url.netloc,'INDEPENDENCE')
    score,duration,events,spans=extract(game,body(sheet),body(event))
    side=game['side']
    stamp=datetime.fromisoformat(game['kickoff'])
    check(stamp.tzinfo and stamp.astimezone(ZoneInfo('Europe/Madrid')).date().isoformat()==gap['day']
          and side==gap['side'] and '-'.join(map(str,score))==gap['score'],'DIRECTORY_CONFLICT')
    club=int(game['unit'].split(':')[0])
    check(game['teams'][side]=='club:'+str(club) and not game['teams'][1-side].startswith('club:'),
          'TRACKED_TEAM')
    teams=[]
    for i,k in enumerate(game['teams']):
        name,=db.execute("SELECT name FROM canonical_entities WHERE kind='TEAM' AND entity_id=?",(k,)).fetchone()
        check(name in (game['names'][i],gap['teams'][i]) or
              normalized(name)==normalized(game['names'][i]) or (i==side and game['names'][i]==gap['teams'][i]),'TEAM')
        teams.append(dict(id=k,name=name))
    check(not db.execute('SELECT 1 FROM matches WHERE ? IN (home_id,away_id) AND local_date=?',
                         (club,gap['day'])).fetchone(),'EXISTING_GAME')
    check(not db.execute('SELECT 1 FROM canonical_fixtures WHERE home_key=? AND away_key=? AND edition=? '
                         "AND match_id IN (SELECT match_id FROM matches WHERE local_date=?)",
                         (*game['teams'],game['unit'].split(':')[1][:7],gap['day'])).fetchone(),'EXISTING_PAIR')
    cid=game['competition']
    proof=dict(provider='PlayerStats',provider_match_id=native,url=event['url'],sha256=event['sha256'],
               response_timestamp=event['observed'],size=event['bytes'],path=event['sha256']+'.response',
               lineup=sheet,calendar=gap['url'],duration=duration,events=events,complete_squad=True,
               source_identity_verified=True)
    if game.get('confirm'):
        check(' - '.join(game['names']) in text(body(game['confirm'])),'CORROBORATION')
        proof['corroboration']=game['confirm']
    existing=db.execute("SELECT name FROM canonical_entities WHERE kind='COMPETITION' AND entity_id=?",(cid,)).fetchone()
    check((existing and existing[0]==game['label']) or
          (not existing and game['label']==game['tournament'] and cid==re.sub('[^A-Z0-9]+','_',game['label'].upper())),'COMPETITION')
    f=dict(match_id='fx_'+digest(['PlayerStats',native])[:32],provider='PlayerStats',
           provider_match_id=native,actual_provider_match_id=native,competition_key=cid,
           competition_label=game['label'],season=game['unit'].split(':')[1][:7],
           kickoff_utc=game['kickoff'],home=teams[0],away=teams[1],status='FINISHED',
           home_score=score[0],away_score=score[1])
    fields={k:dict(value=v,sha256=event['sha256'],url=event['url'],state='VERIFIED',
                   source_path=native) for k,v in f.items()}
    result=process_fixture(db,f,dict(field_evidence=fields),gap['day'],mode='BACKFILL')
    check(result['decision']=='ACCEPT','FIXTURE_QUALITY')
    mid=result['match_id']
    discovery={k:dict(name=t['name'],id=club if i==side else None)
               for i,(k,t) in enumerate(zip(('home','away'),teams))}
    discovery['tournament']=dict(name=game['label'])
    persist_fixture_row(db,dict(fixture=f,source=proof,discovery_row=discovery),mid)
    db.execute("UPDATE matches SET metadata_json=json_set(metadata_json,'$.reviewed_sheet',json(?)) WHERE match_id=?",
               (json.dumps(game),mid))
    seen=set()
    for i,(person,span) in enumerate(zip(game['players'],spans,strict=True)):
        pid=int(person['id'])
        check(pid not in seen and db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()[0]==person['name'],'IDENTITY')
        link=db.execute("SELECT player_id FROM verified_identity_links WHERE provider='FotMob' AND provider_player_id=?",
                        (person['native'],)).fetchall()
        parts=[normalized(x) for x in person['name'].split()]
        check(len(link)==1 and link[0][0]==pid and all(any(
            normalized(word) in parts and len(normalized(word))>1 for word in person[k].split())
            for k in ('official','short')),'PERSON_LINK')
        seen.add(pid)
        mins=span[1]-span[0] if span else 0
        status='STARTER' if i<11 else 'SUBSTITUTE_USED' if span else 'UNUSED_SUBSTITUTE'
        player=dict(name=person['name'],provider_player_id=person['native'],provider_key='fotmob:'+person['native'],
                    participation_status=status,role='starters' if i<11 else 'bench',minutes=mins,
                    source_path='lineup/'+str(i))
        source=dict(proof,identity=person,interval=span)
        res=apply_appearance(db,club,mid,player,source,gap['day'],'BACKFILL',canonical_player_id=pid)
        check(res['state']=='RECORDED' and res['quality']['decision']=='ACCEPT','PERSON_QUALITY')
        db.execute("UPDATE player_match_minutes SET derived_minutes=minutes,method='REVIEWED_LINEUP_AND_TIMELINE' "
                   "WHERE club_id=? AND match_id=? AND player_id=?",(club,mid,pid))
    gap['labels']=[t['name'] for t in teams]
    return mid


def active_windows(inputs):
    return {str(row['club_id'])+':'+row['unit']:(w['start'],w['end_exclusive'])
            for row in inputs['matrix']['units'] if not row['data_accepted']
            for w in [unit_window(row)]}


def advancement(db, active):
    """A won semi-final requires a subsequent match even if both lists omit it."""
    issues=[]
    for unit,(lo,hi) in active.items():
        club=int(unit.split(':')[0])
        for day,side,score,meta,cid in db.execute(
                "SELECT local_date,home_id,result,metadata_json,competition_id FROM matches "
                "WHERE ? IN (home_id,away_id) AND local_date>=? AND local_date<? AND match_state='COMPLETED'",
                (club,lo,hi)):
            info=json.loads(meta or '{}')
            stage=normalized(str(info.get('round') or info.get('stage') or ''))
            if info.get('leg') or info.get('two_legged'):
                continue
            # Four-team Spanish Super Cup. The first match is a semi-final.
            if stage not in ('semifinal','semifinals','sf'):
                if str(cid)!='139' or not '2024-07-01'<=day<'2026-07-01':
                    continue
                if db.execute('SELECT 1 FROM matches WHERE competition_id=? AND ? IN (home_id,away_id) '
                              'AND local_date>=? AND local_date<?',(cid,club,lo,day)).fetchone():
                    continue
                if info.get('reviewed_sheet',{}).get('stage')=='FINAL' or stage=='final':
                    continue
            m=re.fullmatch(r'(\d+)\s*-\s*(\d+)',score or '')
            if not m:
                continue
            score=[int(m[1]),int(m[2])]
            if score[0]==score[1]:
                score=info.get('shootout',{}).get('penalties',score)
            if score[0 if side==club else 1]<=score[1 if side==club else 0]:
                continue
            if not db.execute("SELECT 1 FROM matches WHERE competition_id=? AND ? IN (home_id,away_id) "
                              "AND local_date>? AND local_date<? AND match_state='COMPLETED'",
                              (cid,club,day,str(int(unit.split(':')[1][:4])+1)+'-07-01')).fetchone():
                issues.append(dict(unit=unit,day=day,reason='CHECK_NEXT_ROUND',competition=str(cid)))
    return issues


def reconcile(db,folder,inputs,removed):
    from .historical_workload.engine import persist,resume
    old=resume(db,'reviewed-calendar')
    pack=inputs.pop('_reviewed_calendar',None)
    if not pack:
        return
    active=active_windows(inputs)
    days={(e['unit'],e['day']) for e in pack['calendar']}
    check(all((x['unit'],x['day']) in days for x in old.get('calendar',[]) if x['unit'] in active),
          'DIRECTORY_REGRESSION')
    token=digest(pack)
    check(not removed.intersection(pack['bodies']),'WITHDRAWN')
    capture(folder,pack)
    if old.get('digest')==token:
        return
    entries=[dict(x) for x in pack['calendar']]
    check(entries and all(x['unit'] in active and x['url'].startswith('https://') for x in entries),'SCOPE')
    before=directory_diff(db,entries,active)+advancement(db,active)
    admitted=[]
    for game in pack['games']:
        key=game['unit'],datetime.fromisoformat(game['kickoff']).astimezone(ZoneInfo('Europe/Madrid')).date().isoformat()
        hits=[x for x in entries if (x['unit'],x['day'])==key]
        check(len(hits)==1 and any((x['unit'],x['day'])==key and x['reason']=='MISSING_FIXTURE'
                                  for x in before),'NO_GAP')
        admitted.append(admit(db,folder,game,hits[0]))
    persist(db,'reviewed-calendar',dict(digest=token,calendar=entries,before=before,admitted=admitted,
                                        source=pack['review'],directory=pack['calendar_sha256']))


def inspect_calendar(db,inputs):
    from .historical_workload.engine import resume
    active=active_windows(inputs)
    state=resume(db,'reviewed-calendar')
    issues=advancement(db,active)
    entries=state.get('calendar',[])
    if entries:
        issues+=directory_diff(db,entries,active)
    covered={x['unit'] for x in entries}
    issues.extend(dict(unit=u,reason='NO_INDEPENDENT_DIRECTORY') for u in sorted(active.keys()-covered))
    decisions=inputs['calendar_index']['decisions']
    missing={tuple(x) for x in inputs['calendar_index']['missing']}
    editions={}
    for x in decisions.values():
        k=x['competition'],x['season']
        if k in missing and x['status'] in ('EMPTY','EDITION_DRIFT','UNAVAILABLE','WITHDRAWN'):
            alert=editions.setdefault(k,dict(competition=k[0],edition=k[1],reasons=[],units=[]))
            alert['reasons']=sorted(set(alert['reasons'])|{x['status']})
            alert['units']=sorted(set(alert['units'])|set(x['units']))
    return dict(directory=state.get('directory'),rows=len(entries),issues=issues,
                source_alerts=[editions[k] for k in sorted(editions)],
                missing_editions=sorted(missing))
