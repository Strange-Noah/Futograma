"""Durable classified retry queue. Unknown competition is never assigned a guessed competition."""
import json,hashlib,sqlite3,re
from datetime import datetime,timezone,timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from .core import ROOT
from .production_schedule import PLAN, plan_on
TEMP={'TEMPORARY_SOURCE_INCOMPLETE','TEMPORARY_SOURCE_UNAVAILABLE'}
CLASSES=TEMP|{'UNSUPPORTED_OR_UNKNOWN_COMPETITION','ROSTER_IDENTITY_CONFLICT','PARSER_OR_SCHEMA_REGRESSION','DATA_INTEGRITY_FAILURE'}
DEFAULT={'initial_hours':24,'alternative_after_hours':72,'escalate_after_hours':168,'max_recent_days':7}
DDL="""CREATE TABLE IF NOT EXISTS match_retry_queue(match_key TEXT PRIMARY KEY,club_id INTEGER,provider TEXT,provider_match_id TEXT,canonical_match_id TEXT,url TEXT,match_date TEXT,first_observed_at TEXT,match_completion_at TEXT,last_attempt_at TEXT,attempt_count INTEGER DEFAULT 0,failure_classification TEXT,evidence_json TEXT,next_retry_at TEXT,escalation_status TEXT,state TEXT,last_error TEXT,candidate_json TEXT,resolved_at TEXT);
CREATE TABLE IF NOT EXISTS match_retry_history(event_id TEXT PRIMARY KEY,match_key TEXT,observed_at TEXT,attempt_token TEXT,result_json TEXT);
CREATE INDEX IF NOT EXISTS match_retry_due ON match_retry_queue(state,next_retry_at);"""
def policy():
 p=ROOT/'ops/cloud/retry-policy.json'
 settings=DEFAULT | (json.loads(p.read_text()) if p.is_file() else {})
 return settings | {k:PLAN[k] for k in ('daily_hour','daily_minute','timezone')}
def side_indexes(db):
 # Preserve every legacy row, including documents not associated with a retry.
 for table,columns in [('live_tasks','url,club_id,provider'),('live_documents','url,club_id,provider,match_id')]:
  sql=db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()
  if not sql:continue
  keys=[r[1] for r in db.execute('PRAGMA table_info('+table+')') if r[5]]
  if keys!=['url']:continue
  import re
  definition,n=re.subn(r'(?i)url\s+TEXT\s+PRIMARY\s+KEY','url TEXT',sql[0])
  if n!=1:raise RuntimeError('UNKNOWN_LEGACY_SIDE_SCHEMA')
  db.execute('SAVEPOINT migrate_sides')
  try:
   db.execute('ALTER TABLE '+table+' RENAME TO '+table+'_legacy')
   db.execute(definition.rstrip().removesuffix(')')+',PRIMARY KEY('+columns+'))')
   db.execute('INSERT INTO '+table+' SELECT * FROM '+table+'_legacy')
   db.execute('DROP TABLE '+table+'_legacy')
  except Exception:
   db.execute('ROLLBACK TO migrate_sides')
   raise
  finally:db.execute('RELEASE migrate_sides')

def select_details(candidates,limit):
 # A retry can supersede its directory entry, never another team's obligation.
 tasks={}
 for c in candidates:
  identity=(c['club_id'],c['provider'],c['url'],key(c))
  prior=tasks.get(identity,{})
  tasks[identity]=(prior|c if c.get('durable_pending_retry') else c|prior)
 ordered=sorted(tasks.values(),key=lambda c:(c['date'],c['provider']!='Torlytics'),reverse=True)
 urls=set(list(dict.fromkeys(c['url'] for c in ordered))[:limit])
 return [c for c in ordered if c['url'] in urls],[c for c in ordered if c['url'] not in urls]

