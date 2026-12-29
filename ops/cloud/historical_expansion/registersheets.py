"""Supplement only previously verified senior fixtures with full named substitution ledgers."""
import json
import re
import sqlite3
from urllib.parse import urljoin
from squad_pipeline.international_parse import minutes_from_events,clock,ParseError,Pending
from ops.cloud.historical_workload import facts,identity
from .intake import data,previous,require
from .rosters import HOST
from .tenure import text


def side_ledger(section,duration):
    halves = re.split('(?is)<h4[^>]*>Substitutes</h4>',section)
    require(len(halves)==2,'NO_SUBS')
    players,events = [],[]
    for index,part in enumerate(halves):
        for link,label,rest in re.findall(r'(?is)class="player-link" href="(/player/[1-9]\d*/[\w-]+[.]html)"[^>]*>(.*?)</a>(.*?)</li>',part):
            pid = urljoin(HOST,link)
            players.append(dict(provider_key=pid,role='bench' if index else 'starters',label=text(label)))
            kinds = re.findall(r'class="mark mark-([^"]+)"',rest)
            marks = re.findall(r'class="mark mark-([^"]+)" title="([^"]+)"',rest)
            require(len(kinds)==len(marks),'MARK_REVIEW')
            for kind,title in marks:
                if kind in ('yellow','goal','penalty','own_goal'):
                    continue
                require(kind in ('in','out'),'DISMISSAL_REVIEW')
                field = re.fullmatch(r"(on|off) (\d+(?:[+]\d+)?')",title)
                require(field and (field[1]=='on')==(kind=='in'),'EVENT_DETAIL')
                tick = clock(field[2])
                require(tick and 0<tick['base']<=duration,'EVENT_PERIOD_REVIEW')
                events.append(dict(type='sub-'+field[1],provider_key=pid,clock=tick))
    require(section.count('class="player-link"')==len(players),'PLAYER_LIST')
    checked = minutes_from_events(players,events,duration)
    require(sum(r['derived_minutes'] or 0 for r in checked)==11*duration,'LEDGER_TOTAL')
    return {r['provider_key']:r for r in checked},events


def fixture(db,raw,day,line):
    pairs = re.findall(r'Match report: (.+?) vs[.] (.+?) (\d+)[–-](\d+)(?: |$)',line)
    require(len(pairs)==1,'PLAYER_REPORT')
    home,away,a,b = pairs[0]
    stamp = re.findall(r'<time datetime="([^"]+)"',raw)
    heading = re.findall('(?is)<h1 class="board-score"[^>]*>(.*?)</h1>',raw)
    require(stamp and stamp[0]==day and len(heading)==1 and
            text(heading[0]).startswith(f'{home} {a} – {b} {away} ,'),'REPORT_HEADER')
    candidates = []
    for game in db.execute("""select m.match_id,m.madrid_date,m.duration_minutes,m.home_team_key,m.away_team_key,
        h.display_name,g.display_name,m.score,m.competition_key from international_matches m
        join football_teams h on h.team_key=m.home_team_key join football_teams g on g.team_key=m.away_team_key
        where h.level='SENIOR' and g.level='SENIOR' and m.match_state in ('COMPLETED','FINISHED')
        and abs(julianday(m.madrid_date)-julianday(?))<=1 and m.kickoff_utc is not null""",(day,)):
        if (identity.team(game[5]),identity.team(game[6]))!=(identity.team(home),identity.team(away)):
            continue
        candidates.append(game)
    require(len(candidates)==1,'FIXTURE_REVIEW')
    game, = candidates
    require(game[2] in (90,120) and game[8] and (game[7] or '').replace(' ','')==a+'-'+b,'DURATION_OR_SCORE')
    return game


def consume(db,job):
    db.execute('create table intake_supplement(pid INTEGER,url TEXT,sha256 TEXT,state TEXT,mid TEXT,primary key(pid,url))')
    folder = job.work/'register-national-football-teams'
    refs = previous(folder)
    for pid,day,source,url,line in db.execute('select * from intake_caps order by report,pid'):
        if url not in refs:
            continue
        rec = refs[url]
        raw = data(rec,folder).decode()
        mid = None
        try:
            game = fixture(db,raw,day,line)
            mid,madrid,duration = game[:3]
            profiles = {r[0]:json.loads(r[1]) for r in db.execute('select profile,proof from intake_register where pid=?',(pid,))}
            require(len(profiles)==1,'PROFILE_REVIEW')
            profile, = profiles
            require(profile in refs and refs[profile]['sha256']==source,'PROFILE_DIGEST')
            sections = re.findall('(?is)<section class="lineup" aria-labelledby="line-up-(home|away)"[^>]*>(.*?)</section>',raw)
            require([r[0] for r in sections]==['home','away'],'SIDE_ORDER')
            rows = []
            for i,(side,part) in enumerate(sections):
                header = re.findall('(?is)<h3[^>]*>(.*?)</h3>',part)
                require(len(header)==1 and identity.team(text(header[0]))==identity.team(game[i+5]),'ORDERED_TEAM')
                if 'class="player-link" href="'+profile[len(HOST):]+'"' in part:
                    rows.append((i,part))
            require(len(rows)==1,'UNIQUE_PLAYER')
            (idx,section), = rows
            ledger,changes = side_ledger(section,duration)
            person = ledger[profile]
            require(identity.key(person['label'])==identity.key(profiles[profile]['name']),'PROFILE_LABEL')
            mins,role = person['derived_minutes'],person['participation_status']
            require(mins and role in ('STARTER','SUBSTITUTE_USED'),'CLOCK_REVIEW')
            require(not db.execute("""select 1 from international_appearances a join international_matches m using(match_id)
                where a.player_id=? and abs(julianday(m.madrid_date)-julianday(?))<=1""",(pid,madrid)).fetchone(),'PRIOR_OR_NEARBY')
            require(not db.execute("""select 1 from player_match_minutes p join matches m using(match_id)
                    where p.player_id=? and m.local_date=? and p.minutes>0""",(pid,madrid)).fetchone(),'CLUB_DAY')
            proof = dict(provider='National Football Teams',url=url,sha256=rec['sha256'],provider_match_id=url.split('/')[-2],
                         location='lineup/'+sections[idx][0]+'/'+profile.split('/')[-2],player_key='NFT:'+profile.split('/')[-2],
                         label=person['label'],profile=source,registration=profiles[profile],events=changes,closed_side=True)
            state = facts.atomic(db,lambda:facts.promote(db,mid,pid,game[3+idx],madrid,role,mins,proof))
        except (ValueError,TypeError,KeyError,IndexError,sqlite3.IntegrityError,ParseError,Pending) as exc:
            state = 'REVIEW:'+str(exc)[:80]
        db.execute('insert into intake_supplement values(?,?,?,?,?)',(pid,url,rec['sha256'],state,mid))
