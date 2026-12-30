"""Independent match evidence. No unit or roster prerequisite."""
import json
import re
import sqlite3
from collections import defaultdict, Counter
from datetime import datetime
from ops.cloud.historical_discovery import clock_relation
from ops.cloud import historical_national as nt
from ops.cloud.historical_squad_material import SKY
from squad_pipeline.cloud.quality import sha
from squad_pipeline.core import ROOT
from squad_pipeline.identity_sources import next_data
from squad_pipeline.international_parse import nominal, clock
from squad_pipeline.international_store import digest, evidence, put_appearance, encoded
from squad_pipeline.live_parse import Tree, uk_datetime, canon


def rows(db, table):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
        yield from (dict(x) for x in db.execute('SELECT * FROM '+table))


def require(ok, err):
    if not ok:
        raise ValueError(err)


from . import identity as parties


def identity(label):
    return parties.key(label)


def bind(label, names, side, opposed, counts, country=None):
    key = parties.person(label,country)
    options = parties.candidates(names,label,country)
    if len(label.split()) < 2 or counts.get(key,0) != 1:
        return None
    candidates = options & side
    if len(candidates) != 1 or candidates & opposed or len(options) != 1:
        return None
    return next(iter(candidates))


def clock_role(previous,own,role):
    from squad_pipeline.minute_policy import PLAYED
    if not previous or previous[0]!=own:return None
    old=previous[1]
    if old==role:return role
    if old=='PLAYED_ROLE_UNKNOWN' and role in PLAYED:return role
    if role=='PLAYED_ROLE_UNKNOWN' and old in PLAYED:return old
    return None


def decision(previous, own, role, minutes):
    if not previous:
        return 'ADD' if minutes is not None else 'PARTIAL'
    team, old, value = previous
    if not clock_role(previous,own,role) or (old!=role and role=='PLAYED_ROLE_UNKNOWN' and value is None):
        return 'CONFLICT'
    if value is None:
        return 'FILL' if minutes is not None else 'PARTIAL'
    return 'CONFLICT' if minutes is not None and value != minutes else 'EXISTING'


def promote(db, mid, pid, team, day, role, minutes, proof):
    old = db.execute('SELECT represented_team_key,participation_status,minutes FROM '
                     'international_appearances WHERE match_id=? AND player_id=?', (mid, pid)).fetchone()
    profile=proof.get('scope')=='RETAINED_PLAYER_HISTORY'
    unknown=role=='PLAYED_ROLE_UNKNOWN'
    if unknown:
        require(profile and proof.get('played') is True and proof.get('player_key') and
                proof.get('sha256') and proof.get('location') and proof.get('url') and
                proof.get('provider_match_id'),'INCOMPLETE_HISTORY')
    action = decision(old, team, role, minutes)
    if action=='PARTIAL' and old is None and (unknown or role in ('STARTER','SUBSTITUTE_USED')):
        action='ADD'
    compatible=clock_role(old,team,role)
    if (action=='CONFLICT' and compatible and proof.get('url') and proof.get('sha256')
            and minutes is not None and old[2] is not None):
        from squad_pipeline.minute_policy import audit, select
        # Normalize for clock comparison only. Do not relabel the stored fact.
        check=select([dict(status=compatible,observed_status=old[1],minutes=old[2],provider='RETAINED_ACCEPTED'),
                      dict(status=compatible,observed_status=role,minutes=minutes,provider=proof['provider'],source_url=proof['url'],
                           sha256=proof['sha256'],events=proof.get('events'))])
        audit(db,'NATIONAL',mid,pid,check)
        if check['accepted'] and check['minutes']==old[2]:
            return 'RECONCILED'
    if action not in ('ADD', 'FILL'):
        return action
    if (minutes is not None and minutes <= 0) or (not unknown and role not in ('STARTER', 'SUBSTITUTE_USED')):
        return 'PARTIAL'
    from squad_pipeline.minute_policy import select
    from squad_pipeline.quality_pipeline import verify_participation
    reported = proof.get('provider') in ('FotMob','BBC') and proof.get('reported') is True
    if minutes is not None and not unknown:
        require(select([dict(status=role, minutes=minutes, provider=proof['provider'] if reported else 'DERIVED_CLOCK')])['accepted'], 'CLOCK')
    scope = 'RETAINED_PLAYER_HISTORY' if profile else 'MATCH_REPORT'
    claim = dict(match_id=mid, player_id=pid, represented_team_key=team,
                 participation_status=role, minutes=minutes, derived_minutes=minutes, reported_minutes=None,
                 verification_status='VERIFIED_PROVIDER_RECORD', evidence_scope=scope,
                 minutes_precision='DERIVED_CLOCK', revision=1,
                 metadata_json=encoded(dict(source=proof, policy='workload-v1')))
    if minutes is None:
        claim.update(minutes_precision=None,verification_status='VERIFIED_PARTICIPATION')
    elif reported:
        claim.update(derived_minutes=None,reported_minutes=minutes,minutes_precision='SOURCE_REPORTED_INTEGER')
    native = proof.get('player_key') or 'sky-name:'+team+':'+canon(proof['label']).replace(' ', '')
    if unknown:
        if minutes is not None:nt.participation(role,minutes,False)
    elif minutes is None:
        from squad_pipeline.quality_pipeline import participation_contract
        obligations=participation_contract(dict(claim,provider_player_id=native),proof)
        require(all(obligations[k]['status']=='SATISFIED' for k in ('player_identity','participation')),
                'PARTICIPATION_REVIEW')
    else:
        result=verify_participation(db,mid,dict(claim,provider_player_id=native),proof,day,'BACKFILL')
        require(result['decision'] == 'ACCEPT', 'PARTICIPATION_REVIEW')
    eid = evidence(db, proof, scope, 'RETAINED_PRIOR_VERIFICATION' if profile else 'RAW_RESPONSE_VERIFIED')
    if action == 'ADD':
        require(put_appearance(db, claim), 'INSERT_CONFLICT')
    else:
        prior = dict(db.execute('SELECT * FROM international_appearances WHERE match_id=? AND player_id=?',
                                (mid, pid)).fetchone())
        require(prior.get('reported_minutes') in (None, minutes)
                and prior.get('derived_minutes') in (None, minutes), 'VALUE_CONFLICT')
        claim['revision'] = (prior['revision'] or 1)+1
        claim['metadata_json'] = encoded(dict(previous=prior, source=proof))
        require(db.execute('''UPDATE international_appearances SET minutes=:minutes,
            derived_minutes=coalesce(derived_minutes,:derived_minutes),reported_minutes=coalesce(reported_minutes,:reported_minutes),
            minutes_precision=:minutes_precision,verification_status=:verification_status, revision=:revision, metadata_json=:metadata_json
            WHERE player_id=:player_id AND match_id=:match_id AND minutes IS NULL''', claim).rowcount == 1,
                'STALE_NULL')
    db.execute('INSERT INTO international_fact_evidence VALUES(?,?,?,?,?,?,?)',
               (mid, pid, eid, 'lineup' if minutes is None else 'lineup_and_minutes', encoded(claim), 1, claim['verification_status']))
    return action


def atomic(db, fn):
    db.execute('SAVEPOINT one_fact')
    try:
        return fn()
    except Exception:
        db.execute('ROLLBACK TO one_fact')
        raise
    finally:
        db.execute('RELEASE one_fact')


def unpack_sky(raw):
    root = Tree(raw.decode()).root
    header = root.one('sdc-site-match-header')
    h = 'sdc-site-match-header__'
    teams = [n.txt() for n in header.all(h+'team-name-block-target')]
    start = uk_datetime(header.one(h+'detail-time').txt())
    score = '-'.join(n.txt().strip() for n in header.all(h+'team-score-block'))
    prefix = 'sdc-site-team-lineup__'
    people, issues = [], []
    for col in root.all(prefix+'col'):
        try:
            side = col.one(prefix+'team-name').txt()
        except Exception:
            issues.append('SIDE_LABEL')
            continue
        for group in col.all(prefix+'players'):
            start_xi = prefix+'players--subs' not in group.attrs.get('class', '')
            for n in group.all(prefix+'player-name'):
                try:
                    label = (n.one(prefix+'player-initial').attrs.get('title', '')+' '+
                             n.one(prefix+'player-surname').txt()).strip()
                    require(label, 'EMPTY_NAME')
                except Exception:
                    issues.append('NAME')
                    continue
                events = []
                for event in n.all(prefix+'event'):
                    try:
                        icon = event.one(prefix+'item-event-icon')
                        kind, = [v.split('icon--')[1] for v in icon.attrs['class'].split() if 'icon--' in v]
                        events.append([kind, clock(event.one(prefix+'event_time').txt())])
                    except Exception:
                        events.append(['?', None])
                people.append([side, label, start_xi, events])
    title=' '.join(n.txt() for n in header.all(h+'detail-fixture'))
    canonical=[n.attrs.get('href') for n in root.all(tag='link') if n.attrs.get('rel')=='canonical']
    return dict(teams=teams, start=start, score=score, people=people, issues=issues,
                title=' '.join(title.split()),canonical=canonical,
                after_extra_time='After Extra Time' in header.txt(),
                penalties=re.findall(r'win ([0-9]+-[0-9]+) on penalties',header.txt(),re.I),
                status=header.attrs.get('data-status'))


def played(xi, events, duration):
    from squad_pipeline.live_parse import field_conflict
    incoming = [c for k, c in events if k == 'sub-on']
    outgoing = [c for k, c in events if k in ('sub-off', 'red', 'yellow-red', 'second-yellow',
                                               'red-card', 'yellow-red-card')]
    role = 'STARTER' if xi else 'SUBSTITUTE_USED' if incoming else 'LISTED'
    conflict=field_conflict(not xi, incoming[0] if incoming else None,
                            outgoing[0] if outgoing else None, events)
    if conflict:
        return ('STARTER' if xi else 'SUBSTITUTE_USED'), None
    if not duration and xi and not incoming and len(outgoing)==1 and outgoing[0] and all(k!='?' for k,c in events):
        n=outgoing[0].get('base')
        return role,n if isinstance(n,int) and 0<n<=90 else None
    if (not duration or len(incoming) != int(not xi) or len(outgoing) > 1
            or any(k == '?' for k, c in events)):
        return role, None
    # Absence of an exit is not itself a full-match clock in a partial panel.
    lo = 0 if xi else nominal(incoming[0], duration)
    hi = nominal(outgoing[0], duration) if outgoing else None
    return role, hi-lo if None not in (lo, hi) and hi >= lo else None



def career_identity(label,names,counts,opposite,own,day,stamp,home,away,careers):
    """Separate provider-native career verification from a single-token match label."""
    key=parties.person(label,own)
    candidates=parties.candidates(names,label,own)
    if len(candidates)!=1 or counts.get(key,0)!=1 or candidates & opposite:
        return None,None
    pid, = candidates
    for r in careers.get(str(pid),[]):
        if (not r.get('roster_name') or str(r.get('pid',pid))!=str(pid) or not r.get('native') or not r.get('source') or not r.get('path') or not r['lo']<=day<=r['hi']
                or parties.team(r['team'])!=parties.team(own) or parties.person(r['roster_name'],own)!=parties.person(label,own)):
            continue
        match = None
        for game in r.get('games',[]):
            if (parties.team(game['opponent'])!=parties.team(away if game['home'] else home)
                    or parties.team(own)!=parties.team(home if game['home'] else away)):
                continue
            if stamp and clock_relation(stamp,game['kickoff'])=='COMPATIBLE':
                match = game
                break
        if len(label.split())<2 and not match:
            continue
        return pid,dict(source=r['source'],identity=r['native'],path=r['path'],specific_game=match)
    return None,None


