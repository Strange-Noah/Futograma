"""Historical content graph. No credentials or remote mutations in business code."""
import base64, gzip, hashlib, http.client, json, os, re, sqlite3, subprocess, time
from contextlib import closing,contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from squad_pipeline.core import ROOT
from squad_pipeline.cloud.quality import sha,unpack,inspect
from squad_pipeline.international_store import digest
from .historical_local_state import safe,save,read,assert_parent

MODES=('preflight','verify-output','restore','batch','real-sample','history-sample','replay','blind-prepare','blind-run','real-delta','repeat-check')


def check(test,reason):
    if not test:
        raise ValueError(reason)


def log(root,entry):
    with safe(root,root/'traffic.jsonl').open('a') as f:
        f.write(json.dumps(entry,separators=(',',':'))+'\n')
        f.flush()


@contextmanager
def meter(root,mode):
    """Count response body bytes including redirects and retries, never signed URLs."""
    conn=http.client.HTTPConnection
    response=http.client.HTTPResponse
    call,start,receive=conn.request,conn.getresponse,response.read
    entries=[]
    def request(self,method,url,*args,**kw):
        check(method=='GET','READ_ONLY')
        path=urlsplit(url).path
        origin=getattr(self,'_tunnel_host',None) or self.host
        row=dict(stage=mode,origin=origin,resource=path if origin=='api.github.com' else
                 'CDN' if 'github' in origin or path.startswith('/github-production') else path,bytes=0,status=None)
        entries.append(row)
        self._historical=row
        return call(self,method,url,*args,**kw)
    def reply(self,*a,**kw):
        r=start(self,*a,**kw)
        r._historical=self._historical
        r._historical['status']=r.status
        return r
    def consume(self,*a,**kw):
        data=receive(self,*a,**kw)
        if hasattr(self,'_historical'):
            self._historical['bytes']+=len(data)
        return data
    try:
        with patch.object(conn,'request',request),patch.object(conn,'getresponse',reply),patch.object(response,'read',consume):
            yield entries
    finally:
        for x in entries:
            log(root,x)
        log(root,dict(stage=mode,requests=len(entries),response_bytes=sum(x['bytes'] for x in entries),
            kib=int(subprocess.check_output(['du','-sk',str(root)]).split()[0])))


def read_tree(store,head):
    row=store.api('GET',store.base+'/git/trees/'+head)
    check(not row['truncated'],'TREE_INCOMPLETE')
    return {x['path']:x['sha'] for x in row['tree']}


def blob(store,token,expected=None):
    row=store.api('GET',store.base+'/git/blobs/'+token)
    data=base64.b64decode(row['content'])
    check(row['sha']==token and hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()==token
          and (not expected or hashlib.sha256(data).hexdigest()==expected),'BLOB_DIGEST')
    return data


def verify_scope(root,b,path):
    check(path==safe(root,root/'scope.json'),'SCOPE_PATH')
    row=read(path)
    s=row['scope']
    check(row['signature']==digest(s) and all(s.get(k)==v for k,v in b.items()),'BINDING')
    check(s['purpose']=='WINDOW' and s['case']==read(root/'request.json')['name'] and
          s['request']==sha(root/'request.json'),'REQUEST_CHANGED')
    from .historical_gateway import check_config
    folder=hydrate(root,s)
    check(check_config(read(root/'request.json'),read(folder/'input.json'),read(root/'authority.json'))==s['access'],'CAP_CHANGED')
    return s


def bind(root,args):
    from .historical_local import git,checked_checkout,DEV
    identity=(root/'.owner').read_text().strip()
    check(root==ROOT.parent==root.resolve() and root.parent==Path('/Users/strangenoah/Desktop/Futbol')
          and re.fullmatch('HIST-[0-9]{8}-[0-9]{3}',identity)
          and root.name.startswith('.hist-local-'+identity[5:]+'-') and not os.getenv('GITHUB_ACTIONS')
          and git(ROOT,'branch','--show-current')==DEV and not git(ROOT,'status','--porcelain'),'ROOT_OR_TREE')
    return dict(task=identity,code=args.code,tree=checked_checkout(ROOT,args.code),parent=args.parent,database=args.database)


