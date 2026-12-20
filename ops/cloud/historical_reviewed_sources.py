"""Bounded exceptional source leads. A reviewed URL alone proves no football fact."""
from dataclasses import asdict
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit
import html,json,re,io,time
from squad_pipeline.cloud.quality import sha
from squad_pipeline.source_interface import SourceRequest
from squad_pipeline.canonical_fixture import score_fields,instant
from squad_pipeline.live_parse import Tree
from squad_pipeline.international_store import digest

HOSTS={'www.thefa.com','www.premierleague.com','www.chelseafc.com','www.southamptonfc.com','www.manutd.com','www.uefa.com','www.fff.fr','www.11v11.com'}
ROUTES={'www.thefa.com':r'/news/\d{4}/[a-z]{3}/\d{2}/[a-z0-9-]+','www.premierleague.com':r'/en/news/\d+(?:/[a-z0-9-]+)?',
        'www.chelseafc.com':r'/en/(?:news/article|match)/[a-z0-9-]+',
        'www.southamptonfc.com':r'/en/news/article/[a-z0-9-]+',
        'www.manutd.com':r'/en/(?:news|matches/mens-team)/[a-z0-9-]+',
        'www.fff.fr':r'/equipe-nationale/joueur/\d+-[a-z0-9-]+/fiche\.html',
        'www.11v11.com':r'/(?:teams/[a-z-]+/tab/matches/season/\d{4}/|matches/[a-z0-9-]+-\d+/)',
        'www.uefa.com':r'/(?:newsfiles/(?:UNL|EURO|SuperCup|UCL)/\d{4}/\d+_FR\.pdf|uefanationsleague/news/[a-z0-9-]+/|uefachampionsleague/news/[a-z0-9-]+--club-facts-[a-z0-9-]+/)'}


def approved_url(url):
    u=urlsplit(url)
    if (u.scheme!='https' or u.netloc not in ROUTES or u.query or u.fragment
            or not re.fullmatch(ROUTES[u.netloc],u.path)):raise ValueError('REVIEW_SOURCE_URL')
    return u.netloc


def normalized(raw):
    text=Tree(re.sub(r'(?is)<(script|style)\b[^>]*>.*?</\1>',' ',raw.decode('utf-8'))).root.txt()
    return ' '.join(html.unescape(text).lower().replace('–','-').replace('‑','-').split())


def rendered(item,url,kind):
    if (item.get('url')!=url or item.get('kind')!=kind or not isinstance(item.get('lines'),list)
        or not item['lines'] or not all(isinstance(x,str) and x.strip() for x in item['lines'])):
        raise ValueError('RENDERED_SCOPE_MISMATCH')
    return ' '.join(' '.join(item['lines']).lower().replace('–','-').replace('‑','-').split())


def indexed_pairs(source,selected,work):
    from hashlib import sha256
    for pair in source.get('indexed_fixtures',[]):
        target=pair['native']
        if target in selected:continue
        candidates=[r for r in source['fixtures'] if r['native']==target and str(r['competition'])=='132'
                    and all(r[k]==pair[k]['url'] for k in ('result','clock'))]
        if len(candidates)!=1:raise ValueError('UNREGISTERED_INDEXED_PAIR')
        result={}
        for kind in ('result','clock'):
            item=pair[kind]
            if approved_url(item['url'])!='www.thefa.com':raise ValueError('INDEXED_HOST')
            rendered(item,item['url'],kind)
            data=json.dumps(item,sort_keys=True,ensure_ascii=False).encode()
            token=sha256(data).hexdigest()
            path=work/(token+'.response')
            with path.open('xb') as dest:dest.write(data)
            result[kind]=dict(url=item['url'],sha256=token,method='INDEXED_OFFICIAL_LINES_V1')
        selected[target]=result


