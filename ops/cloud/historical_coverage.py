"""Pre-audit national coverage from dated affiliations, directories and accepted observations."""
from collections import defaultdict,Counter
from ops.cloud import historical_national as nt
from datetime import date, timedelta,datetime
import json,re
from urllib.parse import urlsplit
from squad_pipeline.international_store import digest
from squad_pipeline.roster_policy import dated_roster_decision,latest
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_discovery import team_payload
from ops.cloud.historical_batch import local_path

KINDS=('membership','calendar','callups','appearances')


COMPLETE_SHEETS=frozenset({'COMPLETE_SHEET','COMPLETE_MATCHDAY_SQUAD','COMPLETE_SQUAD','COMPLETE_MATCH_SHEET'})

def complete_sheet(scope):
    return isinstance(scope,str) and scope in COMPLETE_SHEETS


def directory(db,team,window,ref):
    """An undated, paginated or current-only directory cannot certify a historical window."""
    path=local_path(ref['path'])
    if sha(path)!=ref['sha256']:raise ValueError('DIRECTORY_DIGEST_MISMATCH')
    if ref.get('provider')=='11v11':return nt.annual_binding(db,team,window,ref,path.read_bytes())
    ids={str(r[0])for r in db.execute("""SELECT provider_team_id FROM football_team_provider_ids
            WHERE provider='FotMob' AND team_key=? AND evidence_id IS NOT NULL""",(team,))}
    if len(ids)!=1:raise ValueError('AMBIGUOUS_TEAM_BINDING')
    native=ids.pop()
    if ref['url']!='https://www.fotmob.com/teams/'+native+'/fixtures':raise ValueError('TEAM_DIRECTORY_URL')
    from ops.cloud.historical_scope import team_pages
    for child in ref.get('pages',[]):local_path(child['path'])
    rows=team_pages(ref,native,window)
    from zoneinfo import ZoneInfo
    def madrid(row):
        stamp=datetime.fromisoformat(row['status']['utcTime'])
        if stamp.tzinfo is None:raise ValueError('TEAM_TIMEZONE_REQUIRED')
        return stamp.astimezone(ZoneInfo('Europe/Madrid')).date().isoformat()
    dates=list(map(madrid,rows))
    result=[]
    gaps=[]
    for match,day in zip(rows,dates):
        if not window['start']<=day<window['end_exclusive']:continue
        if match['status'].get('cancelled'):continue
        sides=[str(match[k]['id']) for k in ('home','away')]
        if not match['status'].get('finished') or sides.count(native)!=1:raise ValueError('UNRESOLVED_TEAM_FIXTURE')
        bound=db.execute("""SELECT i.match_id,m.home_team_key,m.away_team_key,m.madrid_date,m.kickoff_utc
               FROM international_match_provider_ids i JOIN international_matches m USING(match_id)
               WHERE i.provider='FotMob' AND i.provider_match_id=? AND i.evidence_id IS NOT NULL""",(str(match['id']),)).fetchall()
        if len(bound)!=1 or bound[0][1+sides.index(native)]!=team or bound[0][3]!=day:
            gaps.append(str(match['id']))
            continue
        if datetime.fromisoformat(bound[0][4])!=datetime.fromisoformat(match['status']['utcTime']):
            raise ValueError('TEAM_TIME_MISMATCH')
        for key,provider_id in zip(bound[0][1:3],sides):
            if not db.execute("SELECT 1 FROM football_team_provider_ids WHERE team_key=? AND provider='FotMob' AND provider_team_id=? AND evidence_id IS NOT NULL",(key,provider_id)).fetchone():
                raise ValueError('TEAM_OPPONENT_NOT_BOUND')
        result.append(bound[0][0])
    if gaps:raise ValueError('TEAM_FIXTURE_NOT_BOUND:'+','.join(sorted(set(gaps))))
    if not result or len(result)!=len(set(result)):raise ValueError('EMPTY_OR_DUPLICATED_TEAM_CALENDAR')
    return sorted(result)


def differences(expected,actual):
    return nt.compare(expected,actual)