def preflight(root,args):
    b=bind(root,args)
    r=read(root/'request.json')
    check(re.fullmatch('[a-zA-Z0-9_-]{1,40}',args.case) and args.case==r['name'] and
          all(r[k]==v for k,v in b.items()) and r['permission']=='LOCAL_COPY_ONLY','INPUT_BINDING')
    checked=read(root/'authority.json')
    check(checked['parent']==b['parent'] and checked['database']==b['database'] and
          checked['task']==b['task'] and checked['restore']==r['restore'] and
          checked['controls']==r['controls'] and checked['locked'] is False,'STALE_AUTHORITY')
    scope=dict(b,purpose='WINDOW',case=args.case,request=sha(root/'request.json'),restore=r['restore'],
               authority=sha(root/'authority.json'),input=r['input'],files=r['files'])
    from .historical_gateway import check_config
    folder=hydrate(root,scope)
    scope['access']=check_config(r,read(folder/'input.json'),checked)
    save(root/'scope.json',dict(scope=scope,signature=digest(scope)))
    return scope


def hydrate(root,scope):
    folder=safe(root,root/'jobs'/scope['case'])
    for name,token in scope['files'].items():
        check(re.fullmatch(r'(?:input.json|base.sqlite|[0-9a-f]{64}\.response)',name)
              and sha(safe(folder,folder/name))==token,'INPUT_DIGEST')
    check(scope['files']['input.json']==scope['input'],'INPUT_SIGNATURE')
    return folder


def materialize(store,root,scope):
    from .historical_local_state import clone_closed
    folder=hydrate(root,scope)
    target=safe(folder,folder/'candidate.sqlite')
    if not target.exists():
        clone_closed(folder/'base.sqlite',target)
    check(target.stat().st_nlink==1 and not target.samefile(folder/'base.sqlite'),'WRITABLE_ALIAS')
    return folder


def restricted(folder):
    """Isolated Python process, no network, subprocess or SQLite outside its working set."""
    import sys
    import zoneinfo
    libraries=[Path(sys.base_prefix).resolve(),*(Path(p).resolve() for p in zoneinfo.TZPATH)]
    access=set()
    def guard(event,args):
        if event.startswith(('socket.','os.fork','os.exec','os.spawn','os.system','subprocess.','ctypes.dlopen',
                             'sqlite3.load_extension')):
            raise PermissionError(event)
        if event in ('open','sqlite3.connect','os.listdir','os.scandir') and args and isinstance(args[0],(bytes,str,Path)):
            value=os.fsdecode(args[0])
            if value==':memory:':
                return
            p=Path(value.removeprefix('file:').split('?')[0]).resolve()
            if p.is_relative_to(folder):
                access.add((event,p.name))
                return
            if (p==ROOT.parent/'authority.json' or p.is_relative_to(ROOT) or
                any(p.is_relative_to(lib) for lib in libraries)):
                if event=='sqlite3.connect' or (event=='open' and (args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC))):
                    raise PermissionError('READ_ONLY')
                return
            raise PermissionError('OUT_OF_WINDOW')
    sys.addaudithook(guard)
    import socket
    for fn in (lambda:open(ROOT.parent/'baseline.sqlite'),lambda:open(ROOT.parent/'answers.json'),
               lambda:os.listdir(ROOT.parent/'inputs'),lambda:sqlite3.connect('../candidate.sqlite'),socket.socket):
        try:
            fn()
        except PermissionError:
            continue
        raise ValueError('LEAK')
    return access