def result_pair(f,refs,body):
    pages={}
    for role in ('result','clock'):
        ref=refs[role]
        host=approved_url(ref['url'])
        path=body(ref['sha256'])
        if not path or sha(path)!=ref['sha256']:raise ValueError('OFFICIAL_REFERENCE_CHANGED')
        if ref.get('method')=='INDEXED_OFFICIAL_LINES_V1':
            if host!='www.thefa.com' or str(f['competition_key'])!='132':raise ValueError('UNSUPPORTED_INDEXED_SOURCE')
            pages[role]=(host,rendered(json.loads(path.read_bytes()),ref['url'],role))
        else:pages[role]=(host,normalized(path.read_bytes()))
    host,report=pages['result']
    clock_host,clock=pages['clock']
    when=datetime.fromisoformat(instant(f['kickoff'])).astimezone(ZoneInfo('Europe/London'))
    home,away=[f[k]['name'].lower() for k in ('home','away')]
    scores=score_fields(f['score'])
    a,b=scores['home_score'],scores['away_score']
    date=rf"\b0?{when.day}(?:st|nd|rd|th)? {when.strftime('%b').lower()}[a-z]*"
    if host==clock_host=='www.thefa.com' and str(f['competition_key'])=='132':
        if 'fa cup' not in report or 'fa cup' not in clock:raise ValueError('OFFICIAL_CUP_CONTEXT')
        label=away.replace('manchester united','man utd')
        hour=when.strftime('%I%p' if not when.minute else '%I.%M%p').lower().lstrip('0')
        header=date+' '+str(when.year)+r'\s*-\s*'+re.escape(hour)+' '+when.tzname().lower()
        sections=re.split(header,clock)
        if len(sections)!=2:raise ValueError('CUP_DATE_TIME_UNBOUND')
        block=re.split(r'(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday) \d{1,2} ',sections[1])[0]
        if not re.search(r'\b'+re.escape(home)+' v '+re.escape(label)+r'\b',block):
            raise ValueError('CUP_ORDERED_TEAMS_UNBOUND')
        scores_pattern=re.escape(home)+rf'\s+{a}\s*-\s*{b}\s+'+re.escape(away)+r'\s*\((\d+)-(\d+) pens\)'
        if (len(set(re.findall(scores_pattern,report)))!=1 or a!=b
                or '/news/'+str(when.year)+'/'+when.strftime('%b').lower()+'/' not in refs['result']['url']):
            raise ValueError('CUP_SHOOTOUT_REVIEW')
        return (home,away),instant(f['kickoff']),scores
    if not re.search(date+' '+str(when.year)+r'\b',report) or not re.search(date+r'\b',clock):
        raise ValueError('OFFICIAL_DATE_UNPROVEN')
    hours=[when.strftime('%H:%M'),when.strftime('%I:%M%p').lower().lstrip('0'),
           when.strftime('%I.%M%p').lower().lstrip('0')]
    if not when.minute:hours.append(when.strftime('%I%p').lower().lstrip('0'))
    zone='(?:'+when.tzname().lower()+r'|\(uk time\)|uk time)'
    if not any(re.search(r'(?<!\d)'+re.escape(h)+r'\s*'+zone,clock) for h in hours):
        raise ValueError('OFFICIAL_CLOCK_UNPROVEN')
    if not all(n in clock or n in refs['clock']['url'].replace('-',' ') or
               (n.split()[0] in clock_host and len(n.split()[0])>=5) for n in (home,away)):
        raise ValueError('CLOCK_TEAM_UNPROVEN')
    score=rf'\b{a}\s*-\s*{b}\b'
    if host==clock_host=='www.premierleague.com':
        binding=(re.escape(home)+' v '+re.escape(away)+r'\b[^.]{0,100}kick off at '+
            when.strftime('%H:%M')+' '+when.tzname().lower()+' on '+when.strftime('%A').lower()+' '+date)
        if refs['clock']['sha256']==refs['result']['sha256'] or not re.search(binding,clock):
            raise ValueError('OFFICIAL_CLOCK_PAIR_UNPROVEN')
    if (host=='www.premierleague.com' and str(f['competition_key'])=='47'
            and clock_host in {'www.premierleague.com','www.chelseafc.com','www.southamptonfc.com'}):
        if not re.search(r'report: '+re.escape(home)+' '+score+' '+re.escape(away)+r'\b',report):
            raise ValueError('OFFICIAL_FINAL_SCORE_UNPROVEN')
    elif host==clock_host=='www.manutd.com' and str(f['competition_key'])=='132':
        if ('fa cup' not in report or 'fa cup' not in clock or 'post match' not in report
                or not re.search(re.escape(home)+r'(?: fc)?\s+'+score+r'\s+'+re.escape(away.replace('manchester united','man utd'))+r'\s+ft\b',report)):
            raise ValueError('OFFICIAL_CUP_RESULT_UNPROVEN')
    else:raise ValueError('OFFICIAL_COMPETITION_UNPROVEN')
    return (home,away),instant(f['kickoff']),scores