def migrate(db):
 db.executescript(DDL)
 side_indexes(db)
 if not db.execute("SELECT 1 FROM sqlite_master WHERE name='live_tasks'").fetchone():return
 for old in db.execute("SELECT * FROM live_tasks WHERE status NOT IN ('NEW_MATCH','UPDATED_MATCH','UNCHANGED')").fetchall():
  old=dict(old);c=json.loads(old['payload_json'] or '{}')
  if not all(k in c for k in ['club_id','provider','url','date']) or old.get('last_error') in ('NOT_CONFIRMED_FULL_TIME','SKY_NOT_FULL_TIME','FUTURE_KICKOFF'):continue
  if db.execute('SELECT 1 FROM match_retry_queue WHERE match_key=?',(key(c),)).fetchone():continue
  c['legacy_first_observation_precision']='EARLIEST_RETAINED_RUN_OR_MIGRATION_NOT_ORIGINAL_FIRST_FAILURE';run=db.execute('SELECT started_at FROM live_runs WHERE run_id=?',(old.get('last_run'),)).fetchone();at=dt(run[0]) if run and run[0] else clock();observe(db,c,dict(status=old['status'],error=old.get('last_error')),'legacy-migration:'+str(old.get('last_run')),at);db.execute('UPDATE match_retry_queue SET attempt_count=MAX(attempt_count,?) WHERE match_key=?',(old.get('attempts') or 0,key(c)))
 db.commit()
def iso(d):return d.astimezone(timezone.utc).isoformat()
def dt(s):return datetime.fromisoformat(s.replace('Z','+00:00'))
def clock():return datetime.now(timezone.utc)
def key(c):
 if c.get('retry_queue_key'):return c['retry_queue_key']
 stable=c.get('catalog_provider_id') or c.get('provider_match_id') or c['url'].rstrip('/').rsplit('/',1)[-1]
 return hashlib.sha256(json.dumps([c['club_id'],c['provider'],str(stable)]).encode()).hexdigest()
def next_slot(at,p):
 local=at.astimezone(ZoneInfo(p['timezone']));slot=local.replace(hour=p['daily_hour'],minute=p['daily_minute'],second=0,microsecond=0)
 if slot<=local:slot+=timedelta(days=1)
 for _ in range(7):
  if slot.isoweekday() in plan_on(slot.date()).get('iso_weekdays',range(1,8)):
   return iso(slot)
  slot+=timedelta(days=1)
 raise ValueError('no_scheduled_retry_day')
