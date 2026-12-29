"""Bind a verified official senior sheet to outstanding roster obligations."""
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from ops.cloud.historical_uefa_sheet import normalized,require
from ops.cloud import historical_national as national
from squad_pipeline.international_store import evidence,put_appearance,digest
from squad_pipeline.quality_pipeline import verify_participation
from squad_pipeline.minute_policy import select


def verify_match(db,team,mid,day,selection,competition=national.CUPS['UNL']):
    row=db.execute("""SELECT m.*,h.display_name home,a.display_name away
        FROM international_matches m JOIN football_teams h ON m.home_team_key=h.team_key
        JOIN football_teams a ON m.away_team_key=a.team_key WHERE m.match_id=?
        AND h.level='SENIOR' AND a.level='SENIOR'""",(mid,)).fetchone()
    require(row and row['competition_key']==competition
            and row['match_state'] in ('COMPLETED','FINISHED') and row['madrid_date']==day,
            'UNPROVED_MATCH_SCOPE')
    names=[normalized(row[k]) for k in ('home','away')]
    require(len(selection['teams'])==2 and all(name in national.team_labels(label)
        for name,label in zip(names,selection['teams'])),'ORDERED_TEAMS')
    kick=datetime.fromisoformat(row['kickoff_utc'])
    require(kick.tzinfo and kick.astimezone(ZoneInfo('Europe/Paris')).strftime('%H:%M')==selection['time'],'KICKOFF')
    require(row['duration_minutes']==selection['duration'],'DURATION')
    score=re.fullmatch(r'\s*(\d+)\s*[-:]\s*(\d+)\s*',row['score'] or '')
    require(score and list(map(int,score.groups()))==selection['score'],'RESULT')
    side,=[k for k in ('home','away') if row[k+'_team_key']==team]
    return side


def separate_names(name,other,number,side_name,day,reports):
    """Both full names must co-occur on a separate dated list for the same side."""
    for record in reports:
        days=abs((datetime.fromisoformat(record['date'])-datetime.fromisoformat(day)).days)
        if not 0<days<=100:continue
        panel=record['selection']
        for team,side in zip(panel['teams'],('home','away')):
            if normalized(team)!=normalized(side_name):continue
            peers={str(n):normalized(p['name']) for n,p in panel['sides'][side].items()}
            if (peers.get(str(number))==normalized(other) and normalized(name)!=normalized(other)
                and list(peers.values()).count(normalized(name))==1
                and list(peers.values()).count(normalized(other))==1):
                return dict(date=record['date'],source=record['source'],team=team,
                            names=[name,other],other_shirt=str(number))
    return None