def retry_record(record):
    """Recover bounded retries only when both the count and clock can be proved."""
    if not record or record.get('status')!='TEMPORARILY_FAILED':return record
    count=record.get('attempts')
    deadline=record.get('retry_after')
    def valid_clock(value):
        return type(value) in (int,float) and 0<=value<float('inf')
    history=record.get('history')
    if (isinstance(history,list) and history and
            all(isinstance(r,dict) and r.get('outcome')=='TEMPORARILY_FAILED' and
                valid_clock(r.get('at')) for r in history) and
            all(a['at']<b['at'] for a,b in zip(history,history[1:]))):
        if count is None:count=len(history)
        if type(count) is int and count==len(history) and 0<count<3:
            earliest=history[-1]['at']+3600*2**(count-1)
            if deadline is None:deadline=earliest
            elif valid_clock(deadline):deadline=max(deadline,earliest)
    if type(count) is int and count>=3:
        return dict(record,attempts=count,retry_state='EXHAUSTED')
    if type(count) is not int or count<1 or not valid_clock(deadline):
        return dict(record,retry_state='HISTORY_REQUIRED')
    result=dict(record,attempts=count,retry_after=deadline)
    result.pop('retry_state',None)
    return result


def request_due(record,now):
    saved=retry_record(record)
    return not saved or (saved.get('status')=='TEMPORARILY_FAILED'
                         and not saved.get('retry_state') and saved['retry_after']<=now)


def review_order(due, discovery, by_url, previous, now):
    """Interleave a due season page with details under the same transport ceiling."""
    first=list(due)[:3]
    annual=next((u for u in discovery if u.startswith('https://www.11v11.com/teams/')
                 and u not in by_url and request_due(previous.get(u),now)),None)
    if annual:first.insert(1,annual)
    return first


