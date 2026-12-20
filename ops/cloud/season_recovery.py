"""Offline, additive recovery from a reviewed private release. No live transport here."""
import base64
import gzip
import hashlib
import json
import os
import sqlite3
import re
from collections import Counter,defaultdict
from contextlib import closing
from pathlib import Path

from squad_pipeline import canonical_fixture as cf, club_calendar as cal, club_duplicate as dup
from squad_pipeline.live_parse import catalogs,sky_detail,torly_detail,canon
from squad_pipeline.identity_registry import lookup
from squad_pipeline.identity_sources import key
from . import independent_sheet as old, automatic_club_backfill as auto

PIN=Path(__file__).with_name('recovery_manifest.json')
SCOPE='reports/production/season-recovery.json'
ERRORS=(ValueError,LookupError,TypeError,AttributeError,AssertionError,StopIteration,UnicodeError)


def require(test,why):
    if not test:raise ValueError(why)


def bundle(path):
    archive={}
    links={}
    with gzip.open(path,'rt',encoding='utf-8') as stream:
        header=json.loads(next(stream))
        require(header['schema']==1,'SCHEMA')
        for line in stream:
            kind,r,body=json.loads(line)
            raw=base64.b64decode(body,validate=True)
            require(hashlib.sha256(raw).hexdigest()==r['sha256'],'BODY_DIGEST')
            if kind=='catalog':
                try:items=catalogs(raw.decode(),'Sky',int(r['club']),r['month'])
                except ValueError:continue
                for item in items:
                    if item['date'][:7]==r['month'][:7]:
                        links[int(r['club']),item['catalog_provider_id']]=(item,r)
            elif kind=='source':
                require(r['status']=='SUCCESS' and r['http_status']==200 and r['transport_mode']=='REAL_HTTP'
                        and r['response_timestamp'] and r['url'].startswith('https://'),'UNVERIFIED_SOURCE')
                require(r['url'] not in archive,'DUPLICATE_CAPTURE')
                archive[r['url']]=(r,raw)
            else:raise ValueError('UNKNOWN_CAPTURE')
    return archive,links


def retain(db,r,b):
    require(hashlib.sha256(b).hexdigest()==r['sha256'],'DIGEST')
    db.execute('insert or ignore into cloud_evidence_blobs values(?,?)',(r['sha256'],gzip.compress(b,mtime=0)))


def certificate(db,scope,unit,state,sig,detail):
    db.execute('insert or replace into club_source_checks values(?,?,?,?,?,?)',
        (scope,unit,state,sig,cf.encoded(detail),os.environ['GITHUB_RUN_ID']))


def evidence(db,task,archive):
    rec=json.loads(task['evidence_json']).get('source') or {}
    h=rec.get('reused_body_sha256') or rec.get('sha256')
    row=db.execute('select payload_gzip from cloud_evidence_blobs where payload_sha256=?',(h,)).fetchone()
    if row and rec.get('url')==task['url'] and rec.get('sha256')==h and rec.get('status')=='SUCCESS':
        raw=gzip.decompress(row[0])
        require(hashlib.sha256(raw).hexdigest()==h,'PRIOR_DIGEST')
        return rec,raw
    return archive[task['url']]


def history(db,club,label):
    """Use exact, already accepted provider spellings, scoped to the same club."""
    matches=defaultdict(list)
    for raw,h in db.execute("select payload_json,version_sha from live_sheets where club_id=? and provider='Sky'",(club,)):
        s=json.loads(raw)
        if s['source']['sha256']!=h:continue
        for z in s['players']:
            if key(z['name'])==key(label) and z.get('player_id') is not None:
                if lookup(db,club,z)==z['player_id']:
                    matches[z['player_id']].append(h)
    if len(matches)==1 and len(label.split())>=2:
        pid,hashes=next(iter(matches.items()))
        return dict(pid=pid,kind='PRIOR_VERIFIED_PROVIDER_LABEL',evidence=sorted(set(hashes)))


