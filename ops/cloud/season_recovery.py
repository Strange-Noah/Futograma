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
from squad_pipeline.identity_registry import lookup,resolve_club_player,CLUB_RULE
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


def capture_time(rec):
    from datetime import datetime
    t=datetime.fromisoformat(rec['response_timestamp'])
    require(t.tzinfo is not None,'MISSING_CAPTURE_TIME')
    return t


def validate_response(rec,url,digest,raw):
    require(rec['url']==url and rec.get('transport_mode')=='REAL_HTTP'
            and rec['status']=='SUCCESS' and rec['http_status']==200,'CAPTURE_SCOPE')
    require(rec['sha256']==digest==hashlib.sha256(raw).hexdigest(),'BODY_DIGEST')
    capture_time(rec)
    return rec,raw


class Responses:
    """Index only requested club details. Bodies stay private and lazy."""
    def __init__(self, records=(), archive=None):
        self.index=defaultdict(dict)
        self.archive=archive or {}
        self.errors={}
        for r in records:
            if r.get('http_status')==304:
                r=r.get('reused_source') or {}
            if r.get('status')=='SUCCESS' and r.get('http_status')==200 and r.get('sha256'):
                self.add(r,None)

    def add(self,r,body):
        group=self.index[r['url']]
        old=group.get(r['sha256'])
        if not old or (body is not None and old[1] is None):
            group[r['sha256']]=(r,body)

    def read(self,url,h):
        from squad_pipeline.core import ROOT
        rec,body=self.index[url][h]
        if body is None:
            path=(ROOT/rec['path']).resolve()
            require(path.is_relative_to(ROOT),'BODY_PATH')
            require(path.is_file() and path.stat().st_size<=6000000,'BODY_MISSING')
            body=path.read_bytes()
        return validate_response(rec,url,h,body)

    def restore(self,store,tag,work,tasks):
        from .paired_recovery import metadata,retrieve
        from .retained_scope import records
        asset=metadata(store,tag)
        wanted={(t['url'],response_key(t)) for t in tasks}
        for rec,body in records(retrieve(store,asset,work),wanted=wanted,binary=True):
            self.add(rec,body)


def response_key(t):
    r=json.loads(t['evidence_json']).get('source') or {}
    return r.get('reused_body_sha256') or r.get('sha256')


def evidence(db,task,archive):
    import zlib
    from squad_pipeline.live_parse import Pending
    inputs=archive if isinstance(archive,Responses) else Responses(archive=archive)
    rec=json.loads(task['evidence_json']).get('source') or {}
    url,h=task['url'],response_key(task)
    require(rec.get('url',url)==url and rec.get('provider',task['provider'])==task['provider'],'SOURCE_BINDING')
    if h in inputs.errors and inputs.errors[h]!='ARCHIVE_UNAVAILABLE':
        raise ValueError('INVALID_CURRENT_BODY')
    if h:require(re.fullmatch('[a-f0-9]{64}',h),'BAD_SUMMARY')
    original=None  # Never substitute a different response after a digest failure.
    if h in inputs.index[url]:
        original=inputs.read(url,h)
        require(original[0].get('provider',task['provider'])==task['provider'],'SOURCE_BINDING')
    elif h and cf.exists(db,'cloud_evidence_blobs'):
        row=db.execute('select payload_gzip from cloud_evidence_blobs where payload_sha256=?',(h,)).fetchone()
        if row:
            try:raw=gzip.decompress(row[0])
            except (OSError,EOFError,zlib.error) as e:raise ValueError('BODY_DIGEST') from e
            meta=rec.get('reused_source') if rec.get('http_status')==304 else rec
            if meta:original=validate_response(meta,url,h,raw)
            else:require(hashlib.sha256(raw).hexdigest()==h,'BODY_DIGEST')
    supplement=inputs.archive.get(url)
    if not original and supplement and supplement[0]['sha256']==h:
        require(supplement[0].get('provider',task['provider'])==task['provider'],'SOURCE_BINDING')
        original=validate_response(supplement[0],url,h,supplement[1])
    if original:
        r,raw=original
        if rec.get('http_status')==304:
            require(capture_time(r)<=capture_time(rec),'REUSE_TIME')
        elif rec.get('response_timestamp'):
            require(r['response_timestamp']==rec['response_timestamp'] or
                    (rec.get('status')=='SUCCESS' and rec.get('http_status')==200
                     and rec.get('transport_mode')=='REAL_HTTP'),'CAPTURE_TIME')
            original=validate_response(rec,url,h,raw)
        try:
            parse=sky_detail if task['provider']=='Sky' else torly_detail
            parse(raw.decode(),dict(original[0],catalog_candidate=json.loads(task['candidate_json'])))
            return original
        except Pending:pass
    # A later *distinct* body has to pass the caller's full fixture and side
    # verification. Never relabel it with the old hash, time or response.
    versions=[inputs.read(url,d) for d in inputs.index[url] if d!=h and inputs.index[url][d][0].get('provider',task['provider'])==task['provider']]
    if supplement and supplement[0]['sha256']!=h and supplement[0].get('provider',task['provider'])==task['provider']:
        versions.append(validate_response(supplement[0],url,supplement[0]['sha256'],supplement[1]))
    for r,raw in sorted(versions,key=lambda pair:capture_time(pair[0]),reverse=True):
        if rec.get('response_timestamp') and capture_time(r)<=capture_time(rec):continue
        try:
            parse=sky_detail if task['provider']=='Sky' else torly_detail
            parse(raw.decode(),dict(r,catalog_candidate=json.loads(task['candidate_json'])))
        except Pending:continue
        return dict(r,revalidated_version_of=h),raw
    raise ValueError(inputs.errors.get(h) or ('NOT_FINAL' if original else 'BODY_MISSING'))


def side_dependencies(db,club,day):
    def rows(table,where,args):
        if not cf.exists(db,table):return []
        return [tuple(r) for r in db.execute('select * from '+table+' where '+where+' order by rowid',args)]
    ids=set()
    data=[CLUB_RULE,dup.RULE]
    if cf.exists(db,'club_source_checks'):
        data.append([r[:] for r in db.execute("""select signature from club_source_checks where scope=?
            and json_extract(detail,'$.club')=? order by 1""",(CLUB_RULE,club))])
    for table in ('player_affiliations','club_management_events'):
        data.append(rows(table,'club_id=?',(club,)))
        if cf.exists(db,table):
            ids.update(r[0] for r in db.execute('select distinct player_id from '+table+' where club_id=?',(club,)))
    for table in ('verified_identity_links','verified_name_aliases','players','validation_player_aliases'):
        if ids:data.append(rows(table,'player_id in ('+','.join('?'*len(ids))+')',sorted(ids)))
    if cf.exists(db,'matches'):
        if cf.exists(db,'live_sheets'):
            data.append([r[:] for r in db.execute("""select match_id,version_sha from live_sheets
                      where club_id=? and (match_id in (select match_id from matches where local_date=?) or payload_json like '%match_crosscheck%')
                      order by match_id,version_sha""",(club,day))])
        data.append(rows('minute_policy_decisions',"domain='CLUB' and match_id in (select match_id from matches where local_date=?)",(day,)))
        data.append(rows('player_match_minutes','club_id=? and match_id in (select match_id from matches where local_date=?)',(club,day)))
    return cf.digest(data)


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


