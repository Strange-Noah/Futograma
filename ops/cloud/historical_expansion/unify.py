"""Verify immutable half-season exports against their dated views and combine physical fixtures."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, date
from pathlib import Path
import json
import sqlite3
from ops.cloud.historical_batch import unit_window
from ops.cloud.historical_workload.identity import key, national_label
from ops.cloud.historical_workload.view import active
from ops.cloud.historical_workload_export import SCHEMA, FIELDS, check
from squad_pipeline.cloud.quality import sha


def party(r, side, aliases):
    value = r[side]
    if r['domain'] == 'C':
        return aliases.get(key(value),key(value))
    return national_label(value,r[side+'_level'])


def reconcile(rows, rules):
    aliases = {key(v): key(c) for c,other in rules['aliases'].items() for v in [c,*other]}
    competitions = {v:c for c,other in rules['competitions'].items() for v in [c,*other]}
    groups = defaultdict(list)
    reviews = {}
    for rec in rules['decisions']:
        k = ('N',rec['day'],*(national_label(t,'SENIOR') for t in rec['teams']))
        check(k not in reviews and rec['source'].startswith('https://'),'REVIEW_REFERENCE')
        reviews[k] = rec
    sources = {}
    seen = set()
    result = []
    used = set()
    for item in rows:
        r = dict(item)
        d,mid,day = r['domain'],r['match_id'],r['match_day']
        h,a = (party(r,s,aliases) for s in ('home','away'))
        check(h and a and h!=a,'ORDERED_PARTIES')
        k = d,day,h,a
        flip = reviews.get((d,day,a,h),{}).get('reverse')
        if flip:
            k = d,day,a,h
            for one,two in (('home','away'),('home_level','away_level'),('home_pens','away_pens'),('aggregate_home','aggregate_away')):
                r[one],r[two] = r[two],r[one]
            r['score'] = '-'.join(reversed(r['score'].replace(' ','').split('-')))
        groups[k].append((item,r,bool(flip)))
    for k,items in sorted(groups.items()):
        d,day,h,a=k
        for t in (h,a):
            check((d,day,t) not in seen,('SAME_DAY_PARTY',d,day,t))
            seen.add((d,day,t))
        decision = reviews.get(k,{})
        if decision:
            used.add(k)
        r = dict(items[0][1])
        clocks = set()
        for original,v,reverse in items:
            if v['kickoff'] is not None:
                instant = datetime.fromisoformat(v['kickoff'])
                check(instant.utcoffset() is not None,'TIMEZONE')
                clocks.add(instant.timestamp())
            check(v['score'] and v['score'].replace(' ','')==r['score'].replace(' ',''),('SCORE',k))
            if decision:
                check(decision['score']==v['score'].replace(' ',''),'REVIEW_SCORE')
            for col in ('home_pens','away_pens','aggregate_home','aggregate_away','competition'):
                if r[col] is None:
                    r[col]=v[col]
                if v[col] is not None:
                    norm = competitions if col=='competition' else {}
                    check(norm.get(v[col],v[col])==norm.get(r[col],r[col]),('FIELD',k,col))
            ref = d,original['match_id']
            dest = r['match_id']
            check(ref not in sources or sources[ref]==dest,'ID_COLLISION')
            sources[ref]=dest
            if not r['kickoff']:
                r['kickoff']=v['kickoff']
        if len(clocks)>1:
            check(decision.get('kickoff') in [v['kickoff'] for _,v,_ in items],('CLOCK',k))
            r['kickoff']=decision['kickoff']
        if any(flip for _,_,flip in items):
            check(len(clocks)==1 and any(not flip for _,_,flip in items),'ORIENTATION')
        result.append(r)
    check(used==set(reviews),'STALE_DECISION')
    return result,sources


def load_export(meta):
    for field,digest in [('export','bound'),('build','input')]:
        check(sha(Path(meta[field]))==meta[digest],'INPUT_DIGEST')
    def open_db(name):
        return sqlite3.connect(Path(meta[name]).resolve().as_uri()+'?mode=ro&immutable=1',uri=True)
    src=open_db('export')
    source=open_db('build')
    raw=source.execute("select value from historical_workload_state where name='views'").fetchone()[0]
    views=json.loads(raw)
    check(src.execute('pragma integrity_check').fetchall()==[('ok',)] and not src.execute('pragma foreign_key_check').fetchall(),'INPUT_INTEGRITY')
    units = {u:(cid,h) for u,cid,h,f in src.execute('select * from units') if f==1}
    check(set(units)==set(views) and len(units)==len(meta['receipts'])==src.execute('select count(*) from units').fetchone()[0],'FREEZE')
    wanted=Counter()
    periods=[]
    roster=[]
    people=dict(src.execute('select * from players'))
    coverage=[]
    investigations={}
    if source.execute("select 1 from sqlite_master where name='intake_investigation'").fetchone():
        from squad_pipeline.international_store import digest
        for u,p,fp,body in source.execute('select * from intake_investigation'):
            doc=json.loads(body)
            check(digest(doc)==fp and not doc['missing'] and doc['documents'],'EVIDENCE')
            investigations[u,p]=doc
    for u,group in views.items():
        cid,half=units[u]
        check(u==str(cid)+':'+half and meta['receipts'][u]['verified'],'UNIT_KEY')
        span=unit_window(dict(unit=half,club_id=cid))
        for code,v in group.items():
            p=int(code)
            check(people[p]==v['name'],'IDENTITY')
            roster.append((u,p))
            before=span['start']
            manager=False
            for begin,end,cohort,state,*rest in v['periods']:
                check(begin==before and end>begin,'CONTIGUITY')
                before=end
                periods.append((u,p,begin,end,cohort,state))
                if cohort=='FIRST_TEAM':
                    manager=True
                    days={begin,(date.fromisoformat(end)-timedelta(days=1)).isoformat()}
                    days.update(t for event in v['management'] for t in event[1:3] if t and begin<t<end)
                    check(all(active(v['management'],t).get(cid)==state for t in days),('MANAGEMENT',u,p))
            check(before==span['end_exclusive'],'WINDOW')
            bucket=Counter()
            for field in FIELDS:
                for day,kind,mid,mins,role in v[field]:
                    cohort,=[r[2] for r in v['periods'] if r[0]<=day<r[1]]
                    expect={'FIRST_TEAM':'included','UNKNOWN':'unattributed'}.get(cohort,'supplementary')
                    check(field==expect,('ATTRIBUTION',u,p,day))
                    wanted[u,p,kind,mid,field,role,mins,day]+=1
                    if field=='included' and kind=='N':
                        bucket['rows']+=1
                        bucket['unknown']+=int(mins is None)
                        bucket['minutes']+=mins or 0
            if manager:
                doc=investigations.pop((u,p),None)
                if meta.get('graded'):
                    check(doc and doc['status'] in ('VERIFIED_FACTS_PARTIAL_COVERAGE','NO_RECORD_FOUND'),'SCOPE')
                    check(doc['periods']==[r[:2] for r in v['periods'] if r[2]=='FIRST_TEAM'],'SCOPE_PERIOD')
                coverage.append((u,p,bucket['rows'],bucket['minutes'],bucket['unknown'],doc['status'] if doc else 'LEGACY_UNIT_RECEIPT'))
    check(not investigations,'RESIDUAL_INVESTIGATION')
    check(Counter(roster)==Counter(src.execute('select * from roster')),'SQUAD')
    check(Counter(periods)==Counter(src.execute('select * from periods')),'PERIODS')
    check(wanted==Counter(src.execute('select a.*,match_day from appearances a join fixtures using(domain,match_id)')),'VIEW')
    source.close()
    return src,coverage


def validate(db):
    check(db.execute("pragma integrity_check").fetchall()==[('ok',)] and not db.execute("pragma foreign_key_check").fetchall(),'INTEGRITY')
    for sql,reason in [
        ("select player_id,domain,match_id from workload group by 1,2,3 having count(*)>1",'DOUBLE_CREDIT'),
        ("select player_id,match_day from workload where minutes>0 group by 1,2 having count(*)>1",'DOUBLE_DAY'),
        ("select player_id,domain,match_id from appearances group by 1,2,3 having count(distinct role||coalesce(minutes,'?'))>1",'DIFFERENT_PARTICIPATION'),
        ("select unit,match_id from appearances where domain='C' group by 1,2 having sum(role='STARTER')<>11",'XI'),
        ("select 1 from periods a join periods b using(player_id) where a.unit<b.unit and a.start_day<b.end_exclusive and b.start_day<a.end_exclusive and a.cohort='FIRST_TEAM' and b.cohort='FIRST_TEAM'",'TWO_OWNERS'),
        ("select 1 from workload w where not exists (select 1 from periods p where w.unit=p.unit and w.player_id=p.player_id and w.match_day>=p.start_day and w.match_day<p.end_exclusive and p.cohort='FIRST_TEAM')",'CREDIT_OUTSIDE'),
        ("select 1 from units where frozen!=1",'UNFROZEN')]:
        check(not db.execute(sql).fetchone(),reason)


def unify_minutes(rows, ids, rules):
    grouped=defaultdict(list)
    for u,p,d,i,flag,r,n in rows:
        grouped[p,d,ids[d,i]].append((u,flag,r,n))
    decisions={(x['pid'],x['domain'],x['match_id']):x for x in rules.get('minutes',[])}
    for (p,d,i),vals in sorted(grouped.items()):
        check(len({r for u,f,r,n in vals})==1,'ROLE_DISPUTE')
        values={n for u,f,r,n in vals}
        if len(values)>1:
            record=decisions.pop((p,d,i),None)
            check(record and record['source'].startswith('https://') and set(record['observations'])==values,'MINUTE_REVIEW')
            minute=record['minutes']
            check([n for u,f,r,n in vals if f=='included']==[minute],'CREDIT_CORRECTION')
        else:
            minute=values.pop()
        for u,f,r,n in vals:
            yield u,p,d,i,f,r,minute
    check(not decisions,'STALE_MINUTE_REVIEW')


def combine(sources,rules,dest):
    db=sqlite3.connect(':memory:')
    db.executescript(SCHEMA)
    db.executescript("""CREATE TABLE fixture_aliases(batch TEXT,domain TEXT,source_id TEXT,match_id TEXT,
    PRIMARY KEY(batch,domain,source_id),FOREIGN KEY(domain,match_id) REFERENCES fixtures) WITHOUT ROWID, STRICT;
    CREATE TABLE national_coverage(unit TEXT,player_id INTEGER,included_rows INTEGER,known_minutes INTEGER,
    unknown_rows INTEGER,review TEXT,PRIMARY KEY(unit,player_id),FOREIGN KEY(unit,player_id) REFERENCES roster) WITHOUT ROWID, STRICT;
    CREATE VIEW participation AS SELECT player_id,domain,match_id,role,minutes FROM appearances
    GROUP BY player_id,domain,match_id,role,minutes;""")
    fixtures=[]
    rows=[]
    provenance=[]
    people={}
    counts={}
    expected=Counter()
    for meta in sources:
        src,coverage=load_export(meta)
        for pid,name in src.execute('select * from players'):
            check(people.setdefault(pid,name)==name,'PLAYER_COLLISION')
        db.executemany('insert or ignore into players values(?,?)',people.items())
        for table,size in [('clubs',2),('units',4),('roster',2),('periods',6)]:
            db.executemany('insert into '+table+' values('+','.join('?'*size)+')',src.execute('select * from '+table+' order by 1,2'))
        db.executemany('insert into national_coverage values(?,?,?,?,?,?)',coverage)
        rows.extend(src.execute('select * from appearances'))
        cols=[f[1] for f in src.execute('pragma table_info(fixtures)')]
        for v in src.execute('select * from fixtures'):
            fixtures.append(dict(zip(cols,v)))
            provenance.append((meta['name'],v[0],v[1]))
        expected.update(src.execute('select * from workload'))
        counts.update({u:(n,m,z) for u,n,m,z in src.execute('select unit,count(*),sum(minutes),sum(minutes is null) from workload group by 1')})
        src.close()
    canonical,ids=reconcile(fixtures,rules)
    db.executemany('insert into fixtures values('+','.join('?'*len(cols))+')',([r[c] for c in cols] for r in canonical))
    db.executemany('insert into fixture_aliases values(?,?,?,?)',((b,d,i,ids[d,i]) for b,d,i in provenance))
    db.executemany('insert into appearances values(?,?,?,?,?,?,?)',unify_minutes(rows,ids,rules))
    mapped=Counter((u,p,t,d,ids[d,i],role,n) for u,p,t,d,i,role,n in expected.elements())
    check(mapped==Counter(db.execute('select * from workload')),'WORKLOAD_EQUIVALENCE')
    check(counts=={u:(n,m,z) for u,n,m,z in db.execute('select unit,count(*),sum(minutes),sum(minutes is null) from workload group by 1')},'TOTALS')
    validate(db)
    db.commit()
    with Path(dest).open('xb') as f:
        f.write(db.serialize())
    db.close()
    return counts