def side_clocks(people,duration):
    """A closed side ledger supports end-of-game minutes. Individual exits stand alone."""
    from squad_pipeline.international_parse import minutes_from_events
    grouped = defaultdict(list)
    for side,label,xi,events in people:
        grouped[side].append((label,xi,events))
    complete = {}
    for side,rows_for_side in grouped.items():
        players,ledger = [],[]
        if any(k=='?' for _,_,events in rows_for_side for k,_ in events):
            continue
        for name,xi,events in rows_for_side:
            key = identity(name)
            players.append(dict(role='starters' if xi else 'bench',provider_key=key))
            ledger.extend(dict(type=k,clock=c,provider_key=key) for k,c in events)
        try:
            for p in minutes_from_events(players,ledger,duration):
                if p['participation_status'] in ('STARTER','SUBSTITUTE_USED') and p['derived_minutes']:
                    complete[side,p['provider_key']] = p['derived_minutes']
        except (ValueError,KeyError,TypeError,IndexError):
            continue
    return complete


def sky_proof(url,token,side,label,events,clock_minutes,career=None):
    return dict(provider='Sky',url=url,sha256=token,label=label,events=events,
                side_ledger_minutes=clock_minutes,career=career,
                location='lineup/'+side+'/'+label,provider_match_id=SKY.fullmatch(url)[1])


def sky_rows(db, parsed, m, url, token, names, affiliation, record, careers=None):
    labels = [m['home'], m['away']]
    require(list(map(parties.team, parsed['teams'])) == list(map(parties.team, labels)), 'WRONG_TEAMS')
    require(clock_relation(parsed['start'],m['kickoff_utc'])=='COMPATIBLE','MOVED')
    if m['score'] and parsed['score'].strip('-'):
        require(parsed['score'] == re.sub(r'\s+', '', m['score']).replace(':', '-'), 'SCORE')
    counts = Counter(parties.person(p[1],p[0]) for p in parsed['people'])
    clocks = side_clocks(parsed['people'],m['duration_minutes']) if parsed['status'] in ('4','8') else {}
    for side, label, xi, events in parsed['people']:
        which = [i for i, s in enumerate(labels) if parties.team(s) == parties.team(side)]
        team = [m['home_team_key'], m['away_team_key']]
        pid = None
        bridge = None
        own = None
        if len(which) == 1:
            own = team[which[0]]
            pid = bind(label, names, affiliation[own], affiliation[team[1-which[0]]], counts,side)
            if pid is None and careers:
                pid,bridge = career_identity(label,names,counts,affiliation[team[1-which[0]]],side,m['madrid_date'],
                                             m['kickoff_utc'],m['home'],m['away'],careers)
        role, minutes = played(xi, events, m['duration_minutes'] if parsed['status'] in ('4','8') else None)
        from_side = clocks.get((side,identity(label)))
        if minutes is None and role!='LISTED':
            minutes = from_side
        proof = sky_proof(url,token,side,label,events,from_side,bridge)
        outcome = 'TEAM_LABEL' if not own else identify_issue(parties.candidates(names,label,side),affiliation[team[1-which[0]]])
        if pid is not None:
            outcome = 'OBSERVED'
            if role != 'LISTED':
                try:
                    outcome = atomic(db, lambda: promote(db, m['match_id'], pid, own, m['madrid_date'],
                                                         role, minutes, proof))
                except (ValueError, KeyError, TypeError, sqlite3.IntegrityError) as exc:
                    outcome = 'REVIEW:'+str(exc)[:100]
        record.append(dict(source="Sky",native='sky-name:'+str(own)+':'+canon(label).replace(' ',''),day=m['madrid_date'],match=m['match_id'], player=str(pid) if pid is not None else None,
                           candidates=sorted(map(str, parties.candidates(names,label,side))),
                           team=own, side=side, name=label, role=role, minutes=minutes,
                           events=events, sha256=token, outcome=outcome, career=bridge))


def club_detail(raw, native):
    page = next_data(raw.decode())
    data = page.get('data') or page
    g = data['general']
    require(str(g['matchId']) == native, 'NATIVE_ID')
    content = data.get('content') or {}
    lineup = content.get('lineup') or {}
    stats = content.get('playerStats') or {}
    people = []
    for side in ('homeTeam','awayTeam'):
        team = lineup.get(side) or {}
        same = (str(lineup.get('matchId')) == native and team.get('id') is not None
                and str(team['id']) == str((g.get(side) or {}).get('id')))
        for group in ('starters','subs','bench'):
            for i,p in enumerate(team.get(group) or []):
                if not isinstance(p,dict):
                    continue
                pid = str(p.get('id') or '')
                row = dict(side=side,native=pid,name=p.get('name'),group=group,club=team.get('id'),
                           path=side+'.'+group+'['+str(i)+']',minutes=None,
                           role='STARTER' if group=='starters' else 'LISTED',state='OBSERVED')
                people.append(row)
                if not same or not pid.isdigit() or int(pid)<=0:
                    row.update(state='IDENTITY_REVIEW')
                    continue
                try:
                    stat = stats.get(pid)
                    if any(e.get('type')=='subIn' for e in (p.get('performance') or {}).get('substitutionEvents') or []):
                        if group!='starters':
                            row.update(role='SUBSTITUTE_USED')
                    if not stat:
                        continue
                    require(str(stat['id'])==pid and str(stat['teamId'])==str(team['id']),'STAT_ID')
                    values = {v['stat']['value'] for block in stat.get('stats') or []
                              for v in (block.get('stats') or {}).values()
                              if v.get('key')=='minutes_played' and 'value' in (v.get('stat') or {})}
                    if not values:
                        continue
                    require(len(values)==1,'MINUTE_CONFLICT')
                    val, = values
                    require(type(val) in (int,float) and 0<=val<=120 and int(val)==val,'MINUTES')
                    if val>0 and group!='starters':
                        row.update(role='SUBSTITUTE_USED')
                    row.update(minutes=int(val),state='EXACT_STAT')
                except (ValueError,TypeError,KeyError,AttributeError) as exc:
                    row.update(state='REVIEW:'+str(exc)[:60])
    swaps=[]
    for e in ((content.get('matchFacts') or {}).get('events') or {}).get('events') or []:
        if not isinstance(e,dict) or e.get('type')!='Substitution' or type(e.get('isHome'))!=bool:continue
        ids=[str(x.get('id')) for x in e.get('swap') or [] if isinstance(x,dict)]
        if len(ids)==2 and len(set(ids))==2 and all(x.isdigit() for x in ids) and type(e.get('time'))==int:
            swaps.append(dict(players=ids,minute=e['time'],home=e['isHome']))
    panel=dict(native=native, general=g, header=data.get("header") or {}, players=people, fields=list(lineup),swaps=swaps)
    status=panel['header'].get('status') or {}
    if (status.get('reason') or {}).get('longKey')=='afterpenalties':
        events=((content.get('matchFacts') or {}).get('events') or {}).get('events') or []
        panel['period_events']=[{k:e.get(k) for k in ('type','time','halfStrShort')} for e in events if isinstance(e,dict)]
    return panel


def club_evidence(db, row, names):
    general = row['general']
    target = {int(u.split(':')[0]) for u in row['units']}
    day = nt.madrid(general['matchTimeUTCDate'])
    counts = Counter(p['native'] for p in row['players'])
    row.update(day=day,finished=general.get('finished'),linked=0,known=0)
    for p in row['players']:
        if not str(p.get('club')).isdigit() or int(p['club']) not in target:
            continue
        pid, name = p['native'],p.get('name')
        if not pid.isdigit() or counts[pid]!=1 or not isinstance(name,str) or p['state']=='IDENTITY_REVIEW':
            continue
        candidate = names.get(identity(name),set())
        p['candidates'] = sorted(map(str,candidate))
        link = db.execute("SELECT player_id FROM verified_identity_links WHERE provider='FotMob' AND provider_player_id=?", (pid,)).fetchone()
        if link and (not candidate or candidate=={link[0]}):
            p.update(player=str(link[0]))
            row['linked'] += 1
            if p['minutes'] is not None and row['finished']:
                row['known'] += p['minutes']


def match_evidence(db,row,proof):
    from squad_pipeline import canonical_fixture as cf
    from squad_pipeline.quality_pipeline import process_fixture
    from ops.cloud.coldstart_acceptance import persist_fixture_row
    from squad_pipeline.six_club_validation import CLUBS
    g = row['general']
    header = row['header']
    stamp = cf.instant(g['matchTimeUTCDate'])
    require(g.get('finished') and header['status']['finished'] and g.get('gender') in (None,'male')
            and clock_relation(g['matchTimeUTCDate'],header['status']['utcTime'])=='COMPATIBLE', 'RESULT_REVIEW')
    require(row['day']==nt.madrid(g['matchTimeUTCDate']) and not g.get('homeTeamIsNationalTeam')
            and not g.get('awayTeamIsNationalTeam'),'EDITION_REVIEW')
    teams=[]
    for i,side in enumerate(('homeTeam','awayTeam')):
        t=g[side]
        detail=header['teams'][i]
        require(str(detail['id'])==str(t['id']) and type(detail.get('score')) is int,'TEAM_OR_SCORE')
        teams.append((int(t['id']),t['name'],detail['score']))
    return finished_fixture(db,row,proof,teams,g['matchTimeUTCDate'],
                            str(g.get('parentLeagueId') or g['leagueId']),'FotMob.general+header')


def finished_fixture(db,row,proof,observed,kickoff,comp,location):
    from squad_pipeline import canonical_fixture as cf
    from squad_pipeline.quality_pipeline import process_fixture
    from ops.cloud.coldstart_acceptance import persist_fixture_row
    from squad_pipeline.six_club_validation import CLUBS
    teams=[]
    for tid,name,score in observed:
        key = cf.resolve_entity(db,'TEAM','FotMob',provider_id=tid)
        if not key:
            if tid in CLUBS:
                key = cf.legacy_team(db,name,tid,proof)
            else:
                key = 'fotmob-club:'+str(tid)
                cf.entity(db,'TEAM',key,name)
            cf.assert_alias(db,'TEAM','FotMob',name,key,proof,provider_id=tid)
        teams.append(dict(id=key,name=name,native=tid,score=score))
    home,away = teams
    units = [u for u in row['units'] if int(u.split(':')[0]) in {t['native'] for t in teams}]
    require(units and home['id']!=away['id'],'TRACKED_CLUB')
    season,half = units[0].split(':')[1].split('-')
    y = int(season[:4])
    lo,hi = (f'{y}-07-01',f'{y+1}-01-01') if half=='H1' else (f'{y+1}-01-01',f'{y+1}-07-01')
    require(lo<=row['day']<hi,'UNIT_DATE')
    require(comp==row['expected_competition'],'EDITION_COMPETITION')
    cid = cf.resolve_entity(db,'COMPETITION','FotMob',provider_id=comp) or comp
    entity = db.execute("SELECT name FROM canonical_entities WHERE kind='COMPETITION' AND entity_id=?",(cid,)).fetchone()
    require(entity and entity[0],'COMPETITION_BINDING')
    description = entity[0]
    f = dict(match_id='club_fotmob_'+row['native'],provider='FotMob',provider_match_id=row['native'],
             actual_provider_match_id=row['native'],competition_key=cid,competition_label=description,
             season=season,kickoff_utc=kickoff,home=dict(id=home['id'],name=home['name']),
             away=dict(id=away['id'],name=away['name']),status='FINISHED',
             home_score=home['score'],away_score=away['score'])
    from .physical import catalogue,locate
    existing,ambiguous=locate(f,catalogue(db))
    require(not ambiguous,'AMBIGUOUS_FIXTURE')
    if existing:return next(iter(existing))
    fields = {k:dict(value=v,sha256=proof['sha256'],url=proof['url'],state='VERIFIED',
                    source_path=location,directories=row['directories']) for k,v in f.items()}
    output = process_fixture(db,f,dict(field_evidence=fields),row['day'],mode='BACKFILL')
    require(output['decision']=='ACCEPT','FIXTURE_CONFLICT')
    mid = output['match_id']
    # Another game on the same business date is not a match alias.
    for u in units:
        require(not db.execute("""SELECT 1 FROM matches WHERE match_id<>?
            AND ? IN (home_id,away_id) AND julianday(kickoff)=julianday(?)""",
            (mid,int(u.split(':')[0]),kickoff)).fetchone(),'SIMULTANEOUS_FIXTURE')
    discovery = dict(home=dict(name=home['name'],id=home['native']),away=dict(name=away['name'],id=away['native']),
                     tournament=dict(name=description))
    persist_fixture_row(db,dict(fixture=f,source=proof,discovery_row=discovery),mid)
    return mid


