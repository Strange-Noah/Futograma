"""Observed-player profile collection, evidence reuse and management projections."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
import sqlite3
import time
from ops.cloud.historical_collection import HistoricalService
from ops.cloud.historical_workload import collect, engine, history, view
from squad_pipeline.international_store import migrate, digest
from squad_pipeline.source_interface import EvidenceStore, SourceRequest, RawSourceArtifact
from .intake import read, write, require, service, stopped


class ObservedHistory(HistoricalService):
    """Extra clubs are scoped to the audited candidate in this process only."""
    def _observed_for_history(self, club, pid, observed_players):
        return (pid in observed_players.get(club,()) and
                (club,pid) in self.verified_squads)


def observed(db):
    return {(c,str(p)) for c,p in db.execute("""
        SELECT DISTINCT s.club_id,p.player_id
        FROM intake_sides s JOIN appearance_audit a USING(unit,native)
        JOIN player_match_minutes p USING(match_id,club_id)
        JOIN squad_observations o USING(match_id,club_id,player_id)
        WHERE s.review='[]' AND a.review='[]' AND s.starters=11""")}


def targets(db):
    allowed = observed(db)
    chosen = {}
    for cid, pid, total, start in db.execute("""
        SELECT s.club_id,p.player_id,SUM(p.minutes),MIN(u.start)
        FROM intake_sides s JOIN intake_units u USING(unit,club_id)
        JOIN player_match_minutes p USING(match_id,club_id)
        GROUP BY s.club_id,p.player_id ORDER BY 3 DESC,1,2"""):
        if (cid,str(pid)) not in allowed:
            continue
        t = chosen.setdefault(pid,dict(native=str(pid),club=cid,player=str(pid),start=start))
        t['start'] = min(t['start'],start)
    return list(chosen.values())


def profile_root(job):
    return job.work/'profiles'


def cursor_service(job,db,limit):
    base = profile_root(job)
    root = base/'pages'
    client = ObservedHistory(EvidenceStore(root,archives=(base,)), 'cursors-'+str(time.time_ns()),
                             {'pub.fotmob.com'},max_calls=limit,max_bytes=limit*2000000)
    state = root/'origin-holds.json'
    client.configure(read(state) if state.exists() else {}, 'expansion', time.monotonic()+10800)
    client.verified_squads = observed(db)
    return client


def report(job, client, target, online):
    base = profile_root(job)
    prior = read(base/(target['native']+'.json'))
    bound = prior['target']
    require((bound['club'],target['native']) in client.verified_squads and
            bound['player']==bound['native']==target['native'], 'PROFILE_SQUAD')
    # One player can join a second target. Keep the original evidence anchor.
    result = history.walk(client,dict(target,club=bound['club']),base/'walk',online=online,prior=prior)
    if online:
        print('history',target['native'],result['state'],len(result['pages']),result['errors'][:2],flush=True)
        if client.holds:
            write(base/'pages/origin-holds.json',{'origin_holds':client.checkpoint({},time.time())})
    return result


def fetch(job, limit, cursors=0):
    base = profile_root(job)
    base.mkdir(exist_ok=True)
    db = sqlite3.connect((job.work/'candidate.sqlite').as_uri()+'?mode=ro',uri=True)
    work = targets(db)[:limit]
    main = service(base,'www.fotmob.com',2*limit+4,10800)
    pages = cursor_service(job,db,cursors)
    db.close()
    def advance(t):
        if pages.client.calls < cursors and not pages.holds:
            report(job,pages,t,True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        futures = []
        for target in work:
            native = target['native']
            index = base/(native+'.json')
            if not index.exists():
                url = 'https://www.fotmob.com/players/'+native
                request = SourceRequest('FotMob','player_history',url,'Historical date gap',
                                        expected_ids={'player':native},context={'club_id':target['club']},
                                        policy='CACHE_FIRST')
                result = main.acquire(request)
                print('profile',native,result.outcome,result.reason,flush=True)
                if stopped(main,result,base):
                    break
                if result.outcome!='FOUND':
                    continue
                capture = result.artifact
                fields = collect.senior_fields(main.store.read(capture))
                if str(fields['id'])!=native or fields['gender']!='male' or fields['isCoach']:
                    print('REVIEW_PROFILE',native,flush=True)
                    continue
                meta = {k:v for k,v in asdict(capture).items() if k in ('locator','content_sha256','metadata')}
                write(index,dict(target=target,captures={url:meta}))
            if cursors:
                futures.append(pool.submit(advance,target))
        for future in futures:
            future.result()


def collect_profiles(job,db):
    base = profile_root(job)
    client = cursor_service(job,db,0)
    anchors, _ = collect.dated_anchors(db)
    events, reports = defaultdict(list), {}
    for target in targets(db):
        pid = target['native']
        if not (base/(pid+'.json')).exists():
            continue
        result = report(job,client,target,False)
        meta = result['captures']['https://www.fotmob.com/players/'+pid]
        body = client.store.read(RawSourceArtifact(None,meta['content_sha256'],meta['locator'],meta['metadata']))
        profiles = collect.senior_fields(body)
        key = meta['content_sha256']
        observed_on = meta['metadata']['response_timestamp']
        require(str(profiles['id'])==pid and profiles['gender']=='male' and not profiles['isCoach'],'PROFILE_ID')
        spans = collect.periods(profiles,pid,observed_on,None,anchors=anchors[pid])
        for span in spans:
            events[pid].append(span+[key])
            cid,lo,hi,status = span
            if str(cid) in job.teams:
                proof = dict(provider='FotMob',player=pid,sha256=key,url='https://www.fotmob.com/players/'+pid,
                             path='careerHistory.careerItems.senior.teamEntries')
                db.execute('insert into club_management_events values(?,?,?,?,?,?,?,?,?,?,?)',
                           (digest([pid,span,key]),cid,int(pid),status,lo,hi,observed_on[:10],'VERIFIED','DAY',
                            json.dumps(proof),'DATED_SENIOR_SPELL_INTERIOR'))
        db.execute('insert into verified_identity_links values(?,?,?,?,?)',
                   ('FotMob',pid,int(pid),observed_on[:10],json.dumps(dict(method='SAME_NATIVE_KEY',
                    profile=key,player=pid,match_evidence='squad_observations'))))
        reports[pid] = {k:result.get(k) for k in ('target','pages','state','errors','careers','certified_complete')}
        db.execute('insert into intake_profiles values(?,?,?,?,?)',
                   (int(pid),key,result['state'],json.dumps(events[pid]),json.dumps(reports[pid],ensure_ascii=False)))
    return events,reports


def derive(db,job):
    from .national import replay
    db.commit()
    migrate(db)
    db.executescript("""
        CREATE TABLE historical_workload_state(name TEXT PRIMARY KEY,checksum TEXT,value TEXT);
        CREATE TABLE intake_profiles(player_id INTEGER PRIMARY KEY, digest TEXT, state TEXT, spells TEXT, evidence TEXT);
        CREATE TABLE intake_national(native TEXT PRIMARY KEY, state TEXT, data TEXT);
        CREATE TABLE intake_review(unit TEXT, player_id INTEGER, status TEXT, PRIMARY KEY(unit,player_id));
    """)
    for pid, in db.execute('select player_id from players order by player_id'):
        seen = defaultdict(list)
        labels = set()
        for cid,date,mid,label,token in db.execute("""
                SELECT s.club_id,m.local_date,s.match_id,o.source_name,s.detail_sha
                FROM (SELECT a.*,i.detail_sha FROM intake_sides a JOIN intake_sources i USING(native,match_id)) s
                JOIN squad_observations o USING(match_id,club_id) JOIN matches m USING(match_id)
                WHERE o.player_id=? ORDER BY m.local_date,s.match_id""",(pid,)):
            seen[cid].append([date,mid,token])
            labels.add(label)
        db.execute('insert into validation_player_aliases values(?,?,?)',
                   ('fotmob:'+str(pid),pid,json.dumps(dict(fotmob_id=pid,names=sorted(labels)))))
        for cid,rows in seen.items():
            db.execute('insert into validation_roster_membership values(?,?,?,?,?,?,?,?)',
                       (cid,pid,'OBSERVED_MATCHDAY_UNION',rows[0][0],rows[-1][0],None,None,json.dumps(rows)))
    events,reports = collect_profiles(job,db)
    from .tenure import register
    bindings = register(db,job,events)
    from . import official
    official.apply(db,job,events,bindings)
    from . import periods
    periods.apply(db,job,events)
    replay(db,job,reports,bindings)
    from . import rosters, registersheets
    from . import corroboration
    corroboration.prepare(db,job)
    from .youth import supplement
    supplement(db,job,events)
    registersheets.consume(db,job)
    corroboration.adjudicate(db,job,events)
    rosters.reconcile(db,job)
    club, national = defaultdict(list), defaultdict(list)
    names = {str(k):v for k,v in db.execute('select player_id,display_name from players')}
    for c,p,d,m,n,r in db.execute("""SELECT p.club_id,p.player_id,m.local_date,m.match_id,p.minutes,p.participation_status
                                 FROM player_match_minutes p JOIN matches m USING(match_id)"""):
        club[c,str(p)].append([d,'C',m,n,r])
    for p,d,m,n,r in db.execute("""SELECT a.player_id,m.madrid_date,m.match_id,a.minutes,a.participation_status
                                  FROM international_appearances a JOIN international_matches m USING(match_id)"""):
        national[str(p)].append([d,'N',m,n,r])
    notes=periods.allocation(db,club,national,events)
    groups = {}
    for unit,cid,lo,hi in db.execute('select unit,club_id,start,end_exclusive from intake_units'):
        group = groups[unit] = {}
        for pid,name in names.items():
            local = [r for r in club[cid,pid] if lo<=r[0]<hi]
            spans = events[pid]
            if not local and not any(c==cid and start<hi and end>lo for c,start,end,_,_ in spans):
                continue
            rows = sorted(local+[r for r in national[pid] if lo<=r[0]<hi])
            value = view.person(cid,pid,lo,hi,spans,[],bool(local),rows,[],{},notes[cid,pid])
            group[pid] = dict(value,name=name)
            flags = []
            if pid not in reports:
                flags.append('INTERNATIONAL_SCOPE_REVIEW')
            elif reports[pid]['state'] not in ('WINDOW_REACHED','TERMINAL'):
                flags.append('HISTORY_REQUIRED')
            if value['unattributed']:
                flags.append('MANAGEMENT_REVIEW')
            if value['missing_minutes']:
                flags.append('MINUTES_REVIEW')
            db.execute('insert into intake_review values(?,?,?)',(unit,pid,json.dumps(flags)))
    discovery = {}
    for unit,start,end in db.execute('select unit,start,end_exclusive from intake_units'):
        rows = db.execute("""select o.native,s.match_id from intake_obligations o
                              left join intake_sides s using(unit,native) where o.unit=?""",(unit,))
        discovery[unit] = dict(start=start,end=end,club={mid or 'unresolved:'+n:n for n,mid in rows})
    engine.persist(db,'unit-discovery',discovery)
    engine.persist(db,'views',groups)
    engine.persist(db,'event-reviews',{})
    print('profiles',len(reports),'national',tuple(db.execute('select count(*),sum(minutes) from international_appearances').fetchone()))
