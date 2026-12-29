"""Pre-audit national coverage from dated affiliations, directories and accepted observations."""
from collections import defaultdict,Counter
from ops.cloud import historical_national as nt
from datetime import date, timedelta,datetime
import json,re
from urllib.parse import urlsplit
from squad_pipeline.international_store import digest
from squad_pipeline.roster_policy import latest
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
    if ref.get('provider')=='ESPN_RESULTS':
        from .historical_international_results import directory as results_directory
        return results_directory(db,team,window,ref,path.read_bytes())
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


def claim_status(obj, mid, pid, team, role, minutes, *, old_link=False):
    """Separate incomplete claims from disagreements. Never turn an unknown into a vote."""
    from squad_pipeline.minute_policy import PLAYED
    for field, value in [('player_id', pid), ('represented_team_key', team)]:
        if field in obj and str(obj[field]) != str(value):
            return 'CONFLICT'
    if obj.get('match_id', mid) != mid and not old_link:
        return 'CONFLICT'
    old = obj.get('participation_status')
    value = obj.get('minutes')
    if old == 'BENCH_PARTICIPATION_UNKNOWN' and role in ('UNUSED_SUBSTITUTE', 'SUBSTITUTE_USED') and value is None:
        return 'INCOMPLETE'
    if old is not None and old != role:
        return 'CONFLICT'
    if value is None:
        return 'INCOMPLETE' if minutes is not None or old is None else 'MATCH'
    if type(value) not in (int, float) or not 0 <= value <= 150 or minutes is None:
        return 'CONFLICT'
    if value != minutes and not (role in PLAYED and value > 0 and minutes > 0 and abs(minutes-value) <= 5):
        return 'CONFLICT'
    return 'MATCH' if old == role else 'INCOMPLETE'


def archived_claim(registry, source, mid, pid, eid, claim):
    """A moved evidence row retains its original ID and exact payload."""
    if not source or not isinstance(source, str) or source == mid:
        return False
    keys = registry.get('keys', {})
    if (registry.get('links', {}).get(source) != mid or not keys.get(source)
            or keys[source] != keys.get(mid)):
        return False
    old = registry.get('archive', {}).get(source, {}).get('international_fact_evidence', ())
    return any(x['player_id'] == pid and x['match_id'] == source and x['evidence_id'] == eid
               and x['accepted'] == 1 and x['claim_json'] == claim for x in old)