def classify(result,candidate,at=None):
 at=at or clock();p=policy();error=result.get('error') or '';context=result.get('source_context') or {};status=result['status'];recent=False
 try:recent=0<=(at.date()-datetime.fromisoformat(candidate['date']).date()).days<=p['max_recent_days']
 except (ValueError,KeyError):pass
 if candidate.get('task_kind')=='CLUB_CROSSCHECK' and error.startswith('ARCHIVE_UNAVAILABLE:'):
  return 'TEMPORARY_SOURCE_UNAVAILABLE',True
 if any(x in error for x in ['HTTP_429','HTTP_500','HTTP_502','HTTP_503','HTTP_504','Timeout','timed out']):return 'TEMPORARY_SOURCE_UNAVAILABLE',True
 if any(x in error for x in ('RETURNED_MATCH_ID_MISMATCH','LINEUP_MATCH_ID_MISMATCH')):return 'SOURCE_MATCH_ID_MISMATCH',False
 if any(x in error for x in ('PHYSICAL_MATCH_IDENTITY_CONFLICT','ORDERED_TEAM_ID_MISMATCH','MATCH_KICKOFF_MISMATCH','MATCH_COMPETITION_ID_MISMATCH')):return 'FIXTURE_IDENTITY_CONFLICT',False
 if error.startswith('Conflict:') or any(x in error for x in ['IntegrityError','DatabaseError','FOREIGN KEY','INTEGRITY','FACT_OVERWRITE','CONTRADICT','CORROBORATED_CORRECTION','NEGATIVE_PLAYING','MINUTES_OUT_OF_RANGE']):return 'DATA_INTEGRITY_FAILURE',False
 if error.startswith(('ParseError:UNSUPPORTED_COMPETITION','UNSUPPORTED_COMPETITION')):
  if error.endswith(':None') and recent and context.get('confirmed_full_time') and context.get('catalog_competition_known') and context.get('fixture_identity_agrees') and context.get('competition_field_empty'):return 'TEMPORARY_SOURCE_INCOMPLETE',True
  return 'UNSUPPORTED_OR_UNKNOWN_COMPETITION',False
 if error.startswith('IdentityError:') or context.get('identity_conflict') or any(x in error for x in ['IDENTITY','ROSTER_SIDE_MISMATCH','ROSTER_HEADER_TEAM_MISMATCH','PLAYER_ON_BOTH','DUPLICATE_PLAYER','AMBIGUOUS','REQUESTED_CLUB_NOT_ON']):return 'ROSTER_IDENTITY_CONFLICT',False
 if status=='SOURCE_UNAVAILABLE':
  transient=any(x in error for x in ['HTTP_429','HTTP_500','HTTP_502','HTTP_503','HTTP_504','Timeout','timed out','RemoteDisconnected','ConnectionReset','NETWORK_BUDGET_EXHAUSTED'])
  return 'TEMPORARY_SOURCE_UNAVAILABLE',transient
 if error=='DAILY_DETAIL_BUDGET_DEFERRED':return 'TEMPORARY_SOURCE_UNAVAILABLE',True
 if status=='PENDING' and recent and context.get('confirmed_full_time') and context.get('fixture_identity_agrees') and any(x in error for x in ['XI_OR_FULL_BENCH_UNAVAILABLE','SKY_TWO_LINEUP_COLUMNS_REQUIRED','SOURCE_MINUTES_INCOMPLETE']):return 'TEMPORARY_SOURCE_INCOMPLETE',True
 return 'PARSER_OR_SCHEMA_REGRESSION',False

