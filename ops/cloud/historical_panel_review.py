"""Audit archived club sheets against independent player observations, without writes."""
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import re

from squad_pipeline.canonical_fixture import score_fields
from squad_pipeline.identity_sources import next_data
from squad_pipeline.live_parse import sky_detail,Tree,canon,uk_datetime,ParseError
from .historical_official_minutes import dfl_payload,dfl
from .historical_uefa_sheet import normalized,panels,parse,require
from .historical_workload.facts import club_detail


def same_time(a,b):
    first,second=map(datetime.fromisoformat,(a,b))
    return bool(first.tzinfo and second.tzinfo and abs((first-second).total_seconds())<=1800)


def read_panel(body,s,row,club):
    require(sha256(body).hexdigest()==s['sha256'],'DIGEST')
    side='home' if row['home_id']==club else 'away'
    score=list(score_fields(row['result']).values())
    require(club in (row['home_id'],row['away_id']) and row['match_state']=='COMPLETED','MATCH')
    provider=s['provider']
    native=str(s.get('provider_match_id') or '')
    if provider=='PlayerStats':
        import json
        from .historical_calendar_review import extract
        g=json.loads(row['metadata_json'])['reviewed_sheet']
        sheet=s['sheet_body']
        require(g['timeline']['sha256']==s['sha256'] and g['timeline']['url']==s['url']
                and sha256(sheet).hexdigest()==g['sheet']['sha256']
                and g['side']==int(side=='away') and same_time(g['kickoff'],row['kickoff']),'REVIEW_BINDING')
        result,_,_,spans=extract(g,sheet.decode(),body.decode())
        require(result==score,'SCORE')
        return [dict(name=p['name'],role='starters' if i<11 else 'bench',native=p['native'],
                     status='STARTER' if i<11 else 'SUBSTITUTE_USED' if span else 'UNUSED_SUBSTITUTE',
                     derived_minutes=span[1]-span[0] if span else 0)
                for i,(p,span) in enumerate(zip(g['players'],spans,strict=True))]
    if provider=='Sky':
        try:
            f,teams=sky_detail(body.decode(),dict(s,path=s['sha256'],http_status=s.get('http_status'),response_timestamp=s.get('acquired_at')))
        except ParseError as exc:
            # A shortened opponent name can invalidate the two-side events.
            # Read only the ordered, separately identified own-side list.
            if str(exc) not in ('SKY_ROSTER_SIDE_MISMATCH','UNSUPPORTED_COMPETITION:None',
                                 'PLAY_WITHOUT_ENTRY','PLAY_OUTSIDE_INTERVAL'):
                raise
            root=Tree(body.decode()).root
            header,=root.all('sdc-site-match-header')
            labels=header.all('sdc-site-match-header__team-name-block-target')
            cols=root.all('sdc-site-team-lineup__col')
            scores=[int(x.txt()) for x in header.all('sdc-site-match-header__team-score-block')]
            require(header.attrs['data-status']=='4' and len(cols)==len(labels)==2 and score==scores
                    and same_time(uk_datetime(header.one('sdc-site-match-header__detail-time').txt()),row['kickoff']),'HEADER')
            from squad_pipeline.six_club_validation import CLUBS
            col=cols[int(side=='away')]
            require(canon(labels[int(side=='away')].txt())==canon(col.one('sdc-site-team-lineup__team-name').txt())
                    ==CLUBS[club][1],'OWN_SIDE')
            out=[]
            for group in col.all('sdc-site-team-lineup__players'):
                role='bench' if 'sdc-site-team-lineup__players--subs' in group.attrs.get('class','') else 'starters'
                numbers=group.all('sdc-site-team-lineup__player-number')
                names=group.all('sdc-site-team-lineup__player-name')
                for number,node in zip(numbers,names,strict=True):
                    name=node.one('sdc-site-team-lineup__player-initial').attrs.get('title','')+' '+node.one('sdc-site-team-lineup__player-surname').txt()
                    out.append(dict(name=name.strip(),shirt=number.txt(),role=role,roster_only=True))
            from .historical_workload.facts import unpack_sky,played
            from squad_pipeline.live_parse import finish
            observed=[(name,xi,events) for label,name,xi,events in unpack_sky(body)['people']
                      if canon(label)==CLUBS[club][1]]
            actions=[]
            for i,(person,(name,xi,events)) in enumerate(zip(out,observed,strict=True)):
                require(person['name']==name and (person['role']=='starters')==xi,'ROW_BINDING')
                role,_=played(xi,events,90)
                person.update(provider_key=str(i),events=events,status=role)
                actions.extend(dict(type=t,provider_key=str(i),clock=c) for t,c in events)
            try:
                require(all(e['type']!='?' for e in actions),'EVENT_TYPE')
                return finish([dict(p,roster_only=False) for p in out],actions,s,club,'Sky')['players']
            except ValueError as reason:
                return [dict(p,issue=str(reason)) for p in out]
        require(f[side+'_id']==club and same_time(f['kickoff'],row['kickoff']) and
                list(score_fields(f['score']).values())==score,'SKY_FIXTURE')
        sheet,=[t for t in teams if t['club_id']==club and t['complete_squad']]
        return sheet['players']
    if provider=='PSG':
        from squad_pipeline.identity_sources import flight_objects
        from .historical_official_minutes import paris
        data,=[v['initialMatchData'] for _,_,_,v in flight_objects(body.decode())
               if v.get('matchId')==native and isinstance(v.get('initialMatchData'),dict)]
        return paris(data,dict(provider_match_id=native),row,club,side,separate_unused=True)['players']
    if provider=='DFB':
        from .historical_dfb import club_panel
        return club_panel(body,side)
    if provider=='BUNDESLIGA':
        match,lineup=dfl_payload(body.decode(),native)
        sheet=dfl(match,lineup,dict(s,via='REGISTERED_EVENT',declared=dict(match=native)),row,club,side)
        return sheet['players']
    if provider=='LALIGA':
        data=next_data(body.decode())
        match=data['match']
        require(str(match['id'])==native and match['status']=='FullTime' and
                same_time(match['date'],row['kickoff']) and
                [match['home_score'],match['away_score']]==score,'LEAGUE_FIXTURE')
        from .historical_league_events import league_sheet
        return league_sheet(data,side,club)
    if provider=='UEFA':
        from pypdf import PdfReader
        pages=panels(PdfReader(BytesIO(body)))
        from .historical_uefa_sheet import sheet,report_heading,report_time
        from zoneinfo import ZoneInfo
        cells=pages[0]['text']
        stamp=datetime.fromisoformat(row['kickoff']).astimezone(ZoneInfo('Europe/Paris'))
        require(re.search(r'(?<!\d)0?'+stamp.strftime('%d %B %Y').lstrip('0')+r'\b',report_heading(cells)) and
                stamp.strftime('%H:%M')==report_time(cells),'REPORT_DATE')
        try:
            parsed=parse(pages)
        except ValueError:
            # A complete roster can be read without accepting the event ledger.
            scores=[int(z) for x,y,z in sorted(cells) if 203<=y<=226 and x in (24,547) and z.isdigit()]
            from .historical_uefa_sheet import timeline,substitutions,dismissals
            home=side=='home'
            roster=sheet(cells,home)
            if len(pages)==1 and any("90'" in z for x,y,z in cells) and not any("120'" in z for x,y,z in cells):
                try:
                    roster=timeline(roster,substitutions(pages,home,roster),90,dismissals(pages,home,roster,90))
                except ValueError:
                    pass
            parsed=dict(score=scores,sides={side:roster})
        require(parsed['score']==score and native and '/'+native+'_FR.pdf' in s['url'],'REPORT_FIXTURE')
        return [dict(name=p['name'],role=p['role'],shirt=k,status=p.get('status'),
                     derived_minutes=p.get('minutes')) for k,p in parsed['sides'][side].items()]
    if provider=='FotMob':
        panel=club_detail(body,native)
        general=panel['general']
        require(general.get('finished') and same_time(general['matchTimeUTCDate'],row['kickoff'])
                and str(general[side+'Team']['id'])==str(club),'NATIVE_FIXTURE')
        try:
            unused=set(bench_review(body,native,side=='home')['unused'])
        except (ValueError,KeyError,TypeError):
            unused=set()
        return [dict(name=p['name'],role='starters' if p['group']=='starters' else 'bench',
                     native=p['native'],status='UNUSED_SUBSTITUTE' if p['native'] in unused else p['role'],
                     derived_minutes=0 if p['native'] in unused else p['minutes'])
                for p in panel['players'] if str(p.get('club'))==str(club) and p['state']!='IDENTITY_REVIEW']
    raise ValueError('UNSUPPORTED')