def dated_alias(db,pid,native,name,day,roster,opponent):
    """A one-word absence needs a verified full name and two complete, disjoint panels."""
    from datetime import date
    require(len(normalized(name))>=3 and re.fullmatch('[1-9][0-9]*',str(native)) and
            db.execute("""SELECT count(DISTINCT player_id) FROM verified_identity_links
                WHERE provider='FotMob' AND provider_player_id=?""",(native,)).fetchone()[0]==1,'NONUNIQUE_ID')
    require(db.execute("SELECT 1 FROM sqlite_master WHERE name='verified_name_aliases'").fetchone(),
            'AMBIGUOUS_PLAYER_NAME')
    certs={}
    names={normalized(name)}
    dob=set()
    for label,raw in db.execute('SELECT source_name,evidence_json FROM verified_name_aliases WHERE player_id=?',(pid,)):
        names.add(normalized(label))
        if normalized(label)!=normalized(name):continue
        obj=json.loads(raw)
        src=obj.get('source_record') or {}
        if not (obj.get('identity_status')=='VERIFIED' and str(obj.get('player_id'))==str(pid)
                and src.get('retrieved') is True and src.get('authority')=='OFFICIAL'
                and src.get('source_status')=='SUCCESS' and src.get('birth_date')
                and src.get('effective_from') and src.get('end_exclusive')
                and re.fullmatch(r'https://[^/\s]+/\S+',src.get('source_url') or '')
                and re.fullmatch('[a-f0-9]{64}',src.get('source_sha256') or '')):continue
        if not (date.fromisoformat(src['effective_from'])<=date.fromisoformat(day)<
                date.fromisoformat(src['end_exclusive'])):continue
        ids=src.get('provider_ids') or {}
        require(ids and str(ids.get('FotMob',native))==str(native),'ALIAS_ID_CONFLICT')
        for provider,external in ids.items():
            owners={r[0] for r in db.execute("""SELECT player_id FROM verified_identity_links
                    WHERE provider=? AND provider_player_id=?""",(provider,str(external)))}
            require(owners=={pid},'ALIAS_ID_CONFLICT')
        if not any((item.get('method')=='SHARED_STABLE_PROVIDER_ID' and
                    str(item.get('ids',{}).get('FotMob'))==str(native) and str(ids.get('FotMob'))==str(native))
                   or (item.get('method')=='INDEPENDENT_DOB_NAME_OFFICIAL_AFFILIATION'
                       and item.get('date_of_birth')==src['birth_date'] and item.get('clubs')
                       and re.fullmatch('[a-f0-9]{64}',item.get('other_sha256') or '')
                       and item['other_sha256']!=src['source_sha256'])
                   for item in obj.get('identity_proof',[])):continue
        forms=src.get('names',[])
        if not (normalized(name) in {normalized(x) for x in forms}
                and any(len(x.split())>=2 for x in forms)):continue
        dob.add(date.fromisoformat(src['birth_date']))
        names.update(normalized(x) for x in forms)
        names.update(normalized(x.split()[-1]) for x in forms if len(x.split())>=2)
        certs[src['source_sha256']]=dict(alias_sha256=src['source_sha256'],url=src['source_url'],
            identity=str(native),effective_from=src['effective_from'],end_exclusive=src['end_exclusive'],
            certificate=digest(obj))
    require(certs and len(dob)==1 and next(iter(dob))<date.fromisoformat(day),'AMBIGUOUS_PLAYER_NAME')
    require(not any(other!=pid and normalized(label or '') in names for other,label in db.execute(
        'SELECT player_id,display_name FROM players UNION ALL SELECT player_id,source_name FROM verified_name_aliases')),
        'AMBIGUOUS_PLAYER_NAME')
    seen=set()
    for panel in (roster,opponent):
        require(panel and len(panel) in (23,26) and sum(p['role']=='starters' for p in panel.values())==11
                and all(p['role'] in ('starters','bench') for p in panel.values()),'INCOMPLETE_TEAM_SHEET')
        for player in panel.values():
            label=normalized(player['name'])
            require(label and label not in seen,'AMBIGUOUS_SHEET_IDENTITY')
            seen.add(label)
            require(not any(alias in label or label in alias for alias in names),'POSSIBLE_SHEET_PLAYER')
    return [certs[k] for k in sorted(certs)]


