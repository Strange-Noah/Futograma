"""Revalidate reviewed raw club evidence after ordinary ingestion, before publication."""
import base64
import gzip
import hashlib
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from squad_pipeline.cloud.github_store import GitHubStore
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_discovery import profile_hints
from squad_pipeline.international_fotmob import payload
from . import verified_sides as sides
from .club_side_review import registered_on

PIN=Path(__file__).with_name('club_sources.json')
SCOPE='reports/production/verified-club-sources.json'
RULE='verified-club-side-v1'


def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(',',':')).encode()).hexdigest()


class Replay:
    """Exact purpose and URL, including redirects. No transport on a miss."""
    def __init__(self,checksum):
        self.digest=checksum
        self.responses={}
        self.calls=0
        self.budget=1000

    def fetch(self,url,purpose,conditional=False):
        if (url,purpose) not in self.responses:raise ValueError('NO_REVIEWED_RESPONSE')
        rec,body=self.responses[url,purpose]
        self.calls+=1
        return dict(rec),body


def download(pin,work,*,scope=SCOPE):
    token=os.environ.get('GITHUB_TOKEN')
    if not token or os.environ.get('GITHUB_REPOSITORY')!='Strange-Noah/Futograma-data':
        raise ValueError('PRIVATE_STORE_UNAVAILABLE')
    store=GitHubStore(os.environ['GITHUB_REPOSITORY'],token)
    ref=pin['revision']
    if not re.fullmatch('[a-f0-9]{40}',ref):raise ValueError('UNPINNED_INPUT')
    obj=store.api('GET',store.base+'/contents/'+scope+'?ref='+ref)
    raw=base64.b64decode(obj['content'])
    if (obj['sha']!=pin['blob'] or hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()!=pin['blob']):
        raise ValueError('SCOPE_DIGEST_MISMATCH')
    source=json.loads(raw)
    if source['digest']!=pin['sha256']:raise ValueError('RELEASE_DIGEST_MISMATCH')
    if source['schema']!=1 or not re.fullmatch('club-sources-[0-9]+',source['tag']):
        raise ValueError('INVALID_VERSION')
    rel=store.api('GET',store.base+'/releases/tags/'+source['tag'])
    [asset]=[x for x in rel['assets'] if x['id']==source['asset'] and x['name']=='club-sources.jsonl.gz']
    if (rel['draft'] or asset['size']!=source['bytes'] or asset['size']>180000000
            or asset['digest']!='sha256:'+source['digest']):raise ValueError('ASSET_MISMATCH')
    path=work/('sources-'+source['digest']+'.gz')
    if not path.exists():store.download(asset['id'],path)
    if sha(path)!=source['digest']:raise ValueError('SOURCE_DIGEST_MISMATCH')
    return source,path


def decode(db,source,path):
    client=Replay(source['digest'])
    scope=defaultdict(list)
    inputs={};retained={}
    clubs={str(x[0]) for x in db.execute('select club_id from clubs')}
    skipped=Counter()
    with gzip.open(path,'rt',encoding='utf-8') as stream:
        header=json.loads(next(stream))
        if header['schema']!=1 or header['plan']!=source['plan']:raise ValueError('PLAN_MISMATCH')
        plan=header['plan']
        targets=header['units']
        units=[targets.get(str(i)) for i in range(1,max(map(int,targets),default=0)+1)]
        wanted={x[3]:x for x in plan['archive']}
        for line in stream:
            try:
                group,rec,encoded=json.loads(line)
                raw=base64.b64decode(encoded,validate=True)
                h=hashlib.sha256(raw).hexdigest()
                if h!=rec['sha256'] or rec.get('transport_mode')=='TEST_TRANSPORT':
                    raise ValueError('UNVERIFIED_CAPTURE')
                if group=='request':
                    if rec['purpose']!='robots':
                        client.responses[rec['url'],rec['purpose']]=(rec,raw)
                    continue
                if rec['http_status']!=200:raise ValueError('INVALID_CAPTURE')
                if group=='match':
                    fid=str(payload(raw.decode())['general']['matchId'])
                    if rec['url'].endswith('#'+fid):retained[rec['url'],fid]=(rec,raw)
                elif group=='profile':
                    url=rec.get('requested_url') or rec['url']
                    m=re.fullmatch('https://www[.]fotmob[.]com/players/([0-9]+)',url)
                    hints=profile_hints(raw.decode(),rec,plan['first'],header['as_of'],include_club=True)
                    if not m or hints['provider_player_id']!=m[1]:raise ValueError('PROFILE_CONFLICT')
                    for claim in hints['matches']:
                        if claim['domain']=='CLUB' and claim['represented_team_provider_id'] in clubs:
                            scope[claim['provider_match_id']].append(claim)
                elif group=='primary':
                    n,k,tag,_,checksum,status=wanted[h]
                    u=units[n-1]
                    [task]=db.execute('select * from match_retry_queue where match_key=?',(k,)).fetchall()
                    task=dict(task)
                    if (k not in u['keys'] or task['club_id']!=u['club'] or task['match_date']!=u['date']
                            or task['url']!=rec['url']):raise ValueError('ORIGINAL_KEY_MISMATCH')
                    data=(rec,raw,task)
                    if n in plan['support']:inputs['sample',task['provider'],n]=data
                    if task['provider']=='Torlytics' and n in plan['alternate']:inputs['Torlytics',n]=data
                    if task['provider']=='Sky':
                        inputs[n]=(rec,raw)
                        inputs['original',n]=data
            except (KeyError,IndexError,ValueError,TypeError,AttributeError) as exc:
                skipped[type(exc).__name__]+=1
    # A missing alternate cannot silently fall back to a different detail.
    for n in plan['alternate']:
        if ('Torlytics',n) not in inputs:inputs.pop(n,None)
    return client,units,plan,inputs,scope,retained,dict(skipped)


