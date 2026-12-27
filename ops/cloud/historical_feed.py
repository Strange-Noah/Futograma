"""Credential-free GET broker. Only validated, committed work can select URLs."""
import base64
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit,urljoin
from squad_pipeline.acquisition import robots_rules
from squad_pipeline.live_sources import UA
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_store import digest
from .historical_gateway import Budget,LIMITS,require
from .historical_local_state import read,save,safe
from .historical_workload import online


class Meter(Budget):
    permit=None

    def permitted(self,url):
        return self.permit is not None and url==self.permit

    def get(self,url):
        self.permit=url
        try:return self.fetch(url)
        finally:self.permit=None


def redirect(source,location):
    # Explicit provider-disclosed canonical URL only. Never follow a host change.
    url=urljoin(source,location)
    match=online.MATCH.fullmatch(source)
    if match and re.fullmatch(r'https://www\.fotmob\.com/matches/[a-zA-Z0-9-]+/[a-zA-Z0-9]+#'+match[1],url):
        return url
    player=online.PROFILE.fullmatch(source)
    if player and re.fullmatch(online.FM.replace('.',r'\.')+'players/'+player[1]+r'/[a-z0-9-]+',url):
        return url
    team=re.fullmatch(r'https://www\.fotmob\.com/teams/([1-9]\d*)/fixtures',source)
    if team and re.fullmatch(r'https://www\.fotmob\.com/teams/'+team[1]+r'/fixtures/[A-Za-z0-9-]+',url):
        return url


def disclosed(folder,item):
    t=item['parent']
    require(re.fullmatch('[a-f0-9]{64}',t),'PARENT_HASH')
    path=safe(folder,folder/(t+'.response'))
    require(sha(path)==t,'PARENT_CHANGED')
    prev=item['previous'];url=item['url'];pid=urlsplit(url).path.split('/')[-2]
    if prev==online.FM+'players/'+pid:
        from squad_pipeline.identity_sources import next_data
        raw=next_data(path.read_text())['data']
        require(str(raw['id'])==pid,'PLAYER')
        page=raw['initialMatchesPage']
    else:
        require(online.resource(prev)=='cursor' and urlsplit(prev).path==urlsplit(url).path and
                int(online.key(prev).split(':')[-1])>int(online.key(url).split(':')[-1]),'CURSOR_CHAIN')
        page=read(path)
    require(page.get('previous')==url and isinstance(page.get('matches'),list),'DISCLOSURE')


def check_caps(folder,item):
    from html.parser import HTMLParser
    from urllib.parse import urlsplit
    token=item.get('parent','')
    require(online.resource(item['url'])=='caps' and item['route']=='caps'
            and re.fullmatch('[0-9a-f]{64}',token) and item.get('player'),'CAPS_SCOPE')
    path=safe(folder,folder/(token+'.response'))
    require(sha(path)==token,'PARENT_CHANGED')
    class Links(HTMLParser):
        found=False
        def handle_starttag(self,tag,attrs):
            href=dict(attrs).get('href')
            if tag!='a' or not href:return
            path=urlsplit(item['url']).path
            if href.rstrip('/') in (item['url'].rstrip('/'),path.rstrip('/')):self.found=True
    links=Links()
    links.feed(path.read_text(encoding='utf-8',errors='replace'))
    require(links.found,'CAPS_DISCLOSURE')


def valid_destination(item):
    url=item['url'];kind=online.resource(url);subject=item.get('subject')
    if kind=='team':return item['route']==kind and url==online.FM+'teams/'+str(subject)+'/fixtures'
    if kind=='competition':return item['route']==kind and url.split('/')[4]==str(subject)
    if kind=='official':
        from .historical_official import owns_calendar,provider_for
        return owns_calendar(provider_for(item),url,subject,url[-7:])
    if kind=='directory':
        from .historical_national import routes
        return url in routes(subject,item['year'])
    if kind=='profile':return bool(item.get('player')) and url.split('/')[-1]==item['native']
    return False