def calendar_facts(db,index):
    """A final competition listing proves a fixture, never a lineup."""
    results={}
    from .physical import catalogue,locate
    candidates=catalogue(db)
    for url,items in index['leads'].items():
        item=items[0];f=item['fixture'];day=nt.madrid(f['kickoff'])
        units=sorted({x['unit']for x in items})
        ids=[int(f[k]['id']) for k in ('home','away')]
        if locate(f,candidates)[0]:continue
        native=str(f['provider_match_id'])
        try:
            require(len({digest([x['fixture'][k]['id'] for k in ('home','away')]+[x['fixture']['kickoff'],x['fixture']['competition_key']])for x in items})==1 and not item['source'].get('match'),'EDITION_CONFLICT')
            require(url=='https://www.fotmob.com/match/'+native and native.isdigit() and ids[0]!=ids[1],'MATCH_ID')
            score=re.fullmatch(r'([0-9]+)\s*-\s*([0-9]+)',f.get('score') or '')
            require(score is not None,'FINAL_SCORE_REQUIRED')
            obs=[(ids[j],f[k]['name'],int(score[j+1])) for j,k in enumerate(('home','away'))]
            row=dict(native=native,units=units,day=day,expected_competition=f['competition_key'],
                     directories=sorted({r['source']['sha256'] for r in items}))
            proof=dict(item['source'],provider='FotMob',provider_match_id=native,
                       location='fixtures.allMatches/'+native)
            mid=atomic(db,lambda:finished_fixture(db,row,proof,obs,f['kickoff'],f['competition_key'],proof['location']))
            results[url]=dict(status='VERIFIED',match=mid,units=units,proof=proof)
        except (ValueError,KeyError,TypeError,sqlite3.IntegrityError) as exc:
            results[url]=dict(status='PENDING',reason=str(exc)[:100],units=units)
    return results


def promote_club(db,row,path):
    from ops.cloud.coldstart_acceptance import apply_appearance
    proof = dict(provider='FotMob',url=row['url'],sha256=row['sha256'],path=str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else path.name,
                 size=path.stat().st_size)
    mid = atomic(db,lambda:match_evidence(db,row,proof))
    row['match'] = mid
    for p in row['players']:
        if not p.get('player') or p['state'].startswith('REVIEW'):
            continue
        cid,pid = int(p['club']),int(p['player'])
        role = p['role']
        if role=='LISTED':
            continue
        player = dict(name=p['name'],provider_key='fotmob:'+p['native'],provider_player_id=p['native'],
                      role='starters' if role=='STARTER' else 'bench',participation_status=role,
                      minutes=p['minutes'],reported_minutes=p['minutes'],source_path=p['path'])
        try:
            outcome = atomic(db,lambda:apply_appearance(db,cid,mid,player,proof,row['day'],'BACKFILL',
                                                        canonical_player_id=pid,supplement_unknown=True))
            p['formal'] = outcome['state']
        except (ValueError,KeyError,TypeError,sqlite3.IntegrityError) as exc:
            p['formal'] = 'REVIEW:'+str(exc)[:100]


def eleven(raw):
    """Keep player anchors even when other sections do not exist."""
    segments = re.split(rb'(?is)<h[234]\b[^>]*>(.*?)</h[234]>',raw)
    label = None
    teams = defaultdict(lambda:defaultdict(list))
    headings = []
    tables = {}
    pairs = list(zip(segments[1::2],segments[2::2]))
    # Responsive markup repeats the two columns. Read the labelled mobile sections once.
    markers = [i for i,(t,_) in enumerate(pairs) if re.fullmatch(r'\d+\s+.+',nt.flatten(t))]
    if len(markers)>=4:
        pairs = pairs[markers[-2]:]
    for title,body in pairs:
        name = nt.flatten(title).rstrip(':')
        headings.append(name)
        if name not in ('Starting lineup','Substitutions','Cards','On the bench','Goals'):
            if name not in ('Comments','Penalties','Penalty shoot-out'):
                label = parties.score_header(name)[2]
            continue
        def anchors(chunk):
            out = []
            for href,raw_label in re.findall(rb'(?is)<a\b[^>]*href\s*=\s*["\x27]([^"\x27]*)["\x27][^>]*>(.*?)</a>',chunk):
                hit = re.fullmatch(rb'(?:(?:https?:)?//(?:www\.)?11v11\.com)?/players/([^/?#]+-\d+)/?',href)
                if hit and nt.flatten(raw_label):
                    out.append([nt.flatten(raw_label),hit[1].decode()])
            return out
        lines = re.findall(rb'(?is)<(?:tr|li|p)\b[^>]*>(.*?)</(?:tr|li|p)>',body)
        if name in ('Substitutions','Cards','Goals'):
            # The player columns can be plain text in this section.
            lines = re.findall(rb'(?is)<tr\b[^>]*>(.*?)</tr>',body) or lines
            cells = []
            for part in lines:
                text = nt.flatten(part)
                if not text:
                    continue
                cells.append(text)
            if not cells:
                cells = [nt.flatten(body)[:600]]
            tables.setdefault(label or '',{})[name] = cells
        if name in ('Starting lineup','On the bench'):
            for entry in anchors(body):
                teams[label or ''][name].append([entry[0],[entry]])
        else:
            for r in lines:
                entries = anchors(r)
                if entries:
                    teams[label or ''][name].append([nt.flatten(r),entries])
    return dict(teams={k:dict(v) for k,v in teams.items()},headings=headings[:25],tables=tables)


def swaps_from_text(rows,indices,duration=90):
    """Admit only explicit 'incoming for outgoing clock' records on the stated side."""
    lookup = defaultdict(list)
    strict = defaultdict(list)
    for native,entries in indices.items():
        if len(entries)==1:
            lookup[identity(entries[0][0])].append(native)
            strict[parties.exact(entries[0][0])].append(native)
    result = []
    for line in rows:
        hit = re.fullmatch(r"(.+?)\s+for\s+(.+?)\s*(?:[|]\s*)?(\d{1,3})(?:\+\d+)?\s*['’′]?",line.strip())
        if not hit:
            continue
        i,j = [strict[parties.exact(hit[k])] or lookup[identity(hit[k].strip())] for k in (1,2)]
        minute = int(hit[3])
        if len(i)==len(j)==1 and i!=j and minute<=duration:
            result.append((i[0],j[0],minute))
    return result


def competition_alias(info,event):
    # This alias is only usable on an otherwise identical existing senior event.
    if (info.get('fields')!=['competition_key'] or event.get('provider')!='11v11'
            or event.get('level')!='SENIOR' or info.get('existing_keys')!=info.get('incoming_keys')):
        return None
    existing = info.get('existing_competition')
    if (existing=='OFFICIAL_COMPETITION:CAF_AFCON_QUALIFIERS'
            and event.get('competition')=='OFFICIAL_COMPETITION:AFCON_QUALIFYING'):
        return existing
    return None


def label_pair(existing, incoming):
    # A provider's generic label can describe the same senior friendly.
    # This is not a competition equivalence for grouping unrelated fixtures.
    if existing == '114' and incoming in ('INTERNATIONAL_FRIENDLY', 'OFFICIAL_COMPETITION:KIRIN_CHALLENGE_CUP'):
        return 'FotMob'
    if existing in ('INTERNATIONAL_FRIENDLY','OFFICIAL_COMPETITION:SENIOR_FRIENDLY') and incoming == 'OFFICIAL_COMPETITION:KIRIN_CHALLENGE_CUP':
        return 'Sky'


def occurrence_label(db, info, event):
    """Resolve only the label on one otherwise verified, completed match."""
    existing = info.get('existing_competition')
    provider = label_pair(existing, event.get('competition'))
    if (not provider or info.get('fields') != ['competition_key']
            or event.get('level') != 'SENIOR' or event.get('provider') != '11v11'
            or not event.get('kickoff') or event.get('duration') != 90
            or info.get('incoming_competition') != event.get('competition')
            or info.get('existing_keys') != info.get('incoming_keys')):
        return
    row = db.execute("""SELECT m.* FROM international_matches m
        JOIN football_teams h ON h.team_key=m.home_team_key
        JOIN football_teams a ON a.team_key=m.away_team_key
        WHERE m.match_id=? AND h.level='SENIOR' AND a.level='SENIOR'
          AND h.team_type='NATIONAL' AND a.team_type='NATIONAL'
          AND EXISTS (SELECT 1 FROM international_match_provider_ids i
                      WHERE i.match_id=m.match_id AND i.provider=? AND i.evidence_id IS NOT NULL)""",
        (info['match'],provider)).fetchone()
    if (not row or row['competition_key'] != existing or row['duration_minutes'] != 90
            or row['madrid_date'] != event['day'] or not re.fullmatch(r'\d+-\d+', event.get('score') or '')
            or clock_relation(row['kickoff_utc'],event['kickoff']) != 'COMPATIBLE'):
        return
    nt.check_fixture_columns(row,info['incoming_keys'],event,True)
    return existing


def store_event(db,event,registry=None):
    try:
        return atomic(db,lambda:nt.fixture(db,event,registry))
    except ValueError as error:
        info = getattr(error,'differences',{})
        exact = competition_alias(info,event) or occurrence_label(db,info,event)
        if not exact:
            raise
        # Preserve the observed competition label and the decision separately.
        mapped = dict(event,competition=exact,source=dict(event['source'],observed_competition=event['competition'],
                                                        alias_evidence=info))
        def attach():
            mid,keys = nt.fixture(db,mapped,registry)
            require(mid==info['match'] and list(keys)==list(info['existing_keys']),'ALIAS_SCOPE')
            return mid,keys
        result = atomic(db,attach)
        event['alias_evidence'] = info
        return result


def scoped_occurrence(db,row,event):
    """Recheck a prior appearance without changing the match or linking competing team IDs."""
    info = row['differences']
    if not info.get('fields') or not set(info['fields']) <= {'home_team_key','away_team_key'}:
        return
    m = db.execute('''SELECT m.*,h.display_name home,a.display_name away FROM international_matches m
                    JOIN football_teams h ON m.home_team_key=h.team_key
                    JOIN football_teams a ON m.away_team_key=a.team_key
                    WHERE m.match_id=? AND h.level='SENIOR' AND a.level='SENIOR' ''',(info['match'],)).fetchone()
    if (not m or m['duration_minutes']!=event['duration'] or m['madrid_date']!=event['day']
            or [parties.team(m[k]) for k in ('home','away')]!=list(map(parties.team,event['teams']))):
        return
    other = db.execute('SELECT match_id FROM international_match_provider_ids WHERE provider=? AND provider_match_id=?',
                       (event['provider'],event['native'])).fetchone()
    if other and other[0]!=info['match']:
        return
    row.update(match=info['match'],teams=info['existing_keys'],day=event['day'],scope='EXISTING_PLAYER_ONLY')