def rows(db,sql,args=()):
    return [tuple(r) for r in db.execute(sql,args)]


def facts(db,item):
    args=(item['club'],item['day'])
    data=rows(db,"""select p.match_id,p.player_id,p.participation_status,p.minutes
        from player_match_minutes p join matches m using(match_id)
        where p.club_id=? and m.local_date=? order by 1,2""",args)
    return [r for r in data if not item.get('fixture') or r[0]==item['fixture']]


def equivalent(db,item,records):
    mids={x[0] for x in records}
    if len(mids)!=1 or (item['fixture'] and item['fixture'] not in mids):return False
    mid=next(iter(mids))
    if mid not in registered_on(db,item['club'],item['day']):return False
    hit=rows(db,'select payload_json from live_sheets where match_id=? and club_id=?',(mid,item['club']))
    hit=[r for r in hit if json.loads(r[0])['source']['sha256']==item['primary']]
    if len(hit)!=1:return False
    sheet=json.loads(hit[0][0])
    if sheet['source']['sha256']!=item['primary']:return False
    roster={p['player_id']:(p['status'],p['derived_minutes']) for p in sheet['players']}
    if len(roster)!=len(sheet['players']) or len(roster)<11:return False
    for _,pid,status,minutes in records:
        if (status,minutes)!=roster.pop(pid,('NOT_IN_MATCHDAY_SQUAD',0)):return False
    return not roster


def dependency(db,item,cache):
    club=item['club'];day=item['day']
    if club not in cache:
        cache[club]=digest(rows(db,"""select provider,provider_player_id,player_id,evidence_json
            from verified_identity_links v where exists
            (select 1 from player_affiliations a where a.player_id=v.player_id and a.club_id=?)
            or exists (select 1 from json_each(v.evidence_json,'$.source_record.official_clubs') j
                       where cast(j.value as text)=?) order by 1,2,3""",(club,str(club))))
    tasks=rows(db,"""select match_key,state,canonical_match_id,failure_classification,
        evidence_json,candidate_json from match_retry_queue where club_id=? and match_date=? order by 1""",(club,day))
    fixtures=sorted(registered_on(db,club,day))
    fields=[rows(db,'select * from canonical_field_values where match_id=? order by field',(m,)) for m in fixtures]
    return digest([cache[club],tasks,fields,facts(db,item),
        [rows(db,'select version_sha from live_sheets where match_id=? order by 1',(m,)) for m in fixtures]])


def record(db,key,n,state,signature,detail):
    db.execute('insert or replace into club_source_checks values(?,?,?,?,?,?)',
        (key,str(n),state,signature,json.dumps(detail,ensure_ascii=False),os.environ['GITHUB_RUN_ID']))


