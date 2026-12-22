"""Windowed discovery and append-only isolated fact ledger shared by both domains."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
import hashlib, json, re, sqlite3
from .historical_dependencies import check,digest,sha
from .historical_workload import facts as f, view, history
from .historical_workload.collect import venue_map

FIELDS=('raw','identity','periods','coverage','calendar','parser','cursor','prior')
SCHEMA="""
CREATE TABLE IF NOT EXISTS ledger(k TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS receipts(k TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS observations(k TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS aliases(k TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS evidence(k TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS workload(k TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS windows(k TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def actions(plan,prior,*,force=False):
    for key,row in sorted(plan.items()):
        delta=[k for k in FIELDS if row[k]!=prior.get(key,{}).get(k)]
        yield key,dict(changed=delta,action='HOLD' if row.get('hold') and not row['raw'] else
            'SKIP' if not delta and not force else 'NOT_LOADED' if not row['raw'] else 'OFFLINE_REPLAY')


def physical(a,b):
    """Order is significant, including at neutral venues. Time alone never joins games."""
    if any(a.get(k)!=b.get(k) for k in ('level','domain')):
        return 'DISTINCT'
    if a.get('teams') and b.get('teams') and set(a['teams'])!=set(b['teams']):
        return 'DISTINCT'
    if not all(a.get(k) and b.get(k) for k in ('teams','kickoff','score','competition','level')):
        return 'INSUFFICIENT'
    if set(a['teams'])!=set(b['teams']):
        return 'DISTINCT'
    if a['teams']!=b['teams'] or a['score']!=b['score']:
        return 'CONFLICT'
    if a.get('neutral')!=b.get('neutral') and None not in (a.get('neutral'),b.get('neutral')):
        return 'CONFLICT'
    try:
        times=[datetime.fromisoformat(x['kickoff']) for x in (a,b)]
        if any(t.tzinfo is None for t in times):
            return 'INSUFFICIENT'
        if times[0]!=times[1]:
            return 'CONFLICT'
    except ValueError:
        return 'INSUFFICIENT'
    def competition(x):
        key=x['competition']
        if key in ('FIFA_WORLD_CUP_QUALIFYING:FIFA World Cup South America qualifying',
                   'OFFICIAL_COMPETITION:FIFA_WCQ_CONMEBOL'):
            return 'CONMEBOL_WCQ'
        if str(key)=='9806' or 'NATIONS_LEAGUE' in str(key):
            return 'UEFA_NATIONS_LEAGUE'
        return key
    return 'ALIAS' if competition(a)==competition(b) else 'INSUFFICIENT'


def resolve(event,games):
    outcomes={k:physical(event,x) for k,x in games.items() if abs(
        (datetime.fromisoformat(event['day'])-datetime.fromisoformat(x['day'])).days)<=1}
    hits=[k for k,val in outcomes.items() if val=='ALIAS']
    if hits and all(v in ('ALIAS','DISTINCT') for v in outcomes.values()):
        # Use one stable representative, retaining every original id and source observation.
        return min(hits)
    if hits or any(v!='DISTINCT' for v in outcomes.values()):
        return None
    key='event:'+digest([event[k] for k in ('domain','level','teams','kickoff','score','competition')])
    games[key]=event
    return key


def member(periods,day,team,domain):
    units={u for u,lo,hi,status in periods if lo<=day<hi and status=='FIRST_TEAM'
           and (domain=='N' or u.split(':')[0]==team)}
    return next(iter(units)) if len(units)==1 else None


def numbers(proofs):
    links=defaultdict(set)
    for p in proofs:
        key=(p['source'],p['number'],p['side'])
        if p.get('revoked'):
            links[key].add(None)
        elif p.get('proof') and p['method'] in ('CROSS_SOURCE','BIOGRAPHY','VERIFIED_ID'):
            links[key].add(p['player'])
    return links


def bind_person(links,r):
    options=links.get((r['source'],r['number'],r['side']),set())
    return next(iter(options)) if len(options)==1 and r.get('unique') else None


def decode(raw,item,token,labels,domain):
    data=f.eleven(raw)
    try:
        event=f.nt.historical_detail(raw,item,venue_map())
        event.update(domain=domain,teams=[labels[f.canon(t)] for t in item['teams']])
        issue=None
    except (ValueError,KeyError,AssertionError) as exc:
        event=None
        issue=str(exc)
    state=dict(timelines=data['tables'],duration=event and event['duration'])
    result=[]
    for side,sections in data['teams'].items():
        indices,players=f.sheet_side(state,side,sections)
        for native,entries in indices.items():
            name,group=entries[0]
            role,mins,events=players[native]
            line=next(i for i,(_,names) in enumerate(sections[group],1) if [name,native] in names)
            result.append(dict(source=item['provider'],url=item['url'],sha256=token,
                source_match=item['url'].rstrip('/').split('-')[-1],side=side,team=labels.get(f.canon(side)),
                native=native,number=native.split('-')[-1],name=name,unique=len(entries)==1,
                role=role,minutes=mins,events=events,closed=state['ledger_verified'][side],
                locator=[side,group,line],issue=issue))
    return event,result


def put(db,table,k,x):
    encoded=json.dumps(x,sort_keys=True,ensure_ascii=False)
    db.execute(f'INSERT INTO {table} VALUES(?,?) ON CONFLICT(k) DO UPDATE SET value=excluded.value '
               'WHERE value<>excluded.value',(k,encoded))


def load(db,table):
    return {k:json.loads(x) for k,x in db.execute(f'SELECT k,value FROM {table} ORDER BY k')}


def adjudicate(prior,r):
    if not r.get('match'):
        return 'MATCH_PENDING'
    if not r.get('player'):
        return 'IDENTITY_PENDING'
    if r['role'] not in ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE'):
        return 'LISTED'
    if not prior:
        return 'ADD'
    if any(prior[k]!=r[k] for k in ('role','team')):
        return 'CONFLICT'
    if prior['minutes'] is None and r['minutes'] is not None:
        return 'FILL'
    if r['minutes'] is not None and prior['minutes']!=r['minutes']:
        return 'CONFLICT'
    return 'DUPLICATE'


def windows(base,changes):
    rows=defaultdict(dict)
    for p,entries in base.items():
        for day,domain,mid,value,role in entries:
            rows[p][domain,mid]=[day,domain,mid,value,role]
    before={p:list(x.values()) for p,x in rows.items()}
    dates=defaultdict(set)
    for r in changes:
        if not r.get('unit'):
            continue
        p=r['player']
        row=[r[k] for k in ('day','domain','match','minutes','role')]
        rows[p][row[1],row[2]]=row
        dates[p].update(view.plus(row[0],i) for i in range(28))
    for p,days in dates.items():
        for day in sorted(days):
            yield p+'|'+day,dict(before=view.rolling(before.get(p,[]),day),
                after=view.rolling(list(rows[p].values()),day))


def calculate(path,plan,fetch,force=False):
    from .historical_workload import engine as e
    from .historical_workload.collect import collect,acquire_histories
    from .historical_target_audit import audit
    with closing(sqlite3.connect(path)) as db,db:
        db.executescript(SCHEMA)
        db.execute('BEGIN IMMEDIATE')
        previous=load(db,'receipts')
        order=e.recommend(discovery=(plan,previous,force))
        selected={k:row for k,row in order.items() if row['action']=='OFFLINE_REPLAY'}
        count=db.total_changes
        for key in selected:
            context=fetch(key)
            check(dependencies(context)==plan[key],'INPUT_PLAN_DRIFT')
            games=dict(context['games'])
            existing=load(db,'ledger')
            for k,row in context['prior'].items():
                if k not in existing:
                    put(db,'ledger',k,row)
            entries=collect(discovery=(context,))
            proofs=acquire_histories(discovery=(context,))
            links=f.independent_numbers(discovery=(proofs,))
            for proof in proofs:
                put(db,'evidence',digest(proof),proof)
            observations=f.replay(discovery=(context,entries,games))
            observations=history.season_index(discovery=(observations,))
            for r in observations:
                alias=r['source']+'|'+r['source_match']
                if r.get('match'):
                    put(db,'aliases',alias,dict(match=r['match'],event=games[r['match']]))
                pid=f.bound_person(discovery=(links,r))
                r['player']=pid
                k='|'.join([r.get('match') or '',pid or ''])
                ledger=load(db,'ledger') if pid else {}
                prior=ledger.get(k)
                if pid and r.get('match'):
                    aliases=[v for v in ledger.values() if v['player']==pid and v['match'] in games and
                             physical(games[r['match']],games[v['match']])=='ALIAS']
                    if aliases:
                        prior=aliases[0]
                        k=prior['match']+'|'+pid
                        r['match']=prior['match']
                outcome=f.promote(discovery=(prior,r))
                if context.get('allow') is not None and pid and pid not in context['allow']:
                    outcome='OUTSIDE_SCOPE'
                if pid and r.get('match') and len(aliases)>1:
                    outcome='CONFLICT'
                if outcome in ('ADD','FILL'):
                    r['unit']=view.person(discovery=(context['periods'].get(pid,[]),r['day'],r['team'],r['domain']))
                    r['operation']=outcome
                    put(db,'ledger',k,r)
                    if r['unit']:
                        put(db,'workload',k,r)
                r['decision']=outcome
                put(db,'observations',digest([r['sha256'],r['locator'],r['native']]),r)
            for k,w in view.views(discovery=(context['base'],load(db,'workload').values())):
                put(db,'windows',k,w)
            e.settle(discovery=(db,key,plan[key]))
        writes=db.total_changes-count
    with closing(sqlite3.connect('file:'+str(path)+'?mode=ro&immutable=1',uri=True)) as db:
        out={t:load(db,t) for t in ('aliases','observations','evidence','ledger','workload','windows')}
        check(db.execute('pragma integrity_check').fetchone()[0]=='ok','LEDGER')
    return dict(plan=order,writes=writes,digest=digest(out),audit=audit(discovery=(out,)),**out)


def dependencies(x):
    return dict(raw=sorted(x['objects']),parser=x['parser'],calendar=digest(x['calendar']),
        periods=digest(x['periods']),coverage=digest(x['games']),cursor=x.get('cursor'),
        identity=digest([x['labels'],x['proofs'],x.get('allow'),x.get('profiles')]),
        prior=digest([x['base'],x['prior'],x.get('aliases')]))


def calendar(x):
    seen=set()
    for row in x['calendar']:
        k=(row['item']['provider'],row['sha256'])
        if k in seen:
            continue
        seen.add(k)
        yield row


def replay(x,entries,games):
    rows=[]
    for sheet in entries:
        item=sheet['item']
        token=sheet['sha256']
        raw=x['objects'][token]
        check(hashlib.sha256(raw).hexdigest()==token,'SOURCE_HASH')
        event,obs=f.recover_detail(discovery=(raw,item,token,x['labels'],x['domain']))
        mid=f.scoped_occurrence(discovery=(event,games)) if event else None
        known={r['match_id'] for r in x.get('aliases',[]) if event and r['provider']==item['provider']
               and str(r['provider_match_id'])==event['native']}
        if known and any(k not in games or not mid or physical(games[mid],games[k])!='ALIAS' for k in known):
            mid=None
        for r in obs:
            r.update(match=mid,domain=x['domain'],day=event and event['day'])
            if event and r['team'] not in event['teams']:
                r['match']=None
        rows.extend(obs)
    return rows


def schedule(groups):
    return {key:dependencies(x) for key,x in groups.items()}


def apply(path,plan,fetch,force=False):
    return calculate(path,plan,fetch,force)


def recommend(plan,prior,force):
    return dict(actions(plan,prior,force=force))


def settle(db,key,item):
    put(db,'receipts',key,item)


def collect(x):
    from .historical_workload.collect import national_rows as rows
    return rows(discovery=(x,)) if x['domain']=='N' else calendar(x)


def season_index(observations):
    # Discovery precedes any review against an appearance table.
    return observations


def acquire_histories(context):
    return context['proofs']+biographies(context)


def independent_numbers(proofs):
    return f.reconcile_numbers(discovery=(proofs,))


def bound_person(links,row):
    return f.bind(discovery=(links,row))


def scoped_occurrence(event,games):
    return view.occurrence_context(discovery=(event,games))


def views(base,changes):
    return view.destinations(discovery=(base,changes))


def audit(out):
    from .historical_workload import engine
    return engine.delta(discovery=(out,))


def delta(out):
    return dict(decisions=dict(Counter(r['decision'] for r in out['observations'].values())),
        facts=sum('operation' in r for r in out['ledger'].values()),loads=len(out['workload']),
        minutes=sum(r['minutes'] or 0 for r in out['workload'].values()),
        unknown=sum(r['minutes'] is None for r in out['workload'].values()))


occurrence_context=resolve
separate_overlaps=physical
reconcile_numbers=numbers
bind=bind_person
person=member
promote=adjudicate
destinations=windows
national_rows=calendar
recover_detail=decode
sky_rows=f.unpack_sky


def biographies(context):
    import unicodedata
    def normal(name):
        return ''.join(ch for ch in unicodedata.normalize('NFKD',name.casefold()) if ch.isalnum())
    profiles=context.get('profiles',[])
    out=[]
    for a in profiles:
        if a['provider']!='FotMob':
            continue
        try:
            data=f.next_data(context['objects'][a['sha256']].decode())['data']
            dob=(data.get('birthDate') or {}).get('utcTime','')[:10]
            if str(data['id'])!=a['number'] or not dob or data.get('isCoach') or data.get('gender')!='male':
                continue
            date=datetime.fromisoformat(dob)
        except (ValueError,KeyError):
            continue
        for b in profiles:
            if b['provider']!='11v11' or normal(b['name'])!=normal(data['name']):
                continue
            raw=context['objects'][b['sha256']]
            text=f.nt.flatten(raw)
            title=re.findall(rb'(?is)<h1\b[^>]*>(.*?)</h1>',raw)
            names=[f.nt.flatten(t) for t in title] or [f.nt.flatten(t) for t in
                re.findall(rb'(?is)<title[^>]*>(.*?)</title>',raw)]
            if not any(normal(b['name']) in normal(t) for t in names):
                continue
            born=re.search(r'(?i)\b(?:born|birth(?: date)?|date of birth|dob)\s*:?\s*(\d{1,2})(?:st|th|nd|rd)?\s+(\w+)\s+(\d{4})',text)
            if not born or (int(born[1]),born[2][:3].lower(),int(born[3]))!=(
                    date.day,date.strftime('%b').lower(),date.year):
                continue
            out.append(dict(player=a['player'],side=b['side'],source=b['provider'],number=b['number'],
                method='BIOGRAPHY',proof=[a['sha256'],b['sha256'],dob,a['link']]))
    return out
