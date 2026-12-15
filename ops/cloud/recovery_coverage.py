"""Read-only counts against the input snapshot and observed provider directories."""
from contextlib import closing
import sqlite3


def inventory(path):
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as db:
        return dict(club=db.execute('SELECT count(DISTINCT match_id),count(*),count(minutes) FROM player_match_minutes').fetchone(),
                    national=db.execute('SELECT count(DISTINCT match_id),count(*),count(minutes) FROM international_appearances').fetchone(),
                    management=db.execute('SELECT count(*) FROM club_management_events').fetchone()[0],
                    queues={name:dict(db.execute('SELECT state,count(*) FROM '+name+' GROUP BY state'))
                            for name in ('match_retry_queue','international_acquisition_queue')})


def coverage(before, after, report):
    result = dict(before=inventory(before), after=inventory(after), clubs={})
    with closing(sqlite3.connect(after.as_uri()+'?mode=ro', uri=True)) as db:
        for club, name in db.execute('SELECT club_id,name FROM clubs ORDER BY club_id'):
            bound = list(db.execute("""SELECT m.local_date,c.name,m.result,count(*),count(p.minutes),m.match_id
                FROM player_match_minutes p JOIN matches m USING(match_id)
                LEFT JOIN competitions c USING(competition_id)
                WHERE p.club_id=? AND m.local_date>=? GROUP BY m.match_id ORDER BY m.local_date""",
                (club,report['window_start_utc'][:10])))
            entries = [x for x in report.get('directory_scope',[]) if x['club_id']==club]
            checks = []
            for x in entries:
                links = db.execute("""SELECT DISTINCT s.match_id FROM canonical_fixture_sources s
                    JOIN player_match_minutes p ON p.match_id=s.match_id JOIN matches m ON m.match_id=p.match_id
                    WHERE s.domain='CLUB' AND s.provider=? AND s.provider_match_id=?
                    AND p.club_id=? AND m.local_date=?""",
                    (x['provider'],str(x.get('catalog_provider_id')),club,x['date'])).fetchall()
                checks.append(dict(x, bound_id=links[0][0] if len(links)==1 else None))
            result['clubs'][name] = dict(fixtures=bound, directory=checks,
                unavailable=[x['provider'] for x in report['catalogs']
                             if x['club_id']==club and x['status']!='SUCCESS'])
    return result