def observe(db,candidate,result,attempt_token,at=None):
 at=at or clock();p=policy();k=key(candidate);old=db.execute('SELECT * FROM match_retry_queue WHERE match_key=?',(k,)).fetchone();success=result['status'] in ('NEW_MATCH','UPDATED_MATCH','UNCHANGED')
 # A fixture skipped merely because it is old is not a successful source retry.
 if result.get('reason')=='BEFORE_EXACT_72H_OR_CATCHUP_BOUND;NO_FACT_WRITE':return
 if result.get('dry_run') and result['status']=='VALIDATED_DRY_RUN':return
 if success and not old:return
 evidence=dict(retry_phase='FIRST_24_HOURS' if not old or at-dt(dict(old).get('match_completion_at') or dict(old)['first_observed_at'])<timedelta(hours=p['initial_hours']) else 'DAILY_24_TO_72' if at-dt(dict(old).get('match_completion_at') or dict(old)['first_observed_at'])<timedelta(hours=p['alternative_after_hours']) else 'DAILY_WITH_VERIFIED_ALTERNATIVES',source=result.get('source'),context=result.get('source_context'),error=result.get('error'));event=hashlib.sha256(json.dumps([k,attempt_token,result],sort_keys=True,default=str).encode()).hexdigest()
 if db.execute('SELECT 1 FROM match_retry_history WHERE event_id=?',(event,)).fetchone():return
 db.execute('INSERT INTO match_retry_history VALUES(?,?,?,?,?)',(event,k,iso(at),str(attempt_token),json.dumps(result,ensure_ascii=False,sort_keys=True)))
 # Preserve the failed refresh in history. An unavailable response or an
 # older non-final observation cannot revoke an already verified final side.
 if (old and old['state']=='RESOLVED' and old['canonical_match_id'] and old['url']==candidate['url']
     and old['match_date']==candidate['date'] and candidate['provider'] in ('Sky','Torlytics')
     and (result['status']=='SOURCE_UNAVAILABLE' or result.get('error') in
          ('SKY_NOT_FULL_TIME','NOT_CONFIRMED_FULL_TIME','Pending:SKY_NOT_FULL_TIME','Pending:NOT_CONFIRMED_FULL_TIME'))
     and db.execute("select 1 from sqlite_master where name='canonical_revalidation_events'").fetchone()
     and db.execute("""select 1 from canonical_revalidation_events where task_key=? and queue='match_retry_queue'
             and action in ('VERIFIED_DUPLICATE_SOURCE','VERIFIED_RETAINED_WORKLOAD','VERIFIED_PRIOR_SHEET')
             and json_extract(evidence_json,'$.match_id')=?""",(k,old['canonical_match_id'])).fetchone()):
  return
 if success and old['state'] in ('QUARANTINED','HUMAN_REVIEW') and not result.get('human_review_authorized'):return
 if success:
  db.execute("UPDATE match_retry_queue SET state='RESOLVED',resolved_at=?,last_attempt_at=?,attempt_count=attempt_count+1,canonical_match_id=COALESCE(?,canonical_match_id),next_retry_at=NULL,escalation_status='RESOLVED' WHERE match_key=?",(iso(at),iso(at),result.get('match_id'),k));return
 if candidate.get('alternative_source_for') and old:
  # Keep alternative evidence in history without replacing the primary retry.
  return
 classification,retryable=classify(result,candidate,at);old=dict(old) if old else {};first=old.get('first_observed_at') or iso(at);completion=old.get('match_completion_at') or candidate.get('match_completion_at');age=at-dt(completion or first);escalated=age>=timedelta(hours=p['escalate_after_hours']);state='HUMAN_REVIEW' if escalated else 'PENDING' if retryable else 'QUARANTINED';escalation='MAX_RETRY_AGE_REACHED' if escalated else 'REQUIRES_REVIEW' if not retryable else 'NONE';attempted=result.get('error')!='DAILY_DETAIL_BUDGET_DEFERRED';count=old.get('attempt_count',0)+int(attempted)
 if old.get('state') in ('QUARANTINED','HUMAN_REVIEW') and not result.get('human_review_authorized'):state=old['state'];classification=old['failure_classification'];escalation=old['escalation_status']
 values=(k,candidate['club_id'],candidate['provider'],str(candidate.get('catalog_provider_id') or candidate.get('provider_match_id') or candidate['url'].rstrip('/').rsplit('/',1)[-1]),result.get('match_id') or old.get('canonical_match_id') or candidate.get('match_id'),candidate['url'],candidate['date'],first,completion,iso(at) if attempted else old.get('last_attempt_at'),count,classification,json.dumps(evidence,ensure_ascii=False),next_slot(at,p) if state=='PENDING' else None,escalation,state,result.get('error'),json.dumps(candidate,ensure_ascii=False),None)
 db.execute('INSERT INTO match_retry_queue VALUES('+','.join('?' for _ in values)+') ON CONFLICT(match_key) DO UPDATE SET canonical_match_id=COALESCE(excluded.canonical_match_id,canonical_match_id),last_attempt_at=excluded.last_attempt_at,attempt_count=excluded.attempt_count,match_completion_at=COALESCE(match_completion_at,excluded.match_completion_at),failure_classification=excluded.failure_classification,evidence_json=excluded.evidence_json,next_retry_at=excluded.next_retry_at,escalation_status=excluded.escalation_status,state=excluded.state,last_error=excluded.last_error,candidate_json=excluded.candidate_json,resolved_at=NULL',values)

def should_attempt(db,candidate,at=None):
 r=db.execute('SELECT state,next_retry_at FROM match_retry_queue WHERE match_key=?',(key(candidate),)).fetchone()
 return not r or r['state']=='RESOLVED' or (r['state']=='PENDING' and r['next_retry_at'] and dt(r['next_retry_at'])<=(at or clock()))