def proof_rows(db,freeze,refs=None,registration=None,investigation=None):
    registry = None
    panels = None
    folder=(investigation or {}).get('retained_sheets')
    if folder:
        from .historical_sheet_scope import PanelReplay
        panels=PanelReplay(db,folder)
    secondary=None
    if panels and investigation.get('independent_panels'):
        from .historical_secondary import NationalReview
        secondary=NationalReview(db,investigation['independent_panels'],panels.removed)
    window=freeze['unit']
    cid,start,end=(window[k]for k in ('club_id','start','end_exclusive'))
    window_review=None
    if (investigation or {}).get('window_evidence'):
        from .historical_national_window import WindowReview
        window_review=WindowReview(db,investigation['window_evidence'],start,end,panels)
    people=sorted(set(map(int,freeze['player_ids'])))
    coverage=dict(version=nt.VERSION,limited=[],excluded=[],investigations=[],empty_proof=False)
    coverage.update(dispositions=[],interval_review=[],player_search=[],holds=(investigation or {}).get('holds',[]))
    if not people:raise ValueError('EMPTY_POPULATION')
    from ops.cloud import historical_scope_policy as policy
    refs_v4=(investigation or {}).get('scope_reviews',[])
    unit=freeze.get('unit_key','').replace(':H','-H')
    if refs_v4 and unit!=investigation.get('unit'):raise ValueError('REVIEW_UNIT')
    scoped=policy.reviews(refs_v4,unit,people)
    coverage.update(youth_gaps=[],friendly_reviews=[])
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
    aliases=nt.calendar_aliases(db,start,end)
    paired={**aliases,**{v:k for k,v in aliases.items()}}
    canonical_days={m:d for m,d in db.execute(
        'SELECT match_id,madrid_date FROM international_matches WHERE madrid_date>=? AND madrid_date<?',
        (start,end)) if m in paired}
    facts={}
    limited={}
    careers={}
    from squad_pipeline.core import ROOT
    for mid,pid,team,status,minutes,day,scope in db.execute(f"""SELECT a.match_id,a.player_id,a.represented_team_key,
        a.participation_status,a.minutes,m.madrid_date,a.evidence_scope FROM international_appearances a
        JOIN international_matches m USING(match_id) WHERE player_id IN ({keys})
        AND m.madrid_date>=? AND m.madrid_date<? ORDER BY 1,2""",[*people,start,end]):
        if mid in aliases:
            day=canonical_days[aliases[mid]]
        facts[mid,pid]=[team,status,minutes,day,scope]
        if scope=='PLAYER_EVENT_TIMELINE':
            meta=db.execute('SELECT metadata_json FROM international_appearances WHERE match_id=? AND player_id=?',(mid,pid)).fetchone()
            proof=json.loads(meta[0] or '{}').get('source',{})
            spec=proof.get('career_spec')
            if spec:
                try:
                    asset=local_path(ROOT/proof['asset'])
                    events,held=nt.career(dict(spec,raw=asset.read_bytes(),asset=proof['asset'],source=proof))
                    event,=[e for e in events if e['day']==day]
                    row=db.execute("""SELECT h.display_name,a.display_name,m.score,m.kickoff_utc,t.display_name,i.provider_match_id
                        FROM international_matches m JOIN football_teams h ON m.home_team_key=h.team_key
                        JOIN football_teams a ON a.team_key=m.away_team_key JOIN football_teams t ON t.team_key=?
                        JOIN international_match_provider_ids i ON i.match_id=m.match_id
                        WHERE m.match_id=? AND i.provider=?""",(team,mid,event['provider'])).fetchone()
                    if (held or not row or list(row)!=[*event['teams'],event['score'],event['kickoff'],spec['team'],event['native']]
                        or status!=event['role'] or minutes!=event['minutes'] or int(spec['player'])!=pid
                        or proof['sha256']!=spec['extract'] or not db.execute("""SELECT 1 FROM verified_identity_links
                        WHERE player_id=? AND provider='FotMob' AND provider_player_id=?""",(pid,spec['provider_id'])).fetchone()):
                        raise ValueError('CAREER_BINDING')
                    if spec['start']<=start and spec['end_exclusive']>=end:
                        careers[pid,team]=[spec['extract'],sorted(x['day'] for x in events if start<=x['day']<end)]
                except (OSError,ValueError,KeyError,TypeError,IndexError) as exc:
                    conflicts.append(['CAREER_REPLAY',pid,mid,str(exc)[:80]])
        if scope=='OFFICIAL_PLAYER_HISTORY':
            try:
                meta=db.execute('SELECT metadata_json FROM international_appearances WHERE match_id=? AND player_id=?',(mid,pid)).fetchone()
                proof=json.loads(meta[0])['source']
                item=proof['profile']
                path=local_path(ROOT/item['asset'])
                replay_item=dict(item,raw=path.read_bytes())
                person,events=nt.profile(replay_item)
                nt.profile_identity(db,replay_item,person)
                event,=[x for x in events if x['day']==day]
                row=db.execute("""SELECT t.level,t.display_name,m.score,m.competition_key,h.display_name,a.display_name
                     FROM international_matches m JOIN football_teams t ON t.team_key=?
                     JOIN football_teams h ON h.team_key=m.home_team_key JOIN football_teams a ON a.team_key=m.away_team_key
                     WHERE m.match_id=?""",(team,mid)).fetchone()
                if (not row or list(row)!=[event['level'],event['teams'][event['side']],event['score'],event['competition'],*event['teams']]
                      or int(item['player'])!=pid or event['role']!=status or minutes!=event['minutes']
                      or item['start']>start or item['end_exclusive']<end):
                    raise ValueError('PROFILE_FACT_MISMATCH')
                limited[pid,team,day]=item['source']['sha256']
                coverage['limited'].append([pid,team,day,nt.classify(row[0],True,False,1,False,False),item['source']['sha256']])
            except (KeyError,TypeError,OSError,ValueError) as exc:
                conflicts.append(['PROFILE_REPLAY',pid,mid,str(exc)[:100]])
        if not any(lo<=day<hi for lo,hi,*_ in links[pid,team]):
            links[pid,team].append([day,(date.fromisoformat(day)+timedelta(days=1)).isoformat(),mid,None,'OBSERVATION_ONLY'])
            if not investigation and (pid,team,day) not in limited:open_items.append(['VERIFY_TEAM_INTERVAL',pid,team,day])
    for pid in people:
        if not db.execute("SELECT 1 FROM verified_identity_links WHERE player_id=? AND provider_player_id IS NOT NULL",(pid,)).fetchone():
            open_items.append(['IDENTITY_EVIDENCE',pid])
    directory_path=(investigation or {}).get('players')
    profiles={}
    if directory_path:
        path=local_path(directory_path)
        if sha(path)!=investigation['sha256']:raise ValueError('DIRECTORY_CHANGED')
        profiles=json.loads(path.read_bytes())
    opportunities=[]
    if (investigation or {}).get('calendar'):
        from squad_pipeline.reconstruction.calendar import fifa_windows
        from datetime import timezone
        archive=local_path(investigation['calendar'])
        try:
            observed=datetime.fromtimestamp(archive.stat().st_mtime,timezone.utc).isoformat()
            windows=fifa_windows(archive.read_bytes(),'https://inside.fifa.com/tournament-organisation/international-match-calendars',
                         observed,start,(date.fromisoformat(end)-timedelta(days=1)).isoformat())
            opportunities=sorted({(v.start,v.end) for v in windows})
            coverage['r5']=dict(sha256=sha(archive),windows=[list(x) for x in opportunities])
        except ValueError as exc:open_items.append(['R5_WINDOW_EVIDENCE',str(exc)[:100]])
    senior={r[0] for r in db.execute("SELECT team_key FROM football_teams WHERE level='SENIOR' AND team_type='NATIONAL'")}
    youth_teams={r[0] for r in db.execute("SELECT team_key,level FROM football_teams WHERE team_type='NATIONAL'")
                 if policy.youth_level(r[1])}
    for issue in coverage['holds']:
        if issue['resolution']!='OPEN':continue
        if issue['severity']=='CONFLICT':conflicts.append(['OBSERVATION_CONFLICT',issue['issue_id']])
        elif (policy.youth_level(issue.get('level')) and issue['severity'] in ('IDENTITY','REVIEW')
              and 'CONFLICT' not in issue['reason'] and 'MISMATCH' not in issue['reason']):
            coverage['youth_gaps'].append(['SUPPLEMENTARY_OBSERVATION',issue['issue_id']])
        elif issue['severity'] in ('IDENTITY','REVIEW'):open_items.append(['OBSERVATION_REVIEW',issue['issue_id']])
    for pid in people:
        periods=[(lo,hi) for (person,team),timeframes in links.items() if person==pid
                 for lo,hi,eid,token,level in timeframes if token and level=='SENIOR']
        gaps=nt.uncovered(start,end,periods)
        if not gaps:continue
        teams={team for p,team in links if p==pid and team in senior}
        known={v[3] for (_,p),v in facts.items() if p==pid and v[0] in senior}
        searches=[]
        for team in sorted(teams):
            matches=list(db.execute("""SELECT match_id,madrid_date FROM international_matches
                WHERE ? IN (home_team_key,away_team_key) AND madrid_date>=? AND madrid_date<? ORDER BY madrid_date,match_id""",
                (team,start,end)))
            # A positive selection or a peer at the same competition window
            # triggers review, never a synthetic negative appearance.
            for mid,d in matches:
                if (mid,pid) in facts:continue
                nearby=any(abs((date.fromisoformat(d)-date.fromisoformat(v)).days)<=14 for v in known)
                if not nearby:continue
                if nt.opportunity_gaps([d],[(lo,hi) for lo,hi,*_ in links[pid,team]]):
                    links[pid,team].append([d,(date.fromisoformat(d)+timedelta(days=1)).isoformat(),mid,None,'OPPORTUNITY_ONLY'])
                    searches.append([mid,d])
        conclusion=None
        if not teams and investigation:
            record=nt.survey(db,pid,profiles.get(str(pid)),start,end)
            alternate=investigation.get('surveys',{}).get(str(pid))
            if alternate and not (record or {}).get('reviewed_empty'):
                bounded=nt.targeted_survey(db,alternate,pid,window,opportunities)
                if record:bounded['provider_review']=record
                record=bounded
            youth=[x for x in coverage['limited'] if x[0]==pid]
            history=list(db.execute("""SELECT DISTINCT t.team_key FROM football_teams t JOIN international_appearances a
                 ON t.team_key=a.represented_team_key JOIN international_matches m USING(match_id)
                 WHERE a.player_id=? AND t.level='SENIOR' AND m.madrid_date<?""",(pid,end)))
            review=scoped.get((pid,None))
            youth_links=sorted(t for p,t in links if p==pid and t in youth_teams)
            marker=None
            if review:
                name=db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()
                if name and policy.youth_review(review,name[0],start,end):marker=review['sha256']
                else:conflicts.append(['YOUTH_REVIEW_BINDING',pid])
            level_proofs=[]
            signal=policy.senior_signal(record,start,end,db=db,levels=scoped,proofs=level_proofs)
            if level_proofs:
                coverage.setdefault('team_levels',[]).extend(level_proofs)
            if history or signal:
                if signal and record.get('provider_review'):
                    record.update(reviewed_empty=False,reason='SENIOR_SIGNAL_REVIEW')
                conclusion=None
            elif record and record.get('reviewed_empty') and not level_proofs:
                conclusion='NO_RECORD_FOUND'
            elif youth or youth_links or marker or level_proofs or any(
                    nt.management(db,cid,pid,d,dossiers,registrations)['cohort']=='YOUTH'
                    for d in freeze.get('players',{}).get(str(pid),{}).get('observed_dates',[]) if start<=d<end):
                conclusion='SUPPLEMENTARY_OBSERVATION' if not youth else policy.PARTIAL
                coverage['youth_gaps'].append(['PLAYER_HISTORY_REQUIRED',pid,conclusion,marker,youth_links])
            if (not conclusion and window_review and opportunities
                    and not any(person==pid and fact[0] in senior for (_,person),fact in facts.items())):
                proof=window_review.investigate(pid,record,profiles.get(str(pid)),[x[0] for x in history],cid)
                if proof:
                    coverage.setdefault('window_searches',[]).append(proof)
                    conclusion='SUPPLEMENTARY_OBSERVATION' if proof.get('listings') else 'NO_RECORD_FOUND'
            coverage['player_search'].append([pid,conclusion or 'UNINVESTIGATED',record,sorted(x[0] for x in history)])
        # An exclusion must survive all management event boundaries, including early returns.
        for lo,hi in gaps:
            dates={lo}
            for event in db.execute("""SELECT effective_from,end_exclusive,observed_on FROM club_management_events
                                     WHERE player_id=? AND verification_status='VERIFIED'""",(pid,)):
                dates.update(v[:10] for v in event if v and lo<=v[:10]<hi)
            proof=[nt.management(db,cid,pid,d,dossiers,registrations) for d in sorted(dates)]
            if any(x.get('status')=='LOAN_CONFLICT' for x in proof):
                conflicts.append(['LOAN_CONFLICT',pid,lo,hi])
            if all(x['cohort']=='EXCLUDED' and x.get('sources') and x.get('effective_from')
                   and x.get('date_precision')=='DAY' for x in proof) and not any(
                       p==pid and lo<=value[3]<hi for (_,p),value in facts.items()):
                coverage['excluded'].append([pid,lo,hi,'NOT_APPLICABLE',digest(proof)])
                continue
            if not investigation:
                open_items.append(['AFFILIATION_OR_EXCLUSION',pid,lo,hi])
                continue
            coverage['interval_review'].append([pid,lo,hi,conclusion or ('MATCHDAY_SCOPE' if teams else 'UNINVESTIGATED'),
                [x for x in searches if lo<=x[1]<hi]])
        if investigation and not teams and not conclusion and nt.uncovered(start,end,[(x[1],x[2]) for x in coverage['excluded'] if x[0]==pid]):
            open_items.append(['PLAYER_HISTORY_REQUIRED',pid])
    membership=[]
    calendar=[]
    callups=[]
    appearances=[]
    for team in sorted({k[1]for k in links}):
        matches=list(db.execute("""SELECT match_id,madrid_date,home_team_key,away_team_key,match_state,competition_key
               FROM international_matches WHERE ? IN (home_team_key,away_team_key) AND madrid_date>=? AND madrid_date<?
               ORDER BY madrid_date,match_id""",(team,start,end)))
        mids={row[0] for row in matches}
        displaced={m for m in mids if aliases.get(m) in mids}
        if displaced:
            coverage.setdefault('calendar_aliases',{})[team]=[[m,aliases[m]] for m in sorted(displaced)]
        ref=(refs or {}).get(team)
        failed=(investigation or {}).get('alternatives',{}).get(team,[])
        if failed:coverage.setdefault('directory_checks',{})[team]=[[x['sha256'],message] for x,message in failed]
        first_open=len(open_items)
        if all((pid,team,lo) in limited and level=='OBSERVATION_ONLY'
               for (pid,t),periods in links.items() if t==team for lo,hi,eid,token,level in periods):
            ref=None
        elif not ref:open_items.append(['INDEPENDENT_TEAM_CALENDAR',team])
        else:
            try:
                external=directory(db,team,window,ref)
                evidence=ref.get('clock_evidence',{})
                if evidence.get('clocks') or evidence.get('boundary'):
                    # Retain the actual ordered reports and boundary decisions in the receipt.
                    papers={u:r['sha256'] for group in ('boundary','clocks')
                            for u,r in evidence.get(group,{}).items()}
                    coverage.setdefault('calendar_corroboration',{})[team]=digest([
                        papers,{u:evidence['reports'][u]['sha256'] for u in papers},
                        {mid:evidence['ordered'][mid]['sha256'] for mid in external if mid in evidence['ordered']}])
                if ref.get('tournaments'):
                    # Every independently read results feed affects the stable fingerprint.
                    coverage.setdefault('calendar_sources',{})[team]={
                        k:v['sha256']for k,v in dict(ref['tournaments'],results=ref['results']).items()}
                coverage['investigations'].append([team,ref['sha256'],nt.classify('SENIOR',True,True,len(external),False,False)])
                delta=differences(external,[x[0]for x in matches if x[0] not in displaced])
                if any(delta.values()):open_items.append(['CALENDAR_DIFFERENCE',team,delta])
            except (ValueError,KeyError,TypeError,FileNotFoundError) as exc:
                open_items.append(['INDEPENDENT_TEAM_CALENDAR',team,str(exc)[:100]])
        subjects=sorted({p for p,t in links if t==team})
        if (len(open_items)>first_open and open_items[-1][0]=='INDEPENDENT_TEAM_CALENDAR'
            and subjects and all((p,team) in careers and careers[p,team][1]==sorted(
                v[3] for (m,i),v in facts.items() if i==p and v[0]==team and v[2] is not None and v[2]>0)
                for p in subjects) and not any('UNBOUND_' in reason or 'CONFLICT' in reason for _,reason in failed)
            and (len(open_items[-1])==2 or open_items[-1][2] in ('PAGE_END_UNPROVEN','WINDOW_NOT_COVERED'))):
            open_items.pop()
            coverage['investigations'].append([team,digest([[p,careers[p,team]] for p in subjects]),
                                              nt.classify('SENIOR',True,False,len(subjects),False,False)])
        if (len(open_items)>first_open and open_items[-1][0]=='INDEPENDENT_TEAM_CALENDAR'
                and team in senior and opportunities and matches and not failed
                and (len(open_items[-1])==2 or open_items[-1][2] in ('PAGE_END_UNPROVEN','WINDOW_NOT_COVERED'))):
            # Alternate policy path. Each official window must be investigated.
            # A directory with an actual discrepancy cannot be waived this way.
            confirmed={mid for (mid,pid),fact in facts.items() if fact[0]==team and fact[2] is not None}
            checked=[(mid,d) for mid,d,*_ in matches if mid in confirmed]
            if len(checked)==len(matches) and all(any(lo<=d<hi for mid,d in checked) for lo,hi in opportunities):
                open_items.pop()
                coverage['investigations'].append([team,digest(checked),nt.classify('SENIOR',True,False,len(checked),False,False)])
        if investigation and team in youth_teams and len(open_items)>first_open:
            gaps=open_items[first_open:]
            if all(g[0]=='INDEPENDENT_TEAM_CALENDAR' and
                   (len(g)==2 or g[2] in ('PAGE_END_UNPROVEN','WINDOW_NOT_COVERED')) for g in gaps):
                coverage['youth_gaps'].extend(gaps)
                del open_items[first_open:]
        for mid,day,home,away,state,competition in matches:
            if mid in displaced:
                day=canonical_days[aliases[mid]]
            else:
                calendar.append([team,mid,day,home,away,state,competition,ref and ref['sha256']])
            if state=='INTERRUPTED' and competition:
                from .historical_interrupted import replay
                try:
                    review=replay(db,mid,(investigation or {}).get('window_evidence',{}))
                    coverage.setdefault('interruptions',[]).append([mid,review])
                except (ValueError,KeyError,TypeError,OSError,IndexError) as exc:
                    open_items.append(['MATCH_SCOPE',mid,str(exc)[:100]])
            elif state not in ('COMPLETED','FINISHED') or not competition:open_items.append(['MATCH_SCOPE',mid])
            for (pid,affiliation),periods in sorted(links.items()):
                if team!=affiliation or not any(lo<=day<hi for lo,hi,*_ in periods):continue
                # The directory counts the occurrence once. Validate each original
                # assertion under its own id, including overlapping observations.
                if (mid,pid) not in facts and (mid in displaced or (paired.get(mid),pid) in facts):
                    continue
                key=[pid,team,mid,day]
                decision=nt.management(db,cid,pid,day,dossiers,registrations)
                cohort=decision['cohort']
                if decision.get('status')=='RESERVE_ON_DAY':
                    from .historical_club_bulletin import reserve_entry
                    try:
                        evidence=investigation['window_evidence']
                        reviewed=reserve_entry(db,cid,pid,profiles[str(pid)],evidence['reserves'][mid],
                                               mid,evidence['ordered'][mid])
                        if decision['sources']!=[reviewed]:raise ValueError('RESERVE_MISMATCH')
                        coverage.setdefault('reserve_days',[]).append(reviewed)
                    except (KeyError,TypeError,ValueError,IndexError,OSError) as exc:
                        conflicts.append(['RESERVE_REPLAY',key,str(exc)[:80]])
                membership.append([key,cohort,digest(decision),periods])
                fact=facts.get((mid,pid))
                level=db.execute('SELECT level FROM football_teams WHERE team_key=?',(team,)).fetchone()[0]
                category=nt.load_class(level,cohort,fact[2] if fact else None)
                if fact:coverage['dispositions'].append([mid,pid,category,fact[2],cohort])
                if decision.get('status')=='LOAN_CONFLICT':conflicts.append(['LOAN_CONFLICT',key])
                if cohort=='EXCLUDED' or (cohort=='YOUTH' and not fact):
                    exclusions.append([key,cohort,digest(decision)])
                    continue
                if state=='INTERRUPTED' and not fact:
                    open_items.append(['CALLUP_OR_COMPLETE_SHEET',key])
                    continue
                if not fact and investigation and team in youth_teams:
                    coverage['youth_gaps'].append(['CALLUP_OR_COMPLETE_SHEET',key])
                    continue
                if cohort!='FIRST_TEAM' and category!='SUPPLEMENTARY_OBSERVATION':open_items.append(['MANAGEMENT_INTERVAL',key])
                if not fact:
                    review=scoped.get((pid,mid))
                    if review and team in senior and cohort=='FIRST_TEAM':
                        try:
                            record=policy.friendly_review(db,review,key)
                        except (ValueError,KeyError,TypeError,AttributeError) as exc:
                            conflicts.append(['FRIENDLY_REVIEW',key,str(exc)[:80]])
                        else:
                            coverage['friendly_reviews'].append(record)
                            continue
                    if panels and level=='SENIOR' and cohort=='FIRST_TEAM':
                        reviewed=panels.review(key)
                        if reviewed:
                            coverage.setdefault('replayed_sheets',[]).append(reviewed)
                            continue
                        if secondary:
                            review=secondary.investigate(key,panels.entries[mid,team])
                            if review:
                                coverage.setdefault('independent_sheets',[]).append(review)
                                continue
                        if window_review:
                            from .historical_national_checks import competition_scope
                            review=competition_scope(window_review,cid,key,competition,panels.entries[mid,team])
                            if review:
                                coverage.setdefault('competition_scope',[]).append(review)
                                continue
                            review=window_review.review_fixture(key,panels.entries[mid,team])
                            if review:
                                coverage.setdefault('calendar_sheets',[]).append(review)
                                continue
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
                    old_link = False
                    if obj.get('match_id',mid) != mid:
                        if registry is None:
                            registry = {}
                            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='historical_workload_state'").fetchone():
                                row = db.execute("SELECT value FROM historical_workload_state WHERE name='event-registry'").fetchone()
                                if row:
                                    registry = json.loads(row[0])
                        old_link = archived_claim(registry,obj.get('match_id'),mid,pid,eid,claim)
                    agreement = claim_status(obj,mid,pid,team,fact[1],fact[2],old_link=old_link)
                    if agreement == 'CONFLICT':
                        conflicts.append(['CLAIM_DIFFERENCE',key,eid])
                        continue
                    if agreement == 'INCOMPLETE':
                        continue
                    if (obj.get('minutes') is None and (fact[2] is not None or category!='SUPPLEMENTARY_OBSERVATION')) or obj.get('participation_status')!=fact[1]:continue
                    if fact[2]==0 and fact[1]=='SUBSTITUTE_USED':
                        proof=json.loads(obj.get('metadata_json') or '{}').get('source',{})
                        if proof.get('sha256')!=token or not nt.zero_entry(fact[1],fact[2],proof):continue
                    sources.setdefault(token,[eid,url,token,digest(obj)])
                if (fact[2] is None and category!='SUPPLEMENTARY_OBSERVATION') or not sources or (fact[2]==0 and fact[1] not in ('UNUSED_SUBSTITUTE','NOT_IN_MATCHDAY_SQUAD','SUBSTITUTE_USED')):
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
    if investigation and not all(sets.values()) and not open_items and not conflicts:
        coverage['empty_proof']=bool(coverage['excluded'] or coverage['investigations'] or coverage['player_search'] or exclusions
                                     or coverage['friendly_reviews'] or coverage['youth_gaps'])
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
    ex=audit.get('execution')
    if not ex:raise ValueError('UNPROVEN_EMPTY_AUDIT')
    if ex:
        m=audit['metrics']
        if (execution(audit,ex['players'],ex['matches'],ex['players'],ex['matches'],ex['windows'],freeze,dependency)!=ex
            or any(m.get(k)!=0 for k in ('conflicts','source_work_required','unperformed_paths','human_pending','pending','accepted_challenges','final_gap_count'))
            or m.get('resolved')!=len(resolutions) or len(resolutions)!=m.get('r4_triggers')
            or any(x['state'] in ('CONFLICT','INSUFFICIENT_COVERAGE') or x.get('challenge') for x in audit['final_opportunities'])):
            raise ValueError('AUDIT_NOT_CLOSED')
    if (audit['stages']!=stages or any(r['state']!='RESOLVED' or r.get('next_retry_on')
            for r in resolutions) or audit.get('final_gaps') or any(audit['metrics'].get(k) for k in
            ('conflicts','source_work_required','unperformed_paths','human_pending','pending','accepted_challenges'))):
        raise ValueError('UNSTABLE_REVIEW')
    return dict(dependency=dependency,freeze=freeze,review=digest(audit),resolutions=digest(resolutions))