def replay(db,work,pin,day):
    if not __debug__ or db.in_transaction:raise RuntimeError('UNSAFE_REPLAY_STATE')
    key=digest([pin,RULE])
    db.execute("""create table if not exists club_source_checks(
        scope text,unit text,state text,signature text,detail text,run_id text,
        primary key(scope,unit))""")
    saved={n:(state,sig,json.loads(detail)) for n,state,sig,detail in rows(db,
        'select unit,state,signature,detail from club_source_checks where scope=?',(key,))}
    items=saved.get('_scope',(None,None,{}))[2]
    if items and digest(items)!=saved['_scope'][1]:raise RuntimeError('CHECKPOINT_CORRUPT')
    def obtain():
        try:return download(pin,work)
        except Exception as exc:
            # Only retrieval is optional. Database and publication failures propagate.
            report.update(state='DEFERRED',reason=type(exc).__name__+(':INVALID_EVIDENCE' if isinstance(exc,ValueError) else ':UNAVAILABLE'))
            return None
    report=dict(state='CHECKED',scope=key,results=[],added=0,minutes=0)
    source=path=None
    if not items:
        got=obtain()
        if not got:return report
        source,path=got
        items=source['sides']
    pending=set();cache={}
    for item in items:
        n=item['id']
        if item['day']>day:continue
        state,sig,_=saved.get(str(n),('',None,None))
        current=facts(db,item)
        from squad_pipeline.club_calendar import roster
        if current and len({r[0] for r in current})==1 and roster(db,current[0][0],item['club'])=='COMPLETE':
            matched=equivalent(db,item,current)
            if state=='APPLIED' and sig!=digest(current):matched=False
            result='PRESENT' if matched else 'CONFLICT'
            report['results'].append(dict(n=n,state=result))
        elif state=='HELD' and sig==dependency(db,item,cache):
            report['results'].append(dict(n=n,state='UNCHANGED_HOLD'))
        else:pending.add(n)
    if not pending:
        if items and '_scope' not in saved:
            record(db,key,'_scope','SCOPE',digest(items),items)
            db.commit()
        return report
    if not source:
        got=obtain()
        if not got:return report
        source,path=got
    try:
        cl,units,plan,inputs,scope,retained,skipped=decode(db,source,path)
    except (ValueError,LookupError,OSError,EOFError,TypeError,StopIteration) as exc:
        return dict(report,state='DEFERRED',reason=type(exc).__name__)
    report.update(skipped=skipped,source=source['digest'])
    indexed={a['id']:a for a in items}
    if source['sides']!=items or len(indexed)!=len(items) or set(indexed)!=set(plan['targets'])|{x['id'] for x in plan['calendar']}:
        raise RuntimeError('REVIEW_SCOPE_CHANGED')
    if '_scope' not in saved:
        record(db,key,'_scope','SCOPE',digest(items),items)
        db.commit()
    held={}
    def audit(tag,**data):
        if tag=='HOLD':held[data['n']]=data
    def checkpoint(issue):
        n=issue['n'];item=indexed[n]
        if not (n in pending and item['primary']==issue['primary'] and item['secondary']==issue['secondary']
                and item['club']==issue['club'] and item['day']==issue['day']
                and (not item['fixture'] or item['fixture']==issue['mid'])):
            raise ValueError('REVIEW_SCOPE_MISMATCH')
        actual=facts(db,item)
        if not equivalent(db,item,actual):raise ValueError('SHEET_READBACK_CONFLICT')
        record(db,key,n,'APPLIED',digest(actual),issue)
    accepted=sides.batch(db,cl,units,plan,inputs,scope,retained,plan['first'],day,audit,
                         active=pending,save=checkpoint)
    for issue in accepted:
        pending.remove(issue['n'])
        report['results'].append(dict(state='ADDED',**{k:issue[k] for k in
            ('n','mid','club','day','rows','squad','outside','minutes','primary','secondary')}))
        report['added']+=issue['rows']
        report['minutes']+=issue['minutes']
    # Compute holds after all successful transactions so unrelated progress cannot reopen them.
    cache={}
    for n in sorted(pending,key=str):
        detail=held.get(n,dict(n=n,reason='NO_VERIFIABLE_INPUT'))
        record(db,key,n,'HELD',dependency(db,indexed[n],cache),detail)
        report['results'].append(dict(state='HELD',**detail))
    db.commit()
    if rows(db,'pragma foreign_key_check') or rows(db,'pragma integrity_check')!=[('ok',)]:
        raise RuntimeError('SHARED_INTEGRITY_FAILURE')
    return report


def after_daily(database,work,day):
    if not PIN.exists():return dict(state='DISABLED')
    with closing(sqlite3.connect(database)) as db:
        db.row_factory=sqlite3.Row
        db.execute('pragma foreign_keys=on')
        report=replay(db,Path(work),json.loads(PIN.read_text()),day)
    print('CLUB_BACKFILL',json.dumps(report,ensure_ascii=False),flush=True)
    return report
