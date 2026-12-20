"""Reconcile a whole original club panel. No player matching by proximity."""
import json,re
from datetime import datetime
from ops.cloud.historical_match_report import require,only,normalized,Hold
from squad_pipeline.live_parse import finish
from squad_pipeline.canonical_fixture import score_fields


def result(row,kickoff,score):
    left=datetime.fromisoformat(row['kickoff'].replace('Z','+00:00'))
    right=datetime.fromisoformat(kickoff.removeprefix('$D').replace('Z','+00:00'))
    require(left.tzinfo and right.tzinfo and left==right and row['match_state']=='COMPLETED','OFFICIAL_TIME')
    require(list(score_fields(row['result']).values())==score,'OFFICIAL_RESULT')


def lineup(rows):
    values={json.dumps(v,sort_keys=True):v for v in rows}
    return only(values.values(),'DISTINCT_PANELS')


def dfl_payload(text,native):
    obj=json.loads(only(re.findall(r'<script\b(?=[^>]*\bid="ng-state")[^>]*>(.*?)</script>',text,re.S),'DFL_STATE'))
    blocks=[x['b'] for x in obj.values() if isinstance(x,dict) and isinstance(x.get('b'),dict)]
    match=lineup(b[native] for b in blocks if isinstance(b.get(native),dict) and b[native].get('matchId')==native)
    panel=lineup(b for b in blocks if all(isinstance(b.get(k),dict) and 'startingEleven' in b[k] for k in ('home','away')))
    return match,panel


def dfl(match,panel,source,row,club,side):
    native=source['provider_match_id']
    require(match['matchId']==native==match['dflDatalibraryMatchId'] and match['matchStatus']=='FINAL_WHISTLE'
            and match['matchDateFixed'] and match['dflDatalibraryCompetitionId']=='DFL-COM-000001','DFL_EVENT')
    if source.get('via')=='REGISTERED_EVENT':
        require(all(match['teams'][s]['dflDatalibraryClubId']==source['declared'][s] for s in ('home','away'))
                and club==9823 and match['teams'][side]['dflDatalibraryClubId']=='DFL-CLU-00000G','DFL_TEAM')
    result(row,match['plannedKickOff'],[match['score'][k]['fulltime'] for k in ('home','away')])
    entries=sorted(match['liveBlogEntries'].values(),key=lambda r:r['order'])
    require(any(r['entryType']=='finalWhistle' for r in entries),'DFL_CLOCK_END')
    ledgers={}
    ids=set()
    for key in ('home','away'):
        ps=[]
        events=[]
        pitch=set()
        team=match['teams'][key]['dflDatalibraryClubId']
        for group,role in [('startingEleven','starters'),('bench','bench')]:
            for p in panel[key][group]['persons']:
                pid=p['dflDatalibraryObjectId']
                require(pid and pid not in ids and team.lower() in p['imageUrl'].lower(),'DFL_SIDE_OR_ID')
                ids.add(pid)
                if role=='starters':pitch.add(pid)
                ps.append(dict(provider_key=pid,name=p['name'],shirt=p['shirtNumber'],role=role))
        for e in entries:
            kind=e['entryType']
            if kind=='yellowCard':continue
            if kind not in ('sub','redCard','yellowRedCard'):
                require('card' not in kind.lower() and not kind.lower().startswith('sub'),'DFL_UNHANDLED_EVENT')
                continue
            require(e.get('side') in ('home','away'),'DFL_EVENT_SIDE')
            if e['side']!=key:continue
            require(not e.get('hidden') and e.get('matchSection') in ('FIRST_HALF','SECOND_HALF','HALF_TIME','HALFTIME','HALF'),'DFL_PHASE')
            minute=e['playtime']['minute']
            added=e['playtime'].get('injuryTime',0)
            require(e['matchSection'] not in ('HALF','HALFTIME','HALF_TIME') or minute==45,'DFL_HALF_TIME')
            require(type(minute)==int and 0<=minute<=90 and type(added)==int and added>=0,'DFL_CLOCK')
            c=dict(base=minute,added=added)
            detail=e['detail']
            if kind=='sub':
                on,off=(detail[x]['dflDatalibraryObjectId'] for x in ('in','out'))
                require(off in pitch and on not in pitch,'DFL_CHANGE')
                pitch.remove(off)
                pitch.add(on)
                events.append(dict(type='sub',provider_key=on,out_key=off,clock=c))
            else:
                sent=detail['person']['dflDatalibraryObjectId']
                require(sent in pitch,'DFL_DISMISSAL')
                pitch.remove(sent)
                events.append(dict(type='red',provider_key=sent,clock=c))
        require(0<sum(e['type']=='sub' for e in events)<=5,'DFL_SUBSTITUTIONS_REQUIRED')
        sheet=finish(ps,events,source,club if key==side else None,'BUNDESLIGA')
        loss=sum(90-e['clock']['base'] for e in events if e['type']=='red')
        require(not sheet['issues'] and sum(p['derived_minutes'] for p in ps)==990-loss,'DFL_TOTAL')
        ledgers[key]=sheet
    return ledgers[side]


