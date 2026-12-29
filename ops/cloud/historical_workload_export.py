"""Standalone workload data product. No storage engine pages or recovery records are copied."""
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from contextlib import closing

from .historical_workload.engine import resume, replay_checkpoint

SCHEMA = """
PRAGMA user_version=1;
PRAGMA foreign_keys=ON;
CREATE TABLE clubs(club_id INTEGER PRIMARY KEY, name TEXT NOT NULL) STRICT;
CREATE TABLE players(player_id INTEGER PRIMARY KEY, name TEXT NOT NULL) STRICT;
CREATE TABLE units(unit TEXT PRIMARY KEY, club_id INTEGER REFERENCES clubs NOT NULL,
                   half_season TEXT NOT NULL, frozen INTEGER NOT NULL) STRICT;
CREATE TABLE roster(unit TEXT REFERENCES units NOT NULL, player_id INTEGER REFERENCES players NOT NULL,
                    PRIMARY KEY(unit,player_id)) WITHOUT ROWID, STRICT;
CREATE TABLE periods(unit TEXT,player_id INTEGER,start_day TEXT,end_exclusive TEXT NOT NULL,
                     cohort TEXT NOT NULL,status TEXT NOT NULL,PRIMARY KEY(unit,player_id,start_day),
                     FOREIGN KEY(unit,player_id) REFERENCES roster,CHECK(start_day<end_exclusive)) WITHOUT ROWID, STRICT;
CREATE TABLE fixtures(domain TEXT CHECK(domain IN ('C','N')),match_id TEXT,match_day TEXT NOT NULL,
                      kickoff TEXT,home TEXT NOT NULL,away TEXT NOT NULL,competition TEXT,
                      home_level TEXT,away_level TEXT,score TEXT,home_pens INTEGER,away_pens INTEGER,
                      aggregate_home INTEGER,aggregate_away INTEGER,PRIMARY KEY(domain,match_id),
                      CHECK((home_pens IS NULL)=(away_pens IS NULL)),CHECK(home_pens<>away_pens)) WITHOUT ROWID, STRICT;
CREATE TABLE appearances(unit TEXT, player_id INTEGER,domain TEXT, match_id TEXT,
                         allocation TEXT NOT NULL CHECK(allocation IN ('included','supplementary','unattributed')),
                         role TEXT NOT NULL,minutes INTEGER CHECK(minutes BETWEEN 0 AND 150),
                         PRIMARY KEY(unit,player_id,domain,match_id),
                         FOREIGN KEY(unit,player_id) REFERENCES roster,
                         FOREIGN KEY(domain,match_id) REFERENCES fixtures) WITHOUT ROWID, STRICT;
CREATE VIEW workload AS SELECT a.unit,a.player_id,f.match_day,a.domain,a.match_id,a.role,a.minutes
  FROM appearances a JOIN fixtures f USING(domain,match_id) WHERE a.allocation='included';
CREATE VIEW totals AS SELECT unit,player_id,
  SUM(CASE WHEN domain='C' THEN COALESCE(minutes,0) ELSE 0 END) AS club_minutes,
  SUM(CASE WHEN domain='N' THEN COALESCE(minutes,0) ELSE 0 END) AS national_minutes,
  SUM(COALESCE(minutes,0)) AS known_minutes,SUM(minutes IS NULL) AS unknown_rows
  FROM workload GROUP BY unit,player_id;
"""
FIELDS = ('included','supplementary','unattributed')


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def clean(value):
    if value=='':
        return None
    if value is None or type(value) in (int,float):
        return value
    check(isinstance(value,str) and 0<len(value)<=240 and not re.search(
        r'(?i)https?:|file:|www\.|/users/|/home/|/tmp/|\.response|<|>|[{}\x00-\x1f]|[a-z0-9+/]{64}',value),
        'UNEXPECTED_FIELD')
    return value


def insert(db, table, *values):
    cols=','.join('?' for _ in values)
    db.execute('INSERT INTO '+table+' VALUES ('+cols+')',tuple(map(clean,values)))