def bridge(db,club,p,z,mid):
    source=history(db,club,z['name'])
    if source:return source
    pid=p['player_id']
    if not pid:return
    if len(z['name'].split())>=2 and key(z['name'])==key(p['name']) and lookup(db,club,p)==pid:
        return dict(pid=pid,kind='EXACT_STABLE_FULL_NAME',evidence=[p['provider_key']])


def legacy(db,plan,archive,links):
    totals=Counter()
    audit=[]
    for cid,native,mid in plan:
        unit=cf.digest([str(cid),mid,native])
        sig=old.fingerprint(db,cid,mid)
        if not sig:
            totals['CHANGED']+=1
            continue
        try:
            item,catalog=links[cid,native]
            rec,b=archive[item['url']]
            proof=old.check(db,cid,mid,item,catalog,rec,b,review=bridge)
            proof.update(club=cid,native=native,mid=mid)
            retain(db,rec,b)
            certificate(db,old.RULE,unit,'VERIFIED',sig,proof)
            require(old.certified(db,str(cid),native,mid),'BAD_CERTIFICATE')
            totals[proof['status']]+=1
            audit.append([cid,native,proof['status'],len(proof['differences']),len(proof['bridges'])])
        except ERRORS as e:
            totals[str(e)[:78]]+=1
            audit.append([cid,native,'HELD',str(e)[:78]])
    return dict(counts=dict(totals),sides=audit)


def directory(db,calendar,archive,links):
    results={}
    for cid,team in calendar['clubs'].items():
        for row in team['items']:
            native,day,teams,competition,status=row
            if status not in ('STATUS_PENDING','DISPUTED','FT') or day>=calendar['as_of']:continue
            try:
                item,cat=links[int(cid),native]
                if [item['catalog_home'],item['catalog_away']]!=teams or str(cal.SKY_LABELS.get(item['catalog_competition']))!=competition:continue
                rec,raw=archive[item['url']]
                result=cal.checked_result(item,rec,raw)
                if status=='FT' and result['status']=='FT':continue
                prior=team['details'].get(native,{})
                if prior.get('status')=='FT' and prior.get('kickoff')!=result['kickoff']:continue
                data=[row,item['url'],item['catalog_competition'],team['times'].get(native)]
                result.update(input=hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest(),
                              checked=rec['response_timestamp'][:10])
                team['details'][native]=result
                row[-1]=result['status']
                results[native]=result['status']
            except ERRORS:continue
    return results

# Ordered, exact club labels from independent catalog comparisons, never substrings.
SPELLINGS=[{'atleticodemadrid','atleticomadrid'},{'fsvmainz05','mainz'},
           {'fckoln','cologne','koln'},{'hamburgersv','hamburg'},
           {'deportivoacoruna','deportivolacoruna'},{'brightonandhovealbion','brightonhovealbion'},
           {'parissaintgermain','psg'},{'troyes','estactroyes'}]


def same(a,b):
    return a==b or bool(a and b and any({a,b}<=g for g in SPELLINGS))


def associate(db,keys,archive,at):
    out=[]
    for k in keys:
        row=db.execute('select * from match_retry_queue where match_key=?',(k,)).fetchone()
        if not row or row['state']!='QUARANTINED' or row['last_error']!=dup.ERROR:
            out.append([k,'NOT_PENDING'])
            continue
        t=dict(row)
        db.execute('savepoint duplicate_source')
        try:
            src,raw=evidence(db,t,archive)
            mid,proof=dup.verify(db,t,src,raw,names=same)
            prior=(json.loads(t['evidence_json']).get('source') or {}).get('sha256')
            proof.update(previous=prior,response_timestamp=src['response_timestamp'],
                         capture_run=src['run_id'],task=k)
            retain(db,src,raw)
            dup.close(db,t,mid,proof,at.isoformat())
            out.append([k,'RESOLVED',mid,prior!=src['sha256']])
        except ERRORS as err:
            db.execute('rollback to duplicate_source')
            out.append([k,'HELD',str(err)[:105]])
        db.execute('release duplicate_source')
    return out


def slot(p):
    return str(p['shirt']),p['role']