def labels(db,club):
    names=defaultdict(set)
    for p,name,source in db.execute("""SELECT DISTINCT o.player_id,p.display_name,o.source_name
            FROM squad_observations o JOIN players p USING(player_id) WHERE o.club_id=?""",(club,)):
        for n in (name,source):
            if n:names[str(p)].add(normalized(n))
    return names


def shirt_history(db,club):
    """Prior observations are witnesses, not additions to a match roster."""
    history=defaultdict(set)
    for pid,number,mid in db.execute(
            'SELECT player_id,shirt_number,match_id FROM squad_observations WHERE club_id=?',
            (club,)):
        if number is not None:
            history[str(pid),str(number)].add(mid)
    return history


def recover_bench(rows,players,people,names,ids,history,excluded):
    """Bind a missing person only by unique club alias AND another fixture.
    A listing is not proof of non-use. Preserve the original timeline verdict.
    """
    used={r['id'] for r in rows if r['id']}
    pending=defaultdict(list)
    for row,raw in zip(rows,players,strict=True):
        if row['id'] or row['role']!='bench' or not row['shirt']:
            continue
        forms={normalized(n) for n in (row['name'],raw.get('alias')) if n}
        forms.discard('')
        hits={p for p,aliases in names.items() if aliases & forms}
        if len(hits)!=1:
            continue
        pid,=hits
        native=ids.get(str(raw.get('native')),set())
        if pid in used or pid in people or (native and native!={pid}):
            continue
        pending[pid].append(row)
    for pid,group in pending.items():
        if len(group)!=1:
            continue
        row=group[0]
        other=history.get((pid,row['shirt']),set())-set(excluded)
        if other:
            row.update(id=pid,basis='CLUB_ALIAS_SHIRT',witness=sorted(other)[0])