def exits(indices,cards,duration):
    by_name=defaultdict(list)
    for native,items in indices.items():
        if len(items)==1:
            by_name[identity(items[0][0])].append(native)
    sent={}
    cautions=Counter()
    for line in cards or []:
        if not line.strip():continue
        m=re.fullmatch(r'(.+?)\s+(\d{1,3})(?:\+\d+)?\s+(Y|R|YR|2Y|Y/R)',line.strip())
        if not m or len(by_name[identity(m[1])])!=1:
            return None
        native=by_name[identity(m[1])][0]
        if native in sent:
            # A second yellow and its simultaneous red are one dismissal.
            if m[3]=='R' and cautions[native]==2 and int(m[2])==sent[native]:
                cautions[native]=0
                continue
            return None
        if m[3]=='Y':
            cautions[native]+=1
            if cautions[native]<2:continue
        # A lone caution in added time cannot close a playing interval.
        if int(m[2])>duration:return None
        sent[native]=int(m[2])
    return sent if cards is not None else None


def closed_side(indices,timeline,swaps,duration=90):
    """Each dismissal closes only that player's interval."""
    if any(len(v)!=1 for v in indices.values()) or len({parties.exact(v[0][0]) for v in indices.values()})!=len(indices):
        return False
    started={n for n,v in indices.items() if v[0][1]=='Starting lineup'}
    ledger=timeline.get('Substitutions',[])
    sent=exits(indices,timeline.get('Cards'),duration)
    if len(started)!=11 or not swaps or len(swaps)!=len(ledger) or sent is None:return False
    active=set(started)
    used=set(started)
    for a,b,t in sorted(swaps,key=lambda x:x[2]):
        if not 0<t<=duration or a not in indices or a in used or b not in active or b in sent:return False
        active.remove(b)
        used.add(a)
        active.add(a)
    return all(k in active and t>next((v for a,b,v in swaps if a==k),0) for k,t in sent.items())


def sheet_side(row,header,sections):
    players = {}
    indices = {}
    for group in ('Starting lineup','On the bench'):
        for text,entries in sections.get(group,[]):
            for name,native in entries:
                indices.setdefault(native,[]).append((name,group))
    swaps = []
    for text,entries in sections.get('Substitutions',[]):
        if len(entries)!=2:
            continue
        (a,i),(b,j) = entries
        hit = re.fullmatch(re.escape(a)+r'\s+for\s+'+re.escape(b)+r'\s+(\d{1,2})(?:\+\d+)?(?:[′\x27])?',text)
        if hit and int(hit[1])<=90:
            swaps.append((i,j,int(hit[1])))
    duration=row.get('duration')
    explicit = swaps_from_text(row['timelines'].get(header,{}).get('Substitutions',[]),indices,duration or 90)
    swaps = sorted(set(swaps+explicit))
    row.setdefault('timed_changes',{})[header] = len(swaps)
    timeline=row['timelines'].get(header,{})
    closed = duration in (90,120) and closed_side(indices,timeline,swaps,duration)
    provisional=(not closed and duration in (90,120) and 'Cards' not in timeline and
                 closed_side(indices,dict(timeline,Cards=[]),swaps,duration))
    row.setdefault('ledger_verified',{})[header] = closed
    sent=exits(indices,row['timelines'].get(header,{}).get('Cards'),duration or 90)
    for native,values in indices.items():
        name,group = values[0]
        xi = group=='Starting lineup'
        events = [['sub-off' if j==native else 'sub-on',dict(base=n)] for i,j,n in swaps if native in (i,j)]
        if len(values)==1 and sum(v[0][0]==name for v in indices.values())==1:
            for line in row['timelines'].get(header,{}).get('Goals',[]):
                goal=re.fullmatch(re.escape(name)+r'\s+(\d{1,3})(?:\+\d+)?',line.strip())
                if goal and 0<int(goal[1])<=(duration or 90):
                    events.append(['goal',dict(base=int(goal[1]))])
        if sent and native in sent:events.append(['red',dict(base=sent[native])])
        role,mins = played(xi,events,row.get('duration'))
        if (closed or provisional) and mins is None and role!='LISTED' and not any(k in ('red','sub-off') for k,_ in events):
            start = 0 if xi else next(n for i,j,n in swaps if i==native)
            if start<duration:
                if closed:mins = duration-start
                else:row.setdefault('conditional',{}).setdefault(header,{})[native]=duration-start
        players[native] = role,mins,events
    return indices,players


def shootout_matches(heads,shoot):
    # Zero is taken only from the explicit result line. A missing nonzero
    # shootout value cannot be inferred from a heading.
    if len(heads)!=2 or not shoot or not int(shoot[2])>int(shoot[3]):return False
    winners=[i for i,h in enumerate(heads) if parties.team(h[2])==parties.team(shoot[4])]
    if len(winners)!=1:return False
    winner=winners[0]
    loser=heads[1-winner][1]
    return heads[winner][1]==int(shoot[2]) and (loser==int(shoot[3]) or loser is None and shoot[3]=='0')


def appearances(db, row, data, names, affiliation, records, careers=None, links=(), permit=None):
    item = row['item']
    row['headings'] = data['headings']
    row['timelines'] = data.get('tables',{})
    row['sections'] = {k:{s:len(rows) for s,rows in v.items()} for k,v in data['teams'].items()}
    heads=[parties.score_header(h) for h in data['headings'] if re.match(r'^\d+\s',h)]
    penalty=any(x[1] is not None for x in heads)
    if penalty:
        score=(row.get('detail',{}).get('labels',{}).get('Score') or [''])[0]
        shoot=re.fullmatch(r'(\d+-\d+) :: penalties (\d+)-(\d+) to (.+)',nt.normal_score(score))
        ok=bool(len(heads)==2 and shoot and [parties.team(x[2]) for x in heads]==list(map(parties.team,item['teams']))
                and '-'.join(str(x[0]) for x in heads)==shoot[1]==nt.normal_score(item['score'])
                and shootout_matches(heads,shoot))
        row['shootout']=dict(headers=heads,checked=ok)
    for header,sections in data['teams'].items():
        side = [i for i,t in enumerate(item['teams']) if parties.team(t)==parties.team(header) and (not penalty or ok)]
        indices,players = sheet_side(row,header,sections)
        closed = row['ledger_verified'][header]
        counts = Counter(parties.person(name,header) for values in indices.values() for name,_ in values)
        for native,values in indices.items():
            name,group = values[0]
            role,mins,events = players[native]
            xi = group=='Starting lineup'
            result = dict(match=row.get('match'),source_match=row.get('native'),day=row.get('day'),team=None,name=name,side=header,
                          native=native,candidates=sorted(map(str,parties.candidates(names,name,header))),
                          role=role,minutes=mins,events=events,sha256=row['sha256'],
                          player=None,outcome='MATCH_PENDING' if not row.get('match') else 'TEAM_LABEL',source='11v11')
            estimate=row.get('conditional',{}).get(header,{}).get(native)
            if estimate:result['conditional']=estimate
            records.append(result)
            if len(side)!=1 or not row.get('match') or len(values)!=1:
                continue
            own,opponent = row['teams'][side[0]],row['teams'][1-side[0]]
            stable = {r[0] for r in db.execute("SELECT player_id FROM verified_identity_links "
                "WHERE provider='11v11' AND provider_player_id=?",(native.split('-')[-1],))}
            options = parties.candidates(names,name,header)
            result['candidates']=sorted(map(str,options))
            result.update(location='players/'+native,closed_side=row['ledger_verified'][header],unambiguous=counts[parties.person(name,header)]==1)
            anchors=[a for a in links if a['source']=='11v11' and a['number']==native.rsplit('-',1)[-1]
                     and parties.team(a['side'])==parties.team(header) and a.get('match')!=row['match']
                     and a.get('physical') not in (row['match'],row.get('physical',row['match']))
                     and parties.independent_target(a,result|dict(team=own),row.get('physical',row['match']))
                     and a.get('lo','')<=row['day']<a.get('hi','9999-12-31')]
            if anchors:
                if any(a.get('revoked') for a in anchors) or counts[parties.person(name,header)]!=1:
                    result.update(outcome='IDENTITY_REVOKED_OR_AMBIGUOUS')
                    continue
                stable.update(int(a['player']) for a in anchors)
            p = None
            if stable:
                if len(stable)!=1 or stable & affiliation[opponent] or (options and not stable<=options):
                    result.update(team=own,outcome='IDENTITY_CONFLICT')
                    continue
                p = next(iter(stable))
                result['identity_anchor'] = native
            else:
                p = bind(name,names,affiliation[own],affiliation[opponent],counts,header)
            if p is None and careers:
                p,bridge = career_identity(name,names,counts,affiliation[opponent],header,row['day'],
                                           row.get('kickoff'),*item['teams'],careers)
                if bridge:
                    result['career'] = bridge
            result.update(team=own,outcome=identify_issue(options,affiliation[opponent]))
            if p is None:
                continue
            result.update(player=str(p),outcome='OBSERVED')
            if anchors:
                result['anchors']=anchors
            if role=='LISTED':
                continue
            if permit is not None and str(p) not in permit:
                result.update(outcome='OUTSIDE_SCOPE')
                continue
            if row.get('scope')=='EXISTING_PLAYER_ONLY':
                prior = db.execute('SELECT represented_team_key,participation_status,minutes FROM international_appearances '
                                   'WHERE match_id=? AND player_id=?',(row['match'],p)).fetchone()
                if not prior or prior[0]!=own or prior[1]!=role or prior[2] is not None:
                    result.update(outcome='OCCURRENCE_REVIEW')
                    continue
            proof = dict(provider='11v11',identity_proof=anchors,career=result.get('career'),closed_side=closed,scope_review=row.get('differences'),url=row['url'],sha256=row['sha256'],location='players/'+native,
                         label=name,events=events,provider_match_id=row['url'].rstrip('/').split('-')[-1],
                         player_key='11v11:'+native.split('-')[-1])
            try:
                result['outcome'] = atomic(db,lambda:promote(db,row['match'],p,own,row['day'],role,mins,proof))
            except (ValueError,KeyError,TypeError,sqlite3.IntegrityError) as exc:
                result['outcome'] = 'REVIEW:'+str(exc)[:100]


def dated_side(db,day,mid):
    sides = defaultdict(set)
    for p,t in db.execute('SELECT player_id,represented_team_key FROM international_appearances WHERE match_id=?',(mid,)):
        sides[t].add(p)
    for r in db.execute("""SELECT * FROM national_affiliation_events WHERE evidence_id IS NOT NULL
            AND verification_status LIKE 'VERIFIED%' AND coalesce(effective_from,observed_on)<=?
            AND (end_exclusive>? OR (end_exclusive IS NULL AND coalesce(effective_from,observed_on)=?))""",(day,day,day)):
        sides[r['team_key']].add(r['player_id'])
    return sides


retain_detail = nt.detail_fields


def awaiting_clock(row):
    return not row.get('match') and (row.get('status')=='DETAIL_CLOCK' or
                                      (row.get('status') or '').startswith('VENUE_ZONE:'))