def proof_rows(db,freeze,refs=None,registration=None):
    window=freeze['unit']
    cid,start,end=(window[k]for k in ('club_id','start','end_exclusive'))
    people=sorted(set(map(int,freeze['player_ids'])))
    coverage=dict(version=nt.VERSION,limited=[],excluded=[],investigations=[],empty_proof=False)
    if not people:raise ValueError('EMPTY_POPULATION')
    keys=','.join('?' for _ in people)
    links=defaultdict(list)
    open_items=[]
    conflicts=[]
    exclusions=[]
    dossiers=latest(db)
    registrations={}
    if registration:
        from ops.cloud.historical_frozen_scope import verified_registrations
        registrations=verified_registrations(db,freeze,registration['cohort'],registration['proof'])
    for pid,team,begin,until,observed,precision,eid,url,token,level in db.execute(f"""
        SELECT a.player_id,a.team_key,a.effective_from,a.end_exclusive,a.observed_on,a.date_precision,
               a.evidence_id,p.source_url,p.body_sha256,t.level
        FROM national_affiliation_events a JOIN football_teams t USING(team_key)
        LEFT JOIN persistent_source_evidence p USING(evidence_id)
        WHERE a.player_id IN ({keys}) AND t.team_type='NATIONAL' ORDER BY a.event_id""",people):
        if (precision or '').startswith('MATCH_DATE_ONLY'):
            # A capture date is not a registration interval. Use the associated appearances below.
            continue
        if not nt.overlaps(begin,until,start,end):
            exclusions.append([pid,team,'OUTSIDE_AFFILIATION',eid])
            continue
        if not begin or not url or not url.startswith('https://') or not token or not re.fullmatch('[a-f0-9]{64}',token):
            open_items.append(['AFFILIATION_SOURCE',pid,team])
            continue
        links[pid,team].append([begin[:10],until[:10] if until else end,eid,token,level])
    facts={}
    limited={}
    from squad_pipeline.core import ROOT
    for mid,pid,team,status,minutes,day,scope in db.execute(f"""SELECT a.match_id,a.player_id,a.represented_team_key,
        a.participation_status,a.minutes,m.madrid_date,a.evidence_scope FROM international_appearances a
        JOIN international_matches m USING(match_id) WHERE player_id IN ({keys})
        AND m.madrid_date>=? AND m.madrid_date<? ORDER BY 1,2""",[*people,start,end]):
        facts[mid,pid]=[team,status,minutes,day,scope]
        if scope=='OFFICIAL_PLAYER_HISTORY':
            try:
                meta=db.execute('SELECT metadata_json FROM international_appearances WHERE match_id=? AND player_id=?',(mid,pid)).fetchone()
                proof=json.loads(meta[0])['source']
                item=proof['profile']
                path=local_path(ROOT/item['asset'])
                person,events=nt.profile(dict(item,raw=path.read_bytes()))
                event,=[x for x in events if x['day']==day]
                row=db.execute("""SELECT t.level,t.display_name,m.score,m.competition_key,h.display_name,a.display_name
                     FROM international_matches m JOIN football_teams t ON t.team_key=?
                     JOIN football_teams h ON h.team_key=m.home_team_key JOIN football_teams a ON a.team_key=m.away_team_key
                     WHERE m.match_id=?""",(team,mid)).fetchone()
                if (not row or list(row)!=[event['level'],'France',event['score'],event['competition'],*event['teams']]
                      or int(item['player'])!=pid or event['role']!=status or minutes!=event['minutes']
                      or item['start']>start or item['end_exclusive']<end or not db.execute(
                      """SELECT 1 FROM verified_identity_links i JOIN players p USING(player_id)
                      WHERE player_id=? AND provider='FotMob' AND provider_player_id=? AND p.display_name=?""",
                      (pid,str(item['provider_id']),person)).fetchone()):
                    raise ValueError('PROFILE_FACT_MISMATCH')
                limited[pid,team,day]=item['source']['sha256']
                coverage['limited'].append([pid,team,day,nt.classify(row[0],True,False,1,False,False),item['source']['sha256']])
            except (KeyError,TypeError,OSError,ValueError) as exc:
                conflicts.append(['PROFILE_REPLAY',pid,mid,str(exc)[:100]])
        if not any(lo<=day<hi for lo,hi,*_ in links[pid,team]):
            links[pid,team].append([day,(date.fromisoformat(day)+timedelta(days=1)).isoformat(),mid,None,'OBSERVATION_ONLY'])
            if (pid,team,day) not in limited:open_items.append(['VERIFY_TEAM_INTERVAL',pid,team,day])
    for pid in people:
        if not db.execute("SELECT 1 FROM verified_identity_links WHERE player_id=? AND provider_player_id IS NOT NULL",(pid,)).fetchone():
            open_items.append(['IDENTITY_EVIDENCE',pid])
    for pid in people:
        periods=[(lo,hi) for (person,team),timeframes in links.items() if person==pid
                 for lo,hi,eid,token,level in timeframes if token and level=='SENIOR']
        gaps=nt.uncovered(start,end,periods)
        if not gaps:continue
        # An exclusion must survive all management event boundaries, including early returns.
        for lo,hi in gaps:
            dates={lo}
            for event in db.execute("""SELECT effective_from,end_exclusive,observed_on FROM club_management_events
                                     WHERE club_id=? AND player_id=? AND verification_status='VERIFIED'""",(cid,pid)):
                dates.update(v[:10] for v in event if v and lo<=v[:10]<hi)
            proof=[dated_roster_decision(db,cid,pid,d,dossiers) for d in sorted(dates)]
            if all(x['cohort']=='EXCLUDED' and x.get('sources') and x.get('effective_from')
                   and x.get('date_precision')=='DAY' for x in proof) and not any(
                       p==pid and lo<=value[3]<hi for (_,p),value in facts.items()):
                coverage['excluded'].append([pid,lo,hi,'NOT_APPLICABLE',digest(proof)])
                continue
            open_items.append(['AFFILIATION_OR_EXCLUSION',pid,lo,hi])
    membership=[]
    calendar=[]
    callups=[]
    appearances=[]
    for team in sorted({k[1]for k in links}):
        matches=list(db.execute("""SELECT match_id,madrid_date,home_team_key,away_team_key,match_state,competition_key
               FROM international_matches WHERE ? IN (home_team_key,away_team_key) AND madrid_date>=? AND madrid_date<?
               ORDER BY madrid_date,match_id""",(team,start,end)))
        ref=(refs or {}).get(team)
        if all((pid,team,lo) in limited and level=='OBSERVATION_ONLY'
               for (pid,t),periods in links.items() if t==team for lo,hi,eid,token,level in periods):
            ref=None
        elif not ref:open_items.append(['INDEPENDENT_TEAM_CALENDAR',team])
        else:
            try:
                external=directory(db,team,window,ref)
                coverage['investigations'].append([team,ref['sha256'],nt.classify('SENIOR',True,True,len(external),False,False)])
                delta=differences(external,[x[0]for x in matches])
                if any(delta.values()):open_items.append(['CALENDAR_DIFFERENCE',team,delta])
            except (ValueError,KeyError,TypeError,FileNotFoundError) as exc:
                open_items.append(['INDEPENDENT_TEAM_CALENDAR',team,str(exc)[:100]])
        for mid,day,home,away,state,competition in matches:
            calendar.append([team,mid,day,home,away,state,competition,ref and ref['sha256']])
            if state not in ('COMPLETED','FINISHED') or not competition:open_items.append(['MATCH_SCOPE',mid])
            for (pid,affiliation),periods in sorted(links.items()):
                if team!=affiliation or not any(lo<=day<hi for lo,hi,*_ in periods):continue
                key=[pid,team,mid,day]
                decision=dated_roster_decision(db,cid,pid,day,dossiers)
                cohort=decision['cohort']
                # Never extrapolate a registration snapshot from a single day.
                if decision.get('date_precision')=='OBSERVED_SNAPSHOT' and not db.execute("""
                     SELECT 1 FROM club_management_events WHERE club_id=? AND player_id=? AND observed_on=?
                     AND verification_status='VERIFIED'""",(cid,pid,day)).fetchone():cohort='UNKNOWN'
                role=registrations.get(pid)
                if (cohort=='UNKNOWN' and decision.get('status')!='RETURN_UNVERIFIED' and role
                        and role['effective_from']<=day<role['end_exclusive']):
                    cohort='FIRST_TEAM'
                    decision=role
                membership.append([key,cohort,digest(decision),periods])
                if cohort in ('EXCLUDED','YOUTH'):
                    exclusions.append([key,cohort,digest(decision)])
                    continue
                if cohort!='FIRST_TEAM':open_items.append(['MANAGEMENT_INTERVAL',key])
                fact=facts.get((mid,pid))
                if not fact:
                    open_items.append(['CALLUP_OR_COMPLETE_SHEET',key])
                    continue
                if fact[0]!=team or fact[3]!=day:
                    conflicts.append(['TEAM_DATE_CONFLICT',key])
                    continue
                sources={}
                for eid,url,token,claim in db.execute("""SELECT e.evidence_id,p.source_url,p.body_sha256,e.claim_json
                      FROM international_fact_evidence e JOIN persistent_source_evidence p USING(evidence_id)
                      WHERE e.match_id=? AND e.player_id=? AND e.accepted=1 ORDER BY e.evidence_id""",(mid,pid)):
                    obj=json.loads(claim)
                    if not url or urlsplit(url).scheme!='https' or not re.fullmatch('[a-f0-9]{64}',token or ''):continue
                    if not isinstance(obj,dict):continue
                    if any(k in obj and str(obj[k])!=str(value) for k,value in
                           [('match_id',mid),('player_id',pid),('represented_team_key',team),
                            ('participation_status',fact[1]),('minutes',fact[2])]):
                        conflicts.append(['CLAIM_DIFFERENCE',key,eid])
                        continue
                    if obj.get('minutes') is None or obj.get('participation_status')!=fact[1]:continue
                    sources.setdefault(token,[eid,url,token,digest(obj)])
                if fact[2] is None or not sources or (fact[2]==0 and fact[1] not in ('UNUSED_SUBSTITUTE','NOT_IN_MATCHDAY_SQUAD')):
                    open_items.append(['POSITIVE_PARTICIPATION_MINUTES',key])
                    continue
                evidence=sorted(sources.values())
                if fact[1]=='NOT_IN_MATCHDAY_SQUAD' and not complete_sheet(fact[4]):
                    open_items.append(['EXPLICIT_SQUAD_EXCLUSION',key])
                    continue
                callups.append([key,fact[1],evidence])
                appearances.append([key,fact[1],fact[2],evidence])
    covered={(x[0][2],x[0][0]) for x in membership}
    for mid,pid in facts.keys()-covered:conflicts.append(['UNBOUND_OBSERVATION',mid,pid])
    sets=dict(membership=membership,calendar=calendar,callups=callups,appearances=appearances)
    coverage['empty_proof']=not links and not facts and not open_items and not conflicts and nt.confirmed_empty(people,coverage['excluded'])
    for kind,rows in sets.items():
        if not rows and not coverage['empty_proof']:open_items.append(['EMPTY_SET',kind])
    # One team sheet can address many players, with separate per-player verdicts.
    grouped=defaultdict(set)
    for item in open_items:
        if item[0]=='CALLUP_OR_COMPLETE_SHEET':
            pid,team,mid,day=item[1]
            grouped[team,mid,day].add(pid)
    return dict(coverage=coverage,sheet_requests=[[list(key),sorted(ids)] for key,ids in sorted(grouped.items())],
                sets=sets,exclusions=sorted(exclusions,key=digest),missing=sorted(open_items,key=digest),
                conflicts=sorted(conflicts,key=digest),teams=sorted({t for _,t in links}))


def summary(proof):
    return dict(coverage=proof.get('coverage',{}),fingerprint=digest(proof),counts={k:len(v) for k,v in proof['sets'].items()},
                missing=dict(Counter(r[0]for r in proof['missing'])),conflicts=len(proof['conflicts']),
                exclusions=len(proof['exclusions']),teams=len(proof['teams']))


def stable_receipt(audit,dependency,freeze):
    stages=['R1','R2','R5','R3_R4','R6']
    resolutions=audit['resolutions']
    if (audit['stages']!=stages or not resolutions or any(r['state']!='RESOLVED' or r.get('next_retry_on')
            for r in resolutions) or audit.get('final_gaps') or any(audit['metrics'].get(k) for k in
            ('conflicts','source_work_required','unperformed_paths','human_pending','pending','accepted_challenges'))):
        raise ValueError('UNSTABLE_REVIEW')
    return dict(dependency=dependency,freeze=freeze,review=digest(audit),resolutions=digest(resolutions))