def collect(folder,items,cap,previous):
    work=safe(folder,folder/'network'/cap['run_id'])
    work.mkdir(parents=True,exist_ok=True)
    journal=work/'source-budget.json'
    finished=work/'receipt.json'
    if finished.exists():
        result=read(finished)
        require(result['binding']==digest(cap),'RECEIPT_BINDING')
        return result
    # A crash may leave a pending debit. Never repeat such a GET automatically.
    if journal.exists():
        prior=read(journal)
        require(prior['binding']==digest(cap),'BUDGET_BINDING')
        if prior.get('pending'):
            prior['log'][-1]['error']='UNSETTLED'
            prior['spent']+=prior['log'][-1]['reserved']
            prior['pending']=False
            save(journal,prior)
    meter=Meter(journal,cap)
    records=[];rules={};blocked=set(previous.get('blocked',[]))
    def get(url):
        # A retry of the same batch recovers previously journalled complete bytes.
        prior=next((x for x in meter.state['log'] if x['url']==url),None)
        if prior:
            if prior.get('error') or prior.get('status')!=200:return prior.get('status'),{},b''
            path=work/'wire'/prior['sha256']
            require(sha(path)==prior['sha256'],'WIRE_CHANGED')
            return 200,{},path.read_bytes()
        result=meter.get(url)
        return result.get('code'),{k.lower():v for k,v in result.get('headers',{}).items()},base64.b64decode(result.get('body',''))
    start=time.monotonic()
    for item in items:
        if time.monotonic()-start>=500:break
        url=item['url'];kind=online.resource(url)
        require(kind and item['questions'],'NO_LIVE_EDGE')
        host=urlsplit(url).netloc
        if host in blocked:continue
        if kind=='cursor':disclosed(folder,item)
        if kind=='caps':check_caps(folder,item)
        if kind in ('competition','team','profile','directory','official'):
            require(valid_destination(item),'DESTINATION')
        require(online.key(url)==item['key'] and item['number']==len(previous.get('history',{}).get(item['key'],[]))+1,'ATTEMPT')
        row=dict(item,status='UNAVAILABLE')
        try:
            if host not in rules:
                code,_,body=get('https://'+host+'/robots.txt')
                if code not in (200,404,410) or (code==200 and (not body or b'<html' in body.lower())):
                    row.update(status='ROBOTS_UNAVAILABLE',code=code)
                    blocked.add(host);records.append(row);continue
                rules[host]=body.decode('utf8','replace') if code==200 else ''
            target=url
            for hop in range(2):
                allowed,delay=robots_rules(rules[host],target,UA)
                if not allowed:
                    if kind=='cursor':blocked.add(host)
                    row['status']='ROBOTS_DISALLOWED'
                    break
                if delay>2:time.sleep(max(0,delay+meter.last-time.monotonic()))
                if time.monotonic()-start>=500:raise RuntimeError('SOURCE_LIMIT')
                code,headers,body=get(target)
                row.update(code=code,actual=target)
                if code in (301,302,303,307,308) and hop==0:
                    target=redirect(url,headers.get('location',''))
                    if target:continue
                    row['status']='REDIRECT_REVIEW'
                if code in (401,403,429,451):
                    blocked.add(host);row['status']='HOST_LIMIT'
                if code==200:
                    if not body or b'cf-chl-' in body or re.search(b'<title[^>]*>[^<]*(access denied|just a moment|verify)',body,re.I):
                        row['status']='CHALLENGE';blocked.add(host)
                    elif (kind=='cursor' and body.lstrip().startswith(b'{') or
                          kind!='cursor' and b'<html' in body.lower()):
                        row.update(status='CAPTURED',sha256=hashlib.sha256(body).hexdigest())
                    else:row['status']='UNEXPECTED_CONTENT'
                break
            records.append(row)
        except RuntimeError as exc:
            if str(exc)!='SOURCE_LIMIT':raise
            break
        if sum(x['status']=='UNAVAILABLE'for x in records)>=3:break
    result=dict(binding=digest(cap),records=records,blocked=sorted(blocked),wire=meter.state['log'],
                bytes=meter.state['spent'],plan=items,run=cap['run_id'])
    save(finished,result)
    return result


def broker():
    from .historical_workload.engine import resume
    folder=Path.cwd().parent/'production'
    session=read(folder/'session.json')
    progress=read(folder/'progress.json')
    request=json.loads(sys.stdin.readline())
    require(request['session']==digest(session) and progress['database']==request['database'] and
            request['run'].startswith(session['binding']['task']+'-') and
            re.fullmatch(r'[A-Za-z0-9_-]{1,60}',request['run']) and
            1<=request['limit']<=LIMITS['details'] and bool(progress['batches']),'CAPABILITY')
    require(sha(folder/'input.json')==session['input'],'INPUT_DRIFT')
    with closing(sqlite3.connect((folder/'candidate.sqlite').as_uri()+'?mode=ro&immutable=1',uri=True))as db:
        db.row_factory=sqlite3.Row
        previous=resume(db,'online')
        plan=resume(db,'material-plan')
        require(plan and plan['ledger']==digest(previous) and plan['queue']==digest(resume(db,'queue'))
                and sha(folder/'candidate.sqlite')==request['database'],'PLAN_BINDING')
        items,holds=plan['items'],plan['holds']
    chosen=online.planned(plan,previous,request['limit'])
    if not chosen:
        print(json.dumps({'stop':online.control(items,previous)}),flush=True)
        return
    cap=dict(mode='GET',limits=LIMITS,run_id=request['run'],request=request,plan=digest(chosen))
    result=collect(folder,chosen,cap,previous)
    print(json.dumps(dict(result,origin=digest(plan),limit=request['limit'],holds=holds,
                          eligible=len(online.planned(plan,previous,LIMITS['details'])))),flush=True)


class Feed:
    def __init__(self,folder,session,run,limit):
        self.request=dict(session=digest(session),run=run,limit=limit)
        self.proc=subprocess.Popen([sys.executable,'-B','-m','ops.cloud.historical_feed'],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,
            env=dict(PATH=os.environ['PATH'],TMPDIR=str(folder),LC_ALL='C'))

    def acquire(self,database):
        out,_=self.proc.communicate(json.dumps(dict(self.request,database=database))+'\n')
        require(self.proc.returncode==0,'BROKER_FAILED')
        return json.loads(out)

    def __call__(self,*args):
        raise RuntimeError('UNPLANNED_GET')

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait()


if __name__=='__main__':broker()