def review_clocks(db,material,fields,registry,links,careers,permit,removed):
    """Revisit only held reports after other sources have supplied new fixtures.
    A local date is not a Madrid date. No synthetic match ID enters the fact index.
    """
    pending=[]
    for token,packet in sorted(material.items()):
        if token in removed or token not in fields.paths:continue
        out=packet['output']
        rows=out.get('fixtures',())
        if len(rows)!=1 or not awaiting_clock(rows[0]):continue
        row=rows[0]
        item=row['item']
        try:
            detail=fields.read('11v11:head',token,retain_detail)
            native,_,competition,score,_=nt.detail_context(detail,item)
            if native!=row['native'] or row['url']!=item['url']:continue
            trial=dict(row,detail=detail)
            recover_detail(db,trial)
            if trial.get('binding_issue')=='NOT_FINAL':
                row['binding_issue']='NOT_FINAL'
                continue
            data=fields.sheet(token)
        except (ValueError,KeyError,IndexError,TypeError):
            continue
        heads=[parties.score_header(h) for h in data['headings'] if re.match(r'^\d+\s',h)]
        teams=list(map(parties.team,item['teams']))
        if (len(set(teams))!=2 or [parties.team(h[2]) for h in heads]!=teams or
                '-'.join(str(h[0]) for h in heads)!=score or
                any(h[1] is not None for h in heads) and not row.get('shootout',{}).get('checked')):
            continue
        trial['detail'].pop('text',None)
        row.update(trial)
        if row.get('match'):
            row.pop('binding_issue',None)
            resolved=[]
            appearances(db,row,data,registry['names'],dated_side(db,row['day'],row['match']),
                        resolved,careers,links,permit)
            out['observations']=resolved
            continue
        review=dict(sha256=token,source='11v11',native=native,local_day=item['day'],teams=item['teams'],
                    competition=competition,score=score,kickoff=row.get('kickoff'),reason=row['status'],
                    binding=row.get('binding_issue'),players=[])
        pending.append(review)
        for side,sections in data['teams'].items():
            if parties.team(side) not in teams:continue
            indices,players=sheet_side(row,side,sections)
            counts=Counter(parties.person(n,side) for labels in indices.values() for n,_ in labels)
            for key,labels in indices.items():
                if len(labels)!=1:continue
                name=labels[0][0]
                options=set(map(str,parties.candidates(registry['names'],name,side)))
                number=key.rsplit('-',1)[-1]
                stable=set(registry['verified'].get(('11v11',number),()))
                anchors=[a for a in links if a['source']=='11v11' and a['number']==number
                         and parties.team(a['side'])==parties.team(side)
                         and a.get('lo','')<=item['day']<a.get('hi','9999-12-31')
                         and parties.independent_target(a,item)
                         and not parties.withdrawn(a,removed|{token})]
                stable.update(str(a['player']) for a in anchors)
                if not (stable or options):continue
                known=(len(stable)==1 and (not options or options==stable) and
                       counts[parties.person(name,side)]==1 and not any(a.get('revoked') for a in anchors))
                player=next(iter(stable)) if known else None
                if permit is not None and not (stable|options)&set(permit):continue
                role,minutes,events=players[key]
                review['players'].append(dict(side=side,location='players/'+key,player=player,
                    candidates=sorted(stable|options),identity='VERIFIED' if known else 'REVIEW',
                    role=role,minutes=minutes,events=events,anchors=[digest(a) for a in anchors]))
    return pending


def recover_detail(db,row):
    """A missing format does not erase an independently attested fixture."""
    item,detail = row['item'],row['detail']
    day = item['day']
    if awaiting_clock(row):
        if re.search(r'\b(?:abandoned|postponed)\b',detail['text'],re.I):
            row['binding_issue']='NOT_FINAL'
            return
        _,_,competition,_,_=nt.detail_context(detail,item)
        row.update(local_day=day,competition=competition)
    expected = ' v '.join(item['teams'])+datetime.fromisoformat(day).strftime(', %d %B %Y')
    if detail['headings']!=[expected]:
        return
    normalized=nt.normal_score(item['score'])
    a,b=map(int,normalized.split('-'))
    score=normalized if a==b else str(max(a,b))+'-'+str(min(a,b))+' to '+item['teams'][int(b>a)]
    text=[nt.normal_score(t) for t in detail['labels'].get('Score',[])]
    if text!=[score] and not (len(text)==1 and text[0].split(' :: penalties ')[0]==normalized and
                              ' :: penalties ' in text[0] and text[0].split(' to ')[-1] in item['teams']):
        return
    options = []
    for r in db.execute("""SELECT m.*,h.display_name home,a.display_name away FROM international_matches m
        JOIN football_teams h ON h.team_key=m.home_team_key JOIN football_teams a ON a.team_key=m.away_team_key
        WHERE abs(julianday(m.madrid_date)-julianday(?))<=1 AND h.level='SENIOR' AND a.level='SENIOR' """,(day,)):
        if (list(map(parties.team,item['teams']))==[parties.team(r['home']),parties.team(r['away'])]
                and nt.normal_score(r['score'] or '')==normalized):
            options.append(r)
    bound = {x[0] for x in db.execute("SELECT match_id FROM international_match_provider_ids "
            "WHERE provider='11v11' AND provider_match_id=?",(row['native'],))}
    if row.get('kickoff') and options:
        # Each alias must independently agree. A coincident calendar day
        # does not establish a physical match or permit a global team merge.
        expected=datetime.fromisoformat(row['kickoff'])
        if expected.tzinfo is None or not row.get('competition'):return
        from ..historical_discovery import physical
        def event(teams,stamp,competition,duration,delay=None):
            return dict(domain='N',level='SENIOR',score=normalized,teams=teams,kickoff=stamp,
                        duration=duration,competition=competition,delay_minutes=delay)
        incoming=event(item['teams'],row['kickoff'],row['competition'],row.get('duration'),row.get('delay_minutes'))
        for m in options:
            if m['match_state'] not in ('FINISHED','COMPLETED') or physical(incoming,
                    event([m['home'],m['away']],m['kickoff_utc'],m['competition_key'],m['duration_minutes']))!='ALIAS':
                return
        from itertools import combinations
        if any(clock_relation(a['kickoff_utc'],b['kickoff_utc'])!='COMPATIBLE' for a,b in combinations(options,2)):return
        if len({m['duration_minutes'] for m in options})!=1:return
        row['occurrence_ids']=sorted(m['match_id'] for m in options)
        if bound:options=[m for m in options if m['match_id'] in bound]
        elif len(options)>1:options=[min(options,key=lambda m:m['match_id'])]
    if len(options)==1 and (not bound or bound=={options[0]['match_id']}):
        m = options[0]
        if awaiting_clock(row) and not row.get('kickoff'):
            if (m['match_state'] not in ('FINISHED','COMPLETED') or not m['kickoff_utc'] or
                    parties.competition(m['competition_key'],day)!=parties.competition(row['competition'],day)):
                row['binding_issue']='UNCONFIRMED_OCCURRENCE'
                return
        if m['madrid_date']!=day and not bound and not row.get('kickoff'):
            return
        row.pop('binding_issue',None)
        row.update(match=m['match_id'],teams=[m['home_team_key'],m['away_team_key']],day=parties.madrid(m['kickoff_utc']) if m['kickoff_utc'] else m['madrid_date'],kickoff=m['kickoff_utc'],
                   scope='INDEPENDENT_OCCURRENCE',clock_source='canonical' if m['duration_minutes'] else None,
                   duration=m['duration_minutes'])
    else:
        row['binding_issue'] = 'AMBIGUOUS_OR_CONFLICT' if options else 'NO_OCCURRENCE'


def identify_issue(candidates,opposed):
    if not candidates:
        return 'NO_NAME_MATCH'
    if len(candidates)>1:
        return 'MULTIPLE'
    if candidates & opposed:
        return 'TEAM_CONFLICT'
    return 'DATED_EVIDENCE_REQUIRED'


def national_duration(status,events):
    period=status.get('halfs') or {}
    reason=status.get('reason') or {}
    code=(reason.get('short') or '').upper()
    if reason.get('longKey')=='afterpenalties':
        # The provider uses 121 for the shootout even after a regulation draw.
        from ..historical_catalogue import regulation_to_shootout
        if (period.get('gameEnded') and period.get('secondHalfEnded') and
                period.get('firstExtraHalfStarted') and period.get('secondExtraHalfStarted') and
                len(events)>=2 and events[-1]['type']=='PenaltyShootout' and
                events[-2]['type']=='Half' and events[-2]['time']==120 and events[-2]['halfStrShort']=='AET'
                and not any(e['type']=='PenaltyShootout' for e in events[:-1])):
            return 120
        try:
            return regulation_to_shootout(status,events)
        except (ValueError,KeyError,TypeError):
            return None
    if period.get('secondExtraHalfEnded') or code=='AET':return 120
    if code=='FT' and period.get('secondHalfEnded') and not any(
            period.get(k) for k in ('firstExtraHalfStarted','secondExtraHalfStarted')):return 90


def match_context(panel,claims,*,bound=False):
    from squad_pipeline.international_discovery import level
    g,h = panel['general'],panel['header']
    status = h['status']
    require(g.get('finished') and status.get('finished') and not status.get('awarded')
            and not status.get('cancelled') and g.get('gender') in (None,'male'),'RESULT_REVIEW')
    require(all(g.get(s+'TeamIsNationalTeam') is not False for s in ('home','away')),'NATIONAL_TYPE')
    ids = [str(g[k]['id']) for k in ('homeTeam','awayTeam')]
    teams = [g[k]['name'] for k in ('homeTeam','awayTeam')]
    tiers=[level(t) for t in teams]
    require(len(set(ids))==2 and all(re.fullmatch('[1-9][0-9]*',i) for i in ids) and len(set(tiers))==1,'LEVEL')
    require(level(g.get('leagueName') or '') in ('SENIOR',tiers[0]),'LEVEL')
    require(not any(re.search(r"\b(?:Women(?:'s)?|Female|Girls|Ladies)\b",name,re.I)
                    for name in [*teams,g.get('leagueName') or '']),'NATIONAL_SCOPE')
    require(all(t.get('gender') in (None,'male') for t in [g['homeTeam'],g['awayTeam'],*h['teams']]),'NATIONAL_SCOPE')
    require([str(t['id']) for t in h['teams']]==ids,'HEADER_IDS')
    require(all(type(t.get('score')) is int and t['score']>=0 for t in h['teams']),'SCORE')
    kick = datetime.fromisoformat(g['matchTimeUTCDate'])
    require(kick.tzinfo and clock_relation(kick,status['utcTime'])=='COMPATIBLE','KICKOFF')
    day = nt.madrid(kick.isoformat())
    require('2024-07-01'<=day<'2026-07-01' and (claims or bound),'WINDOW')
    for c in claims:
        require(panel['native']==c['native'] and c['ids']==ids,'ORDERED_TEAMS')
        if c.get('kind')=='calendar':
            # Missing gender is not a contradiction. New fixtures must still
            # prove both team identities independently in personal_fixture.
            require(all(g.get(s+'TeamIsNationalTeam') is True for s in ('home','away'))
                    and tiers[0]=='SENIOR','NATIONAL_SCOPE')
            if c.get('score'):
                require(re.sub(r'\s+','',c['score']).replace(':','-')==
                        '-'.join(str(t['score']) for t in h['teams']),'CALENDAR_SCORE')
        from .identity import national_label
        require(len(c['teams'])==2 and all(national_label(x,t)==national_label(y,t)
                for x,y,t in zip(teams,c['teams'],tiers)),'TEAM_LABEL_CONFLICT')
        require(clock_relation(kick,c['kickoff'])=='COMPATIBLE','MOVED')
        if c.get('kind')=='calendar' and c.get('via')=='report' and c['competition'] is None:
            # Recent form discloses the fixture, not its competition. The full
            # match must supply it and personal_fixture checks existing bindings.
            require(c.get('score') and str(g.get('leagueId')).isdigit(),'COMPETITION')
        else:
            require(c['competition'] in {str(g.get('leagueId')),str(g.get('parentLeagueId'))},'COMPETITION')
    duration=national_duration(status,panel.get('period_events',[]))
    return dict(ids=ids,teams=teams,level=tiers[0],day=day,kickoff=kick.isoformat(),duration=duration,
                score='-'.join(str(t['score']) for t in h['teams']),
                competitions=sorted({str(g[k]) for k in ('parentLeagueId','leagueId') if g.get(k)}),
                competition=next((c['competition'] for c in claims if c['competition']),
                                 str(g.get('parentLeagueId') or g.get('leagueId'))))


def reported_role(row,history,duration):
    values = [n for n in history if n is not None]
    if row.get('minutes') is not None:
        values.append(row['minutes'])
    require(not row['state'].startswith('REVIEW') and all(type(n) is int and 0<=n<=(duration or 120)
            for n in values),'STAT_REVIEW')
    if len(set(values))>1:
        require(min(values)>0 and max(values)-min(values)<=5,'MINUTE_CONFLICT')
    minutes = values[-1] if values and values[-1]>0 else None
    return ('SUBSTITUTE_USED' if row['role']=='LISTED' and minutes else row['role']),minutes