def execution(audit,population,fixtures,observed,evaluated,windows,freeze,dependency):
    players=sorted(set(map(str,population)))
    matches=sorted(set(fixtures))
    if (not players or not matches or not windows or set(map(str,observed))!=set(players)
        or set(evaluated)!=set(matches) or not dependency or not freeze):
        raise ValueError('UNREVIEWED_POPULATION')
    def assessed(rows):
        return sorted([x['domain'],x['player'],x['canonical'],x['team']] for x in rows)
    initial=assessed(audit['opportunities'])
    final=assessed(audit['final_opportunities'])
    if (not initial or initial!=final or len(initial)!=audit['metrics']['opportunities']
        or len(initial)!=len(set(map(tuple,initial))) or any(str(x[1]) not in players for x in initial)
        or any(x[0]=='CLUB' and x[2] not in matches for x in initial)):
        raise ValueError('AUDIT_EVALUATION_MISMATCH')
    return dict(players=players,matches=matches,windows=windows,opportunities=digest(initial),
                output=digest({k:v for k,v in audit.items() if k!='execution'}),freeze=freeze,dependency=dependency)


def next_review(before,after,seen,round_number):
    if before==after:return 'UNCHANGED'
    if after in seen:return 'REPEATED'
    return 'CHECKPOINT' if round_number>=3 else 'RECOMPILE'