def bind(db,team,mid,pid,roster,side_name,day,reports,*,opponent=None,alternative=None):
    labels={normalized(p['name']):p for p in roster.values()}
    require(len(labels)==len(roster),'DUPLICATE_PLAYER_NAME')
    links=list(db.execute("""SELECT DISTINCT i.provider_player_id,p.display_name
           FROM players p JOIN verified_identity_links i USING(player_id)
           WHERE i.player_id=? AND i.provider='FotMob' AND i.provider_player_id IS NOT NULL""",(pid,)))
    require(len(links)==1 and links[0][1],'UNPROVED_PLAYER_ID')
    native,name=links[0]
    words=name.split()
    require(words,'AMBIGUOUS_PLAYER_NAME')
    aliases=[]
    if len(words)==1:
        aliases=dated_alias(db,pid,native,name,day,roster,opponent)
        require(db.execute("""SELECT 1 FROM international_appearances a JOIN international_fact_evidence e
                ON a.player_id=e.player_id AND a.match_id=e.match_id WHERE e.accepted=1
                AND a.player_id=? AND a.match_id<>? AND a.represented_team_key=?
                AND a.participation_status IN ('STARTER','SUBSTITUTE_USED') AND a.minutes>0""",
                (pid,mid,team)).fetchone(),'PLAYER_TEAM_SCOPE')
    # Require a separately accepted appearance for the represented side and
    # positive agreement with the matchday list for other known teammates.
    require(db.execute("""SELECT 1 FROM international_appearances WHERE player_id=? AND match_id<>?
            AND represented_team_key=? AND participation_status IN ('STARTER','SUBSTITUTE_USED')
            AND minutes>0""",(pid,mid,team)).fetchone(),'PLAYER_TEAM_SCOPE')
    corroborated=set()
    for other,label,status,minutes in db.execute("""SELECT a.player_id,p.display_name,a.participation_status,a.minutes
            FROM international_appearances a JOIN players p USING(player_id)
            WHERE a.match_id=? AND a.represented_team_key=? AND a.player_id<>?""",(mid,team,pid)):
        player=labels.get(normalized(label or ''))
        if not player:continue
        require(player['status']==status and minutes is not None and abs(player['minutes']-minutes)<=5,
                'TEAMMATE_CONTRADICTION')
        corroborated.add(normalized(label))
    distinctions=aliases
    if aliases:require(len(corroborated)>=2,'UNCONFIRMED_TEAMMATES')
    if len(corroborated)<2:
        # An official selection in the same window can identify this exact player
        # even when the other internationals are outside the club's frozen cohort.
        require(db.execute("""SELECT count(DISTINCT player_id) FROM verified_identity_links
                  WHERE provider='FotMob' AND provider_player_id=?""",(native,)).fetchone()[0]==1,'NONUNIQUE_ID')
        for record in reports:
            other=record['date']
            if not 0<abs((datetime.fromisoformat(day)-datetime.fromisoformat(other)).days)<=10:continue
            panel=record['selection']
            linked=db.execute("""SELECT a.match_id,a.participation_status,a.minutes FROM international_appearances a
                JOIN international_matches m USING(match_id) WHERE a.player_id=? AND a.represented_team_key=?
                AND m.madrid_date=? AND a.minutes>0 AND EXISTS(SELECT 1 FROM international_fact_evidence e
                WHERE e.player_id=a.player_id AND e.match_id=a.match_id AND e.accepted=1)""",(pid,team,other)).fetchall()
            if len(linked)!=1:continue
            other_mid,role,minutes=linked[0]
            try:side=verify_match(db,team,other_mid,other,panel,national.itinerary(record)['competition'])
            except ValueError:continue
            peer=panel['sides'][side]
            if not panel_witness(roster,peer,name):continue
            positive=next(p for p in peer.values() if normalized(p['name'])==normalized(name))
            if positive['status']==role and positive['minutes']==minutes:
                distinctions.append(dict(match=other_mid,date=other,identity=native,counterpart=record['source'],panel=digest(peer)))
        if not distinctions and alternative and len(words)>=2:
            prior=alternative()
            if prior:distinctions.append(prior)
        require(distinctions,'UNCONFIRMED_TEAMMATES')
    for number,player in roster.items():
        parts=player['name'].split()
        if normalized(words[-1]) in normalized(player['name']):
            require(len(parts)>=2 and normalized(parts[-1])==normalized(words[-1])
                    and normalized(parts[0])[0]!=normalized(words[0])[0]
                    and len(parts[0])>2,'POSSIBLE_SHEET_PLAYER')
            if normalized(player['name']) not in corroborated:
                proof=separate_names(name,player['name'],number,side_name,day,reports)
                require(proof,'POSSIBLE_SHEET_PLAYER')
                distinctions.append(proof)
    return native,sorted(corroborated),distinctions