def personal_fixture(db,ctx,native,proof):
    """Match ordered sides, UTC, result and provider bindings without merging team entities."""
    from squad_pipeline.international_store import put_match,team
    from squad_pipeline.canonical_fixture import resolve_entity
    kick = datetime.fromisoformat(ctx['kickoff'])
    prior = db.execute("SELECT match_id FROM international_match_provider_ids WHERE provider='FotMob' "
                       "AND provider_match_id=?",(native,)).fetchone()
    from .identity import national_label
    tier=ctx.get('level','SENIOR')
    sides = []
    expired_binding=False
    for tid,label in zip(ctx['ids'],ctx['teams']):
        bindings={r[0] for r in db.execute("SELECT team_key FROM football_team_provider_ids "
                  "WHERE provider='FotMob' AND provider_team_id=? AND evidence_id IS NOT NULL "
                  "AND (valid_from IS NULL OR valid_from<=?) AND (end_exclusive IS NULL OR end_exclusive>?)",
                  (tid,ctx['day'],ctx['day']))}
        require(len(bindings)<=1,'TEAM_PROVIDER_CONFLICT')
        bound=tuple(bindings)
        if not bound and db.execute("""SELECT 1 FROM football_team_provider_ids
                WHERE provider='FotMob' AND provider_team_id=? AND evidence_id IS NOT NULL""",
                (tid,)).fetchone():
            expired_binding=True
        central = resolve_entity(db,'TEAM','FotMob',provider_id=tid)
        require(not bound or not central or bound[0]==central,'TEAM_REGISTRY_CONFLICT')
        fixed = bound[0] if bound else central
        options = {k for k,name in db.execute("SELECT team_key,display_name FROM football_teams "
                  "WHERE level=? AND team_type='NATIONAL'",(tier,))
                   if national_label(name,tier)==national_label(label,tier)}
        if tier!='SENIOR':require(bound and fixed in options,'AGE_BINDING')
        require(not fixed or fixed in options,'TEAM_PROVIDER_CONFLICT')
        sides.append(({fixed} if fixed else options,options))
    candidates = []
    scoped={}
    unresolved=set()
    for m in db.execute("SELECT * FROM international_matches WHERE abs(julianday(madrid_date)-julianday(?))<=1",(ctx['day'],)):
        pair = [m['home_team_key'],m['away_team_key']]
        if not any(k in options for k in pair for _,options in sides):
            continue
        ordered=all(k in choices for k,(choices,_) in zip(pair,sides))
        other=datetime.fromisoformat(m['kickoff_utc']) if m['kickoff_utc'] else None
        if prior and prior[0]!=m['match_id']:continue
        if clock_relation(other,kick)!='COMPATIBLE':
            same_pair=any(all(k in options for k,(_,options) in zip(order,sides))
                          for order in (pair,pair[::-1]))
            if same_pair or not other or not other.tzinfo or abs((other-kick).total_seconds())<=7200:
                unresolved.add('TIME_CONFLICT')
            continue
        if not ordered:
            from .physical import friendly_orientation
            # Never rebind teams or admit new appearances from a scoped match.
            labels=[db.execute("SELECT display_name FROM football_teams WHERE team_key=? "
                "AND level='SENIOR' AND team_type='NATIONAL'",(k,)).fetchone() for k in pair]
            orientation=None
            if (tier=='SENIOR' and all(labels) and m['match_state'] in ('FINISHED','COMPLETED')
                    and all(len(choices)==1 for choices,_ in sides)):
                orientation=friendly_orientation(dict(ctx,sides=list(map(parties.team,ctx['teams']))),
                    dict(sides=[parties.team(x[0]) for x in labels],duration=m['duration_minutes'],
                         kickoff=m['kickoff_utc'],competition=m['competition_key'],
                         score=re.sub(r'\s+','',m['score'] or '').replace(':','-')))
            aligned=pair[::-1] if orientation=='REVERSED' else pair
            if not orientation or not all(k in options for k,(_,options) in zip(aligned,sides)):
                unresolved.add('ORDER_OR_TEAM_CONFLICT')
                continue
            scoped[m['match_id']]=orientation
            candidates.append((m['match_id'],aligned,m['duration_minutes']))
            continue
        require(m['match_state'] in ('FINISHED','COMPLETED') and
                re.sub(r'\s+','',m['score'] or '').replace(':','-')==ctx['score'],'SCORE_CONFLICT')
        require(not m['duration_minutes'] or not ctx['duration'] or m['duration_minutes']==ctx['duration'],'DURATION_CONFLICT')
        if str(m['competition_key']).isdigit():
            require(str(m['competition_key']) in ctx.get('competitions',[ctx['competition']]),'COMPETITION_CONFLICT')
        candidates.append((m['match_id'],pair,m['duration_minutes'] or ctx['duration']))
    required={c['required_match'] for c in proof.get('career',[]) if c.get('required_match')}
    if required:
        require(len(candidates)==1 and required=={candidates[0][0]},'BACKLINK_BINDING')
    if candidates:
        require(len(candidates)==1 and not unresolved and (not prior or prior[0]==candidates[0][0]),'PROVIDER_CONFLICT')
        if scoped:
            proof.update(scope='EXISTING_PLAYER_ONLY',orientation=scoped[candidates[0][0]])
        return candidates[0]
    if unresolved:raise ValueError(sorted(unresolved)[0])
    require(tier=='SENIOR' and not prior and ctx['duration'] and all(len(options)<=1 for options,_ in sides),'NEW_FIXTURE_REVIEW')
    # Explicit contradictions have already been checked in match_context.
    # An absent optional field must not create a second admission policy.
    require(proof['national_flags'] and not expired_binding,'NEW_FIXTURE_SCOPE')
    eid = evidence(db,proof,'MATCH_REPORT','RAW_RESPONSE_VERIFIED')
    keys = [next(iter(options)) if options else team(db,label,'SENIOR',eid,'FotMob',tid)
            for (options,_),label,tid in zip(sides,ctx['teams'],ctx['ids'])]
    require(keys[0]!=keys[1],'TEAM_COLLISION')
    match = dict(match_id='nt_'+digest([ctx['day'],keys,ctx['competition'],'SENIOR'])[:24],
        home_team_key=keys[0],away_team_key=keys[1],kickoff_utc=ctx['kickoff'],madrid_date=ctx['day'],
        competition_key=ctx['competition'],match_state='COMPLETED',score=ctx['score'],duration_minutes=ctx['duration'],
        extra_time_status='EXTRA_TIME' if ctx['duration']==120 else 'REGULATION',
        identity_status='VERIFIED_PROVIDER_RECORD',metadata_json=encoded(dict(source=proof,level='SENIOR')))
    return put_match(db,match,'FotMob',native,eid),keys,ctx['duration']


def check_substitutions(fields,observations):
    """Check the event stream independently of the player-stat value for disputed Sky clocks."""
    for row in observations:
        if row.get('source')!='FotMob' or row.get('outcome')!='CONFLICT' or not row.get('minutes'):continue
        token=row['sha256']
        if token not in fields.paths or not row.get('source_match'):continue
        try:panel=fields.panel(token,row['source_match'])
        except ValueError:continue
        found=[r for r in panel['players'] if r['native']==row['native']]
        if len(found)!=1 or found[0]['state']!='EXACT_STAT' or found[0]['minutes']!=row['minutes']:continue
        person=found[0]
        if person['role']!=row['role'] or person['role'] not in ('STARTER','SUBSTITUTE_USED'):continue
        transitions=[]
        for event in panel.get('swaps',[]):
            if event['home']!=(person['side']=='homeTeam'):continue
            if row['native'] in event['players']:transitions.append(event)
        if len(transitions)!=1:continue
        event=transitions[0]
        starter=row['role']=='STARTER'
        if event['players'][int(starter)]!=row['native']:continue
        expected=event['minute'] if starter else 90-event['minute']
        if abs(row['minutes']-expected)<=1:
            row['events']=dict(swap=event,stat=row['minutes'],role=row['role'])


def personal_sheet(db,panel,source,record,observations,registry=None,permit=None):
    claims = source['claims']
    bound=not claims and db.execute("SELECT 1 FROM international_match_provider_ids "
             "WHERE provider='FotMob' AND provider_match_id=?",(panel['native'],)).fetchone() is not None
    ctx = match_context(panel,claims,bound=bound)
    g = panel['general']
    proof = dict(provider='FotMob',url=record['url'],sha256=record['sha256'],location='general+header',
                 provider_match_id=panel['native'],career=claims,gender=g.get('gender'),
                 national_flags=all(g.get(s+'TeamIsNationalTeam') is True for s in ('home','away')))
    mid,teams,duration = atomic(db,lambda:personal_fixture(db,ctx,panel['native'],proof))
    record.update(match=mid,teams=teams,day=ctx['day'],duration=duration,
                  status='PARSED' if panel['players'] else 'NO_LINEUP')
    if proof.get('orientation'):
        record.update(scope=proof['scope'],orientation=proof['orientation'])
    counts = Counter(r['native'] for r in panel['players'])
    for row in panel['players']:
        native = row['native']
        entry = dict(match=mid,team=None,role=row['role'],minutes=row['minutes'],native=native,
                     player=None,candidates=[],name=row['name'],sha256=proof['sha256'],source='FotMob',
                     source_match=panel['native'],day=ctx['day'],outcome='IDENTITY_REVIEW')
        observations.append(entry)
        if counts[native]!=1 or row['state']=='IDENTITY_REVIEW' or str(row['club']) not in ctx['ids']:
            continue
        own = teams[ctx['ids'].index(str(row['club']))]
        ids={int(p) for p in registry['verified'].get(('FotMob',native),())} if registry else {
            r[0] for r in db.execute("SELECT player_id FROM verified_identity_links WHERE provider='FotMob' AND provider_player_id=?",(native,))}
        entry.update(team=own,candidates=sorted(map(str,ids)))
        if len(ids)!=1:
            entry['outcome'] = 'NO_NATIVE_LINK' if not ids else 'IDENTITY_CONFLICT'
            continue
        pid, = ids
        if permit is not None and str(pid) not in permit:
            entry['outcome']='OUTSIDE_SCOPE'
            continue
        personal = [c for c in claims if c.get('provider_player')==native]
        if any(c['represented']!=str(row['club']) or c['pid']!=str(pid) for c in personal):
            entry['outcome'] = 'IDENTITY_CONFLICT'
            continue
        if proof.get('orientation') and not db.execute(
                "SELECT 1 FROM international_appearances WHERE player_id=? AND match_id=? AND represented_team_key=?",
                (pid,mid,own)).fetchone():
            entry['outcome']='OCCURRENCE_REVIEW'
            continue
        if db.execute("SELECT 1 FROM international_appearances WHERE player_id=? AND match_id=? "
                      "AND represented_team_key<>?",(pid,mid,own)).fetchone():
            entry['outcome'] = 'TEAM_CONFLICT'
            continue
        entry.update(player=str(pid),outcome='OBSERVED')
        try:
            role,mins = reported_role(row,[c['minutes'] for c in personal],duration)
            entry.update(role=role,minutes=mins)
            if role=='LISTED':
                continue
            data = dict(proof,location='lineup/'+row['path'],label=row['name'],player_key=native,reported=True,
                        history=personal,stat=row['minutes'],represented_id=str(row['club']))
            entry['outcome'] = atomic(db,lambda:promote(db,mid,pid,own,ctx['day'],role,mins,data))
        except (ValueError,KeyError,TypeError,sqlite3.IntegrityError) as exc:
            entry['outcome'] = 'REVIEW:'+str(exc)[:100]