def registered_slot(db,club,p,z):
    """Match-local proof only. Join the original provider alias to a legal
    register entry and the full given name and surname in the same slot."""
    from squad_pipeline.identity_pipeline import variants
    def tokens(s):
        return variants(s)['forms'].get('LATIN_TRANSLITERATION','').split()
    def fits(name,full):
        legal=tokens(name)
        return (len(full)>=2 and all(len(x)>1 for x in full) and len(legal)>=len(full)
                and full[0]==legal[0] and full[1:]==legal[1-len(full):])
    pid=p.get('player_id')
    source=p.get('provider_key','')
    if not (pid and source.startswith('sky:'+str(club)+':') and
            z.get('provider_key','').startswith('sky-name:'+str(club)+':') and
            slot(p)==slot(z) and p['status']==z['status']):return
    full=tokens(z['name'])
    alias=db.execute('select player_id,identity_json from validation_player_aliases where provider_key=?',
                     (source,)).fetchone()
    if not alias or alias[0]!=pid:return
    names=json.loads(alias[1]).get('names',[])
    if p['name'] not in names or not any(fits(n,full) for n in names):return
    matches=[]
    for ref,identity,raw in db.execute("""select provider_key,player_id,identity_json from
            validation_player_aliases where provider_key like ?""",('pl-registered:'+str(club)+':%',)):
        doc=json.loads(raw)
        if (doc.get('method')=='UNIQUE_KNOWN_NAME_TOKENS_IN_LEGAL_SENIOR_REGISTER;NOT_JERSEY'
                and any(fits(n,full) for n in doc.get('names',[]))):
            matches.append((identity,ref))
    if {x[0] for x in matches}=={pid}:
        return dict(pid=pid,kind='REGISTER_AND_PRIOR_SAME_SLOT',
                    evidence=[source]+[x[1] for x in matches])


def local_player(db,club,mid,z):
    if not cf.exists(db,'validation_match_sheets'):return
    ids=set()
    for raw, in db.execute("""select payload_json from validation_match_sheets
            where club_id=? and match_id=? and provider='Sky'""",(club,mid)):
        sheet=json.loads(raw)
        hits=[p for p in sheet['players'] if slot(p)==slot(z)]
        if len(hits)!=1 or not sheet['complete_squad'] or sheet.get('issues'):return
        link=registered_slot(db,club,hits[0],z)
        if not link:return
        ids.add(link['pid'])
    if len(ids)==1:return next(iter(ids))