def recover(db,requests,reports,body,dates=(),audit=None,verified=None):
    from ops.cloud.historical_uefa_sheet import panels,parse,report_heading
    from squad_pipeline.cloud.quality import sha
    from pypdf import PdfReader
    changes=[]
    holds=[]
    checked=[]
    for record in reports:
        if (record.get('status')!='REPORT_DATE_VERIFIED' or
                not any('/newsfiles/'+k+'/' in record['source']['url'] for k in national.CUPS) or
                record.get('selection',{}).get('status')!='VERIFIED_LEDGER'):continue
        raw=body(record['source']['sha256'])
        require(raw and sha(raw)==record['source']['sha256'],'REPORT_DIGEST')
        cells=panels(PdfReader(str(raw),strict=True))
        view=parse(cells)
        require(digest(view)==digest({k:v for k,v in record['selection'].items() if k!='panels'}),'SHEET_REPLAY_CONFLICT')
        replay=dict(record,selection=view)
        try:
            if '/newsfiles/EURO/' in record['source']['url']:
                replay['report_heading']=report_heading(cells[0]['text'])
            national.itinerary(replay)
        except ValueError as exc:
            holds.append(dict(date=record['date'],teams=view['teams'],reason=str(exc),
                              provider='UEFA',evidence_refs=[record['source']['sha256']]))
            continue
        checked.append(replay)
    if verified is not None:verified.extend(checked)
    if audit is not None:
        for pid,team,day in sorted(set(dates)):
            candidates=[v for v in checked if v['date']==day]
            if not candidates:continue
            try:
                event=confirm_date(db,pid,team,day,candidates)
            except (KeyError,ValueError,TypeError) as exc:
                audit['held'].append([pid,team,day,str(exc)[:90]])
            else:
                if event:audit['verified'].append(event)
    for (team,mid,day),people in requests:
        eligible=[v for v in checked if v['date']==day]
        def compatible(r):
            f=national.itinerary(r)
            verify_match(db,team,mid,day,r['selection'],f['competition'])
            prior=db.execute("SELECT match_id FROM international_match_provider_ids WHERE provider='UEFA' AND provider_match_id=?",
                             (f['native'],)).fetchone()
            require(not prior or prior[0]==mid,'REPORT_ID_CONFLICT')
        try:bound=national.resolve(eligible,compatible)
        except ValueError as exc:
            holds.extend([mid,pid,str(exc)[:100]] for pid in sorted(people))
            continue
        report=bound[0]
        ref=report['source']
        replay=report['selection']
        for pid in sorted(people):
            if db.execute('SELECT 1 FROM international_appearances WHERE player_id=? AND match_id=?',(pid,mid)).fetchone():continue
            try:
                side=verify_match(db,team,mid,day,replay,national.itinerary(report)['competition'])
                native,peers,distinctions=bind(db,team,mid,pid,replay['sides'][side],
                    replay['teams'][int(side=='away')],day,checked,
                    opponent=replay['sides']['away' if side=='home' else 'home'])
            except (KeyError,ValueError,TypeError) as exc:
                holds.append([mid,pid,str(exc)[:90]])
                continue
            proof=dict(provider='UEFA',url=ref['url'],sha256=ref['sha256'],location='Full Time Report / '+side,
                       corroboration=[x['source'] for x in bound],selection=digest(replay),team=team,match_id=mid,teammates=peers,distinctions=distinctions)
            claim=dict(match_id=mid,player_id=pid,represented_team_key=team,minutes=0,
                       participation_status='NOT_IN_MATCHDAY_SQUAD',evidence_scope='COMPLETE_MATCHDAY_SQUAD',
                       minutes_precision='EXPLICIT_NONPARTICIPATION',verification_status='VERIFIED_FULL_REPORT',
                       revision=1,metadata_json=json.dumps(dict(source_provider='UEFA',source=proof),sort_keys=True))
            require(select([dict(status=claim['participation_status'],minutes=0,provider='OFFICIAL_REPORTED')])['accepted'],
                    'MINUTE_POLICY')
            quality=verify_participation(db,mid,dict(claim,provider_player_id=native),proof,day,'BACKFILL')
            require(quality['decision']=='ACCEPT','NATIONAL_QUALITY')
            eid=evidence(db,proof,'COMPLETE_MATCHDAY_SQUAD','RAW_RESPONSE_VERIFIED')
            require(put_appearance(db,claim),'UNEXPECTED_EXISTING_APPEARANCE')
            db.execute('INSERT INTO international_fact_evidence VALUES(?,?,?,?,?,?,?)',
                (mid,pid,eid,'lineup_and_minutes',json.dumps(claim,sort_keys=True),1,'VERIFIED_OFFICIAL_MATCHDAY_EXCLUSION'))
            require(not put_appearance(db,claim),'NON_IDEMPOTENT_EXCLUSION')
            changes.append([mid,pid,eid])
    return changes,holds