def independent_numbers(db, observations):
    """Cross-check a provider number on a game also proven by a different source."""
    numbers = defaultdict(set)
    for x,other in parties.report_pairs(observations):
        if not db.execute("""SELECT 1 FROM international_fact_evidence e
             JOIN persistent_source_evidence p USING(evidence_id)
             WHERE e.match_id=? AND e.player_id=? AND p.body_sha256=?""",
             (x['match'],x['player'],other['sha256'])).fetchone():
            continue
        key = (x['native'],identity(x['name']),x['team'],x['player'])
        numbers[key].add((x['match'],x['sha256'],other['source'],other['sha256']))
    return numbers


def corroborations(db, records, aliases):
    """Produce independent evidence, never write facts from a second resolver."""
    numbers=independent_numbers(db,records)
    for row in records:
        if row.get('source')!='11v11' or not row.get('player') or row.get('identity_anchor'):
            continue
        k=(row['native'],identity(row['name']),row['team'],row['player'])
        for mid,token,provider,other in sorted(numbers.get(k,())):
            if row['sha256']!=token:continue
            yield dict(source='11v11',number=row['native'].rsplit('-',1)[-1],side=row['side'],
                       player=row['player'],method='DUAL_REPORT',match=mid,physical=aliases.get(mid,mid),
                       proof=[token,other,provider],locator=row['location'],role=row['role'])


def sky_occurrence(db,panel,url,token,registry,contexts,opts,bound):
    """Require independently observed final score, stage, side order and UTC."""
    from .identity import team
    from squad_pipeline.international_discovery import level
    stamp=datetime.fromisoformat(panel['start'].replace('Z','+00:00'))
    exact={m for m in opts if contexts[m]['kickoff_utc'] and
        clock_relation(contexts[m]['kickoff_utc'],stamp)=='COMPATIBLE'}
    if bound:
        require(len(bound)==1 and bound[0] in exact,'PROVIDER_CONFLICT')
        return bound[0]
    if len(exact)==1 and exact==set(opts):return next(iter(exact))
    require(not opts,'MATCH_NOT_UNIQUE' if exact else 'MOVED')
    extra=panel['status']=='8' and panel.get('after_extra_time') and len(panel.get('penalties',[]))==1
    require(panel.get('canonical')==[url] and (panel['status']=='4' or extra) and
            re.fullmatch('[0-9]+-[0-9]+',panel['score']),'FINAL_HEADER_REQUIRED')
    labels=panel['teams']
    require(len(labels)==2 and team(labels[0])!=team(labels[1]) and
            all(level(x)=='SENIOR' for x in labels),'LEVEL_REQUIRED')
    title=panel['title']
    if extra and title.endswith('. FIFA World Cup European Qualifying Play-off Finals.'):
        require(len(set(panel['score'].split('-')))==1,'SHOOTOUT_SCORE')
        competition='OFFICIAL_COMPETITION:FIFA_WCQ_UEFA'
    elif title.endswith('. International Match.') and not extra:competition='INTERNATIONAL_FRIENDLY'
    elif re.search(r'[.] FIFA World Cup Group [A-L][.]$',title):competition='OFFICIAL_COMPETITION:FIFA_WORLD_CUP'
    else:raise ValueError('COMPETITION_REVIEW')
    day=nt.madrid(panel['start'])
    require('2024-07-01'<=day<'2026-07-01' and stamp.tzinfo is not None,'OUTSIDE_SCOPE')
    for old in contexts.values():
        if old['kickoff_utc'] and abs((datetime.fromisoformat(old['kickoff_utc'].replace('Z','+00:00'))-stamp).total_seconds())<86400:
            require(not {team(old['home']),team(old['away'])}.intersection(map(team,labels)),'NEARBY_GAME')
    event=dict(provider='Sky',native=SKY.fullmatch(url)[1],teams=labels,level='SENIOR',
        competition=competition,score=panel['score'],day=day,kickoff=panel['start'],duration=120 if extra else 90,
        shootout=panel['penalties'][0] if extra else None,
        source=dict(url=url,sha256=token,title=title,status=panel['status']))
    def insert():
        mid,_=nt.fixture(db,event,registry)
        require(mid not in contexts,'EXISTING_FIXTURE_REVIEW')
        db.execute("UPDATE international_matches SET identity_status='VERIFIED_PROVIDER_RECORD' WHERE match_id=?",(mid,))
        return mid
    mid=atomic(db,insert)
    contexts[mid]=dict(db.execute('SELECT * FROM international_matches WHERE match_id=?',(mid,)).fetchone(),
                       home=labels[0],away=labels[1])
    return mid