def project(db):
    """Only columns read by ordinary workload views and their foreign-key closure."""
    schema=[tuple(r) for r in db.execute("select type,sql from sqlite_master where sql is not null and name not like 'sqlite_%' order by rowid")]
    data={}
    relevant=set("""clubs players verified_name_aliases football_teams national_affiliation_events international_matches
      international_appearances verified_identity_links international_match_provider_ids football_team_provider_ids
      international_schema_migrations validation_roster_membership player_affiliations roster_verification_dossiers
      matches player_match_minutes squad_observations club_management_events player_eligibility""".split())
    keep={'verified_name_aliases':'alias_hash player_id source_name','matches':'match_id home_id away_id kickoff local_date result',
          'player_match_minutes':'club_id match_id player_id minutes participation_status played',
          'squad_observations':'club_id match_id player_id role',
          'verified_identity_links':'provider provider_player_id player_id verified_at',
          'club_management_events':'event_id club_id player_id status effective_from end_exclusive observed_on verification_status date_precision',
          'player_affiliations':'player_id club_id start_date end_date effective_from verified_as_of',
          'validation_roster_membership':'player_id club_id start_date end_date observed_at first_seen',
          'roster_verification_dossiers':'player_id club_id start_date end_date verified_as_of first_seen'}
    evidence=set()
    for name in sorted(relevant):
        fields=[r[1] for r in db.execute('pragma table_info('+name+')')]
        if not fields:
            continue
        names=[k for k in fields if name not in keep or k in keep[name].split()]
        rows=[]
        for row in db.execute('select '+','.join(names)+' from '+name):
            r=dict(row)
            if 'metadata_json' in r:
                r['metadata_json']=json.dumps({'unloaded_sha256':digest(r['metadata_json'])})
            if r.get('evidence_id'):
                evidence.add(r['evidence_id'])
            rows.append(list(r.values()))
        data[name]=[names,rows]
    fields=[r[1] for r in db.execute('pragma table_info(persistent_source_evidence)')]
    ev=[]
    for item in db.execute('select * from persistent_source_evidence'):
        if item['evidence_id'] in evidence:
            record=dict(item)
            record['payload_json']=json.dumps({'unloaded_sha256':digest(item['payload_json'])})
            ev.append(list(record.values()))
    data['persistent_source_evidence']=[fields,ev]
    return dict(schema=schema,tables=data)


def import_project(path,projection):
    check(not path.exists(),'FRESH_COPY')
    with closing(sqlite3.connect(path)) as db,db:
        for kind,sql in projection['schema']:
            if kind=='table':
                db.execute(sql)
        for table,(fields,rows) in projection['tables'].items():
            check(all(re.fullmatch('[a-zA-Z0-9_]+',n) for n in [table,*fields]),'TABLE_SCOPE')
            db.executemany('insert into '+table+'('+','.join(fields)+') values ('+','.join('?' for _ in fields)+')',rows)
        for kind,sql in projection['schema']:
            if kind!='table':
                db.execute(sql)
        check(not db.execute('pragma foreign_key_check').fetchone(),'CLOSURE')


def select(directory,windows):
    return {item['url']:directory['bodies'][item['url']] for d in directory['directories']
            for item in d['match_links'] if item['url'] in directory['bodies'] and
            any(team==d['url'] and a<=item['day']<b for team,a,b in windows)}


def upgrade(context,spells,expected):
    """Restore full, typed profiles from the parent report, never infer missing games."""
    from copy import deepcopy
    check(digest(spells)==expected,'CAREER_PARENT')
    rows=deepcopy(spells['careers'])
    old=context.get('careers',{})
    migrated={}
    for pid in old.keys()|rows.keys():
        records=rows.get(pid)
        if records is None:
            migrated[pid]='NOT_LOADED'
            continue
        valid=[]
        for r in records:
            fields='pid native roster_name team team_id lo hi source path games'.split()
            if not all(k in r for k in fields) or str(r['pid'])!=pid or type(r['games'])!=list:
                migrated[pid]='FIELD_LOSS'
                continue
            valid.append(r)
        if len(records)!=len(valid):
            rows[pid]=valid
        else:
            migrated[pid]='UNCHANGED' if records==old.get(pid) else 'RESTORED'
    management=deepcopy(context.get('management',{}))
    for p,items in spells.get('external',{}).items():
        group=management.setdefault(str(p),[])
        for row in items:
            if row not in group:group.append(row)
    return dict(context,careers=rows,career_version=2,career_parent=expected,
                management=management,external=spells.get('external',{}),spells=spells.get('spells',[])),migrated