def bridge(db,club,p,z,mid):
    registration=registered_slot(db,club,p,z)
    if registration:return registration
    source=history(db,club,z['name'])
    if source:return source
    pid=p['player_id']
    if not pid:return
    if p.get('provider_key')=='fotmob:'+str(pid):
        from .club_bound_identity import roster_identity
        day=cf.value(db,mid,'kickoff')[0][:10]
        if db.execute('select count(distinct player_id),min(player_id) from verified_name_aliases where source_name=?',
                      (z['name'],)).fetchone()[:]==(1,pid):
            sources=roster_identity(db,club,pid,str(pid),day)
            if len(sources)>=2 and any(x.get('birth_date') for x in sources):
                return dict(pid=pid,kind='UNIQUE_VERIFIED_ALIAS_ON_BOUND_SHEET',evidence=[x['source_sha256'] for x in sources])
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
SPELLINGS=[{'milan','acmilan'},{'1fckoln','fckoln','cologne','koln'},{'celtadevigo','celtavigo'},
           {'paderborn','scpaderborn07'},{'manchestercity','mancity'},{'paris','parisfc'},
           {'lyon','olympiquelyonnais'},{'atleticodemadrid','atleticomadrid'},{'fsvmainz05','mainz'},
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


def resolved(db,club,p,day,provider=None,mid=None,context=None):
    if not provider:
        provider='Torlytics' if p.get('provider_key','').startswith('https://torlytics.de/') else 'Sky'
    return resolve_club_player(db,club,day,provider,p,match_id=mid,context=context)[0]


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
        if player.get('workload_selection'):
            choice=player['workload_selection']
            require(choice['accepted'] and choice['selected_source']['status']==row['status'],'SELECTION')
            row['minutes']=choice['minutes']
            row['minute_selection']=choice
            row['minute_method']=choice['reason']
            if choice['selected_source']['provider']=='FotMob':row['reported_minutes']=choice['minutes']
        prior=db.execute('select participation_status,minutes from player_match_minutes where club_id=? and match_id=? and player_id=?',
                         (club,mid,pid)).fetchone()
        if prior:
            require(tuple(prior)==(row['status'],row['minutes']),'EXISTING_FACT_CONFLICT')
            continue
        audit_participation(db,mid,row,people,source,day)
        from squad_pipeline.minute_policy import audit
        audit(db,'CLUB',mid,pid,row['minute_selection'])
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

def exact_kickoff(db,mids,f):
    selected={m for m in mids if cf.value(db,m,'kickoff')==(cf.instant(f['kickoff']),'VERIFIED')}
    require(len(selected)==1,'SAME_DAY_AMBIGUITY')
    return selected


def group(db,item,archive,scope,day,index):
    from . import club_gap_review as gap,club_side_review as side
    from squad_pipeline import live_ingest as live
    from .club_bound_identity import known
    from squad_pipeline.minute_policy import select
    club,when=item['club'],item['day']
    tasks=[dict(r) for r in db.execute("""select * from match_retry_queue where match_date=? and club_id=?
           and provider in ('Sky','Torlytics') order by provider""",(when,club))]
    unrelated=[t for t in tasks if t['url'] not in item['urls']]
    tasks=[t for t in tasks if t['url'] in item['urls']]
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
    for other in unrelated:
        other_mid=other['canonical_match_id']
        require(other_mid and other_mid not in (item.get('mid'),t['canonical_match_id']) and
                cf.value(db,other_mid,'kickoff')[1]=='VERIFIED' and
                cf.value(db,other_mid,'kickoff')[0]!=cf.instant(f['kickoff']),'UNSCOPED_NEW_SOURCE')
    [(fid,claims)]=[(i,v) for i,v in gap.shortlist(scope,club,when).items()
                    if cf.instant(v[0]['kickoff'])==cf.instant(f['kickoff'])]
    claim=claims[0]
    require(len({r['player_provider_id'] for r in claims})>=2 and
            all(all(x[k]==claim[k] for k in ('home','away','kickoff','competition_key','url')) for x in claims)
            and all(same(canon(claim[k]['name']),f[k+'_team']) and
                    (str(claim[k]['id'])==str(club))==(f[k+'_id']==club) for k in ('home','away'))
            and cf.instant(f['kickoff'])==cf.instant(claim['kickoff'])
            and str(f['competition_id'])==str(claim['competition_key']),'INDEPENDENT_HISTORY')
    entry,origin=index[str(club),str(fid)]
    require(entry['status']['finished'] and cf.instant(entry['status']['utcTime'])==cf.instant(f['kickoff'])
            and str(entry['tournament']['leagueId'])==str(f['competition_id'])
            and all(str(entry[k]['id'])==str(claim[k]['id']) for k in ('home','away')),'DIRECTORY_MATCH')
    scores=cf.score_fields(f['score'])
    require(all(entry[k]['score']==scores[k+'_score'] for k in ('home','away')) or
            entry['status'].get('scoreStr','').replace(' ','')==f['score'],'DIRECTORY_SCORE')
    mids=side.registered_on(db,club,when)
    if mids and not item.get('mid') and not t['canonical_match_id'] and all(
            cf.value(db,m,'kickoff')[0]!=cf.instant(f['kickoff']) for m in mids):
        side.require_distinct(db,club,f)
        mids=set()
    if len(mids)>1:
        mids=exact_kickoff(db,mids,f)
    require(len(mids)<=1,'SAME_DAY_AMBIGUITY')
    if mids:
        mid=next(iter(mids))
        if cf.value(db,mid,'match_status') in (('SCHEDULED','VERIFIED'),('NOT_STARTED','VERIFIED')):
            meta=cf.metadata(db,mid)
            require(cf.value(db,mid,'kickoff')==(cf.instant(f['kickoff']),'VERIFIED') and
                    meta['competition_id']==str(f['competition_id']) and all(
                    same(f[k+'_team'],canon(meta[k+'_team'])) and (f[k+'_id']==club)==
                    (meta[k+'_team_id']=='club:'+str(club)) for k in ('home','away')),'SCHEDULED_SCOPE')
            ev=dict(sheet['source'],independent=origin)
            obs=dict(domain='CLUB',provider=t['provider'],provider_match_id=ev.get('directory_match_id') or t['url'],
                home_key=meta['home_team_id'],away_key=meta['away_team_id'],competition_key=meta['competition_id'],
                fields=dict(scores,kickoff=f['kickoff'],match_status='COMPLETED'),evidence=ev)
            require(cf.reconcile(db,obs,create=False)['match_id']==mid,'SCHEDULED_ID')
        verified_fixture(db,mid,club,f)
        require(item.get('mid') in (None,mid) and t['canonical_match_id'] in (None,mid),'WRONG_FIXTURE')
        if cal.roster(db,mid,club)=='COMPLETE':return dict(state='PRESENT',mid=mid)
    else:
        require(not item.get('mid') and not t['canonical_match_id'] and (len(rows)>1 or claim['url'] in archive),'NOT_REGISTERED')
        # Provider IDs belong to the independently verified directory only.
        directory_source=dict(provider='FotMob',provider_match_id=str(fid),
            url='https://www.fotmob.com'+entry['pageUrl'],sha256=origin,acquired_at=archive[next(
            u for u,(r,_) in archive.items() if r['sha256']==origin)][0]['response_timestamp'])
        f=dict(f,provider_team_keys={k:str(entry[k]['id']) for k in ('home','away')},
               source_evidence=[directory_source,*f['source_evidence']])
        f=live.bind_fixture(db,f,directory_source['url'])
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
    contexts=defaultdict(dict)
    primary={slot(z) for z in sheet['players']}
    require(len(primary)==len(sheet['players']),'DUPLICATE_SLOT')
    for z in sheet['players']:
        try:
            pid=resolved(db,club,z,when,mid=mid,context=contexts[sheet['provider']])
            # A historic label alone is insufficient. A same-match stable
            # actor must independently identify this exact role and slot.
            if pid is None and sheet['provider']=='Sky' and extra:
                prior=history(db,club,z['name'])
                for others in extra:
                    peer=others.get(slot(z))
                    if not prior or not peer or peer['status']!=z['status']:continue
                    from squad_pipeline.identity_registry import stable_id
                    if (stable_id(db,peer.get('provider_key',''))==prior['pid']
                            and resolved(db,club,peer,when,mid=mid,context=contexts['peer'])==prior['pid']):
                        pid=prior['pid']
                        z=dict(z,identity_basis=dict(method='SAME_MATCH_STABLE_AND_PRIOR_LABEL',
                               provider_key=peer['provider_key'],prior=prior['evidence']))
            external=aux.get(slot(z))
            if pid is None and external and len(z['name'].split())>=2 and key(external['name'])==key(z['name']):
                pid=known(db,'FotMob',str(external['provider_player_id']))
            if pid is None and external and extra:
                candidate=known(db,'FotMob',str(external['provider_player_id']))
                if candidate and any(slot(z) in x and resolved(db,club,x[slot(z)],when,mid=mid,context=contexts['peer'])==candidate and
                        x[slot(z)]['provider_key'].startswith('https://torlytics.de/spieler/') for x in extra):
                    # Independent provider IDs agree, including the role. Use their identity.
                    z=dict(z,identity_basis=[external['provider_player_id'],extra[0][slot(z)]['provider_key']],provider_key='fotmob:'+str(external['provider_player_id']))
                    pid=resolved(db,club,z,when,mid=mid,context=contexts[sheet['provider']])
            require(pid is not None,'NO_STABLE_PERSON')
            status=z['status']
            minute=z['derived_minutes']
            require(status in ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE') and minute is not None,'STATUS')
            votes=[dict(status=status,minutes=minute,provider='DERIVED_CLOCK',source_url=sheet['source']['url'])]
            for others in extra:
                peer=others.get(slot(z))
                if not peer:continue
                linked=resolved(db,club,peer,when,mid=mid,context=contexts['peer'])
                require((linked==pid or (linked is None and external and len(z['name'].split())>=2
                        and key(peer['name'])==key(z['name'])==key(external['name']))) and
                        peer['status']==status,'SECONDARY_PERSON')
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
            if z.get('reported_minutes') is not None:
                votes.append(dict(status=status,minutes=z['reported_minutes'],provider=sheet['provider']))
            choice=select(votes)
            require(choice['accepted'],'CLOCK_DISAGREEMENT')
            minute=choice['minutes']
            z=dict(z,workload_selection=choice)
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
    complete=(not missing and support and extra and len(people)==len(aux)==len(primary)
              and all(set(x)==primary for x in extra) and sheet['provider']=='Sky')
    if complete:
        verified=dict(sheet,players=people,match_id=mid)
        stamp=live.now()
        db.execute('insert or ignore into live_sheets values(?,?,?,?,?,?)',
                   (club,mid,'Sky',src['sha256'],cf.encoded(verified),stamp))
        db.execute('insert or ignore into live_documents values(?,?,?,?,?,?,?)',
                   (src['url'],club,mid,'Sky',src['sha256'],stamp,cf.encoded(sheet['source'])))
        db.execute("insert or ignore into validation_match_aliases values(?,?,'LIVE_PUBLIC_PROVIDER_BINDING')",
                   ('url:'+src['url'],mid))
        require(cal.roster(db,mid,club)=='COMPLETE','READBACK')
    detail=dict(state='COMPLETE' if complete else 'PARTIAL',mid=mid,club=club,day=when,missing=missing,accepted=len(people),
                inserted=inserted,minutes=total,source=sheet['source'],detail_error=problem)
    detail['primary']=[dict(z,player_id=next((p['player_id'] for p in people if slot(p)==slot(z)),None))
                       for z in sheet['players']]
    certificate(db,'club-full-v1' if complete else 'club-partial-v1',str(club)+'/'+mid,detail['state'],cf.digest(people),detail)
    detail.pop('primary')
    return detail

def team_directory(archive):
    from squad_pipeline.international_fotmob import payload
    result={}
    def walk(x):
        if isinstance(x,dict):
            if 'pageUrl' in x and 'home' in x and 'away' in x:yield x
            for y in x.values():yield from walk(y)
        if isinstance(x,list):
            for y in x:yield from walk(y)
    for url,(rec,raw) in archive.items():
        match=re.fullmatch(r'https://www[.]fotmob[.]com/teams/(\d+)/fixtures/[a-z0-9-]+',url)
        if not match:continue
        cid=match[1]
        data=payload(raw.decode())['fallback']['team-'+cid]
        require(str(data['details']['id'])==cid,'WRONG_CLUB')
        for x in walk(data):
            if cid not in (str(x['home']['id']),str(x['away']['id'])):continue
            fid=str(x['id'])
            require(x['pageUrl'].endswith('#'+fid),'FIXTURE_LINK')
            result[cid,fid]=(x,rec['sha256'])
    return result


def match_feed(body):
    """Decode one completed official match report from a hosted match page."""
    text=body.decode().replace('\\"','"')
    def section(name):
        [hit]=re.finditer('"'+name+'":',text)
        return json.JSONDecoder().raw_decode(text[hit.end():])[0]
    return [section(k) for k in ('matchInfo','matchDetails','lineUp','substitute')]


def official_clock(team,events):
    """A listed substitute alone is not evidence of a zero. Require the
    complete event ledger, formation and individual official match statistics."""
    roster=team['player']
    players={p['playerId']:p for p in roster}
    require(len(players)==len(roster)>11 and all(players),'PARTICIPANTS')
    start={pid for pid,p in players.items() if p['position']!='Substitute'}
    require(len(start)==11,'STARTERS')
    active=set(start)
    on={pid:0 for pid in start}
    off={}
    for e in sorted(events,key=lambda z:z['timeMin']):
        if e['contestantId']!=team['contestantId']:continue
        i,o,t=e['playerOnId'],e['playerOffId'],e['timeMin']
        require(i in players and i not in on and o in active and e['periodId'] in (1,2)
                and type(t)==int and 0<t<=90,'EVENT')
        active.remove(o)
        active.add(i)
        on[i]=off[o]=t
    require(0<len(off)<=5 and len(active)==11,'EVENT_TOTAL')
    out={}
    for pid,p in players.items():
        num=str(p['shirtNumber'])
        require(num.isdigit() and num not in out,'DUPLICATE_SHIRT')
        stats=[int(x['value']) for x in p['stat'] if x['type']=='minsPlayed']
        if pid not in on:
            require(p['position']=='Substitute' and not p['substitution'] and stats in ([],[0])
                    and any(x['type']=='formationPlace' and str(x['value'])=='0' for x in p['stat'])
                    and not p.get('goals') and not p.get('cards'),'UNCONFIRMED_BENCH')
            status='UNUSED_SUBSTITUTE'
            minutes=0
        else:
            status='STARTER' if pid in start else 'SUBSTITUTE_USED'
            minutes=off.get(pid,90)-on[pid]
            require(len(stats)==1 and abs(stats[0]-minutes)<=1,'OFFICIAL_MINUTES')
        out[num]=(p,status,minutes)
    require(sum(x[2] for x in out.values())==990,'TEAM_MINUTES')
    return out


def verify_official(info,finished,rosters,events,f,line,club):
    require(info['postMatch']=='1' and info['numberOfPeriods']==2 and info['periodLength']==45 and
            finished['matchStatus']=='Played' and len(finished['period'])==2,'NOT_FINAL')
    require(cf.instant(info['date']+'T'+info['time'])==cf.instant(f['kickoff']) and
            info['competition']['name']==f['competition'],'FIXTURE')
    teams={t['position']:t for t in info['contestant']}
    score=cf.score_fields(f['score'])
    for side in ('home','away'):
        team=teams[side]
        require(canon(f['source_team_names'][side]) in {canon(team[k]) for k in ('name','officialName')}
                and finished['scores']['ft'][side]==score[side+'_score'],'ORDER_OR_SCORE')
    [side]=[k for k in ('home','away') if f[k+'_id']==club]
    [team]=[t for t in rosters if t['contestantId']==teams[side]['id']]
    clock=official_clock(team,events)
    require(line['complete_squad'] and len(line['players'])==len(clock) and
            set(clock)=={str(x['shirt']) for x in line['players']},'ROSTER')
    for z in line['players']:
        person,status,minutes=clock[str(z['shirt'])]
        require((z['role']=='starters')==(status=='STARTER'),'ROLE')
        if z['participation_status']=='BENCH_PARTICIPATION_UNKNOWN':
            require(status=='UNUSED_SUBSTITUTE' and z['minutes'] is None and
                    key(z['name'])==key(person['firstName']+' '+person['lastName']),'BENCH_PERSON')
        else:
            require((z['participation_status'],z['minutes'])==(status,minutes),'WORKLOAD')
            # Existing stable entities stay with their provider. Match-specific
            # agreement, including exact shirt, role, minutes and name tokens.
            labels={key(person[k]) for k in ('matchName','firstName','lastName','shortFirstName','shortLastName') if person.get(k)}
            tokens=[key(w) for w in z['name'].split()]
            require(key(z['name']) in labels or (len(tokens)>=2 and
                    tokens[-1] in {key(word) for k in ('lastName','shortLastName','matchName') for word in (person.get(k) or '').split()}
                    and tokens[0][:1] in {key(w)[:1] for k in ('firstName','shortFirstName','matchName') for w in (person.get(k) or '').split()}),'LINEUP_NAME')
    return clock


def cup_support(archive,f,line,club):
    candidates=[]
    problems=[]
    for url,(rec,raw) in archive.items():
        if not url.startswith('https://www.psg.fr/en/matches/') or f['match_date'] not in url:continue
        try:
            require(hashlib.sha256(raw).hexdigest()==rec['sha256'] and rec['transport_mode']=='REAL_HTTP','DIGEST')
            parts=match_feed(raw)
            clock=verify_official(*parts,f,line,club)
            candidates.append((rec,raw,clock,parts[0]['id']))
        except ERRORS as exc:problems.append(str(exc)[:90])
    if len(candidates)==1 and not problems:return candidates[0],None
    return None,problems or ['NO_UNIQUE_OFFICIAL_REPORT']


def close_cup(db,mid,club,sheet,people,fid,when,at):
    from squad_pipeline.live_ingest import now
    src=sheet['source']
    prior=db.execute("select 1 from live_sheets where match_id=? and club_id=? and provider=? and version_sha=?",(mid,club,sheet['provider'],src['sha256'])).fetchone()
    if not prior:
        verified=dict(sheet,players=people,match_id=mid,complete_squad=True,complete_events=True,issues=[])
        stamp=now()
        db.execute('insert into live_sheets values(?,?,?,?,?,?)',
                   (club,mid,sheet['provider'],src['sha256'],cf.encoded(verified),stamp))
        db.execute('insert or ignore into live_documents values(?,?,?,?,?,?,?)',
                   (src['url'],club,mid,sheet['provider'],src['sha256'],stamp,cf.encoded(src)))
    require(cal.roster(db,mid,club)=='COMPLETE','CUP_READBACK')
    for row in db.execute("""select * from match_retry_queue where state!='RESOLVED' and club_id=?
            and match_date=? and provider='FotMob' and url=? and last_error='ValueError:NO_VERIFIED_PRIMARY_SHEET'""",
            (club,when,src['url'])).fetchall():
        t=dict(row)
        c=json.loads(t['candidate_json'])
        require(c['task_kind']=='CLUB_CROSSCHECK' and c['provider']=='FotMob' and c['club_id']==club and
                c['url']==src['url'] and str(c['provider_match_id'])==str(t['provider_match_id'])==fid and
                c['date']==when and dup.key(c)==t['match_key'] and t['canonical_match_id'] in (None,mid),'TASK')
        proof=dict(rule='OFFICIAL_EVENT_LEDGER_AND_NATIVE_STATS',match_id=mid,source=src['sha256'],
                   official=src['official'],count=len(people))
        db.execute('insert or ignore into canonical_revalidation_events values(?,?,?,?,?,?,?)',
               (cf.digest([t['match_key'],proof]),'match_retry_queue',t['match_key'],t['failure_classification'],
                'RESOLVED','VERIFIED_OFFICIAL_CROSSCHECK',cf.encoded(proof)))
        result=db.execute("""update match_retry_queue set state='RESOLVED',canonical_match_id=?,resolved_at=?,
             next_retry_at=NULL,escalation_status='RESOLVED' where match_key=? and state=? and evidence_json=?""",
             (mid,at,t['match_key'],t['state'],t['evidence_json']))
        require(result.rowcount==1,'STALE')


def cup(db,url,archive,index,scope,day,at):
    from squad_pipeline.international_fotmob import payload,parse_public_club_match
    from squad_pipeline.live_parse import COMP
    from squad_pipeline.live_ingest import bind_fixture
    from .club_side_review import registered_on
    from .club_bound_identity import known
    r,raw=archive[url]
    fid=url.split('#')[-1]
    [(cid,(entry,origin))]=[(c,v) for (c,k),v in index.items() if k==fid]
    require('https://www.fotmob.com'+entry['pageUrl']==url,'DIRECTORY_MISMATCH')
    club=int(cid)
    context={}
    g=payload(raw.decode())['general']
    when=cf.instant(g['matchTimeUTCDate'])
    start=when[:10]
    require(start<=day and cf.instant(entry['status']['utcTime'])==when and entry['status']['finished'],'TIME')
    claims=scope.get(fid,[])
    fixture=dict(provider_match_id=fid,kickoff=when,home=entry['home'],away=entry['away'],
                 competition_key=str(g.get('parentLeagueId') or g['leagueId']))
    rec=dict(r,provider='FotMob',provider_match_id=fid,acquired_at=r['response_timestamp'],
             directory_digest=origin,location='lineup and playerStats')
    m=parse_public_club_match(raw.decode(),rec,fixture,claims)
    score=cf.score_fields(m['score'])
    require(m['duration_minutes']==90 and len(score)==2 and all(score[k+'_score']==entry[k]['score'] for k in ('home','away')),'SCORE')
    label=m['competition_label']
    comp=COMP.get(label)
    if comp is None:
        require(label=='FIFA Intercontinental Cup' and fixture['competition_key']=='10703'
                and str(entry['tournament']['leagueId'])==fixture['competition_key'],'COMPETITION:'+str(label))
        comp='FIFA_INTERCONTINENTAL_CUP'
    require(not claims or all(str(x['competition_key'])==fixture['competition_key'] and
            cf.instant(x['kickoff'])==when and all(str(x[k]['id'])==str(entry[k]['id']) for k in ('home','away')) for x in claims),'HISTORY_MISMATCH')
    f=dict(match_id='FotMob:'+fid,competition_id=comp,competition=label,kickoff=when,scheduled_kickoff=when,
           match_date=m['madrid_date'],match_state='COMPLETED',score=str(score['home_score'])+'-'+str(score['away_score']),
           provider_team_keys={},source_team_names={},source_evidence=[rec])
    for k in ('home','away'):
        team=g[k+'Team']
        f['source_team_names'][k]=team['name']
        f[k+'_team']=canon(team['name'])
        f[k+'_id']=club if str(team['id'])==cid else None
        f['provider_team_keys'][k]=str(team['id'])
    mids=registered_on(db,club,f['match_date'])
    if len(mids)>1:mids=exact_kickoff(db,mids,f)
    if mids:
        [mid]=mids
    else:
        mid=bind_fixture(db,f,url)['match_id']
    verified_fixture(db,mid,club,f)
    [line]=[s for s in m['sheets'] if str(s['provider_team_id'])==cid]
    people=[]
    missing=[]
    support,diagnostic=cup_support(archive,f,line,club)
    if support:
        record,official_body,clock,official_id=support
        retain(db,record,official_body)
        rec['official']=dict(url=record['url'],sha256=record['sha256'],acquired_at=record['response_timestamp'],
                             match_id=official_id,scope='FT_LINEUP_PLAYER_STATS_AND_SUBSTITUTIONS')
    for obs in line['players']:
        pid=known(db,'FotMob',str(obs['provider_player_id']))
        status=obs['participation_status']
        minute=obs['minutes']
        derived=None
        if support:
            _,status,derived=clock[str(obs['shirt'])]
            if minute is None:minute=derived
        if pid is None and (status in ('STARTER','SUBSTITUTE_USED') or (support and status=='UNUSED_SUBSTITUTE')) and minute is not None:
            # Only a real native lineup and explicit matching player-stat record
            # can establish a new, provider-local entity. No transfer inference.
            from squad_pipeline.source_player_registration import register
            native=str(obs['provider_player_id'])
            stat=payload(raw.decode())['content']['playerStats'].get(native,{})
            db.execute('savepoint native_player')
            try:
                require(str(stat.get('id'))==native and str(stat.get('teamId'))==cid
                        and key(stat.get('name'))==key(obs['name']) and len(obs['name'].split())>=2
                        and str(stat.get('shirtNumber'))==str(obs['shirt'])
                        and (obs['verification_status']=='PROVIDER_ID_AND_MATCH_VERIFIED' or
                             (support and status=='UNUSED_SUBSTITUTE' and minute==0)),'PLAYER_STAT')
                require(not db.execute('select 1 from validation_player_aliases where provider_key=?',
                        ('fotmob:'+native,)).fetchone(),'PRIOR_ALIAS')
                pid=register(db,club,dict(provider_key='fotmob:'+native,name=obs['name'],
                                 json_path=obs['source_path']),rec)
                require(known(db,'FotMob',native)==pid,'NATIVE_READBACK')
            except ERRORS as exc:
                db.execute('rollback to native_player')
                missing.append([obs['name'],status,str(exc)[:88]])
                db.execute('release native_player')
                continue
            db.execute('release native_player')
        if pid is None or status not in ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE') or minute is None:
            missing.append([obs['name'],status,'PERSON' if pid is None else 'MINUTES_OR_STATUS'])
            continue
        person=dict(name=obs['name'],provider_key='fotmob:'+str(obs['provider_player_id']),player_id=pid,
            role=obs['role'],status=status,reported_minutes=obs['minutes'],derived_minutes=derived,
            shirt=obs['shirt'],json_path=obs['source_path'])
        try:require(resolved(db,club,person,f['match_date'],'FotMob',context=context)==pid,'PERSON')
        except ERRORS:
            missing.append([obs['name'],status,'AFFILIATION'])
            continue
        people.append(person)
    retain(db,r,raw)
    sheet=dict(provider='FotMob',source=rec,club_id=club)
    count,minutes=insert_side(db,mid,club,f,sheet,people,day)
    if support and not missing:
        close_cup(db,mid,club,sheet,people,fid,f['match_date'],at)
        result=dict(state='COMPLETE',mid=mid,club=club,day=f['match_date'],accepted=len(people),
                    inserted=count,minutes=minutes,missing=[],source=rec['sha256'],official=rec['official'])
        certificate(db,'club-full-v1',str(club)+'/'+mid,'COMPLETE',cf.digest(people),result)
        return result
    result=dict(state='PARTIAL',mid=mid,club=club,day=f['match_date'],accepted=len(people),official_review=diagnostic,
                 inserted=count,minutes=minutes,missing=missing,source=r['sha256'])
    certificate(db,'club-partial-v1',str(club)+'/'+mid,'PARTIAL',cf.digest(people),result)
    return result



# Catalog-only, keyed by the provider's stable team ID and exact observed
# names. Never apply directory abbreviations to player or match ingestion.
DIRECTORY_NAMES={
    '10203':('Nottm Forest','Nottingham Forest'),
    '8463':('Leeds','Leeds United'),
    '8667':('Hull','Hull City'),
    '8484':('Bradford','Bradford City'),
    '10261':('Newcastle','Newcastle United'),
    '8586':('Tottenham','Tottenham Hotspur'),
    '9789':('Dortmund','Borussia Dortmund'),
    '8226':('Hoffenheim','TSG Hoffenheim'),
    '8177':('Hertha BSC','Hertha Berlin'),
    '951893':('Sabah FK','Sabah'),
}


def directory_team(team, expected):
    left,right=canon(team['name']),canon(expected)
    uid=str(team['id'])
    if uid in DIRECTORY_NAMES:
        names={canon(n) for n in DIRECTORY_NAMES[uid]}
        return left in names and right in names
    if any(left in {canon(n) for n in pair} for pair in DIRECTORY_NAMES.values()):
        return False
    return same(left,right)


def directory_competition(tournament):
    native=str(tournament['leagueId'])
    if native=='141':
        require(tournament.get('name')=='Coppa Italia','COMPETITION_LABEL')
        return str(cal.COMP['Coppa Italia'])
    if native=='134':
        require(tournament.get('name')=='Coupe de France','COMPETITION_LABEL')
        return str(cal.COMP['Coupe de France'])
    return {'8924':'DFL_SUPERCUP','10703':'FIFA_INTERCONTINENTAL_CUP'}.get(native,native)


def compare_index(db,calendar,index):
    """Second catalog comparison, including competitions missing from the primary catalog."""
    lookup=defaultdict(list)
    for mid,h,a,c in db.execute("select match_id,home_key,away_key,competition_key from canonical_fixtures where domain='CLUB'"):
        instant,state=cf.value(db,mid,'kickoff')
        if state!='VERIFIED':continue
        for t in (h,a):
            if t.startswith('club:'):
                lookup[t[5:],str(c),instant].append((mid,h,a))
    out={}
    for cid in calendar['clubs']:
        seen=set()
        rows={}
        excluded=[]
        for (team,fid),(x,digest) in index.items():
            if team!=cid:continue
            time=cf.instant(x['status']['utcTime'])
            if not calendar['first']<=time[:10]<=calendar['as_of']:continue
            league=str(x['tournament']['leagueId'])
            if league=='489':
                excluded.append(fid)
                continue
            comp=league
            try:
                comp=directory_competition(x['tournament'])
                require(x['status']['finished'] and not x['status'].get('cancelled'),'NOT_FINAL')
                require(len(lookup[cid,comp,time])==1,'NO_UNIQUE_EXACT_KICKOFF')
                [(mid,h,a)]=lookup[cid,comp,time]
                require(cf.value(db,mid,'match_status') in (('FINISHED','VERIFIED'),('COMPLETED','VERIFIED')),'CANONICAL_NOT_FINAL')
                require(mid not in seen,'DUPLICATE')
                m=cf.metadata(db,mid)
                require(all((str(x[k]['id'])==cid)==(t=='club:'+cid) and
                        directory_team(x[k],m[k+'_team']) for k,t in [('home',h),('away',a)]),
                        'ORDERED_NAMES')
                scores=cf.score_fields(x['status']['scoreStr'])
                require(len(scores)==2 and all(cf.value(db,mid,k)==(v,'VERIFIED') for k,v in scores.items()),'SCORE')
                seen.add(mid)
                rows[fid]=[mid,cal.roster(db,mid,int(cid))]
            except ERRORS as err:
                rows[fid]=[None,str(err)[:65],time,comp,x['home']['name'],x['away']['name'],
                    [cf.metadata(db,z)[k+'_team'] for z,_,_ in lookup[cid,comp,time] for k in ('home','away')]]
        out[cid]=dict(count=len(rows),matched=len(seen),excluded=excluded,rows=rows)
    return out


def align(db,calendar,index,links,archive):
    """Compare exact ordered events. Retain catalog dates and defer material disagreements."""
    out=directory(db,calendar,archive,links)
    audit={}
    for cid,team in calendar['clubs'].items():
        club=int(cid)
        covered=set()
        events={fid:x for (c,fid),(x,h) in index.items() if c==cid and
                calendar['first']<=x['status']['utcTime'][:10]<=calendar['as_of']}
        for native,day,pair,competition,status in team['items']:
            try:
                item,_=links[club,native]
                r,b=archive[item['url']]
                check=cal.checked_result(item,r,b)
                require([item['catalog_home'],item['catalog_away']]==pair and
                        str(cal.SKY_LABELS[item['catalog_competition']])==competition,'CATALOG')
                clock=cf.instant(check['kickoff'])
                prior=team['details'].get(native,{})
                require(not prior or (prior['status'] in ('FT','DISPUTED') and
                        cf.instant(prior['kickoff'])==clock and prior['score']==check['score']),'PRIOR_HEADER')
                [fid]=[k for k,x in events.items() if x['status']['finished'] and
                    cf.instant(x['status']['utcTime'])==clock and
                    directory_competition(x['tournament'])==competition and
                    all(directory_team(x[side],pair[i]) and str(x[side]['score'])==check['score'][i]
                        for i,side in enumerate(('home','away')))]
                [mid]=[mid for mid, in db.execute("""select match_id from canonical_fixtures where domain='CLUB'
                      and competition_key=? and ? in (home_key,away_key)""",(competition,'club:'+cid))
                      if cf.value(db,mid,'kickoff')==(clock,'VERIFIED')]
                m=cf.metadata(db,mid)
                require(all(same(pair[i],canon(m[side+'_team'])) and
                    cf.value(db,mid,side+'_score')==(int(check['score'][i]),'VERIFIED')
                    for i,side in enumerate(('home','away'))),'ORDER_OR_SCORE')
                require(fid not in covered,'DUPLICATE')
                covered.add(fid)
                team['details'][native]={**prior,**check,
                    'reviewed_match':mid,'secondary':fid,'secondary_digest':index[cid,fid][1],'catalog_date':day,'kickoff':clock}
            except ERRORS:continue
        audit[cid]=dict(sky=len(team['items']),directory=len(events),exact=len(covered),
            outside=[[k,x['status']['utcTime'][:10],x['tournament']['name'],x['status']['finished']]
                     for k,x in events.items() if k not in covered])
    return dict(headers=out,clubs=audit,second=compare_index(db,calendar,index))


def retained_actor(db,club,mid,z,when,facts):
    """Recover old accepted Sky spellings against an independently stored fact.

    Early snapshots can retain the original and verified keys on the player
    without a per-binding record in the source metadata. This never registers
    an alias or authorizes insertion of a new workload.
    """
    from squad_pipeline.identity_registry import stable_id
    from squad_pipeline.managed_roster import decision
    if not (cf.exists(db,'live_sheets') and cf.exists(db,'club_management_events')
            and z.get('provider_key','').startswith('sky-name:'+str(club)+':')):return
    prior=history(db,club,z['name'])
    if not prior or prior['pid'] not in facts:return
    pid=prior['pid']
    if not decision(db,club,pid,when)['included']:return
    rows=db.execute("""select m.local_date,s.version_sha,s.payload_json from live_sheets s
             join matches m using(match_id) where s.club_id=? and s.provider='Sky' and s.match_id!=?""",(club,mid))
    for day,h,raw in cal.effective_sheets(rows):
        if h not in prior['evidence'] or not decision(db,club,pid,day)['included']:continue
        s=json.loads(raw)
        if (s['club_id']!=club or s['provider']!='Sky' or not s['complete_events']
                or not s['complete_squad'] or s.get('issues') or s['source']['sha256']!=h):continue
        if db.execute("""select 1 from club_management_events where club_id=? and player_id=?
             and verification_status='VERIFIED' and status in ('TRANSFERRED_OUT','LOAN_OUT','MANAGEMENT_ENDED')
             and coalesce(effective_from,observed_on) between ? and ?""",(club,pid,min(day,when),max(day,when))).fetchone():
            continue
        hits=[p for p in s['players'] if p.get('original_provider_key')==z['provider_key']
              and key(p['name'])==key(z['name'])]
        if len(hits)!=1 or hits[0].get('player_id')!=pid or stable_id(db,hits[0]['provider_key'])!=pid:continue
        bindings=s['source'].get('match_crosscheck',{}).get('bindings',[])
        if any(b['original']==z['provider_key'] and (b.get('scope')=='MATCH_ONLY' or b['player_id']!=pid)
               for b in bindings):continue
        return pid,h


def check_workload(db,club,mid,sheet,when):
    """A source may be fully represented even when the union still needs a bench."""
    from squad_pipeline.minute_policy import select
    require(sheet['complete_squad'] and sheet['complete_events'] and not sheet.get('issues'),'INCOMPLETE:'+','.join(sheet.get('issues') or ['STRUCTURE']))
    people=sheet['players']
    require(len(people)>11 and len({slot(z) for z in people})==len(people)
            and sum(z['status']=='STARTER' for z in people)==11,'SLOTS')
    facts={r[0]:r[1:] for r in db.execute("""select player_id,participation_status,minutes
             from player_match_minutes where club_id=? and match_id=?""",(club,mid))}
    ids=set()
    proof=[]
    context={}
    for z in people:
        pid=resolved(db,club,z,when,sheet['provider'],mid,context)
        if pid is None:pid=local_player(db,club,mid,z)
        if pid is None and sheet['provider']=='Sky':
            actor=retained_actor(db,club,mid,z,when,facts)
            if actor:
                pid,h=actor
                sheet.setdefault('retained_actors',[]).append([pid,h])
        require(pid is not None,'UNBOUND_PARTICIPANT:'+str(slot(z)))
        require(pid in facts,'MISSING_PLAYER_FACT:'+str(slot(z)))
        require(pid not in ids,'DUPLICATE_PLAYER:'+str(slot(z)))
        status,minute=facts[pid]
        require(status==z['status'] and status in ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE')
                and minute is not None and z.get('derived_minutes') is not None,'PARTICIPATION')
        require((status=='STARTER')==(z['role']=='starters'),'ROLE')
        if status=='UNUSED_SUBSTITUTE':
            require(minute==0 and not z.get('entry') and not z.get('exit'),'BENCH')
        from squad_pipeline.minute_policy import active
        active(db,'CLUB',mid,pid,minute,club)
        selected=select([dict(status=status,minutes=minute,provider='RETAINED_ACCEPTED'),
                         dict(status=status,minutes=z.get('reported_minutes'),provider=sheet['provider']),
                         dict(status=status,minutes=z['derived_minutes'],provider='DERIVED_CLOCK')])
        require(selected['accepted'] and selected['minutes']==minute,'CLOCK')
        ids.add(pid)
        proof.append([slot(z),pid,status,minute,z['derived_minutes']])
    require(all(s in ('UNUSED_SUBSTITUTE','NOT_IN_MATCHDAY_SQUAD','NOT_IN_SQUAD','ABSENT','NOT_SELECTED')
                and m==0 for pid,(s,m) in facts.items() if pid not in ids),'OMITTED_ACTIVE')
    return proof


def reconcile_sources(db,archive,at,*,keys=None):
    """Only resolve identity and entity tasks against the retained, unique fixture.
    Keep the original retry evidence, row counts, and completeness state intact.
    """
    results=[]
    for row in db.execute("""select * from match_retry_queue where (state in ('PENDING','QUARANTINED') or
            (state='HUMAN_REVIEW' and escalation_status='MAX_RETRY_AGE_REACHED'))
            and coalesce(escalation_status,'') not in ('MANUAL_HOLD','HUMAN_HOLD')
            and provider in ('Sky','Torlytics') and (last_error like 'IdentityError:%'
             or last_error like 'ValueError:VERIFIED_PROVIDER_TEAM_KEY_REQUIRED%')""").fetchall():
        t=dict(row)
        club,when,k=t['club_id'],t['match_date'],t['match_key']
        if keys is not None and k not in keys:continue
        db.execute('savepoint original_source')
        try:
            candidate=json.loads(t['candidate_json'])
            native=str(candidate.get('catalog_provider_id') or candidate.get('provider_match_id') or t['url'].rstrip('/').rsplit('/',1)[-1])
            require(native==t['provider_match_id']==t['url'].rstrip('/').rsplit('/',1)[-1]
                    and not candidate.get('manual_hold'),'PROVIDER_MATCH_ID')
            require(k==dup.key({a:b for a,b in candidate.items() if a!='retry_queue_key'}) and candidate['club_id']==club and candidate['provider']==t['provider']
                    and candidate['url']==t['url'] and candidate['date']==when,'KEY')
            rec,body=evidence(db,t,archive)
            require(rec['url']==t['url'] and rec['transport_mode']=='REAL_HTTP' and rec['http_status']==200
                    and rec['status']=='SUCCESS' and hashlib.sha256(body).hexdigest()==rec['sha256'],'CAPTURE')
            parse=sky_detail if t['provider']=='Sky' else torly_detail
            f,sheets=parse(body.decode(),dict(rec,catalog_candidate=candidate))
            sheet=dup.one_side([s for s in sheets if s['club_id']==club],'SOURCE_SIDE')
            require(sheet['provider']==t['provider'] and sheet['source']['sha256']==rec['sha256']
                    and f['match_state']=='COMPLETED','SOURCE_BINDING')
            mids=[]
            for match in auto.registered_on(db,club,when):
                try:verified_fixture(db,match,club,f)
                except ValueError:continue
                mids.append(match)
            mid=dup.one_side(mids,'VERIFIED_FIXTURE')
            require(t['canonical_match_id'] in (None,mid) and f['match_date']==when,'DATE')
            verified_fixture(db,mid,club,f)
            meta=cf.metadata(db,mid)
            for side in ('home','away'):
                known=cf.resolve_entity(db,'TEAM',t['provider'],f['source_team_names'][side])
                require(known in (None,meta[side+'_team_id']),'TEAM_CONFLICT')
            if t['provider']=='Torlytics':
                require(dup.match(db,f,club,names=same)==mid,'ORDER')
            for native in (t['provider_match_id'],t['url']):
                oldmid=db.execute("""select match_id from canonical_fixture_sources where domain='CLUB'
                            and provider=? and provider_match_id=?""",(t['provider'],native)).fetchone()
                require(not oldmid or oldmid[0]==mid,'PRIOR_BINDING')
            proof=dict(rule=CLUB_RULE,task=k,club=club,match_id=mid,provider=t['provider'],url=t['url'],
                       sha256=rec['sha256'],response_timestamp=rec['response_timestamp'],
                       previous=(json.loads(t['evidence_json']).get('source') or {}).get('sha256'),
                       roster=cal.roster(db,mid,club),players=check_workload(db,club,mid,sheet,when),
                       retained_actors=sheet.get('retained_actors',[]))
            retain(db,rec,body)
            db.execute("insert or ignore into canonical_revalidation_events values(?,?,?,?,?,?,?)",
                       (cf.digest([k,proof]),'match_retry_queue',k,t['failure_classification'],'RESOLVED',
                        'VERIFIED_RETAINED_WORKLOAD',cf.encoded(proof)))
            changed=db.execute("""update match_retry_queue set state='RESOLVED',canonical_match_id=?,resolved_at=?,
                  next_retry_at=NULL,escalation_status='RESOLVED' where match_key=? and state=? and evidence_json=?
                  and candidate_json=? and last_error is ? and canonical_match_id is ? and escalation_status is ?""",
                  (mid,at.isoformat(),k,t['state'],t['evidence_json'],t['candidate_json'],t['last_error'],
                   t['canonical_match_id'],t['escalation_status']))
            require(changed.rowcount==1,'STALE')
            results.append([k,'LINKED',mid,proof['roster'],len(proof['players'])])
        except ERRORS as e:
            db.execute('rollback to original_source')
            results.append([k,'HELD',str(e)[:90]])
        except BaseException:
            db.execute('rollback to original_source')
            raise
        finally:
            db.execute('release original_source')
    return results


def dependency(db,scope):
    """Invalidate closed and held work when facts, identities, inputs or rules change."""
    def rows(sql,args=()):return [tuple(r) for r in db.execute(sql,args)]
    identity=cf.digest([rows('select * from '+t+' order by rowid') for t in
                        ('verified_identity_links','verified_name_aliases','player_affiliations','club_management_events') if cf.exists(db,t)])
    evidence=[]
    for club,native,mid in scope['legacy']:
        sig=old.fingerprint(db,club,mid)
        evidence.append((sig,old.certified(db,str(club),native,mid)))
    inputs=[]
    for club,day in scope['dates']:
        ids=sorted(auto.registered_on(db,club,day))
        inputs.append([club,day,rows("""select match_key,state,canonical_match_id,evidence_json,candidate_json
            from match_retry_queue where club_id=? and match_date=? order by 1""",(club,day)),
            [[m,cf.metadata(db,m),rows('select * from player_match_minutes where match_id=? order by player_id',(m,)),
              rows('select version_sha from live_sheets where match_id=? order by 1',(m,))] for m in ids]])
    return cf.digest([identity,evidence,inputs,scope])


def replay_calendar(calendar,stored):
    if not calendar:return
    for cid,team in calendar['clubs'].items():
        for row in team['items']:
            entry=stored.get(cid,{}).get(row[0])
            if not entry or entry[0]!=row[:4]:continue
            current=team['details'].get(row[0],{})
            if current.get('sha256') and current['sha256']!=entry[1].get('sha256'):continue
            team['details'][row[0]]=entry[1]
            if row[-1]=='STATUS_PENDING':row[-1]=entry[1]['status']


def current_inputs(db,records,tag,work,review,allow_archive):
    """Preserve the exact input before packing, with one bounded cold read."""
    from . import club_reconciliation as cross
    inputs=Responses(records)
    db.execute("""create table if not exists club_source_checks(scope text,unit text,state text,
                       signature text,detail text,run_id text,primary key(scope,unit))""")
    db.execute('create table if not exists cloud_evidence_blobs(payload_sha256 text primary key,payload_gzip blob)')
    cold=defaultdict(list)
    with db:
        for row in db.execute("""select * from match_retry_queue where provider in ('Sky','Torlytics')
                and state!='RESOLVED' order by match_date desc""").fetchall():
            t=dict(row)
            h=response_key(t)
            if not h:continue
            url=t['url']
            if t['last_error'] and not (t['last_error'].startswith(('IdentityError:','ValueError:VERIFIED_PROVIDER_TEAM_KEY_REQUIRED'))
                                        or t['last_error']==dup.ERROR):
                continue
            if db.execute('select 1 from cloud_evidence_blobs where payload_sha256=?',(h,)).fetchone():continue
            if h in inputs.index[url]:
                try:  # Guard both path and digest before retaining bytes.
                    r,body=inputs.read(url,h)
                    retain(db,r,body)
                    certificate(db,'club-original-input',t['match_key'],'CAPTURED',h,dict(tag=tag,url=url))
                except (ValueError,OSError,KeyError) as err:inputs.errors[h]=type(err).__name__
                continue
            tags=set()
            for raw, in db.execute("""select detail from club_source_checks where scope='club-original-input'
                    and unit=? and signature=?""",(t['match_key'],h)):
                tags.add(json.loads(raw)['tag'])
            for raw, in db.execute("select payload_json from live_sheets where club_id=?",(t['club_id'],)):
                src=json.loads(raw).get('source',{})
                if h==src.get('sha256') or any(b.get('support_sha256')==h
                        for b in src.get('match_crosscheck',{}).get('bindings',[])):
                    old=src.get('retained_archive')
                    if isinstance(old,str):tags.add(old)
            for old in sorted(tags):
                if old!=tag and re.fullmatch(r'daily-evidence-\d+',old):cold[old].append(t)
        if cold and allow_archive and review['budget']-review['requests']>=3:
            old,tasks=next(iter(cold.items()))
            review['requests']+=3
            try:
                inputs.restore(cross.release.store('main'),old,work,tasks)
                for t in tasks:
                    h=response_key(t)
                    if h in inputs.index[t['url']]:retain(db,*inputs.read(t['url'],h))
            except (cross.ArchiveUnavailable,OSError,RuntimeError) as exc:
                if isinstance(exc,PermissionError):raise
                for t in tasks:inputs.errors[response_key(t)]='ARCHIVE_UNAVAILABLE'
    return inputs


def replay(database,work,at,calendar,*,pin=None,current_evidence=None):
    inputs=current_evidence or Responses()
    result=_special(database,work,at,calendar,inputs,pin=pin)
    with closing(sqlite3.connect(database)) as db,db:
        db.row_factory=sqlite3.Row
        if not all(cf.exists(db,t) for t in ('match_retry_queue','canonical_revalidation_events',
                                             'cloud_evidence_blobs','club_source_checks')):
            return result
        db.execute('begin immediate')
        checks=[]
        for row in db.execute("""select * from match_retry_queue where state!='RESOLVED'
                and provider in ('Sky','Torlytics') order by match_key""").fetchall():
            t=dict(row)
            k,url=t['match_key'],t['url']
            if t['escalation_status'] in ('MANUAL_HOLD','HUMAN_HOLD'):continue
            h=response_key(t)
            blob=db.execute('select payload_gzip from cloud_evidence_blobs where payload_sha256=?',(h,)).fetchone()
            sig=cf.digest([t,side_dependencies(db,t['club_id'],t['match_date']),
                           hashlib.sha256(blob[0]).hexdigest() if blob else None,
                           sorted(inputs.index[url]),inputs.errors.get(h)])
            hit=db.execute("select detail from club_source_checks where scope='daily-original' and unit=? and signature=?",
                           (k,sig)).fetchone()
            if hit and (url not in inputs.archive or blob):
                checks.append([k,'UNCHANGED',json.loads(hit[0])])
                continue
            rows=(associate(db,[k],inputs,at) if t['last_error']==dup.ERROR
                  else reconcile_sources(db,inputs,at,keys={k}))
            for check in rows:
                if check[1]=='HELD':
                    certificate(db,'daily-original',k,'HELD',sig,check[2])
                checks.append(check)
        result['daily_sources']=checks
    return result


def _special(database,work,at,calendar,inputs,*,pin=None):
    if pin is None:
        if not PIN.is_file():return {'status':'DISABLED'}
        pin=json.loads(PIN.read_text())
    key=cf.digest([pin,auto.PIN.read_text(),'club-recovery-001-v4',CLUB_RULE,dup.RULE])
    with closing(sqlite3.connect(database)) as db:
        db.row_factory=sqlite3.Row
        if cf.exists(db,'club_source_checks'):
            hit=db.execute("select signature,detail from club_source_checks where scope=? and unit='_scope'",(key,)).fetchone()
            if hit:
                saved=json.loads(hit[1])
                if dependency(db,saved)==hit[0]:
                    replay_calendar(calendar,saved['details'])
                    return dict(status='UNCHANGED',digest=pin['sha256'],groups=[],review_run=saved['run'],remaining=saved.get('remaining',[]))
    try:
        plan,path=auto.download(pin,work,scope=SCOPE)
        archive,links=bundle(path)
        inputs.archive=archive
        info,bodies=auto.download(json.loads(auto.PIN.read_text()),work)
    except Exception as err:
        inputs.archive={}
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
            index=team_directory(archive)
            out['A']=legacy(db,plan['legacy'],archive,links)
            for item in plan['groups']:
                db.execute('savepoint club_side')
                try:
                    result=group(db,item,archive,scope,at.date().isoformat(),index)
                except ERRORS as exc:
                    db.execute('rollback to club_side')
                    result=dict(state='HELD',reason=type(exc).__name__+':'+str(exc)[:150])
                db.execute('release club_side')
                out['groups'].append(dict(unit=item['unit'],**result))
            for url in plan['cups']:
                db.execute('savepoint cup_side')
                try:
                    result=cup(db,url,archive,index,scope,at.date().isoformat(),at.isoformat())
                except ERRORS as exc:
                    db.execute('rollback to cup_side')
                    result=dict(state='HELD',reason=type(exc).__name__+':'+str(exc)[:150])
                db.execute('release cup_side')
                out['groups'].append(dict(unit=url.split('#')[-1],**result))
            out['D']=align(db,calendar,index,links,archive) if calendar else {}
            keys=[r[0] for r in db.execute("select match_key,url from match_retry_queue where provider='Torlytics'") if r[1] in plan['duplicates']]
            out['B']=associate(db,keys,inputs,at)
            out['identical']=[]
            out['associations']=reconcile_sources(db,inputs,at)
            dates={(x['club'],x['day']) for x in plan['groups']}
            dates.update((int(cid),v[0]['status']['utcTime'][:10]) for (cid,fid),v in index.items()
                         if any(url.endswith('#'+fid) for url in plan['cups']))
            dates.update((c,d) for c,d,u in db.execute('select club_id,match_date,url from match_retry_queue')
                         if u in plan['duplicates'])
            dates.update((r[0],r[1]) for r in db.execute("select club_id,match_date from match_retry_queue where provider='Sky' and last_error like 'IdentityError:%'"))
            details={cid:{row[0]:[row[:4],team['details'][row[0]]] for row in team['items']
                         if team['details'].get(row[0],{}).get('status') in ('FT','DISPUTED')}
                     for cid,team in (calendar or {}).get('clubs',{}).items()}
            saved=dict(dates=sorted(dates),legacy=plan['legacy'],details=details,run=os.environ['GITHUB_RUN_ID'])
            saved['remaining']=[dict(unit=r['unit'],state=r['state']) for r in out['groups'] if r['state'] in ('HELD','PARTIAL')]
            certificate(db,key,'_scope','REVIEWED',dependency(db,saved),saved)
            if db.execute('pragma foreign_key_check').fetchone() or db.execute('pragma integrity_check').fetchone()[0]!='ok':
                raise RuntimeError('RECOVERY_INTEGRITY')
        return out