def paris(match,source,row,club,side):
    require(match['id']==source['provider_match_id'] and match['matchStatus']=='Played'
            and match['currentPeriod']['state']=='fullTime' and match['currentPeriod']['baseTime']==90
            and match['lineupStatus']['available'] is True and match['lineupStatus']['show'] is True,'PSG_SCOPE')
    teams=match['teams']
    scores=[teams[k]['scores'] for k in ('home','away')]
    require(not any(s.get('total_penalties') for s in scores),'PSG_SHOOTOUT_REVIEW')
    result(row,match['matchStartDateTime'],[s['total_regular'] for s in scores])
    own=teams[side]
    if source.get('declared') is not None:
        require(source['declared'].get('match')==match['id'] and
                source['declared'].get('team')==own['id'],'PSG_NATIVE_SIDE')
    require(club==9847 and own['Gender']=='Male' and own['Local_section']=='Pros'
            and own['Name_official']=='Paris Saint-Germain' and own['id']!=teams['away' if side=='home' else 'home']['id'],'PSG_SIDE')
    require(all(c['type']=='YC' for c in own['cards']),'PSG_CARD_REVIEW')
    players=[]
    ends={'in':set(),'out':set()}
    for p in own['players']:
        pid=p['id']
        name=' '.join(str(p.get(k) or '') for k in ('firstName','lastName')).strip()
        require(pid and name and '$' not in name,'PSG_NAME')
        bench=p['position']=='Substitute'
        stats=p['stat']
        started=[s['value'] for s in stats if s['type']=='gameStarted']
        require(started==([] if bench else ['1']),'PSG_START')
        sub=p.get('substitution')
        if isinstance(sub,dict):
            kind=sub['type']
            require(kind in ends and sub['contestantId']==own['id'] and sub['periodId'] in (1,2)
                    and sub['playerOnId' if kind=='in' else 'playerOffId']==pid,'PSG_ENDPOINT')
            ends[kind].add((sub['playerOnId'],sub['playerOffId'],sub['timeMin'],sub['timeMinSec']))
        else:require(sub in (None,'$undefined'),'PSG_SUB_FORMAT')
        played=[int(s['value']) for s in stats if s['type']=='minsPlayed']
        used=isinstance(sub,dict) and sub['type']=='in'
        require(not used or bench,'PSG_STARTER_IN')
        status='STARTER' if not bench else 'SUBSTITUTE_USED' if used else 'UNUSED_SUBSTITUTE'
        if status=='UNUSED_SUBSTITUTE':
            require(not isinstance(sub,dict) and not played and stats and all(s['type']=='formationPlace'
                    and str(s['value'])=='0' for s in stats),'PSG_UNRESOLVED_BENCH')
        else:
            require(len(played)==1 and 0<=played[0]<=90,'PSG_MINUTES')
            clock=min(sub['timeMin'],90) if isinstance(sub,dict) else 90
            expected=90-clock if used else clock
            require(clock>=0 and abs(played[0]-expected)<=1,'PSG_CLOCK_CONFLICT')
        aliases=[x for x in (p.get('knownName'),p.get('matchName')) if isinstance(x,str) and x and '$' not in x]
        players.append(dict(name=name,aliases=aliases,role='bench' if bench else 'starters',shirt=p.get('shirtNumber'),
            provider_key=pid,status=status,derived_minutes=played[0] if played else 0))
    require(ends['in']==ends['out'] and 0<len(ends['in'])<=5,'PSG_SUBS')
    require(len(players)>11 and sum(x['role']=='starters' for x in players)==11 and
            len({x['provider_key'] for x in players})==len(players),'PSG_PANEL')
    return dict(players=players,events=sorted(ends['in']),complete_squad=True,complete_events=True)


