"""Bind reviewed substitution and shootout events to retained match identities."""
import json
import re

from squad_pipeline.canonical_fixture import score_fields
from squad_pipeline.cloud.quality import sha
from squad_pipeline.identity_sources import flight_objects, next_data
from squad_pipeline.international_store import digest, encoded
from .historical_calendar_review import active_windows, capture, text
from .historical_integrity import refs
from .historical_panel_review import same_time
from .historical_workload.facts import require, unpack_sky


def pair(score):
    return list(score_fields(score).values())


def exit_minute(body, fixture, teams, side, name):
    header=unpack_sky(body)
    require(header['teams']==teams and header['score']==fixture['score'] and
            same_time(header['start'],fixture['kickoff_utc']),'EVENT_FIXTURE')
    pattern=(r"(?:^| )(\d{1,3})' Substitution Substitution, "+re.escape(teams[side])+
             r"\. ([^.]+) replaces "+re.escape(name)+r"\. sub-on: \2 sub-off: "+re.escape(name)+r"(?= |$)")
    hits=re.findall(pattern,text(body.decode()))
    require(len(hits)==1 and 0<int(hits[0][0])<=fixture['duration_minutes'],'EXIT_CLOCK')
    return int(hits[0][0])


def confirm_exit(db,review,body,views,active):
    unit,mid,p=review['unit'],review['match'],review['player']
    fixture=dict(db.execute('SELECT * FROM international_matches WHERE match_id=?',(mid,)).fetchone())
    old=dict(db.execute('SELECT * FROM international_appearances WHERE match_id=? AND player_id=?',(mid,p)).fetchone())
    require(digest([fixture,old])==review['before'] and fixture['match_state']=='COMPLETED' and
            old['participation_status']=='STARTER' and old['minutes'] is not None,'CLOCK_PREIMAGE')
    day=fixture['madrid_date']
    person=views[unit][p]
    lo,hi=active[unit]
    require(lo<=day<hi and [day,'N',mid,None,'STARTER'] in person['included'],'CLOCK_SCOPE')
    signal,=[x for x in person['clock_review'] if x['domain']=='N' and x['match']==mid]
    require(signal['reason']=='MATERIAL_MINUTE_SOURCE_CONFLICT' and not signal['accepted'],'CLOCK_SIGNAL')
    ids=[fixture[k+'_team_key'] for k in ('home','away')]
    teams=[db.execute('SELECT display_name FROM football_teams WHERE team_key=?',(key,)).fetchone()[0] for key in ids]
    name=db.execute('SELECT display_name FROM players WHERE player_id=?',(p,)).fetchone()[0]
    ref=review['source']
    require(ref['provider']=='Sky' and ref['url'].startswith('https://www.skysports.com/football/'),'CLOCK_SOURCE')
    n=exit_minute(body(ref),fixture,teams,ids.index(old['represented_team_key']),name)
    require(n==old['minutes'] and n==review['minutes'],'CLOCK_DISAGREES')
    return dict(signal=digest(signal),minutes=n,source=ref,day=day,role='STARTER',before=review['before'])


def outcome(score,pens,aggregate=None):
    for values in (score,pens,aggregate):
        if values is not None:
            require(len(values)==2 and all(type(n) is int and n>=0 for n in values),'SCORE_FIELDS')
    tied=aggregate if aggregate is not None else score
    require(tied[0]==tied[1] and pens[0]!=pens[1],'SHOOTOUT_RESULT')
    if aggregate is not None:
        require(all(a>=b for a,b in zip(aggregate,score)),'AGGREGATE')
    return dict(score=score,penalties=pens,aggregate=aggregate,minutes=0)