def fixtures(db, snapshots):
    # Frozen units can reference records absent from the live match tables.
    club={}; national={}; teams={}
    for snapshot in snapshots.values():
        facts=snapshot['facts']
        club.update((r['match_id'],r) for r in facts['club_fixtures'])
        national.update((r['match_id'],r) for r in facts['national_fixtures'])
        teams.update((r['team_key'],r) for r in facts['national_teams'])
    for table,target,key in [('matches',club,'match_id'),('international_matches',national,'match_id'),
                             ('football_teams',teams,'team_key')]:
        for row in db.execute('SELECT * FROM '+table):
            target[row[key]]=dict(row)
    return club,national,teams


def build(db, out, snapshots):
    views=resume(db,'views')
    clubs=dict(db.execute('SELECT club_id,name FROM clubs'))
    events=resume(db,'event-reviews').get('scores',{})
    club,national,teams=fixtures(db,snapshots)
    people={}; days={}
    out.executescript(SCHEMA)
    for cid in sorted({int(u.split(':')[0]) for u in views}):
        insert(out,'clubs',cid,clubs[cid])
    for unit,group in sorted(views.items()):
        cid,season=unit.split(':')
        insert(out,'units',unit,int(cid),season,int(unit in snapshots))
        for pid,x in sorted(group.items()):
            if pid not in people:
                people[pid]=x['name']
                insert(out,'players',int(pid),x['name'])
            check(people[pid]==x['name'],'PLAYER_NAME')
            insert(out,'roster',unit,int(pid))
            for start,end,cohort,status,*_ in x['periods']:
                insert(out,'periods',unit,int(pid),start,end,cohort,status)
            for field in FIELDS:
                for day,kind,mid,n,role in x[field]:
                    key=kind,mid
                    if key not in days:
                        days[key]=day
                        if kind=='C':
                            row=club[mid]
                            meta=json.loads(row['metadata_json'])
                            split=events.get(mid,{})
                            score=('-'.join(map(str,split['score'])) if split else row['result'])
                            insert(out,'fixtures',kind,mid,day,row['kickoff'],meta['home_team'],meta['away_team'],
                                   meta.get('competition'),None,None,score,*(split.get('penalties') or [None,None]),
                                   *(split.get('aggregate') or [None,None]))
                        else:
                            row=national[mid]
                            h,a=[teams[row[side+'_team_key']] for side in ('home','away')]
                            insert(out,'fixtures',kind,mid,day,row['kickoff_utc'],h['display_name'],a['display_name'],
                                   row['competition_key'],h['level'],a['level'],row['score'],None,None,None,None)
                    check(days[key]==day,'INCONSISTENT_FIXTURE_DAY')
                    insert(out,'appearances',unit,int(pid),kind,mid,field,role,n)
    check(out.execute('PRAGMA integrity_check').fetchall()==[('ok',)] and
          not out.execute('PRAGMA foreign_key_check').fetchall(),'INTEGRITY')
    check(out.execute('PRAGMA freelist_count').fetchone()[0]==0,'UNUSED_PAGES')


def export(folder,target,expected):
    folder=Path(folder).resolve()
    source=folder/'candidate.sqlite'
    target=Path(target)
    check(not target.is_symlink() and not target.exists(),'DESTINATION_EXISTS')
    with source.open('rb') as f:
        check(hashlib.file_digest(f,'sha256').hexdigest()==expected,'SOURCE_DIGEST')
    checkpoint=folder/'reopen.json'
    args=json.loads(checkpoint.read_bytes())
    check(Path(args['candidate']).resolve()==source,'CANDIDATE')
    replay_checkpoint(checkpoint)
    # The first file ever written to disk contains only the selected columns.
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro&immutable=1',uri=True)) as db, \
         closing(sqlite3.connect(':memory:')) as out:
        db.row_factory=sqlite3.Row
        with out:
            build(db,out,args['snapshots'])
        data=out.serialize()
    with target.open('xb') as f:
        f.write(data)
    return hashlib.sha256(data).hexdigest()