def dated_player(roster,name,status,minutes):
    key=normalized(name)
    require(len(name.split())>=2 and len(key)>=6,'SHORT_PLAYER_LABEL')
    rows=[(str(n),p) for n,p in roster.items() if normalized(p['name'])==key]
    require(len(rows)==1,'AMBIGUOUS_OFFICIAL_PLAYER')
    shirt,row=rows[0]
    require(status in ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE')
            and row['status']==status and minutes==row['minutes'],'PLAYER_MINUTES_OR_ROLE')
    return shirt


def confirm_date(db,pid,team,day,checked):
    """An independent roster confirms only the day of an existing canonical appearance."""
    from datetime import date,timedelta
    matches=list(db.execute("""SELECT a.match_id,a.participation_status,a.minutes,p.display_name
        FROM international_appearances a JOIN international_matches m USING(match_id)
        JOIN players p USING(player_id) WHERE a.player_id=? AND m.madrid_date=?
        AND a.represented_team_key=?""",(pid,day,team)))
    require(len(matches)==1,'AMBIGUOUS_DATE')
    mid,status,minutes,name=matches[0]
    links=list(db.execute("""SELECT DISTINCT provider_player_id FROM verified_identity_links
        WHERE player_id=? AND provider='FotMob' AND provider_player_id IS NOT NULL""",(pid,)))
    require(len(links)==1 and db.execute("""SELECT count(DISTINCT player_id) FROM verified_identity_links
        WHERE provider='FotMob' AND provider_player_id=?""",(links[0][0],)).fetchone()[0]==1,'PLAYER_ID')
    associated=[]
    for report in checked:
        try:side=verify_match(db,team,mid,day,report['selection'],national.itinerary(report)['competition'])
        except (ValueError,KeyError,TypeError):continue
        associated.append((report,side))
    require(associated and len({digest(x['selection']) for x,_ in associated})==1,'OFFICIAL_MATCH_BINDING')
    report,side=associated[0]
    roster=report['selection']['sides'][side]
    label=name
    full=name.split()
    if len(full)>2 and not any(normalized(p['name'])==normalized(name) for p in roster.values()):
        from ops.cloud.historical_membership import profile_label
        label=full[0]+' '+full[-1]
        require(profile_label(db,pid,str(links[0][0]),label,name),'UNPROVEN_SHORT_NAME')
        require(db.execute("""SELECT 1 FROM international_fact_evidence e
            JOIN persistent_source_evidence p USING(evidence_id)
            WHERE e.match_id=? AND e.player_id=? AND p.body_sha256 IS NOT NULL
            AND p.body_sha256<>? AND p.source_url LIKE 'https://%'""",
            (mid,pid,report['source']['sha256'])).fetchone(),'NO_DISTINCT_APPEARANCE_PROOF')
    shirt=dated_player(roster,label,status,minutes)
    target=normalized(label)
    peers=set()
    for other,label,role,mins in db.execute("""SELECT a.player_id,p.display_name,a.participation_status,a.minutes
        FROM international_appearances a JOIN players p USING(player_id)
        WHERE a.match_id=? AND a.represented_team_key=? AND a.player_id<>?""",(mid,team,pid)):
        if not label:continue
        require(normalized(label) not in {normalized(name),target},'DUPLICATE_TEAMMATE')
        hits=[p for p in roster.values() if normalized(p['name'])==normalized(label)]
        if not hits:continue
        require(len(hits)==1 and hits[0]['status']==role and mins is not None
                and abs(hits[0]['minutes']-mins)<=5,'PEER_CONFLICT')
        peers.add(normalized(label))
    require(len(peers)>=2,'TEAMMATE_SCOPE')
    require(not db.execute("""SELECT 1 FROM national_affiliation_events a JOIN football_teams t USING(team_key)
        WHERE a.player_id=? AND t.level='SENIOR' AND a.team_key<>? AND a.effective_from<=?
        AND (a.end_exclusive IS NULL OR a.end_exclusive>?)""",(pid,team,day,day)).fetchone(),'COMPETING_TEAM')
    ref=report['source']
    proof=dict(provider='UEFA',url=ref['url'],sha256=ref['sha256'],team=team,
               location='Full Time Report / '+side+' / '+shirt,player=pid,native=links[0][0],
               match_id=mid,day=day,peers=sorted(peers),selection=digest(report['selection']))
    end=(date.fromisoformat(day)+timedelta(days=1)).isoformat()
    event=digest(['OFFICIAL_SELECTION_DAY',pid,team,mid,day,ref['sha256']])
    if db.execute('SELECT 1 FROM national_affiliation_events WHERE event_id=?',(event,)).fetchone():return
    eid=evidence(db,proof,'OFFICIAL_SELECTION_DAY','RAW_RESPONSE_VERIFIED')
    db.execute("""INSERT INTO national_affiliation_events
        (event_id,player_id,team_key,effective_from,end_exclusive,observed_on,affiliation_kind,
         verification_status,evidence_id,date_precision) VALUES(?,?,?,?,?,?,?,?,?,?)""",
         (event,pid,team,day,end,day,'OFFICIAL_SELECTION_DAY','VERIFIED',eid,'EXACT_SINGLE_DAY'))
    return [pid,team,mid,day,end,eid]