def mask_games(careers,blocked):
    from .historical_national import team_labels
    from datetime import date,timedelta
    out={}
    for pid,spells in careers.items():
        out[pid]=[]
        for r in spells:
            if 'games' not in r:
                continue
            def related(g):
                day=date.fromisoformat(g['kickoff'][:10])
                return any(abs((date.fromisoformat(item['day'])-day).days)<=1 and
                    any(team_labels(t)&team_labels(r['team']) for t in item['teams']) for item in blocked)
            keep=[g for g in r['games'] if not related(g)]
            out[pid].append(dict(r,games=keep,games_state='MASKED' if len(keep)!=len(r['games']) else 'RETAINED'))
    return out


def build_inputs(folder,context,windows,read_body,*,permit=None):
    from .historical_prepare import rank_windows
    if not windows:
        windows,_=rank_windows(context.get('views',{}),context['careers'],context['directories'],
                              dict(context.get('index',{}),urls={**context.get('index',{}).get('urls',{}),**context.get('bodies',{})}))
    # Ranked windows are transport hints, never a completeness boundary.
    full='inventory' in context and context.get('offline')
    selected=context['bodies'] if full else select(context,windows)
    x={k:v for k,v in context.items() if k not in ('bodies','directories','profiles','views','supplemental')}
    x.update(bodies=selected,windows=windows,permit=permit,
        directories=[dict(d,match_links=[item for item in d['match_links'] if any(
            team==d['url'] and a<=item['day']<b for team,a,b in windows)])
            for d in context['directories'] if any(t==d['url'] for t,a,b in windows)])
    if full:x['directories']=context['directories']
    x.setdefault('index',{})
    x.setdefault('stop_first',False)
    from .historical_national import team_labels
    sides={t for d in x['directories'] for r in d['match_links'] for t in r['teams']}
    x['profiles']=[p for p in context.get('profiles',[]) if full or any(team_labels(p.get('side')) & team_labels(s) for s in sides)]
    x['careers_sha']=digest(x['careers'])
    alternate={t for tokens in x.get('inventory',{}).get('alternates',{}).values() for t in tokens}
    for t in sorted(alternate|set(selected.values())|set(x.get('captures',{}).values())|{p['sha256'] for p in x['profiles']}):
        check(re.fullmatch('[a-f0-9]{64}',t),'INVALID_TOKEN')
        raw=read_body(t)
        check(hashlib.sha256(raw).hexdigest()==t,'RAW_BODY')
        safe(folder,folder/(t+'.response')).write_bytes(raw)
    save(folder/'input.json',x)
    return x


def load_catalog(catalog,folder,windows,read_blob,*,permit=None):
    """Transport-only materialization, one GET per verified content blob, no fallback."""
    cache={}
    def body(r):
        token=r['git']
        if token not in cache:
            data=read_blob(token)
            check(hashlib.sha256(data).hexdigest()==r['sha256'],'MATERIAL_HASH')
            cache[token]=gzip.decompress(data)
        return cache[token]
    def source(key):
        check(key in catalog['objects'],'NOT_LOADED_NOT_VERIFIED')
        obj=catalog['objects'][key]
        z=body(obj)
        return base64.b64decode(json.loads(z)[key],validate=True) if 'member' in obj else z
    if not catalog and not windows:return []
    index=json.loads(body(catalog['context']))
    if index.get('career_version')!=2 or 'external' not in index:
        check('careers' in catalog,'MIGRATION_REQUIRED')
        index,_=upgrade(index,json.loads(body(catalog['careers'])),catalog['career_parent'])
    schema=json.loads(body(catalog['schema']))
    build_inputs(folder,index,windows,source,permit=permit)
    import_project(folder/'base.sqlite',schema)
    return sorted(cache)