def collect(source,service,root,prior,ledger,work,ceiling=None,*,bodies=None,expand=None):
    if not source:return {},dict(by_url={},reports=[])
    if source.get('role')!='DISCOVERY_ONLY' or source.get('schema')!=1:raise ValueError('UNTRUSTED_LEADS')
    previous={url:retry_record(record) for url,record in prior.get('reviewed_sources',{}).items()}
    by_url={}
    deferred=[]
    selected={}
    report=[]
    def locate(token):
        if not re.fullmatch('[0-9a-f]{64}',token):raise ValueError('REVIEW_SOURCE_DIGEST')
        path=bodies.get(token) if bodies is not None else None
        if not path:path=next(root.rglob(token+'.response'),None)
        if path and not path.resolve().is_relative_to(root.resolve()):raise ValueError('REVIEW_SOURCE_BOUNDARY')
        return path
    def fetch(url,sky=False):
        from ops.cloud.historical_sky_replay import directory_redirect
        ref=one(url,sky)
        if sky and ref and ref.get('status')=='REDIRECT_REQUIRES_REVIEW':
            dest=directory_redirect(url,ref.get('directory_target'))
            if dest:return one(dest,True)
        return ref

    def one(url,sky):
        if sky:
            from ops.cloud.historical_sky_replay import DIRECTORY,SKY
            if not (DIRECTORY.fullmatch(url) or SKY.fullmatch(url)):raise ValueError('SKY_DISCOVERY_URL')
            host='www.skysports.com'
        else:host=approved_url(url)
        if url in by_url:return by_url[url]
        old=previous.get(url)
        if old and request_due(old,time.time()):old=None
        # The legacy receipt discarded Location. Re-probe that directory once.
        if (sky and old and DIRECTORY.fullmatch(url) and old.get('status')=='REDIRECT_REQUIRES_REVIEW'
                and 'directory_target' not in old and old.get('attempts',0)<3):
            old=None
        if old:
            if old.get('sha256'):
                path=locate(old['sha256'])
                if not path or sha(path)!=old['sha256']:raise ValueError('REVIEW_SOURCE_CHANGED')
            by_url[url]=old
            return old
        from ops.cloud.historical_collection import family
        if (family(url) in vars(service).get('resting',set()) or
                service.client.calls>=(service.client.budget-1 if ceiling is None else ceiling) or service.bytes>=service.max_bytes):
            if url not in deferred:deferred.append(url)
            return None
        req=SourceRequest('Sky' if sky else 'UEFA' if host=='www.uefa.com' else 'Official','historical_report',url,
                          'Reviewed public report',policy='LIVE_ALLOWED')
        start=len(getattr(service.client,'records',()))
        acq=service.acquire(req)
        attempts=previous.get(url,{}).get('attempts',0)+1
        ref=dict(url=url,status=acq.outcome,attempts=attempts)
        if sky and DIRECTORY.fullmatch(url) and acq.outcome=='REDIRECT_REQUIRES_REVIEW':
            from ops.cloud.historical_sky_replay import directory_redirect
            hops=[r for r in getattr(service.client,'records',())[start:] if r.get('url')==url]
            ref['directory_target']=None
            if hops and hops[-1].get('http_status') in (301,302,303,307,308):
                headers={k.lower():v for k,v in hops[-1].get('headers',{}).items()}
                ref['directory_target']=directory_redirect(url,headers.get('location'))
        if acq.outcome=='TEMPORARILY_FAILED':
            ref.update(retry_after=int(time.time())+3600*2**(attempts-1),reason=str(acq.reason)[:120])
        if acq.outcome=='BUDGET_EXHAUSTED':
            if url not in deferred:deferred.append(url)
            return None
        if acq.outcome=='FOUND':
            raw=service.store.read(acq.artifact)
            ref.update(sha256=acq.artifact.content_sha256,size=len(raw))
            if bodies is not None:
                path=service.store.root/acq.artifact.locator
                if not path.resolve().is_relative_to(root.resolve()) or sha(path)!=ref['sha256']:
                    raise ValueError('REVIEW_SOURCE_CHANGED')
                bodies[ref['sha256']]=path
        ledger.append(dict(request=asdict(req),obligations=[],cached=False,reason=acq.reason,
            outcome=acq.outcome,artifact=asdict(acq.artifact) if acq.artifact else None,observation=None))
        by_url[url]=ref
        return ref
    # Share the front of the queue with dated obligations. A long Sky directory
    # must not consume the entire season window before the first other origin.
    if source.get('sky_jobs'):
        for child in prior.get('calendar_children',[]):
            if request_due(previous.get(child['url']),time.time()):
                fetch(child['url'])
                break
        for item in source.get('sheets',[]):
            if item.get('day') and request_due(previous.get(item['url']),time.time()):
                fetch(item['url'])
                break
        from ops.cloud.historical_sky_replay import discover
        def sky_body(token):
            path=locate(token)
            if not path or not path.resolve().is_relative_to(root.resolve()) or sha(path)!=token:
                raise ValueError('SKY_DISCOVERY_DIGEST')
            return path.read_bytes()
        discover(source['sky_jobs'],lambda url:fetch(url,True),sky_body)
    # Share the same transport cap. Reuse all saved captures even after the cap.
    for url in source.get('discovery',[])[:1]:fetch(url)
    from ops.cloud.historical_national import children
    known={v['url'] for v in source.get('sheets',[])}
    for hub in source.get('national',{}).get('hubs',[]):
        ref=fetch(hub['url'])
        if not ref or not ref.get('sha256'):continue
        path=locate(ref['sha256'])
        if not path or sha(path)!=ref['sha256']:raise ValueError('HUB_DIGEST')
        try:leads=children(hub,path.read_bytes())
        except (UnicodeError,ValueError):continue
        for child in leads:
            if child['url'] not in known:
                source.setdefault('sheets',[]).append(child)
                known.add(child['url'])
    for item in source.get('fixtures',[]):
        if item['provider']!='FotMob':raise ValueError('SOURCE_PROVIDER_CONFLICT')
        refs={role:fetch(item[role]) for role in ('result','clock')}
        if all(v and v.get('sha256') for v in refs.values()):selected[item['native']]=refs
    indexed_pairs(source,selected,work)
    # First consume dated reports that can close multiple roster obligations.
    for item in source.get('sheets',[]):
        if item.get('day'):fetch(item['url'])
    for url in source.get('club_profiles',[]):fetch(url)
    # A cooling-down child must not occupy a slot ahead of a ready source.
    due = dict.fromkeys(d['url'] for d in prior.get('calendar_children', [])
                        if d['url'] not in by_url and request_due(previous.get(d['url']),time.time()))
    discovery=source.get('discovery',[])[1:]
    front=review_order(due,discovery,by_url,previous,time.time())
    for url in front:fetch(url)
    for url in discovery:
        if url not in front:fetch(url)
    for url in source.get('single_finals',[]):
        fetch(url)
    for item in source.get('sheets',[]):
        ref=fetch(item['url'])
        if not ref or not ref.get('sha256'):continue
        if '/SuperCup/' in item['url'] or '/UCL/' in item['url']:continue
        try:
            from pypdf import PdfReader
            from pypdf.errors import PdfReadError
        except ImportError:
            report.append(dict(date=item['day'],status='PDF_ADAPTER_REQUIRED',source=ref))
            continue
        path=locate(ref['sha256'])
        if not path or sha(path)!=ref['sha256']:raise ValueError('NATIONAL_REPORT_CHANGED')
        try:
            doc=PdfReader(io.BytesIO(path.read_bytes()),strict=True)
            page=' '.join(doc.pages[0].extract_text().split())
            day=datetime.fromisoformat(item['day']).strftime('%d %B %Y')
            verified='Full Time Report' in page and (day in page or day.lstrip('0') in page)
            selection={}
            if verified:
                from ops.cloud.historical_uefa_sheet import panels,parse
                cells=panels(doc)
                try: selection=parse(cells)
                except (ValueError,IndexError,KeyError) as exc:selection=dict(status=str(exc))
                selection['panels']=cells
            report.append(dict(date=item['day'],status='REPORT_DATE_VERIFIED' if verified else 'REPORT_DATE_UNPROVEN',
                               pages=len(doc.pages),source=ref,text_fingerprint=digest(page),selection=selection))
        except (ValueError,PdfReadError,IndexError,KeyError):
            report.append(dict(status='UNREADABLE_REPORT',source=ref))
    for url in due:
        if url not in by_url:fetch(url)
    if expand:
        # One pass over newly proven gaps only. Keep the original transport,
        # deadline, byte ceiling, retry ledger and routine reservations.
        for child in expand(by_url,locate):
            url=child['url']
            if url not in by_url and url not in deferred and request_due(previous.get(url),time.time()):
                fetch(url)
    return selected,dict(by_url=by_url,reports=report,deferred=deferred)