def due_candidates(db,at=None):
 at=at or clock();p=policy();out=[]
 for row in db.execute("SELECT * FROM match_retry_queue WHERE state='PENDING' ORDER BY next_retry_at,first_observed_at").fetchall():
  r=dict(row);age=at-dt(r['match_completion_at'] or r['first_observed_at'])
  if age>=timedelta(hours=p['escalate_after_hours']):
   db.execute("UPDATE match_retry_queue SET state='HUMAN_REVIEW',escalation_status='MAX_RETRY_AGE_REACHED',next_retry_at=NULL WHERE match_key=?",(r['match_key'],));continue
  if dt(r['next_retry_at'])>at:continue
  c=json.loads(r['candidate_json']);c.update(retry_queue_key=r['match_key'],durable_pending_retry=True,window_start_utc=None,alternative_sources_allowed=age>=timedelta(hours=p['alternative_after_hours']));out.append(c)
  # Only previously corroborated alternative URLs; every response still passes full parser/team validation.
  if c['alternative_sources_allowed']:
   for alt in verified_alternatives(db,c):
    if alt.get('provider') in ('Sky','Torlytics') and alt.get('verified_same_fixture'):
     out.append(c|{'url':alt['url'],'provider':alt['provider'],'alternative_source_for':r['match_key'],'primary_candidate':c})
 return out

def sky_context(raw,candidate):
 from .live_parse import Tree,COMP,canon,uk_datetime
 try:
  root=Tree(raw).root;h=root.one('sdc-site-match-header');names=h.all('sdc-site-match-header__team-name-block-target');label=h.one('sdc-site-match-header__detail-fixture').txt();known=next((x for x in COMP if re.search(r'\.\s*'+re.escape(x)+r'\b',label)),None);kick=uk_datetime(h.one('sdc-site-match-header__detail-time').txt());same=len(names)==2 and [canon(x.txt()) for x in names]==[candidate.get('catalog_home'),candidate.get('catalog_away')] and dt(kick).astimezone(ZoneInfo('Europe/Madrid')).date().isoformat()==candidate['date']
  return dict(confirmed_full_time=h.attrs.get('data-status')=='4',fixture_identity_agrees=same,catalog_competition_known=candidate.get('catalog_competition') in COMP,competition_field_empty=known is None and len(names)==2 and not re.sub(r'(?i)\b(?:vs?|versus)\b|[. ;:–—-]','',label.replace(names[0].txt(),'').replace(names[1].txt(),'' )).strip(),identity_conflict=bool(root.all('sdc-site-team-lineup__col')) and ([canon(col.one('sdc-site-team-lineup__team-name').txt()) for col in root.all('sdc-site-team-lineup__col')]!=[canon(n.txt()) for n in names]),detail_label=label,catalog_competition=candidate.get('catalog_competition'),kickoff=kick)
 except Exception:return dict(confirmed_full_time=False,fixture_identity_agrees=False,competition_field_empty=False)

def verified_alternatives(db,c):
 # Only source URLs bound to the same accepted canonical fixture; no guessed discovery links.
 from .live_parse import COMP,canon
 out=list(c.get('verified_alternative_sources',[]));mid=c.get('match_id')
 if not mid and c.get('catalog_home') and c.get('catalog_away'):
  hits=[]
  for row in db.execute('SELECT * FROM matches WHERE local_date=?',(c['date'],)):
   m=json.loads(row['metadata_json'] or '{}')
   if canon(m.get('home_team',''))==c['catalog_home'] and canon(m.get('away_team',''))==c['catalog_away'] and COMP.get(c.get('catalog_competition'))==row['competition_id']:hits.append(row['match_id'])
  if len(hits)==1:mid=hits[0]
 if mid:
  for row in db.execute('SELECT url,provider,body_sha256 FROM live_documents WHERE match_id=? AND club_id=?',(mid,c['club_id'])):
   if row['url']!=c['url'] and row['body_sha256']:out.append(dict(url=row['url'],provider=row['provider'],verified_same_fixture=True,canonical_match_id=mid,evidence='PREVIOUSLY_ACCEPTED_LIVE_DOCUMENT_BINDING'))
 return out