def resolved(db,club,p,day):
    hit=lookup(db,club,p)
    if hit is None:
        prior=history(db,club,p['name'])
        if prior:hit=prior['pid']
    if hit is None:return
    require(not db.execute("""select 1 from player_affiliations where player_id=? and club_id!=?
            and verification_status='VERIFIED' and coalesce(start_date,'')<=?
            and coalesce(end_date,'9999')>=?""",(hit,club,day,day)).fetchone(),'AFFILIATION_CONFLICT')
    return hit


def verified_fixture(db,mid,club,f):
    m=cf.metadata(db,mid)
    scores=cf.score_fields(f['score'])
    require(str(f['competition_id'])==m['competition_id'] and len(scores)==2,'COMPETITION')
    require(cf.value(db,mid,'match_status') in (('FINISHED','VERIFIED'),('COMPLETED','VERIFIED')),'NOT_FINAL')
    require(all(cf.value(db,mid,k)==(v,'VERIFIED') for k,v in
                dict(scores,kickoff=cf.instant(f['kickoff'])).items()),'SCORE_OR_KICKOFF')
    require(all(same(f[k+'_team'],canon(m[k+'_team'])) and
                (f[k+'_id']==club)==(m[k+'_team_id']=='club:'+str(club)) for k in ('home','away')),'ORDER')


def insert_side(db,mid,club,f,sheet,people,day):
    from squad_pipeline import live_ingest as live
    from squad_pipeline.quality_live_bridge import audit_membership,audit_participation
    from squad_pipeline.six_club_experiment import incremental_row,match,fact,ev,encoded
    require(people and len({z['player_id'] for z in people})==len(people),'PERSON_COLLISION')
    verified_fixture(db,mid,club,f)
    f=dict(f,match_id=mid)
    if not db.execute('select 1 from matches where match_id=?',(mid,)).fetchone():
        match(db,f)
        require(f['match_id']==mid,'MATERIALIZED_OTHER_MATCH')
    source=dict(sheet['source'],provider=sheet['provider'])
    audited=dict(sheet,players=people,complete_squad=False,match_id=mid)
    audit_membership(db,club,people,source,day)
    aid=ev(db,source)
    count=0
    minutes=0
    for player in people:
        pid=player['player_id']
        row=incremental_row(club,pid,f,[audited])
        require(not row['issues'] and row['minutes'] is not None and row['status']==player['status'],'MINUTE_PROOF')
        prior=db.execute('select participation_status,minutes from player_match_minutes where club_id=? and match_id=? and player_id=?',
                         (club,mid,pid)).fetchone()
        if prior:
            require(tuple(prior)==(row['status'],row['minutes']),'EXISTING_FACT_CONFLICT')
            continue
        audit_participation(db,mid,row,people,source,day)
        require(fact(db,row,day,'VERIFIED_PARTIAL_CLUB_SOURCE')=='INSERTED','NOT_ADDITIVE')
        live.correction_rollups(db,club,pid,f['match_date'],day)
        db.execute("insert or ignore into squad_observations values(?,?,?,?,?,?,?,?,?)",
            (club,mid,pid,player['role'],player.get('shirt'),player['name'],player['json_path'],aid,source['acquired_at']))
        db.execute("""insert into validation_roster_membership values(?,?,'OBSERVED_MATCHDAY_UNION',?,?,NULL,NULL,?)
            on conflict(club_id,player_id,kind) do update set first_seen=min(first_seen,excluded.first_seen),
            last_seen=max(last_seen,excluded.last_seen)""",(club,pid,f['match_date'],f['match_date'],encoded(source)))
        count+=1
        minutes+=row['minutes']
    return count,minutes