def final_day(ref,body,year):
    """A single final, date and edition are attested on the competition's own domain."""
    if approved_url(ref['url'])!='www.uefa.com' or not urlsplit(ref['url']).path.startswith('/newsfiles/SuperCup/'+str(year)+'/'):
        raise ValueError('UNVERIFIED_FINAL')
    path=body(ref['sha256'])
    if not path or sha(path)!=ref['sha256']:raise ValueError('FINAL_PROOF_CHANGED')
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    try:
        text=' '.join(PdfReader(io.BytesIO(path.read_bytes())).pages[0].extract_text().split())
    except (PdfReadError,IndexError,KeyError) as e:raise ValueError('NO_FINAL_REPORT') from e
    dates=re.findall(r'Final\s*[-–]\s*(\w+ \d{1,2} \w+ \d{4})',text)
    if 'Full Time Report' not in text or len(dates)!=1:raise ValueError('UNPROVEN_FINAL_DATE')
    when=datetime.strptime(dates[0],'%A %d %B %Y')
    if when.year!=year or when.strftime('%A')!=dates[0].split()[0]:raise ValueError('WRONG_FINAL_EDITION')
    return when.date().isoformat()


def shield_day(ref,body,year):
    if approved_url(ref['url'])!='www.thefa.com' or '/news/'+str(year)+'/' not in ref['url']:
        raise ValueError('FINAL_ORIGIN')
    path=body(ref['sha256'])
    if not path or sha(path)!=ref['sha256']:raise ValueError('FINAL_DIGEST')
    page=normalized(path.read_bytes())
    if str(year)+' fa community shield' not in page or 'wembley' not in page:
        raise ValueError('FINAL_EDITION')
    matches=re.findall(r'\b(saturday|sunday) (\d{1,2} august)\b',page)
    if len(set(matches))!=1:raise ValueError('FINAL_DATES')
    day=datetime.strptime(matches[0][1]+' '+str(year),'%d %B %Y')
    if day.strftime('%A').lower()!=matches[0][0]:raise ValueError('FINAL_WEEKDAY')
    return day.date().isoformat()