def adopt(candidate,copy,expected,decisions):
    """Restrict audit mutations to adjudicated national rows and their exact evidence."""
    import sqlite3
    from contextlib import closing
    if sha(candidate)!=expected:raise ValueError('STALE_INPUT')
    approved={}
    for item in decisions:
        change=item.get('result',{})
        if change.get('state') not in ('RECORDED_NEW','SUPPLEMENTED_UNKNOWN'):continue
        domain,mid,pid=item['key']
        if (domain!='NATIONAL' or item['repeat']['state']!='UNCHANGED_ACCEPTED' or
            (change.get('before') or {}).get('minutes') is not None or change['after']['minutes'] is None):
            raise ValueError('NON_ADDITIVE_AUDIT')
        approved[mid,pid]=(change,item['source_sha256'])
    if not approved:raise ValueError('NO_ADJUDICATED_ROWS')
    with closing(sqlite3.connect(candidate)) as db,db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('ATTACH DATABASE ? AS checked',(str(copy),))
        db.execute('BEGIN IMMEDIATE')
        for key,(change,token) in approved.items():
            where=' WHERE match_id=? AND player_id=?'
            prior=db.execute('SELECT * FROM main.international_appearances'+where,key).fetchone()
            observed=db.execute('SELECT * FROM checked.international_appearances'+where,key).fetchone()
            if (dict(prior) if prior else None)!=change.get('before') or dict(observed)!=change['after']:
                raise ValueError('ROW_BINDING')
            claims=list(db.execute("""SELECT e.* FROM checked.international_fact_evidence e
                JOIN checked.persistent_source_evidence s USING(evidence_id) WHERE match_id=? AND player_id=?
                AND accepted=1 AND s.body_sha256=?""",(*key,token)))
            if not claims:raise ValueError('MISSING_FACT_PROVENANCE')
            for claim in claims:
                db.execute("""INSERT OR IGNORE INTO main.persistent_source_evidence
                    SELECT * FROM checked.persistent_source_evidence WHERE evidence_id=?""",(claim['evidence_id'],))
                if not db.execute('SELECT 1 FROM main.persistent_source_evidence WHERE evidence_id=? AND body_sha256=?',
                                  (claim['evidence_id'],token)).fetchone():raise ValueError('EVIDENCE_COLLISION')
            if prior:
                columns=[k for k in observed.keys() if k not in ('match_id','player_id')]
                db.execute('UPDATE main.international_appearances SET '+','.join(k+'=?' for k in columns)+where,
                           [*(observed[k] for k in columns),*key])
            else:db.execute('INSERT INTO main.international_appearances SELECT * FROM checked.international_appearances'+where,key)
            for claim in claims:
                db.execute('INSERT OR IGNORE INTO main.international_fact_evidence VALUES(?,?,?,?,?,?,?)',tuple(claim))
            if dict(db.execute('SELECT * FROM main.international_appearances'+where,key).fetchone())!=change['after']:
                raise ValueError('AUDIT_ADOPTION_DIFF')
        if db.execute('PRAGMA main.foreign_key_check').fetchone():raise ValueError('AUDIT_FOREIGN_KEYS')
    return len(approved)


def panel_receipt(sheets,initial,final,national):
    """All selected players have at least ten starters as peers. Check both R4 passes."""
    roster={(mid,str(pid)) for mid,players in sheets.items() for pid in players}
    def observed(rows):
        return {(r['canonical'],str(r['player'])) for r in rows if r['domain']=='CLUB'}
    if not roster or roster-observed(initial) or roster-observed(final):raise ValueError('FROZEN_EVALUATION_GAP')
    return dict(club_rows=len(roster),club_sha256=digest(sorted(roster)),
                national_rows=len(national),national_sha256=digest(sorted(national)))
