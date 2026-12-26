"""One-shot capability for bounded GET. The worker never opens a network socket."""
import base64, json, os, re, ssl, sys, time, subprocess, hashlib
from pathlib import Path
from datetime import date, datetime
from urllib import request,error
from squad_pipeline.acquisition import NoRedirect
from squad_pipeline.international_store import digest
from .historical_local_state import save,read,safe
from .historical_reviewed_sources import approved_url

DOMAIN='www.11v11.com'
ROOT='https://'+DOMAIN
DIR=re.compile(r'https://www\.11v11\.com/teams/([a-z-]+)/tab/matches/season/(2025|2026)/')
LIMITS=dict(requests=60,details=12,bytes=48*1024*1024)
POLICY='anonymous-11v11-get-v1'


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def check_config(r,inp,authority):
    cap=r['access']
    require(cap['policy']==POLICY and cap['limits']==LIMITS and cap['windows']==inp['windows']
            and cap['index']==digest(inp['index']) and cap['mode'] in ('OFFLINE','GET')
            and re.fullmatch('[A-Za-z0-9_-]{1,60}',cap['run_id']),'CAPABILITY')
    if cap['mode']=='GET':
        require(authority.get('source')==digest([r['name'],r['files'],cap]) and
                inp['stop_first'] and 0<len(cap['windows'])<=3 and inp.get('permit') is None,'AUTHORIZATION')
        for u,a,b in cap['windows']:
            match=DIR.fullmatch(u)
            require(match and 0<(date.fromisoformat(b)-date.fromisoformat(a)).days<=31 and
                    str(int(match[2])-1)+'-07-01'<=a<b<=match[2]+'-07-01','SCOPE_LIMIT')
    return cap


def allowed(url,windows):
    if url==ROOT+'/robots.txt':
        return True
    try:
        host=approved_url(url)
    except ValueError:
        return False
    if host!=DOMAIN:
        return False
    if url in {w[0] for w in windows}:
        return True
    m=re.fullmatch(r'https://www\.11v11\.com/matches/([a-z0-9-]+)-v-([a-z0-9-]+)-(\d\d-[a-z]+-\d{4})-(\d+)/',url)
    if not m:
        return False
    try:
        day=datetime.strptime(m[3],'%d-%B-%Y').date().isoformat()
    except ValueError:
        return False
    return any(DIR.fullmatch(d)[1] in m.group(1,2) and lo<=day<hi for d,lo,hi in windows)


class Budget:
    def __init__(self,path,cap):
        self.path=path
        self.cap=cap
        self.state=read(path) if path.exists() else dict(binding=digest(cap),spent=0,details=[],log=[])
        require(self.state['binding']==digest(cap) and not self.state.get('pending'),'UNSETTLED')
        self.last=0

    def permitted(self,url):
        return allowed(url,self.cap['windows'])

    def debit(self,url):
        s=self.state
        require(self.cap['mode']=='GET' and self.permitted(url),'REQUEST_SCOPE')
        number=url.rstrip('/').split('-')[-1] if '/matches/' in url and '/teams/' not in url else None
        if (len(s['log'])>=LIMITS['requests'] or s['spent']>=LIMITS['bytes'] or
            len(s['details'])>=LIMITS['details'] and number not in s['details']):
            raise RuntimeError('SOURCE_LIMIT')
        if number and number not in s['details']:
            s['details'].append(number)
        limit=min(LIMITS['bytes']-s['spent'],6000001)
        row=dict(url=url,time=time.time(),reserved=limit,wire=0,decoded=0,status=None)
        s['pending']=True
        s['log'].append(row)
        save(self.path,s)
        return row,limit

    def fetch(self,url):
        time.sleep(max(0,2+self.last-time.monotonic()))
        row,limit=self.debit(url)
        body=bytearray()
        try:
            op=request.build_opener(NoRedirect(),request.HTTPSHandler(context=ssl.create_default_context()))
            from squad_pipeline.live_sources import UA
            req=request.Request(url,headers={'User-Agent':UA,'Accept-Encoding':'identity','Accept':'text/html,text/plain'})
            try:
                resp=op.open(req,timeout=22)
            except error.HTTPError as ex:
                resp=ex
            with resp:
                row['status']=resp.code
                while len(body)<limit:
                    chunk=resp.read(min(limit-len(body),65536))
                    if not chunk:
                        break
                    body.extend(chunk)
                row['wire']=len(body)
                require(resp.headers.get('Content-Encoding','identity').lower()=='identity','ENCODING')
                row['decoded']=len(body)
                require(len(body)<limit and (not resp.headers.get('Content-Length') or
                    len(body)==int(resp.headers['Content-Length'])),'INCOMPLETE')
                # The client treats 3xx as review-only. No implicit redirects.
                return dict(code=resp.code,headers={k:v for k,v in resp.headers.items()
                            if k.lower() in ('content-type','last-modified','etag','retry-after','location')},
                            body=base64.b64encode(body).decode())
        except Exception as ex:
            row['error']=type(ex).__name__
            if isinstance(ex,ValueError):
                row['reason']=str(ex)[:48]
            return dict(error=row['error'])
        finally:
            self.last=time.monotonic()
            row.update(wire=len(body),sha256=hashlib.sha256(body).hexdigest(),end=time.time())
            if body and self.path.name=='source-budget.json':
                archive=self.path.parent/'wire'
                archive.mkdir(exist_ok=True)
                target=safe(self.path.parent,archive/row['sha256'])
                if not target.exists():
                    with target.open('xb') as f:
                        f.write(body)
                require(hashlib.sha256(target.read_bytes()).hexdigest()==row['sha256'],'RAW_CHANGED')
            self.state['spent']+=len(body)
            self.state['pending']=False
            save(self.path,self.state)


def broker():
    from .historical_dependencies import sha
    root=Path.cwd().parent
    s=read(root/'scope.json')['scope']
    r=read(root/'request.json')
    require(s['request']==sha(root/'request.json') and s['authority']==sha(root/'authority.json'),'BROKER_BINDING')
    p=safe(root,root/'jobs'/s['case']/'input.json')
    require(sha(p)==s['input'],'BROKER_INPUT')
    cap=check_config(r,read(p),read(root/'authority.json'))
    require(cap==s['access'] and cap['mode']=='GET','OFFLINE')
    ledger=safe(root,root/'source-budget.json')
    require(not ledger.exists(),'ONE_RUN_ONLY')
    budget=Budget(ledger,cap)
    save(ledger,budget.state)
    for line in sys.stdin:
        try:
            out=budget.fetch(json.loads(line))
        except (ValueError,RuntimeError) as ex:
            out=dict(stop=str(ex))
        print(json.dumps(out),flush=True)


class Channel:
    def __init__(self,cap,folder):
        self.proc=None
        if cap['mode']=='GET':
            self.proc=subprocess.Popen([sys.executable,'-B','-m','ops.cloud.historical_gateway'],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,
                env={'TMPDIR':str(folder),'LC_ALL':'C','PATH':os.environ['PATH']})

    def __call__(self,url,headers):
        if not self.proc:
            raise RuntimeError('OFFLINE_MISS')
        print(json.dumps(url),file=self.proc.stdin,flush=True)
        r=json.loads(self.proc.stdout.readline())
        if 'stop' in r:
            raise RuntimeError(r['stop'])
        if 'error' in r:
            raise OSError(r['error'])
        return r['code'],r['headers'],base64.b64decode(r['body'])

    def close(self):
        if self.proc:
            self.proc.stdin.close()
            require(self.proc.wait()==0,'BROKER_EXIT')
            self.proc.stdout.close()


if __name__=='__main__':
    broker()