def panel_witness(roster,other,name):
    if len(name.split())<2:return False
    def complete(panel):
        return (len(panel)==23 and len({normalized(r['name']) for r in panel.values()})==23
                and sum(x['role']=='starters' for x in panel.values())==11
                and sum(x['role']=='bench' for x in panel.values())==12)
    if not complete(roster) or not complete(other):return False
    a,b=({normalized(p['name']) for p in row.values()} for row in (roster,other))
    return (normalized(name) in b and national.exclusion_check(name,roster.values())=='NO_NAME_HIT' and len(a&b)>=11)


def confirm_late_entry(db, mid, pid, report, raw, panel, ledger, visual=None):
    """Replay an official event or a transcribed graphic with an independent event log."""
    import hashlib
    from io import BytesIO
    from pypdf import PdfReader
    from . import historical_secondary as secondary
    from .historical_uefa_sheet import panels, parse
    require(db.in_transaction and report.get('status')==200 and report['url']==report['final']
            and hashlib.sha256(raw).hexdigest()==report['sha256'],'REPORT_DIGEST')
    cells=panels(PdfReader(BytesIO(raw),strict=True))
    view=parse(cells)
    existing=db.execute("""SELECT a.represented_team_key,p.display_name,m.madrid_date
        FROM international_appearances a JOIN players p USING(player_id) JOIN international_matches m USING(match_id)
        WHERE a.player_id=? AND a.match_id=? AND a.participation_status='SUBSTITUTE_USED' AND a.minutes=0""",
        (pid,mid)).fetchone()
    require(existing,'ENTRY_PREIMAGE')
    own,label,day=existing
    stamp=datetime.fromisoformat(day)
    dates={stamp.strftime('%A %d %B %Y'),stamp.strftime('%A %d %B %Y').replace(' 0',' ')}
    headings=[s for x,y,s in cells[0]['text'] if any(s.endswith(d) for d in dates)]
    require(len(headings)==1,'REPORT_STAGE_DATE')
    src=dict(provider='UEFA',url=report['url'],sha256=report['sha256'],acquired_at=report['observed'])
    official=national.itinerary(dict(source=src,selection=view,date=day,report_heading=headings[0]))
    other,duration=secondary.national_panels(db,mid,panel,ledger)
    cross=secondary.counterpart(other[own],[label],existing=True)
    require(len(secondary.human(label))>=2 and secondary.role(cross)=='SUBSTITUTE_USED'
            and secondary.verified_minutes(cross,duration)==0 and cross['subbedIn'] and not cross['subbedOut'],
            'ENTRY_SUBSTITUTION')
    number=str(cross['jersey'])
    if view['status']=='ROSTER_ONLY_IMAGE_EVENTS':
        require(visual and visual.get('report')==src['sha256'] and visual.get('end')==duration
                and visual.get('minute')==duration and str(visual.get('in'))==number,'GRAPHIC_CLOCK_REQUIRED')
        view['duration']=duration
    side=verify_match(db,own,mid,day,view,official['competition'])
    team=view['sides'][side]
    player=team[number]
    require(player['role']=='bench' and normalized(label)==normalized(player['name'])
            and sum(normalized(label)==normalized(x['name']) for x in team.values())==1,'ENTRY_PERSON')
    if view['status']=='ROSTER_ONLY_IMAGE_EVENTS':
        outgoing=str(visual['out'])
        require(visual['side']==side and outgoing!=number and team[outgoing]['role']=='starters','GRAPHIC_SIDE')
        leaving=secondary.counterpart(other[own],[team[outgoing]['name'].removesuffix(' C')],existing=True)
        require(str(leaving['jersey'])==outgoing and leaving['starter'] and leaving['subbedOut']
                and secondary.verified_minutes(leaving,duration)==duration,'GRAPHIC_SUBSTITUTION')
        src['graphic_review']=visual
        src['method']='MATCHED_GRAPHIC_AND_INDEPENDENT_CLOCK'
    else:
        require(view['status']=='VERIFIED_LEDGER' and player['status']=='SUBSTITUTE_USED'
                and player['minutes']==0 and player['entry_clock']==[duration,duration],'REPORT_ENTRY')
    src.update(day=day,player=pid,team=own,location=official['native']+'/'+side+'/'+number,
               entry_clock=[duration,duration],second_sheet=dict(url=panel['url'],sha256=panel['sha256'],
               native=cross['athlete']['id']))
    national.write_fact(db,mid,pid,own,day,number,'SUBSTITUTE_USED',0,src,'COMPLETE_MATCHDAY_SQUAD')
    return src