def unchanged_pair(db, candidate, source, fixture):
    """Only reuse a resolved, present side with the identical two primary captures."""
    if candidate['provider']!='Sky' or not candidate.get('catalog_source',{}).get('sha256'):
        return None
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='canonical_revalidation_events'").fetchone():
        return None
    row=db.execute("""SELECT q.canonical_match_id,e.evidence_json FROM match_retry_queue q
        JOIN canonical_revalidation_events e ON e.task_key=q.match_key
        WHERE q.match_key=? AND q.state='RESOLVED' AND e.action='PENDING_RETRY'
        AND e.queue='match_retry_queue' ORDER BY e.rowid DESC LIMIT 1""",(key(candidate),)).fetchone()
    if not row:
        return None
    proof=json.loads(row[1]).get('competition_pair') or {}
    if (not proof or proof['primary']!=source.get('sha256')
            or proof['directory']!=candidate['catalog_source']['sha256']
            or proof['label']!=candidate.get('catalog_competition')
            or proof['club']!=candidate['club_id'] or proof['date']!=fixture['match_date']
            or any(proof[k]!=fixture[v] for k,v in [('home','home_team'),('away','away_team'),
                                                      ('score','score'),('kickoff','kickoff')])):
        return None
    n=db.execute("SELECT COUNT(*) FROM player_match_minutes WHERE match_id=? AND club_id=?",
                 (row[0],proof['club'])).fetchone()[0]
    return row[0] if n and n==sum(proof['squad'].values()) else None

def unchanged_verified_side(db,candidate,source,fixture,sheet,*,reviewed_mid=None):
    """Retain a prior exact decision only when every typed input still agrees."""
    if candidate.get('provider')!='Sky' or not sheet.get('complete_squad') or sheet.get('issues') or not sheet.get('complete_events'):
        return None
    if not all(db.execute("SELECT 1 FROM sqlite_master WHERE name=?",(t,)).fetchone() for t in
               ('match_retry_queue','live_sheets','canonical_fixtures','player_match_minutes')):
        return None
    from . import canonical_fixture as cf
    from .club_calendar import roster,canon
    club=candidate['club_id']
    hit=db.execute("""SELECT canonical_match_id FROM match_retry_queue WHERE match_key=?
        AND state='RESOLVED' AND url=? AND club_id=?""",(key(candidate),source.get('url'),club)).fetchone()
    if reviewed_mid and not hit:hit=(reviewed_mid,)
    if not hit or not hit[0] or not re.fullmatch('[a-f0-9]{64}',source.get('sha256') or ''):
        return None
    mid=hit[0]
    if roster(db,mid,club)!='COMPLETE':return None
    meta=cf.metadata(db,mid)
    scores=cf.score_fields(fixture['score'])
    if (set(scores)!={'home_score','away_score'} or str(fixture['competition_id'])!=meta['competition_id']
            or any(canon(meta[k+'_team'])!=fixture[k+'_team'] for k in ('home','away'))
            or any(cf.value(db,mid,k)!=(v,'VERIFIED') for k,v in
                   dict(scores,kickoff=cf.instant(fixture['kickoff'])).items())):return None
    def signature(s):
        return sorted(json.dumps([p.get(k) for k in ('shirt','name','role','entry','exit','status',
                      'derived_minutes','reported_minutes')],sort_keys=True) for p in s['players'])
    from .club_calendar import effective_sheets
    for version,raw in effective_sheets(db.execute("SELECT version_sha,payload_json FROM live_sheets WHERE club_id=? AND match_id=? AND provider='Sky'",(club,mid))):
        prior=json.loads(raw)
        record=prior['source']
        if (record['url']==source['url'] and record['sha256']==version and
                record.get('directory_match_id')==candidate.get('catalog_provider_id') and
                prior.get('match_id')==mid and signature(prior)==signature(sheet)):
            return mid
    return None