def replay(db, baseline, refs, fields, zones, careers, *, links, permit, registry):
    """Adjudicate a single planned set. No implicit database-wide source discovery."""
    paths=fields.paths
    fixtures,panels,observations,clubs=[],[],[],[]
    routes={u:[r['sha256']] for u,r in refs.items() if r.get('sha256') in paths}
    seen = set()
    for directory in baseline['directories']:
        for item in directory.get('match_links', []):
            url = item['url']
            if item.get('provider') != '11v11':
                continue
            for token in routes.get(url,[]):
                key = (digest(item), token)
                if key in seen:
                    continue
                seen.add(key)
                row = dict(url=url, sha256=token, directory=directory['url'], item=item)
                fixtures.append(row)
                try:
                    row['native'] = url.rstrip('/').rsplit('-',1)[-1]
                    row['detail'] = dict(fields.read('11v11:head',token,retain_detail))
                    row['day'] = item['day']
                    from .collect import detail_zones
                    local = detail_zones(row['detail'],nt.fixture_zones(item,zones,(),directory=True))
                    event = nt.historical_detail(row['detail'],item,local)
                    row.update(duration=event['duration'],local_day=item['day'],zone=event.get('local_zone'),competition=event['competition'],clock=event.get('clock'))
                    event['source'] = dict(url=url, sha256=token, directory=directory['url'],
                                           directory_sha256=None if directory.get('retained_extract') else refs.get(directory['url'], {}).get('sha256'),
                                           scope='FIXTURE_ONLY')
                    delay=re.search(r'kick[- ]?off (?:was )?delayed by (\d+|ten) minutes',row['detail']['text'],re.I)
                    if delay and event.get('clock',{}).get('actual'):
                        event['delay_minutes']=10 if delay[1].lower()=='ten' else int(delay[1])
                    row.update(kickoff=event['kickoff'],day=event['day'],delay_minutes=event.get('delay_minutes'))
                    mid, teams = store_event(db,event,registry)
                    if event.get('alias_evidence'):
                        row['competition_alias'] = event['alias_evidence']
                    row.update(match=mid, teams=teams, status='BOUND', day=event['day'],kickoff=event['kickoff'])
                except (ValueError, KeyError, TypeError, IndexError, sqlite3.IntegrityError) as exc:
                    row.update(status=str(exc)[:100])
                    if hasattr(exc,'witness'):
                        row.update(exc.witness)
                    if row['status']=='MULTIPLE_SAME_TEAM_FIXTURES':
                        row['kickoff']=event['kickoff']
                        row['day']=event['day']
                    if hasattr(exc,'differences'):
                        row['differences'] = exc.differences
                        scoped_occurrence(db,row,event)
                    if not row.get('match') and row.get('detail') and row.get('native'):
                        recover_detail(db,row)
    for url,source in sorted(baseline.get('personal',{}).items()):
        token = source['sha256']
        native = url.rsplit('/',1)[-1]
        record = dict(url=url,sha256=token,native=native,provider='FotMob',claims=source['claims'])
        panels.append(record)
        try:
            panel = fields.panel(token,native)
            personal_sheet(db,panel,source,record,observations,registry,permit)
        except (ValueError,KeyError,TypeError,AttributeError,IndexError,sqlite3.IntegrityError) as exc:
            record['status'] = str(exc)[:100]
    for item in baseline['club']:
        result = item['result']
        token = result.get('sha256')
        row = dict(url=item['url'],directories=[t for t in result.get('directories',[]) if t in fields.decoded or t in fields.hits],
                   expected_competition=item.get('competition'), units=result.get('units') or [item['unit']], sha256=token)
        clubs.append(row)
        try:
            data = fields.panel(token,item['url'].split('/')[-1])
            row.update(data, status='OBSERVED' if data['players'] else 'NO_LINEUP')
        except (ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            row['status'] = str(exc)[:100]
    names=registry['names']
    for row in clubs:
        if row.get('players'):
            try:
                club_evidence(db,row,names)
                promote_club(db,row,paths[row['sha256']])
            except (ValueError,KeyError,TypeError,AttributeError,IndexError,sqlite3.IntegrityError) as exc:
                row['review'] = str(exc)[:100]
    lookup = defaultdict(set)
    contexts = {}
    for r in db.execute('''SELECT m.*,h.display_name home,a.display_name away FROM international_matches m
        JOIN football_teams h ON m.home_team_key=h.team_key JOIN football_teams a ON m.away_team_key=a.team_key
        WHERE m.madrid_date>='2024-07-01' AND m.madrid_date<'2026-07-01' '''):
        contexts[r['match_id']] = dict(r,madrid_date=nt.madrid(r['kickoff_utc']) if r['kickoff_utc'] else r['madrid_date'])
        if r['kickoff_utc']:
            lookup[(parties.team(r['home']), parties.team(r['away']), nt.madrid(r['kickoff_utc']))].add(r['match_id'])
    ids = defaultdict(set)
    for mid, native, url, token in db.execute('''SELECT b.match_id,b.provider_match_id,p.source_url,p.body_sha256
        FROM international_match_provider_ids b LEFT JOIN persistent_source_evidence p USING(evidence_id)
        WHERE b.provider='Sky' '''):
        ids[str(native)].add(mid)
        if url and SKY.fullmatch(url):
            ids[SKY.fullmatch(url)[1]].add(mid)
    for url, tokens in sorted(routes.items()):
        match = SKY.fullmatch(url)
        if not match:
            continue
        for token in sorted(tokens):
            row = dict(url=url, sha256=token, bound=sorted(ids[match[1]]))
            panels.append(row)
            try:
                panel = fields.read('Sky:sheet',token,unpack_sky)
                pair=tuple(map(parties.team,panel['teams']))
                opts=set(lookup[(*pair,nt.madrid(panel['start']))])
                opts.update(m for m,x in contexts.items() if x.get('kickoff_utc') and
                            (parties.team(x['home']),parties.team(x['away']))==pair and
                            clock_relation(x['kickoff_utc'],panel['start'])=='COMPATIBLE')
                mid=sky_occurrence(db,panel,url,token,registry,contexts,opts,row['bound'])
                opts.add(mid)
                row.update(match=mid, issues=panel['issues'])
                sky_rows(db, panel, contexts[mid], url, token, names, dated_side(db,contexts[mid]['madrid_date'],mid), observations, careers)
                row['status'] = 'PARSED' if panel['people'] else 'NO_LINEUP'
            except (ValueError, KeyError, TypeError, AttributeError, IndexError, UnicodeError, sqlite3.IntegrityError) as exc:
                row['status'] = str(exc)[:100]
    # Apply FotMob, then Sky, then derived clocks in minute policy order.
    for row in fixtures:
        if row.get('sha256') and row['sha256'] in paths:
            try:
                data = fields.sheet(row['sha256'])
                appearances(db,row,data,names,dated_side(db,row.get('day'),row.get('match')),observations,careers,links,permit)
            except (ValueError,KeyError,TypeError,AttributeError,IndexError) as exc:
                row['panel_review'] = str(exc)[:100]
    for row in fixtures:
        if row.get('detail'):
            row['detail'].pop('text',None)
    return dict(fixtures=fixtures, panels=panels, observations=observations, clubs=clubs)


def bound_person(db, row, pid, expected=(), numbers=None):
    """Physical match, date, side and identity are separate from the clock."""
    pid=str(pid)
    mid,team=row.get('match'),row.get('team')
    match=db.execute('SELECT madrid_date,home_team_key,away_team_key FROM international_matches '
                     'WHERE match_id=?',(mid,)).fetchone()
    if not match or not row.get('sha256') or not team or team not in tuple(match)[1:]:
        return 'MISSING_MATCH_PROOF'
    if (row.get('day') and row['day']!=match[0]) or (expected and team not in expected):
        return 'DATE_OR_SIDE_CONFLICT'
    other=match[1] if team==match[2] else match[2]
    if int(pid) in dated_side(db,match[0],mid)[other]:
        return 'OPPOSING_SIDE'
    existing=db.execute('SELECT represented_team_key,participation_status,minutes FROM '
        'international_appearances WHERE player_id=? AND match_id=?',(pid,mid)).fetchone()
    if existing and (existing[0]!=team or (row.get('outcome')!='RECONCILED' and existing[2] is not None and row.get('minutes') is not None
                                            and existing[2]!=row['minutes'])):
        return 'FACT_CONFLICT'
    if str(row.get('player'))==pid and existing and row.get('outcome') in ('EXISTING','RECONCILED','ADD','FILL'):
        return 'FACT_BOUND'
    if [str(p) for p in row.get('candidates') or []]!=[pid]:
        return 'AMBIGUOUS'
    if row.get('source')=='11v11':
        key=(row.get('native'),identity(row.get('name','')),team,pid)
        if any(a[0]!=mid and a[1]!=row['sha256'] for a in (numbers or {}).get(key,())):
            return 'INDEPENDENT_ID_REVIEW'
    return 'NEED_VERIFIED_NUMBER_OR_SAME_GAME_SHEET'


def evidence_index(db,output,views):
    """Only a panel already bound by the ordered fixture parser can supply aliases."""
    aliases=defaultdict(set)
    if any(p.get('provider')=='FotMob' for p in output.get('panels',[])):
        for native,mid in db.execute("""SELECT i.provider_match_id,i.match_id
            FROM international_match_provider_ids i JOIN international_matches m USING(match_id)
            JOIN persistent_source_evidence e USING(evidence_id)
            WHERE i.provider='FotMob' AND e.body_sha256 IS NOT NULL"""):
            aliases['fotmob:'+str(native)].add(mid)
    for panel in output.get('panels',[]):
        if panel.get('provider')!='FotMob' or panel.get('status')!='PARSED' or not panel.get('sha256'):
            continue
        m=db.execute('SELECT madrid_date,home_team_key,away_team_key FROM international_matches '
                     'WHERE match_id=?',(panel.get('match'),)).fetchone()
        if m and list(m)==[panel.get('day'),*panel.get('teams',[])]:
            aliases['fotmob:'+str(panel['native'])].add(panel['match'])
    sides=defaultdict(set)
    loads=set()
    for group in views.values():
        for pid,x in group.items():
            for day,mid,side in x['possible']+x.get('explore',[]):
                sides[mid,pid].add(side)
            loads.update((mid,pid) for _,kind,mid,*_ in x['included'] if kind=='N')
    return aliases,sides,loads,independent_numbers(db,output['observations'])


def cross_source(rows):
    """Identity only. Independent existing observations, excluding the held-out physical events."""
    peers=defaultdict(list)
    for r in rows:
        if r['source'] in ('Sky','FotMob') and r.get('player') and r['outcome']=='EXISTING':
            peers[r['match'],r['team'],identity(r['name'])].append(r)
    out=[]
    for r in rows:
        if r['source']!='11v11' or not r.get('match') or not r.get('team'):
            continue
        for q in peers[r['match'],r['team'],identity(r['name'])]:
            p=q['player']
            if (q['role']!=r['role'] or q['sha256']==r['sha256'] or r.get('candidates')!=[p] or
                q['source']=='Sky' and q.get('candidates')!=[p] or
                q['source']=='FotMob' and str(q.get('native'))!=p):
                continue
            out.append(dict(source='11v11',number=r['native'].rsplit('-',1)[-1],side=r['side'],player=p,
                match=r['match'],method='CROSS_SOURCE',proof=[r['sha256'],q['sha256'],q['source']],
                locator='players/'+r['native'],role=r['role']))
    return out


def reconsider(db,records,fixtures,links,aliases,permit):
    """Apply a new independent number to pending evidence, never infer new anchors here."""
    lookup=defaultdict(list)
    for a in links:
        if a['source']=='11v11':
            lookup[a['number'],parties.team(a['side'])].append(a)
    resolved=[]
    by_token={r['sha256']:r for r in fixtures}
    for o in records:
        if o.get('source')!='11v11' or o['outcome'] not in ('DATED_EVIDENCE_REQUIRED','NO_NAME_MATCH') or not o.get('match'):
            continue
        number=o['native'].rsplit('-',1)[-1]
        candidates=lookup.get((number,parties.team(o['side'])),[])
        mid=aliases.get(o['match'],o['match'])
        proof=[a for a in candidates if a.get('method')=='DUAL_REPORT' and a.get('physical')!=mid
               and parties.independent_target(a,o,mid)
               and a['match']!=o['match'] and o['sha256'] not in a['proof'] and a['locator']==o['location']]
        if not proof or any(a.get('revoked') for a in candidates):continue
        people={a['player'] for a in candidates}
        if len(people)!=1:continue
        if o['candidates']:
            if people!=set(o['candidates']):continue
        else:
            proof=[a for a in proof if a.get('lineup_residual')]
            if not proof:continue
        p,=people
        row=by_token[o['sha256']]
        if row.get('scope')=='EXISTING_PLAYER_ONLY' or permit is not None and p not in permit:continue
        if o['role']=='LISTED' or not o.get('unambiguous'):continue
        opposed=next(t for t in row['teams'] if t!=o['team'])
        if int(p) in dated_side(db,o['day'],o['match'])[opposed]:continue
        evidence=dict(provider='11v11',url=row['url'],sha256=o['sha256'],location=o['location'],
                      identity_proof=proof,label=o['name'],events=o['events'],provider_match_id=row['native'],
                      player_key='11v11:'+number,closed_side=o['closed_side'])
        try:
            action=atomic(db,lambda:promote(db,o['match'],int(p),o['team'],o['day'],o['role'],o['minutes'],evidence))
            o.update(outcome=action,player=p,identity_anchor=o['native'],anchors=proof)
            resolved.append([o['sha256'],number,p,action])
        except (ValueError,KeyError,TypeError,sqlite3.IntegrityError) as exc:
            o['outcome']='REVIEW:'+str(exc)[:100]
    return resolved

def paired_clocks(db,records,panels,fields,permit):
    """A separately verified appearance may borrow a closed clock on that game only."""
    grouped=defaultdict(lambda:defaultdict(list))
    for r in records:
        if (r.get('source') in ('11v11','Sky') and r.get('match') and r.get('team')
                and r.get('day') and len(parties.exact(r.get('name','')))>=2):
            grouped[r['match'],r['team'],r['day'],parties.exact(r['name'])][r['source']].append(r)
    available={r['sha256']:r for r in panels if r.get('status')=='PARSED' and SKY.fullmatch(r.get('url',''))}
    resolved=[]
    for (mid,own,day,_),sources in grouped.items():
        if len(sources['11v11'])!=1 or len(sources['Sky'])!=1:continue
        a,r=sources['11v11'][0],sources['Sky'][0]
        pid=a.get('player')
        if (not pid or permit is not None and pid not in permit or not a.get('unambiguous')
                or not a.get('anchors') or a.get('minutes') is not None or a.get('role')!=r.get('role')
                or a['outcome'] not in ('ADD','EXISTING','PARTIAL') or r.get('player')
                or r['outcome']!='NO_NAME_MATCH' or r['candidates'] or not r.get('minutes')):continue
        panel=available.get(r['sha256'])
        if (not panel or panel.get('match')!=mid or a['sha256']==r['sha256']
                or not all(x['sha256'] in fields.paths and sha(fields.paths[x['sha256']])==x['sha256']
                           for x in (a,r))):continue
        row=db.execute("""SELECT m.duration_minutes FROM international_appearances a
            JOIN international_matches m USING(match_id) WHERE a.match_id=? AND m.madrid_date=?
            AND a.represented_team_key=? AND a.player_id=? AND a.participation_status=?
            AND a.minutes IS NULL""",(mid,day,own,int(pid),a['role'])).fetchone()
        if not row:continue
        sheet=fields.read('Sky:sheet',r['sha256'],unpack_sky)
        if sheet['status'] not in ('4','8'):continue
        clock_minutes=side_clocks(sheet['people'],row[0]).get((r['side'],identity(r['name'])))
        if clock_minutes!=r['minutes']:continue
        proof=sky_proof(panel['url'],r['sha256'],r['side'],r['name'],r['events'],clock_minutes)
        anchors=[dict(link,proof=[*link['proof'],a['sha256']]) for link in a['anchors']]
        proof.update(identity_proof=anchors,appearance_source=a['sha256'],appearance_locator=a['location'])
        try:
            action=atomic(db,lambda:promote(db,mid,int(pid),own,day,a['role'],clock_minutes,proof))
        except (ValueError,KeyError,TypeError,sqlite3.IntegrityError) as exc:
            r['outcome']='REVIEW:'+str(exc)[:100]
            continue
        if action=='FILL':
            r.update(player=pid,outcome=action,anchors=anchors,identity_anchor=a['native'])
            resolved.append([r['sha256'],r['native'],pid,action])
    return resolved


def repair_revision_flags(db, load, withdrawn):
    """Recover only exact null-to-value revisions emitted by the old writer.
    Rejected and superseded evidence is never promoted. No fact is rewritten.
    """
    import hashlib
    import json
    require(db.in_transaction,'SCRATCH_TRANSACTION')
    recovered=[]
    held=[]
    for mid,pid,eid,revision,reason,claim,url,token in list(db.execute('''
        SELECT e.match_id,e.player_id,e.evidence_id,e.accepted,e.decision_reason,e.claim_json,p.source_url,p.body_sha256
        FROM international_fact_evidence e JOIN persistent_source_evidence p USING(evidence_id)
        WHERE e.field_name='lineup_and_minutes' AND e.accepted>1''')):
        fact=db.execute('''SELECT represented_team_key,participation_status,minutes,revision,metadata_json
            FROM international_appearances WHERE match_id=? AND player_id=?''',(mid,pid)).fetchone()
        obj=json.loads(claim)
        meta=json.loads(obj.get('metadata_json') or '{}')
        old=meta.get('previous') or {}
        src=meta.get('source') or {}
        ident=[mid,pid,eid,revision]
        if not (fact and fact[2] and fact[2]>0 and token and token not in withdrawn and
                reason==obj.get('verification_status')=='VERIFIED_PROVIDER_RECORD' and
                src.get('sha256')==token and url==src.get('url') and url.startswith('https://') and
                revision==obj.get('revision')==fact[3] and old.get('revision')==revision-1 and
                tuple(fact)==tuple(obj.get(k) for k in ('represented_team_key','participation_status',
                                   'minutes','revision','metadata_json')) and
                all(x.get('match_id')==mid and x.get('player_id')==pid and
                    x.get('represented_team_key')==fact[0] and x.get('participation_status')==fact[1]
                    for x in [old,obj]) and 'minutes' in old and old['minutes'] is None):
            held.append(ident)
            continue
        raw=load(token)
        if not raw or hashlib.sha256(raw).hexdigest()!=token:
            held.append(ident)
            continue
        require(db.execute('''UPDATE international_fact_evidence SET accepted=1
            WHERE match_id=? AND player_id=? AND evidence_id=? AND accepted=? AND claim_json=?
            AND field_name='lineup_and_minutes' ''',(*ident,claim)).rowcount==1,'REVISION_CHANGED')
        recovered.append(ident+[token])
    return recovered,held
