"""Replay hash-bound full-time reports. Only a complete, typed event ledger can establish unused status."""
import datetime
import hashlib
import io
import json
from pathlib import Path
import re
import sqlite3
import unicodedata

from squad_pipeline.live_parse import finish
from squad_pipeline.canonical_fixture import score_fields
from squad_pipeline import quality_pipeline,minute_policy
from squad_pipeline.six_club_experiment import fact


class Hold(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise Hold(message)


def only(seq, message):
    values=list(seq)
    require(len(values)==1,message)
    return values[0]


def normalized(s):
    return ''.join(unicodedata.normalize('NFC',s).casefold().split())


def layout(raw):
    from pypdf import PdfReader
    pdf=PdfReader(io.BytesIO(raw),strict=True)
    require(len(pdf.pages)==1,'MULTIPAGE_OR_EXTRA_TIME')
    page=pdf.pages[0]
    require(page.rotation==0 and round(page.mediabox.height) in (842,843) and round(page.mediabox.width)==596,'LAYOUT')
    cells=[]
    icons=[]
    def text(value,cm,tm,font,size):
        if value.strip():
            cells.append((round(tm[4]*cm[0]+cm[4]),round(843-tm[5]*cm[3]-cm[5]),round(size*cm[0],1),
                          unicodedata.normalize('NFKC',value).strip()))
    def symbol(op,params,cm,tm):
        if op==b'Do':
            icons.append((round(cm[4]),round(843-cm[5]),round(cm[0]),str(params[0])))
    page.extract_text(visitor_text=text,visitor_operand_before=symbol)
    return cells,icons


def ledger(cells,icons,side,match,roster):
    date=datetime.date.fromisoformat(match['local_date'])
    require('Full Time Report' in [s for x,y,z,s in cells if y<131] and
            any(date.strftime('%d %B %Y') in s for x,y,z,s in cells if 110<=y<150),'REPORT_DATE')
    scores=[int(s) for x,y,z,s in sorted(cells) if z==45 and s.isnumeric()]
    require(scores==list(score_fields(match['result']).values()),'REPORT_SCORE')
    require(any(s=="90'" and z==15 for x,y,z,s in cells) and
            not any(('extra time' in s.lower() or s in ("105'","120'")) for x,y,z,s in cells),'DURATION')
    dismissals=[(x,y,s) for x,y,z,s in cells if 190<y<735 and 255<x<339 and 'R' in s and len(s)<=2]
    require(all(x in (270,271,320) and s=='R' for x,y,s in dismissals),'DISMISSAL_REVIEW')
    require(any(s=='Substitution' and y in (752,753) for x,y,z,s in cells),'LEGEND')
    sub=only((res for x,y,w,res in icons if x in (139,145) and y in (755,756) and w==13),'LEGEND_ICON')
    require(not any(res==sub and y<740 and (x not in (268,317) or w!=11) for x,y,w,res in icons),'EVENT_LAYOUT')
    home=side=='home'
    squad={}
    for x,y,z,s in cells:
        if z!=8.2 or not 207<=y<=476 or not (30<=x<=47 if home else 439<=x<=453) or not s.isdigit():
            continue
        label=''.join(txt for xx,yy,zz,txt in sorted(cells) if yy==y and zz==8.2 and
                      (54<=xx<195 if home else 463<=xx<582))
        require(s not in squad and label,'DUPLICATE_SHIRT')
        squad[s]=label
    require(12<=len(squad)<=23 and set(roster)<=set(squad) and set(list(squad)[:11])<=set(roster),'INCOMPLETE_TEAM_SHEET')
    for i,(shirt,label) in enumerate(squad.items()):
        if shirt not in roster:
            continue
        bound=roster[shirt]
        require(normalized(label)==normalized(bound['source_name']) and
                bound['role']==('starters' if i<11 else 'bench'),'SQUAD_IDENTITY')
    events=[]
    marked=[y for x,y,w,res in icons if res==sub and x==(268 if home else 317)]
    secondary=[y for x,y,w,res in icons if w==9 and x==(259 if home else 328)]
    require(len(secondary)==len(marked) and all(sum(0<=v-y<=3 for v in secondary)==1 for y in marked),
            'SUBSTITUTION_ICON_MISMATCH')
    for x,y,w,res in icons:
        if res!=sub or x!=(268 if home else 317):
            continue
        baseline=y-3
        clock=only((s for xx,yy,zz,s in cells if (275<=xx<=289 if home else 300<=xx<=312)
                    and abs(yy-baseline)<=1 and zz==7.5 and "'" in s),'CLOCK_LAYOUT')
        parsed=re.fullmatch(r"(\d{1,2})'",clock)
        require(parsed and 0<int(parsed[1])<=90,'CLOCK_REVIEW')
        names=[]
        for sign in (-1,1):
            line=sorted((xx,s) for xx,yy,zz,s in cells if (146<xx<258 if home else 338<=xx<438)
                        and 2<=sign*(yy-baseline)<=5 and zz==7.5)
            person=''.join(s for _,s in line)
            split=re.fullmatch(r'(\d{1,2})\s*(\D.*)',person)
            require(split and split[1] in roster and normalized(split[2])==normalized(squad[split[1]]),'SUB_IDENTITY')
            names.append(split[1])
        events.append(dict(type='sub',provider_key=names[0],out_key=names[1],clock=dict(base=int(parsed[1]),added=0)))
    require(1<=len(events)<=5,'SUBSTITUTION_COUNT_REVIEW')
    for x,y,_ in dismissals:
        if (x<300)!=home:
            continue
        clock=only((s for xx,yy,zz,s in cells if (275<=xx<=289 if home else 300<=xx<=312)
                    and abs(yy-y)<=1 and zz==7.5 and "'" in s),'DISMISSAL_CLOCK')
        parsed=re.fullmatch(r"(\d{1,2})'",clock)
        require(parsed and 0<int(parsed[1])<=90,'DISMISSAL_TIME')
        person=''.join(s for xx,yy,zz,s in sorted(cells) if (146<xx<262 if home else 329<=xx<438)
                       and abs(yy-y)<=1 and zz==7.5)
        split=re.fullmatch(r'(\d{1,2})\s*(\D.*)',person)
        require(split and split[1] in roster and normalized(split[2])==normalized(squad[split[1]]) and
                roster[split[1]]['role']=='starters' and
                not any(e.get('out_key')==split[1] or e['provider_key']==split[1] for e in events),
                'DISMISSAL_IDENTITY_OR_SEQUENCE')
        events.append(dict(type='red',provider_key=split[1],clock=dict(base=int(parsed[1]),added=0)))
    return sorted(events,key=lambda x:x['clock']['base'])


def project_panel(players,observed,proof):
    """Project a complete checked ledger onto the stored side. Never infer a missing row."""
    require(len(players)>=len(observed) and sum(p['role']=='starters' for p in players)==11,
            'PANEL_OBSERVATION_COUNT')
    by_shirt={str(p['shirt']):p for p in players}
    require(len(by_shirt)==len(players) and all(k.isdigit() and int(k)>0 for k in by_shirt),'PANEL_SHIRTS')
    require(len({normalized(p['name']) for p in players})==len(players),'PANEL_NAMES')
    used=set()
    for pid,role,name,number in observed:
        require(pid is not None and name,'PANEL_ID_REQUIRED')
        entry=only((p for p in players if p['role']==role and normalized(p['name'])==normalized(name)
                    and (number in (None,'') or str(number)==str(p['shirt']))),'PANEL_ROLE_NAME_NUMBER')
        key=str(entry['shirt'])
        require(key not in used,'PANEL_DUPLICATE')
        used.add(key)
    outside=[p for k,p in by_shirt.items() if k not in used]
    if outside:
        require(all(p['role']=='bench' and p['status'] in ('UNUSED_SUBSTITUTE','SUBSTITUTE_USED')
                    and type(p['derived_minutes']) is int and p['derived_minutes']>=0 for p in outside),
                'PANEL_STARTER_OR_UNKNOWN_OUTSIDE')
        proof['panel_exception']=dict(reason='BENCH_OUTSIDE_OBSERVATIONS',
            total=sum(p['derived_minutes'] for p in players),
            entries=[{k:p[k] for k in ('shirt','name','status','derived_minutes')} for p in outside])
    return [p for p in players if str(p['shirt']) in used]


def read_side(db,mid,club,proof,raw):
    if hashlib.sha256(raw).hexdigest()!=proof['report_sha256']:
        raise ValueError('RETAINED_REPORT_DIGEST_CONFLICT')
    key=proof['actual_provider_match_id']
    require(proof['source_identity_verified'] and proof['complete_squad'] and
            str(key)==str(proof['directory_match_id'])==str(proof['provider_match_id']) and
            re.fullmatch(r'https://www.uefa.com/newsfiles/UCL/\d{4}/'+re.escape(str(key))+'_FR.pdf',proof['report_url']),'FIXTURE_BINDING')
    match=db.execute('SELECT * FROM matches WHERE match_id=?',(mid,)).fetchone()
    side=only((k for k in ('home','away') if match[k+'_id']==club),'TEAM_SIDE')
    observed=db.execute('SELECT * FROM squad_observations WHERE match_id=? AND club_id=?',(mid,club)).fetchall()
    roster={row['shirt_number']:row for row in observed if 'page1 '+side+' XI/bench' in row['json_path']}
    require(len(roster)==len(observed)==len({r['player_id'] for r in observed}),'SHEET_SCOPE')
    from pypdf import PdfReader
    pdf=PdfReader(io.BytesIO(raw),strict=True)
    if len(pdf.pages)==2:
        from ops.cloud.historical_uefa_sheet import panels,parse,club_side
        try:
            pages=panels(pdf)
            require(any('Full Time Report' in s for x,y,s in pages[0]['text'] if y<131),'REPORT_HEADER')
            parsed=parse(pages)
            require(parsed['duration']==120 and parsed['score']==list(score_fields(match['result']).values()),'MATCH_RESULT')
            side_entries=parsed['sides'][side]
            by_number={str(k):v for k,v in roster.items()}
            require(len(by_number)==len(roster),'ROSTER_SHIRT_COLLISION')
            if set(side_entries)!=set(by_number):
                panel=[dict(v,shirt=k,derived_minutes=v['minutes']) for k,v in side_entries.items()]
                selected=project_panel(panel,[(r['player_id'],r['role'],r['source_name'],r['shirt_number'])
                                              for r in observed],proof)
                side_entries={p['shirt']:side_entries[p['shirt']] for p in selected}
            players=club_side(side_entries,by_number)
            source=dict(provider='UEFA',url=proof['report_url'],sha256=proof['report_sha256'],duration=120,
                provider_match_id=key,side=side,events=parsed['events'][side],complete_events=True,
                minute_convention='REGULATION_AND_EXTRA_TIME_EXCLUDING_SHOOTOUT',scope='EXISTING_IDENTITY_BOUND_ROWS_ONLY')
            if proof.get('panel_exception'):source['panel_exception']=proof['panel_exception']
            return dict(players=players),source
        except (ValueError,KeyError,IndexError) as exc:raise Hold('FULL_REPORT:'+str(exc)) from exc
    if len(pdf.pages)==1 and round(pdf.pages[0].mediabox.width)==595:
        from ops.cloud.historical_bitmap import parse
        events=parse(pdf.pages[0],side,match,roster)
    else:
        events=ledger(*layout(raw),side,match,roster)
    source=dict(provider='UEFA',url=proof['report_url'],sha256=proof['report_sha256'],
                provider_match_id=key,side=side,events=events,complete_events=True)
    players=[dict(role=r['role'],player_id=r['player_id'],provider_key=shirt) for shirt,r in roster.items()]
    sheet=finish(players,events,source,club,'UEFA')
    require(sum(p['derived_minutes'] for p in players)==990-sum(90-e['clock']['base'] for e in events if e['type']=='red'),'MINUTES_TOTAL')
    source.update(minute_convention=sheet['minute_convention'],scope='EXISTING_IDENTITY_BOUND_ROWS_ONLY')
    return sheet,source


def apply_side(db,mid,club,proof,raw):
    sheet,source=read_side(db,mid,club,proof,raw)
    return reconcile(db,mid,club,sheet,source)


def compatible_clock(old,status,value):
    if old['participation_status'] not in (status,'BENCH_PARTICIPATION_UNKNOWN'):return False
    if old['minutes'] is None or old['participation_status']=='BENCH_PARTICIPATION_UNKNOWN':
        return all(old[k] in (None,value) for k in ('minutes','reported_minutes','derived_minutes'))
    # Only check already resolved rows against the shared tolerance.
    # They are never modified and the raw observations survive.
    observations=[dict(provider='RETAINED_ACCEPTED',minutes=old[k],status=status)
                  for k in ('minutes','reported_minutes','derived_minutes') if old[k] is not None]
    return minute_policy.select(observations+[dict(provider='DERIVED_CLOCK',minutes=value,status=status)])['accepted']


def verified_replay(source,mid,club,players):
    """Admit a separately checked full Sky sheet even when the original row came from UEFA."""
    if source.get('provider')!='Sky' or source.get('complete_events') is not True:return False
    if source.get('via')=='PACK' and source.get('identity_replayed') is True:return True
    proof=source.get('side_replay') or {}
    return (proof.get('binding') in ('CANONICAL_CAPTURE','ORDERED_FIXTURE')
            and proof.get('match')==mid and proof.get('club')==club
            and proof.get('side') in ('home','away') and proof.get('total')==990
            and bool(re.fullmatch('[a-f0-9]{64}',source.get('sha256') or ''))
            and proof.get('sha256')==source['sha256']
            and proof.get('members')==sorted(str(pid) for pid in players))


def reconcile(db,mid,club,sheet,source):
    date,state=db.execute('SELECT local_date,match_state FROM matches WHERE match_id=?',(mid,)).fetchone()
    require(state=='COMPLETED' and not db.execute('SELECT 1 FROM live_conflicts WHERE match_id=? AND NOT resolved',(mid,)).fetchone(),'MATCH_REVIEW')
    rows={row['player_id']:row for row in db.execute('SELECT * FROM player_match_minutes WHERE match_id=? AND club_id=?',(mid,club))}
    require(set(rows)=={p['player_id'] for p in sheet['players']},'SIDE_MEMBERSHIP')
    changed=[]
    for player in sheet['players']:
        pid=player['player_id']
        old=rows[pid]
        status=player['status']
        value=player['derived_minutes']
        gap=source.get('panel_exception') or {}
        if gap.get('reason')=='PSG_CLOCK_CONFLICT' and status!='UNUSED_SUBSTITUTE':
            # A disputed clock never supplies a value. Only explicit unused
            # bench slots may pass, with all active rows already resolved.
            require(source['provider']=='PSG' and old['minutes'] is not None and
                    old['participation_status']==status,'PSG_ACTIVE_UNRESOLVED')
            if player['provider_key']==gap['key']:
                require(status=='SUBSTITUTE_USED' and old['minutes']>0,'PSG_ENTRY_CONFLICT')
                continue
        require(compatible_clock(old,status,value),'PRIOR_STATUS_OR_VALUE_CONFLICT')
        if old['minutes'] is not None:
            continue
        old_evidence=json.loads(old['evidence_json'])
        # The entire side was re-bound against the exact raw roster digest.
        original_panel=(source['provider'] in ('PSG','BUNDESLIGA') and source.get('roster_replayed') is True
                        and source.get('complete_events') is True and (source.get('via')=='ROSTER' or
                            (source.get('via')=='REGISTERED_EVENT' and source.get('roster_sha256')
                             and (source['provider']=='BUNDESLIGA' or (source.get('registered')
                                  and source.get('declared',{}).get('team'))))))
        verified_alternative=verified_replay(source,mid,club,rows)
        require((original_panel or verified_alternative or source['provider']=='FotMob' or
                 old_evidence.get('source',{}).get('report_sha256' if source['provider']=='UEFA' else 'sha256')==source['sha256']) and
                old_evidence.get('verification',{}).get('state')!='CONFLICTED','PRIOR_SOURCE_SCOPE')
        reported=source['provider']=='FotMob' or (source['provider']=='PSG' and status in ('STARTER','SUBSTITUTE_USED'))
        rule='FotMob' if source['provider']=='FotMob' else 'OFFICIAL_REPORTED' if reported else 'DERIVED_CLOCK'
        decision=minute_policy.select([dict(provider=rule,status=status,minutes=value,source_url=source['url'])])
        require(decision['accepted'] and value==decision['minutes'],'MINUTE_RULE')
        observation=dict(provider_player_id=pid,participation_status=status,minutes=value,shirt=player['provider_key'])
        quality=quality_pipeline.verify_participation(db,mid,observation,source,date,'BACKFILL')
        require(quality['decision']=='ACCEPT','QUALITY_REVIEW')
        minute_policy.audit(db,'CLUB',mid,pid,decision)
        row=dict(club_id=club,match_id=mid,player_id=pid,status=status,minutes=value,derived_minutes=None if reported else value,
                 reported_minutes=value if reported else None,
                 minute_method=source['provider']+'_FULL_REPORT_COMPLETE_EVENTS',source_refs=[source],
                 observations=[dict(shirt=player['provider_key'],verification=quality,prior=old_evidence)])
        if fact(db,row,date,'RECONSTRUCTION_VERIFIED_UNKNOWN_SUPPLEMENT')!='UPDATED':
            raise ValueError('EXPECTED_EXISTING_UNKNOWN')
        changed.append((pid,value))
    return changed


def tasks(db,matrix):
    from ops.cloud.historical_batch import unit_window
    seen=set()
    units=sorted((r for r in matrix['units'] if not r['source_ready'] and not r['data_accepted']),
                 key=lambda r:(r['unknown_minutes'],r['unit'],r['club_id']))
    for row in units:
        unit=unit_window(row)
        for mid,proof in db.execute("""SELECT DISTINCT p.match_id,s.evidence_json
             FROM player_match_minutes p JOIN canonical_fixture_sources s USING(match_id) JOIN matches m USING(match_id)
             WHERE p.club_id=? AND m.local_date>=? AND m.local_date<? AND p.minutes IS NULL AND
             s.domain='CLUB' AND s.provider='UEFA' AND json_extract(s.evidence_json,'$.report_sha256') IS NOT NULL
             ORDER BY p.match_id""",(unit['club_id'],unit['start'],unit['end_exclusive'])).fetchall():
            key=(unit['club_id'],mid)
            if key not in seen:
                seen.add(key)
                yield str(row['club_id'])+':'+row['unit'],mid,unit['club_id'],json.loads(proof)


def retained_reports(db,matrix,root,work,receipt,limit=32,prior=None):
    from ops.cloud.historical_batch import write
    from squad_pipeline.live_parse import ParseError
    from pypdf.errors import PdfReadError
    cache={}
    result=dict(units={},held=[],rows=0,minutes=0,fixtures=0,cache_reads=0,replays=0)
    from ops.cloud.historical_queue import Queue,task,rank
    import time
    q=Queue(prior)
    active={}
    for item in tasks(db,matrix):
        unit,mid,club,proof=item
        t=task('RESTORE_MINUTES',[mid,club],[proof,hashlib.sha256(Path(__file__).read_bytes()).hexdigest()],unit)
        q.offer(t)
        active[t['task_id']]=item
    selected=[active[t['task_id']]for *_,t in rank((q.tasks[k]for k in active),time.time())[:limit]]
    for unit,mid,club,proof in selected:
        key=proof['report_sha256']
        if key not in cache:
            if not re.fullmatch('[a-f0-9]{64}',key):
                raise ValueError('INVALID_EVIDENCE_ID')
            path=Path(proof['retained_pdf_path'])
            require('.cloud' in path.parts and '..' not in path.parts,'REPORT_PATH')
            path=(root/Path(*path.parts[path.parts.index('.cloud')+1:])).resolve()
            if not path.is_relative_to(root.resolve()):
                raise ValueError('REPORT_LOCATION_CONFLICT')
            if not path.is_file():
                path=root/(key+'.pdf')
            if not path.is_file():
                result['held'].append(dict(unit=unit,match=mid,reason='MISSING_RETAINED_REPORT'))
                continue
            cache[key]=path.read_bytes()
            result['cache_reads']+=1
        db.execute('SAVEPOINT report_side')
        try:
            changes=apply_side(db,mid,club,proof,cache[key])
            before=db.total_changes
            if apply_side(db,mid,club,proof,cache[key]) or before!=db.total_changes:
                raise ValueError('IDEMPOTENCY_VIOLATION')
            result['replays']+=1
        except (Hold,ParseError,PdfReadError) as exc:
            db.execute('ROLLBACK TO report_side')
            result['held'].append(dict(unit=unit,match=mid,reason=str(exc)[:100]))
            continue
        finally:
            db.execute('RELEASE report_side')
        if not changes:
            continue
        result['units'].setdefault(unit,[]).append(dict(match=mid,source=key,rows=len(changes),minutes=sum(n for p,n in changes)))
        result['rows']+=len(changes)
        result['minutes']+=sum(n for p,n in changes)
        result['fixtures']+=1
    remaining={(club,mid) for _,mid,club,proof in tasks(db,matrix)}
    for unit,entries in result['units'].items():
        if any((int(unit.split(':')[0]),x['match']) in remaining for x in entries):
            raise ValueError('GAP_REOPENED_AFTER_REPLAY')
        receipt('verified-minutes',scope=unit,fixtures=len(entries),rows=sum(x['rows'] for x in entries))
    for unit,mid,club,proof in selected:
        item=q.tasks[task('RESTORE_MINUTES',[mid,club],[],unit)['task_id']]
        hold=next((h for h in result['held']if h['unit']==unit and h['match']==mid),None)
        item.update(status='BLOCKED' if hold else 'DONE',attempts=item['attempts']+1,result=hold)
    result['queue']=q.snapshot()
    write(work/'retained-reports.json',result)
    return result


def unpack_reports(store,asset,work):
    import tarfile
    from contextlib import closing
    from ops.cloud.historical_delivery import download
    from ops.cloud.historical_batch import refresh_matrix,write
    from squad_pipeline.cloud.quality import sha,inspect
    from squad_pipeline.international_store import digest
    from pypdf import __version__
    if __version__!='6.21.2' or asset['size']>32*1024**2:
        raise ValueError('REPORT_RUNTIME_OR_BUDGET')
    root=work/'verified-reports'
    root.mkdir()
    archive=download(store,asset,work/'full-reports.tar.gz')
    total=0
    with tarfile.open(archive,'r:gz') as t:
        for member in t:
            total+=member.size
            if (not re.fullmatch('[a-f0-9]{64}\\.pdf',member.name) or not member.isfile()
                    or member.size>4000000 or total>64000000):
                raise ValueError('REPORT_BOUNDS')
            data=t.extractfile(member).read()
            if not data.startswith(b'%PDF-') or hashlib.sha256(data).hexdigest()!=member.name[:-4]:
                raise ValueError('REPORT_ASSET_CORRUPT')
            with (root/member.name).open('xb') as f:
                f.write(data)
    return root


def consume(store,handoff,asset,candidate,matrix,work,receipt):
    from contextlib import closing
    from ops.cloud.historical_batch import refresh_matrix,write
    from squad_pipeline.cloud.quality import sha,inspect
    from squad_pipeline.international_store import digest
    root=unpack_reports(store,asset,work)
    before=sha(candidate)
    if before!=handoff['database_sha256']:
        raise ValueError('INPUT_MOVED')
    old={str(r['club_id'])+':'+r['unit']:(r['unknown_minutes'],r['club_minutes'],r['canonical_player_rows'])
         for r in matrix['units'] if not r['data_accepted']}
    with closing(sqlite3.connect(candidate)) as db,db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN')
        first=db.execute('SELECT count(*),count(minutes),sum(minutes) FROM player_match_minutes').fetchone()
        result=retained_reports(db,matrix,root,work,receipt)
        last=db.execute('SELECT count(*),count(minutes),sum(minutes) FROM player_match_minutes').fetchone()
        if [last[i]-first[i] for i in range(3)]!=[0,result['rows'],result['minutes']]:
            raise ValueError('CANONICAL_INCREMENT_MISMATCH')
    inspect(candidate)
    refresh_matrix(matrix,candidate)
    for row in matrix['units']:
        unit=str(row['club_id'])+':'+row['unit']
        if unit not in result['units']:
            continue
        items=result['units'][unit]
        missing,minutes,rows=old[unit]
        if (missing-row['unknown_minutes']!=sum(x['rows'] for x in items)
                or row['club_minutes']-minutes!=sum(x['minutes'] for x in items)
                or row['canonical_player_rows']!=rows):
            raise ValueError('INDEPENDENT_MATRIX_INCREMENT_MISMATCH')
    result.update(asset=asset,input_sha256=before,output_sha256=sha(candidate),
                  state='WAITING_FOR_NEW_EVIDENCE',remaining=len(result['held']))
    result['review_key']=digest([asset['sha256'],result['output_sha256'],result['held']])
    write(work/'retained-reports.json',result)
    return result