def group(db,item,archive,scope,day):
    from . import club_gap_review as gap,club_side_review as side
    from squad_pipeline import live_ingest as live
    from .club_bound_identity import known
    from squad_pipeline.minute_policy import select
    club,when=item['club'],item['day']
    tasks=[dict(r) for r in db.execute("""select * from match_retry_queue where match_date=? and club_id=?
           and provider in ('Sky','Torlytics') order by provider""",(when,club))]
    require(tasks and {t['url'] for t in tasks}==set(item['urls']),'SOURCE_SET_CHANGED')
    rows=[]
    for t in tasks:
        rec,raw=evidence(db,t,archive)
        require(rec['http_status']==200 and rec['transport_mode']=='REAL_HTTP','BAD_CAPTURE')
        candidate=json.loads(t['candidate_json'])
        require(rec['url']==candidate['url']==t['url'] and t['match_key']==dup.key(candidate),'SOURCE_SCOPE')
        f,sheets=(sky_detail if t['provider']=='Sky' else torly_detail)(raw.decode(),dict(rec,catalog_candidate=candidate))
        [sheet]=[x for x in sheets if x['club_id']==club]
        require(f['match_date']==when and sheet['complete_squad'] and sheet['complete_events'] and
                not sheet.get('issues') and f['match_state']=='COMPLETED','INCOMPLETE')
        rows.append((t,f,sheet,rec,raw))
    t,f,sheet,src,body=rows[0]
    require(f['home_id']==club or f['away_id']==club,'TEAM')
    for _,g,other,_,_ in rows[1:]:
        require(str(g['competition_id'])==str(f['competition_id']) and g['score']==f['score'] and
                cf.instant(g['kickoff'])==cf.instant(f['kickoff']) and all(same(g[k+'_team'],f[k+'_team'])
                for k in ('home','away')),'SECONDARY_MATCH')
    [(fid,claims)]=gap.shortlist(scope,club,when).items()
    claim=claims[0]
    require(len({r['player_provider_id'] for r in claims})>=2 and
            all(all(x[k]==claim[k] for k in ('home','away','kickoff','competition_key','url')) for x in claims)
            and all(same(canon(claim[k]['name']),f[k+'_team']) and
                    (str(claim[k]['id'])==str(club))==(f[k+'_id']==club) for k in ('home','away'))
            and cf.instant(f['kickoff'])==cf.instant(claim['kickoff'])
            and str(f['competition_id'])==str(claim['competition_key']),'INDEPENDENT_HISTORY')
    mids=side.registered_on(db,club,when)
    require(len(mids)<=1,'SAME_DAY_AMBIGUITY')
    if mids:
        mid=next(iter(mids))
        verified_fixture(db,mid,club,f)
        require(item.get('mid') in (None,mid) and t['canonical_match_id'] in (None,mid),'WRONG_FIXTURE')
        if cal.roster(db,mid,club)=='COMPLETE':return dict(state='PRESENT',mid=mid)
    else:
        require(not item.get('mid') and not t['canonical_match_id'] and (len(rows)>1 or claim['url'] in archive),'NOT_REGISTERED')
        f=live.bind_fixture(db,f,src['url'])
        mid=f['match_id']
        verified_fixture(db,mid,club,f)
    aux={}
    support=None
    problem=None
    if claim['url'] in archive:
        r,b=archive[claim['url']]
        try:
            members=gap.verify(claims,club,f,r,b)
            aux={slot(z):z for z in members}
            support=r['sha256']
            retain(db,r,b)
        except ERRORS as err:
            problem=str(err)[:125]
            if len(rows)==1 and not item.get('mid') and not mids:raise
    missing=[]
    people=[]
    extra=[{slot(z):z for z in row[2]['players']} for row in rows[1:]]
    primary={slot(z) for z in sheet['players']}
    require(len(primary)==len(sheet['players']),'DUPLICATE_SLOT')
    for z in sheet['players']:
        try:
            pid=resolved(db,club,z,when)
            require(pid is not None,'NO_STABLE_PERSON')
            status=z['status']
            minute=z['derived_minutes']
            require(status in ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE') and minute is not None,'STATUS')
            votes=[dict(status=status,minutes=minute,provider='DERIVED_CLOCK')]
            for others in extra:
                peer=others.get(slot(z))
                if not peer:continue
                require(resolved(db,club,peer,when)==pid and peer['status']==status,'SECONDARY_PERSON')
                votes.append(dict(status=status,minutes=peer['derived_minutes'],provider='DERIVED_CLOCK'))
            external=aux.get(slot(z))
            if external:
                uid=known(db,'FotMob',str(external['provider_player_id']))
                require(uid==pid,'NATIVE_PERSON')
                if external['participation_status']!='BENCH_PARTICIPATION_UNKNOWN':
                    require(external['participation_status']==status,'SECONDARY_STATUS')
                    votes.append(dict(status=status,minutes=external['minutes'],provider='FotMob'))
            if status=='UNUSED_SUBSTITUTE':
                require(z['role']=='bench' and minute==0 and not z.get('entry') and not z.get('exit')
                    and (any(slot(z) in x for x in extra) or
                         (external and external['participation_status']==status and external['minutes']==0)),
                        'UNCONFIRMED_BENCH')
            require(select(votes)['accepted'],'CLOCK_DISAGREEMENT')
            require(z['role']=='starters' or status=='UNUSED_SUBSTITUTE' or z.get('entry'),'NO_SUB_EVENT')
            oldrow=db.execute('select participation_status,minutes from player_match_minutes where club_id=? and match_id=? and player_id=?',(club,mid,pid)).fetchone()
            if oldrow:require(tuple(oldrow)==(status,minute),'OLD_CONFLICT')
            people.append(dict(z,player_id=pid))
        except ERRORS as err:
            missing.append([z['name'],str(err)[:84]])
    absent=(set(aux).union(*[set(x) for x in extra]))-primary
    missing.extend([[list(x),'PRIMARY_OMISSION'] for x in sorted(absent)])
    sheet['source']['crosscheck']=dict(provider_id=fid,claims=len(claims),verified_detail=support,
        hashes=[x[3]['sha256'] for x in rows],missing=missing)
    for _,_,_,r,b in rows:retain(db,r,b)
    inserted,total=insert_side(db,mid,club,f,sheet,people,day)
    detail=dict(state='PARTIAL',mid=mid,club=club,day=when,missing=missing,accepted=len(people),
                inserted=inserted,minutes=total,source=sheet['source'],detail_error=problem)
    certificate(db,'club-partial-v1',str(club)+'/'+mid,'PARTIAL',cf.digest(people),detail)
    return detail

def replay(database,work,at,calendar,*,pin=None):
    if pin is None:
        if not PIN.is_file():return {'status':'DISABLED'}
        pin=json.loads(PIN.read_text())
    try:
        plan,path=auto.download(pin,work,scope=SCOPE)
        archive,links=bundle(path)
        info,bodies=auto.download(json.loads(auto.PIN.read_text()),work)
    except Exception as err:
        return dict(status='DEFERRED',reason=type(err).__name__+':'+str(err)[:80])
    with closing(sqlite3.connect(database)) as db:
        db.row_factory=sqlite3.Row
        db.execute('pragma foreign_keys=ON')
        db.execute("""create table if not exists club_source_checks(scope text,unit text,state text,
                      signature text,detail text,run_id text,primary key(scope,unit))""")
        _,_,_,_,scope,_,_=auto.decode(db,info,bodies)
        with db:
            db.execute('BEGIN IMMEDIATE')
            # Reported by immutable side and source key. No schedule changes.
            out=dict(status='CHECKED',digest=plan['digest'],groups=[])
            out['D']=directory(db,calendar,archive,links) if calendar else {}
            out['A']=legacy(db,plan['legacy'],archive,links)
            for item in plan['groups']:
                db.execute('savepoint club_side')
                try:
                    result=group(db,item,archive,scope,at.date().isoformat())
                except ERRORS as exc:
                    db.execute('rollback to club_side')
                    result=dict(state='HELD',reason=type(exc).__name__+':'+str(exc)[:150])
                db.execute('release club_side')
                out['groups'].append(dict(unit=item['unit'],**result))
            keys=[r[0] for r in db.execute("select match_key,url from match_retry_queue where provider='Torlytics'") if r[1] in plan['duplicates']]
            out['B']=associate(db,keys,archive,at)
            if db.execute('pragma foreign_key_check').fetchone() or db.execute('pragma integrity_check').fetchone()[0]!='ok':
                raise RuntimeError('RECOVERY_INTEGRITY')
        return out