def compare(players,people,names,ids):
    """Resolve exact names first. Never assign a residual row by elimination alone."""
    require(sum(p['role']=='starters' for p in players)==11 and len(players)>11,'XI_AND_BENCH')
    used=set()
    rows=[]
    for q in players:
        name=re.sub(r'(?: (?:C|GK))+$','',q['name']).strip()
        forms={normalized(n) for n in (name,q.get('alias')) if n}
        role=q['role']
        candidates={p for p in people if people[p]['role']==role}
        direct={p for p in candidates if names[p] & forms}
        native=ids.get(str(q.get('native')),set())
        shirt=str(q.get('shirt') or '')
        same={p for p in candidates if shirt and str(people[p]['shirt_number'] or '')==shirt}
        if native:
            hits=native & candidates
            basis='NATIVE'
        elif len(direct)==1:
            hits=direct
            basis='EXACT'
        else:
            hits=set()
            basis='NUMBER_NAME'
            for p in same:
                for n in (people[p]['display_name'],people[p]['source_name']):
                    if not n:continue
                    common={normalized(a)for a in re.findall(r'[^\W_]+',n)} & {normalized(a)for a in re.findall(r'[^\W_]+',name)}
                    if any(len(a)>=3 for a in common):
                        hits.add(p)
        pid=next(iter(hits)) if len(hits)==1 else None
        if pid in used:pid=None
        if pid:used.add(pid)
        rows.append(dict(name=name,id=pid,role=role,shirt=shirt,basis=basis if pid else 'REVIEW'))
    return rows,sorted(people.keys()-used)


def bench_review(body,native,home):
    """Return inferred unused IDs only when events and independent player totals agree."""
    panel=club_detail(body,native)
    status=panel['header']['status']
    duration={'finished':90,'afterextra':120}.get(status['reason']['longKey'])
    if status['reason']['longKey']=='afterpenalties' and 'firstExtraHalfStarted' in status['halfs']:
        duration=120 if status['halfs']['firstExtraHalfStarted'] else 90
    require(duration and status['finished'] and not status['cancelled'] and not status['awarded'],'NOT_FINAL')
    data=next_data(body.decode())
    events=data.get('data',data)['content']['matchFacts']['events']['events']
    require(sum(e['type']=='Substitution' for e in events)==len(panel['swaps']),'INCOMPLETE_EVENTS')
    cards=[dict(player=str(e['player']['id']),minute=e['time']) for e in events
           if e['type']=='Card' and e['isHome']==home and e['card'] in ('Red','YellowRed')]
    require(len(cards)==status['numberOf'+('Home' if home else 'Away')+'RedCards'],'CARDS')
    changes=[{'in':s['players'][0],'out':s['players'][1],'minute':s['minute']}
             for s in panel['swaps'] if s['home']==home]
    people=[x for x in panel['players'] if x['side']==('homeTeam' if home else 'awayTeam')]
    return reconcile(people,changes,cards,duration)


def reconcile(people,changes,cards,duration):
    from .historical_uefa_sheet import timeline
    roster={x['native']:dict(role='starters' if x['group']=='starters' else 'bench') for x in people}
    require(changes and len(roster)==len(people) and all(roster),'PARTIAL_PANEL')
    ledger=timeline(roster,changes,duration,cards)
    unused=[]
    total=0
    for p in people:
        key=p['native']
        row=ledger[key]
        if row['status']=='UNUSED_SUBSTITUTE':
            require(p['state']=='OBSERVED' and p['role']=='LISTED' and p['minutes'] is None,'BENCH_CONFLICT')
            unused.append(key)
        else:
            require(p['state']=='EXACT_STAT' and p['role']==row['status'] and
                    abs(row['minutes']-p['minutes'])<=5,'PLAYER_CONFLICT')
            total+=p['minutes']
    require(total==sum(x['minutes'] for x in ledger.values()),'TOTAL_CONFLICT')
    return dict(unused=sorted(unused),changes=changes,cards=cards,total=total,duration=duration)