def unused_friendly(db,mid,own,pid,entry,report,source,provider):
    """Require an explicit unused slot or a federation bench with both substitution ledgers.
    A second, independent full side must agree on the listed player and all usage counts.
    """
    from . import historical_national_window as win,historical_dfb as dfb,historical_secondary as sec
    from .historical_workload.identity import team as nation
    from .historical_workload.engine import resume
    removed=set(resume(db,'withdrawn-proofs') or [])
    raw=win.content(report,removed)
    body=win.content(source,removed)
    require(source['url']==source['final'] and source['status']==200 and report['url']==entry['url']
            and entry['url'].startswith('https://www.11v11.com/matches/'),'BENCH_REPORT')
    row=db.execute("""SELECT m.*,h.display_name home,a.display_name away FROM international_matches m
        JOIN football_teams h ON h.team_key=m.home_team_key JOIN football_teams a ON a.team_key=m.away_team_key
        WHERE m.match_id=? AND h.level='SENIOR' AND a.level='SENIOR'""",(mid,)).fetchone()
    detail=national.historical_detail(raw,entry,national.fixture_zones(entry,win.ZONES,(),directory=True))
    sides=['home','away']
    ordered=[row[k] for k in sides]
    side,=[k for k in sides if row[k+'_team_key']==own]
    day=row['madrid_date']
    stamp=datetime.fromisoformat(row['kickoff_utc'])
    score=national.normal_score(row['score'])
    require(row['competition_key'] in ('INTERNATIONAL_FRIENDLY','OFFICIAL_COMPETITION:SENIOR_FRIENDLY')
            and detail['competition']=='INTERNATIONAL_FRIENDLY' and row['match_state'] in ('FINISHED','COMPLETED')
            and row['duration_minutes']==90 and score==detail['score']
            and day==national.madrid(row['kickoff_utc'])==detail['day'] and source['observed'][:10]>=day
            and abs((stamp-datetime.fromisoformat(detail['kickoff'])).total_seconds())<=1800
            and list(map(nation,entry['teams']))==list(map(nation,ordered)),'BENCH_FIXTURE')
    sheet=win.full_side(raw,entry,entry['teams'][sides.index(side)])
    label,=db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()
    if provider=='DFB':
        native,=db.execute("SELECT provider_player_id FROM verified_identity_links WHERE player_id=? AND provider='DFB'",(pid,)).fetchone()
        require({i for i, in db.execute("SELECT player_id FROM verified_identity_links WHERE provider='DFB' AND provider_player_id=?",(native,))}=={pid},'BENCH_PERSON')
        count,used=dfb.unused_bench(body,source['url'],side,ordered,score,stamp,native,label)
    else:
        require(provider=='ESPN' and source['url'].startswith(sec.BASE+'fifa.friendly/summary?event='),'BENCH_PROVIDER')
        panels,duration=sec.national_panels(db,mid,source,body)
        rows=panels[own]
        names={normalized(label)}
        for ident,proof in db.execute("SELECT provider_player_id,evidence_json FROM verified_identity_links WHERE player_id=? AND provider='Torlytics'",(pid,)):
            src=json.loads(proof)['source_record']
            if src.get('birth_date') and src['provider_ids']['Torlytics']==ident and src['source_url']==ident:
                names.update(normalized(n)for n in src['names'] if len(n.split())>=2)
        target,=[x for x in rows if normalized(x['athlete']['displayName']) in names]
        label=target['athlete']['displayName']
        native=target['athlete']['id']
        require(not {p for p, in db.execute("SELECT player_id FROM verified_identity_links WHERE provider='ESPN' AND provider_player_id=?",(native,)) if p!=pid},'BENCH_NATIVE_CONFLICT')
        require(duration==90 and sec.role(target)=='UNUSED_SUBSTITUTE' and sec.verified_minutes(target,duration)==0
                and target['starter'] is False and target['subbedIn'] is False and target['subbedOut'] is False,
                'BENCH_APPEARANCE')
        count,used=len(rows),sum(sec.role(x)=='SUBSTITUTE_USED' for x in rows)
    competing={p for p,n in db.execute('SELECT player_id,display_name FROM players') if normalized(n)==normalized(label)}
    competing.update(p for p,ident in db.execute("SELECT player_id,evidence_json FROM verified_identity_links WHERE provider='Torlytics'")
                     if any(normalized(n)==normalized(label) for n in json.loads(ident).get('source_record',{}).get('names',[])))
    require(competing=={pid} and len(label.split())>=2 and len(sheet)==count and
            sum(role=='SUBSTITUTE_USED' for _,_,role in sheet)==used and
            [role for _,name,role in sheet if normalized(name)==normalized(label)]==['LISTED'],'BENCH_CORROBORATION')
    proof=dict(provider=provider,location=side+'/bench/'+native,observed=source['observed'],
               url=source['url'],sha256=source['sha256'],corroboration=report['sha256'],provider_player_id=native)
    return national.write_fact(db,mid,pid,own,day,native,'UNUSED_SUBSTITUTE',0,proof,'COMPLETE_MATCHDAY_SQUAD')
