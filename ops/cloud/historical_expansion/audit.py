"""Independent checks on the ordinary export and the unfrozen candidate projection."""
from contextlib import closing
from pathlib import Path
import json
import sqlite3
import tempfile
from ops.cloud.historical_workload_export import build
from ops.cloud import historical_grid
from squad_pipeline.cloud.quality import inspect
from squad_pipeline.cloud.export import export
from squad_pipeline.core import ROOT
from squad_pipeline.international_store import digest
from .intake import read, require, write


def report(db, result):
    def count(sql):
        return db.execute(sql).fetchone()[0]
    def group(sql):
        return dict(db.execute(sql))
    units = {}
    for u, expected, collected, audited, people, known, unknown, unused in db.execute("""
        SELECT o.unit,count(*),count(s.match_id),SUM(a.review='[]' AND s.review='[]'),SUM(s.players),
               SUM(s.minutes),SUM(s.unknown),SUM(s.unused)
        FROM intake_obligations o LEFT JOIN intake_sides s USING(unit,native)
        LEFT JOIN appearance_audit a USING(unit,native) GROUP BY o.unit ORDER BY o.unit"""):
        units[u] = dict(catalogue=expected,collected=collected,audited=audited,observations=people,
                        reported_club_minutes=known,pending=unknown,unused=unused)
    for key,item in historical_grid.build(db,{}).items():
        if key not in units:
            units[key] = {'catalogue':0}
        units[key]['grid'] = dict(cells=item['counts'],outside=len(item['positive_outside']),
                                  reverse=len(item['reverse']),uncollected=len(item['discovered_only']),
                                  undeclared=len(item['calendar_only']),
                                  incomplete_sheets=sum(bool(r['issues']) for e in item['events']
                                                        for r in e['review'].values()))
    source = {(m,p,c,n,r) for m,p,c,n,r in db.execute(
        'select match_id,player_id,club_id,minutes,participation_status from player_match_minutes')}
    projected = [(m,p,int(u.split(':')[0]),n,r) for m,p,u,n,r in result.execute(
        "select match_id,player_id,unit,minutes,role from appearances where domain='C'")]
    require(set(projected)==source and len(projected)==len(source),'CLUB_EXPORT_DRIFT')
    international = {(m,p,n,r) for m,p,n,r in db.execute(
        'select match_id,player_id,minutes,participation_status from international_appearances')}
    included = set()
    for mid,pid,mins,role,allocation in result.execute(
            "select match_id,player_id,minutes,role,allocation from appearances where domain='N'"):
        require((mid,pid,mins,role) in international,'NATIONAL_EXPORT_DRIFT')
        if allocation=='included':
            require((mid,pid) not in included,'MULTIPLE_MANAGER_CLAIM')
            included.add((mid,pid))
    require(not result.execute('select * from units where frozen<>0').fetchone(),'EARLY_FREEZE')
    for unit,c,p,days in db.execute("""select unit,club_id,player_id,count(*) from
        (select unit,club_id,player_id,m.local_date from intake_sides s
         join player_match_minutes p using(match_id,club_id) join matches m using(match_id)
         where p.minutes>0) group by unit,club_id,player_id,local_date having count(*)>1"""):
        raise ValueError('DOUBLE_PLAYER_DAY:'+unit+'/'+str(p))
    for u,domain,n,minutes in result.execute(
            'select unit,domain,count(*),sum(minutes) from workload group by unit,domain'):
        units[u]['included_'+domain] = [n,minutes]
    fingerprint = digest([list(r) for r in result.execute(
        'select * from appearances order by unit,domain,player_id,match_id')])
    return dict(state='CONSTRUCTION',units=units,accepted=[],frozen=[],ordinary_export='PASS',
                projection='UNFROZEN',projection_sha256=fingerprint,
                distinct_club_matches=count('select count(*) from matches'),
                club_rows=len(source),club_minutes=sum(r[3] or 0 for r in source),
                national_rows=len(international),national_minutes=sum(r[2] or 0 for r in international),
                national_matches=len({x[0] for x in international}),
                registry=count('select count(*) from players'),profiles=group('select state,count(*) from intake_profiles group by state'),
                directory=group('select review,count(*) from directory_audit group by review'),
                sides=group('select review,count(*) from appearance_audit group by review'),
                holds=group('select reason,count(*) from intake_holds group by reason'),
                open_players=group('select status,count(*) from intake_review group by status'),
                national_reports=group('select state,count(*) from intake_national group by state'))


def check(job):
    path = job.work/'candidate.sqlite'
    info = inspect(path)
    meta = dict(current=dict(database=info,version='isolated-historical-check',
                             code_commit='unpublished-validation'),generation=0)
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)) as db, \
            closing(sqlite3.connect(':memory:')) as result:
        db.row_factory = sqlite3.Row
        with tempfile.TemporaryDirectory(dir=job.work) as name:
            export(path,name,'isolated-historical-check',meta,ROOT/'web')
            root = Path(name)/'data'
            games = read(root/'matches.json')
            require(len(games)==len({r['match_id'] for r in games}) and
                    {r['match_id'] for r in games}=={r[0] for r in db.execute('select match_id from matches')},
                    'ORDINARY_MATCH_SET')
            roster = {(int(c['club_id']),int(p['player_id'])) for c in read(root/'cohorts.json') for p in c['members']}
            require(roster==set(map(tuple,db.execute('select distinct club_id,player_id from squad_observations'))),
                    'ORDINARY_ROSTER_SET')
        build(db,result,{})
        summary = report(db,result)
        summary.update(candidate=info['sha256'],parent=job.scope['origin_sha256'],
                       edition_review=read(job.work/'catalog-review.json'),
                       national_queue=len(read(job.work/'national-queue.json')))
        data = result.serialize()
        temp = job.work/'construction.part'
        temp.write_bytes(data)
        temp.replace(job.work/'construction.sqlite')
        write(job.work/'audit.json',summary)
        print('verified',summary['projection_sha256'],summary['club_rows'],summary['national_rows'])
        return summary