def read_score(row,src,body):
    provider=src['provider']
    native=str(src.get('provider_match_id'))
    stored=pair(row['result'])
    meta=json.loads(row['metadata_json'])
    if provider=='PSG':
        data,=[v['initialMatchData'] for _,_,_,v in flight_objects(body.decode())
               if v.get('matchId')==native and isinstance(v.get('initialMatchData'),dict)]
        require(data['id']==native and data['matchStatus']=='Played' and
                same_time(data['matchStartDateTime'].removeprefix('$D'),row['kickoff']),'SCORE_ID')
        from .historical_official_minutes import paris_scores
        regular,pens,total=paris_scores(data)
        require(pens and stored in (regular,total),'SCORE_PREIMAGE')
        agg=[data['teams'][k]['scores'].get('total_aggregate') for k in ('home','away')]
        return outcome(regular,pens,None if agg==[None,None] else agg)
    if provider=='FotMob':
        data=next_data(body.decode())
        header=data['header']
        status=header['status']
        require(str(data['general']['matchId'])==native and status['finished'] and
                same_time(status['utcTime'],row['kickoff']) and
                [int(t['id']) for t in header['teams']]==[row['home_id'],row['away_id']] and
                [t['score'] for t in header['teams']]==stored,'SCORE_HEADER')
        return outcome(stored,status['reason']['penalties'])
    if provider=='Sky':
        header=unpack_sky(body)
        require(header['teams']==[meta['home_team'],meta['away_team']] and
                same_time(header['start'],row['kickoff']) and pair(header['score'])==stored,'SKY_MATCH')
        visible=text(body.decode())
        pens,=[([int(a),int(b)] if i==0 else [int(b),int(a)]) for i,team in enumerate(header['teams'])
               for a,b in re.findall(re.escape(team)+r' win (\d+)-(\d+) on penalties\.',visible)]
        return outcome(stored,pens)
    require(provider=='PlayerStats' and meta['reviewed_sheet']['timeline']['sha256']==src['sha256'],
            'TIMELINE_BINDING')
    (a,b),=re.findall(r" penalties (\d+) - (\d+) ",text(body.decode()))
    return outcome(stored,[int(a),int(b)])


def apply_events(db,folder,inputs,removed):
    from .historical_workload.engine import resume,persist
    pack=inputs.get('_reviewed_calendar') or {}
    state=resume(db,'event-reviews') or dict(clocks={},scores={})
    if pack.get('kind')=='event_review':
        inputs.pop('_reviewed_calendar')
        capture(folder,pack)
        if state.get('last')!=digest(pack):
            def body(ref):
                key=ref['sha256']
                path=folder/(key+'.response')
                require(key in pack['bodies'] and sha(path)==key and key not in removed,'EVENT_BODY')
                return path.read_bytes()
            views=resume(db,'views')
            active=active_windows(inputs)
            for x in pack['clocks']:
                entry=confirm_exit(db,x,body,views,active)
                state['clocks'].setdefault(x['unit'],{}).setdefault(x['player'],{})[x['match']]=entry
            for x in pack['scores']:
                mid=x['match']
                row=dict(db.execute('SELECT * FROM matches WHERE match_id=?',(mid,)).fetchone())
                require(digest(row)==x['before'] and row['match_state']=='COMPLETED','SCORE_DRIFT')
                src=x['source']
                registered=dict(refs(db,mid,row))[src['sha256']]
                require(all(registered[k]==v for k,v in src.items()),'SCORE_SOURCE')
                result=read_score(row,src,body(src))
                require(result['score']==x['score'] and result['penalties']==x['penalties'],'SCORE_CHECK')
                scope=[u for u,(lo,hi) in active.items() if int(u.split(':')[0]) in
                       (row['home_id'],row['away_id']) and lo<=row['local_date']<hi]
                record=dict(result,source=src,original=row['result'],units=scope)
                state['scores'][mid]=record
                if scope:
                    meta=json.loads(row['metadata_json'])
                    meta['shootout']=record
                    canonical=' - '.join(map(str,result['score']))
                    db.execute('UPDATE matches SET result=?,metadata_json=? WHERE match_id=?',
                               (canonical,encoded(meta),mid))
                else:
                    require(pair(row['result'])==result['score'],'FROZEN_RESULT')
            state['last']=digest(pack)
            persist(db,'event-reviews',state)
    for item in state['scores'].values():
        require(item['source']['sha256'] not in removed,'WITHDRAWN_SCORE')
