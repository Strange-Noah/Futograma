"""Played international minutes on verified public post-match player panels."""
from datetime import datetime
import re
import json
from ops.cloud.historical_workload import facts, identity
from ops.cloud.historical_workload.view import plus, active
from squad_pipeline.international_store import digest
from .intake import read, previous, data, require
from .official import evidence
from .corroboration import source
from .tenure import text


def parse(raw):
    page=raw.decode()
    obj=json.loads(json.JSONDecoder().raw_decode(page.split('window.__INITIAL_DATA__=')[1])[0])
    panel,=[v['data'] for k,v in obj['data'].items() if k.startswith('match-lineups?')]
    require(panel['eventStatus']=='PostEvent','UNFINISHED')
    stamps=re.findall(r'"startDate":"(\d{4}-\d+-\d+T\d+:\d+:00Z)"',page)
    urn,=[v['props']['urn'] for k,v in obj['data'].items() if k.startswith('match-lineups?')]
    def events(v):
        if isinstance(v,dict):
            if urn in v.values() and 'startDateTime' in v:
                yield v['startDateTime'].replace('.000Z','Z')
            for value in v.values():
                yield from events(value)
        elif isinstance(v,list):
            for value in v:
                yield from events(value)
    stamp,=set(stamps or list(events(obj)))
    sides=[panel[s+'Team']['name']['fullName'] for s in ('home','away')]
    require(len(set(sides))==2 and all(t.endswith(' U21') for t in sides),'LEVEL')
    title=panel['tournamentName']
    competition={'UEFA U21 Championship':'UEFA_U21_CHAMPIONSHIP',
          'UEFA U21 Championship Qualification':'UEFA_U21_QUALIFIER',
          'U21 National Team Friendlies':'U21_FRIENDLY'}[title]
    score,=set(re.findall(re.escape(sides[0])+r' (\d+) , '+re.escape(sides[1])+r' (\d+) (at Full time|After extra time)',page))
    duration=120 if score[2]=='After extra time' else 90
    players=[]
    if not panel.get('playerStats'):
        for side,label in enumerate(('homeTeam','awayTeam')):
            team=panel[label]['players']
            starters=team['starters']
            bench=team['substitutes']
            changes=set()
            entries=set()
            local=[]
            for player in starters+bench:
                sub=player in bench
                require(all(c['type']=='Yellow Card' for c in player['cards']),'CARD_REVIEW')
                on,off=player.get('substitutedOn'),player.get('substitutedOff')
                require(not on or sub,'STARTER_ENTRY')
                urn=player['urn']
                def tick(event):
                    require(event['periodId'] in (1,2) and 0<event['timeMin']<=110,'CLOCK')
                    return min(event['timeMin'],duration)
                if on:
                    entries.add((player['urn'],on['playerOffUrn'],tick(on)))
                if off:
                    changes.add((off['playerOnUrn'],urn,tick(off)))
                n=None
                if on or not sub:
                    n=(tick(off) if off else duration)-(tick(on) if on else 0)
                    require(0<=n<=duration,'INTERVAL')
                local.append(dict(urn=urn,name=player['name'],substitute=sub,minutes=n,
                                  side=side,side_delta=0,changes=[on,off],derived=True))
            require(entries and entries==changes and len(starters)==11 and
                    sum(x['minutes'] or 0 for x in local)==duration*11,'UNCLOSED_LEDGER')
            players.extend(local)
    for player in panel.get('playerStats') or []:
        require(player['teamName'] in sides,'TEAM')
        values=[r['statValue'] for r in player['stats'] if r['dataField']=='minsPlayed']
        n=values[0] if values else None
        require((not values and player['position']=='Substitute' and not player.get('substitutes')) or
                (len(values)==1 and type(n)==int and 0<=n<=duration),'REPORTED_VALUE')
        players.append(dict(side=sides.index(player['teamName']),name=player['name'],urn=player['urn'],
                            substitute=player['position']=='Substitute',minutes=n,changes=player.get('substitutes') or []))
    require(len({x['urn'] for x in players})==len(players),'DUPLICATE_PLAYER')
    for side in (0,1):
        roster=[x for x in players if x['side']==side]
        for x in roster:
            x['side_delta']=sum(y['minutes'] or 0 for y in roster)-duration*11
        require(sum(not x['substitute'] for x in roster)==11,'STARTERS')
    return dict(teams=sides,day=identity.madrid(stamp),kickoff=datetime.fromisoformat(stamp).isoformat(),
                competition='OFFICIAL_COMPETITION:'+competition,level='U21',duration=duration,
                score='-'.join(score[:2])),players