def bind_roster(db,mid,club,source,sheet):
    rows=list(db.execute("""SELECT o.player_id,o.role,o.source_name,o.shirt_number,a.sha256
        FROM squad_observations o LEFT JOIN raw_artifacts a ON a.artifact_id=o.artifact_id
        WHERE o.match_id=? AND o.club_id=?""",(mid,club)))
    if source.get('via')=='REGISTERED_EVENT':
        provider,native=source['provider'],source['provider_match_id']
        require(provider in ('BUNDESLIGA','PSG'),'UNSUPPORTED_EVENT')
        prefix='DFL' if provider=='BUNDESLIGA' else 'PSG'
        matches=list(db.execute("""SELECT match_id,provider_match_id FROM canonical_fixture_sources
            WHERE domain='CLUB' AND provider=? AND (provider_match_id=? OR match_id=?)""",(provider,native,mid)))
        require([(m,str(n)) for m,n in matches]==[(mid,str(native))],prefix+'_REGISTERED_ID')
        require(rows and all(x[4] for x in rows),prefix+'_ROSTER_REFERENCE')
        source['roster_sha256']=sorted({x[4] for x in rows})
    else:require(all(x[4]==source['sha256'] for x in rows),'ROSTER_ORIGIN')
    require(len(rows)==len(sheet['players']),'OFFICIAL_PANEL_SIZE')
    seen=set()
    for p in sheet['players']:
        names={normalized(x) for x in (p['name'],*p.get('aliases',[]))}
        pid,role,name,shirt,_=only((r for r in rows if r[1]==p['role'] and r[2] and normalized(r[2]) in names),
                                  'OFFICIAL_ROSTER_NAME')
        require(pid is not None and pid not in seen and (shirt in (None,'') or str(shirt)==str(p['shirt'])),'OFFICIAL_ROSTER_ID')
        seen.add(pid)
        if source['provider']=='PSG':
            links=list(db.execute("""SELECT player_id,provider_player_id FROM verified_identity_links
                WHERE provider='PSG_STATS_PERFORM' AND (player_id=? OR provider_player_id=?)""",(pid,p['provider_key'])))
            require(all(x[0]==pid and str(x[1])==str(p['provider_key']) for x in links),'PSG_PLAYER_CONFLICT')
        p['player_id']=pid


def replay(db,mid,club,source,text,row,side):
    from squad_pipeline.identity_sources import flight_objects
    from ops.cloud.historical_match_report import reconcile
    try:
        if source['provider']=='BUNDESLIGA':
            match,panel=dfl_payload(text,source['provider_match_id'])
            sheet=dfl(match,panel,source,row,club,side)
        else:
            data=only((v['initialMatchData'] for _,_,_,v in flight_objects(text)
                       if v.get('matchId')==source['provider_match_id'] and isinstance(v.get('initialMatchData'),dict)),'PSG_MATCH')
            sheet=paris(data,source,row,club,side)
        bind_roster(db,mid,club,source,sheet)
        source=dict(source,events=sheet['events'],complete_events=True,side=side,duration=90,
                    minute_convention=sheet.get('minute_convention','OFFICIAL_REPORTED'),
                    scope='EXISTING_IDENTITY_BOUND_ROWS_ONLY',roster_replayed=True)
    except Hold:raise
    except (KeyError,ValueError,AttributeError,IndexError,TypeError) as exc:
        raise Hold('OFFICIAL_REPLAY:'+str(exc)[:100]) from exc
    return reconcile(db,mid,club,sheet,source)