def bind(db,game):
    actual=[]
    for mid,day,t,d,h,a,score,hk,ak in db.execute("""select m.match_id,m.madrid_date,m.kickoff_utc,m.duration_minutes,
            h.display_name,a.display_name,m.score,m.home_team_key,m.away_team_key
            from international_matches m join football_teams h on m.home_team_key=h.team_key
            join football_teams a on m.away_team_key=a.team_key where h.level='U21' and a.level='U21'
            and abs(julianday(m.madrid_date)-julianday(?))<=1""",(game['day'],)):
        pair=lambda sides:[identity.team(re.sub(r' U21$','',s)) for s in sides]
        if pair([h,a])!=pair(game['teams']):
            continue
        require(score==game['score'] and d==game['duration'] and day==game['day']
                and t and abs((datetime.fromisoformat(t)-datetime.fromisoformat(game['kickoff'])).total_seconds())<=1800,
                'YOUTH_HEADER')
        actual.append((mid,[hk,ak]))
    if actual:
        match,=actual
        return match
    mid,keys=facts.nt.fixture(db,game)
    db.execute("update international_matches set identity_status='VERIFIED_PROVIDER_RECORD' where match_id=?",(mid,))
    return mid,keys


def supplement(db,job,events):
    db.execute('create table intake_youth(url text primary key, sha256 text, details text)')
    if not (job.work/'second-pass.json').exists():
        return
    config=read(job.work/'second-pass.json').get('youth',{})
    people=config.get('players',{})
    for record in config.get('reports',[]):
        raw=source(job.work,record)
        game,rows=parse(raw)
        url=record['url']
        rec=previous(job.work/record['bucket'])[url]
        game.update(native=url.rstrip('/').split('/')[-1],provider='BBC',
                    source=dict(url=url,sha256=rec['sha256'],acquired_at=rec['response_timestamp']))
        day=game['day']
        results=[]
        match=None
        for x in rows:
            if x['urn'] not in people:
                continue
            info=people[x['urn']]
            pid=info['pid']
            name=info['name']
            require(identity.key(name.split()[0])==identity.key(x['name']['first'].split()[0])
                    and identity.key(name.split()[-1])==identity.key(x['name']['last'].split()[0])
                    and db.execute('select display_name from players where player_id=?',(pid,)).fetchone()[0]==name
                    and game['teams'][x['side']]==info['team'],'IDENTITY')
            results.append([pid,x['minutes'],x['urn']])
            if not x['minutes']:
                continue
            if x['side_delta']:
                # An unrelated interval must not invent or suppress another player's minutes.
                change,=x['changes']
                require(not x['substitute'] and change['playerSubbedOutId']==x['urn'] and
                        change['timeLabel']['value']==str(x['minutes'])+"'" and any(
                        y['urn']==change['playerSubbedInId'] and y['substitute'] and y['side']==x['side']
                        and y['minutes']==game['duration']-x['minutes'] for y in rows),'INDEPENDENT_CLOCK')
            if match is None:
                match=bind(db,game)
            mid,teams=match
            require(not db.execute("""select 1 from international_appearances a join international_matches m using(match_id)
                where a.player_id=? and abs(julianday(m.madrid_date)-julianday(?))<=1""",(pid,day)).fetchone(),'YOUTH_NEARBY')
            proof=dict(game['source'],provider='BBC',provider_match_id=game['native'],player_key=x['urn'],
                    label=name,reported=not x.get('derived'),
                    location='match-lineups/substitutions' if x.get('derived') else 'match-lineups/playerStats/minsPlayed',record=x)
            role='SUBSTITUTE_USED' if x['substitute'] else 'STARTER'
            require(facts.promote(db,mid,pid,teams[x['side']],day,role,x['minutes'],proof)=='ADD','YOUTH_RECORD')
            if 'registration' in info:
                register=info['registration']
                require(register['start']<=day<register['end_exclusive'],'YOUTH_REGISTRATION_RANGE')
                for ref in register['documents']:
                    source(job.work,ref)
                club=register['club_id']
                if not active(events[str(pid)],day).get(club):
                    witness=dict(register['documents'][0],registration=register,day=day,match=mid)
                    require(evidence(db,events,pid,club,day,plus(day,1),'FIRST_TEAM',rec['response_timestamp'][:10],
                                     witness,'DAY','REGISTERED_SEASON_AND_NATIONAL_MATCH'),'YOUTH_MANAGEMENT')
        db.execute('insert into intake_youth values(?,?,?)',(url,rec['sha256'],json.dumps(dict(game=game,results=results))))
