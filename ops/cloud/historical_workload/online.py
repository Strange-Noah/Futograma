"""One material plan for the current committed questions; no scoring by unit readiness."""
import hashlib
import json
import re
import time
from collections import Counter, defaultdict
from datetime import datetime,timezone
from urllib.parse import urlsplit,parse_qsl

from ..historical_squad_material import SKY
from ..historical_local_state import save,read,safe
from squad_pipeline.international_store import digest
from .identity import madrid,team

FM='https://www.fotmob.com/'
DETAIL=re.compile(r'https://www\.11v11\.com/matches/[a-z0-9-]+-v-[a-z0-9-]+-\d\d-[a-z]+-20(?:24|25|26)-[1-9]\d*/')
PROFILE=re.compile(r'https://www\.fotmob\.com/players/([1-9]\d*)')
MATCH=re.compile(r'https://www\.fotmob\.com/match/([1-9]\d*)')


def resource(url):
    from .demand import directory_type
    if re.fullmatch(r'https://www\.11v11\.com/players/[a-z0-9]+(?:-[a-z0-9]+)*-[1-9]\d*/',url):
        return 'caps'
    directory=directory_type(url)
    if directory:return directory
    for name,pattern in [('report',MATCH),('profile',PROFILE),('sky',SKY),('eleven',DETAIL)]:
        if pattern.fullmatch(url):return name
    if not re.fullmatch(r'https://pub\.fotmob\.com/prod/db/api/player/[1-9]\d*/matches\?[a-zA-Z0-9=&]+',url):return
    pairs=parse_qsl(urlsplit(url).query,keep_blank_values=True)
    q=dict(pairs)
    if (len(pairs)==3 and q.get('leagueId')==q.get('teamId')=='' and
            re.fullmatch('[1-9][0-9]{9}',q.get('before','')) and int(q['before'])>=1719792000):
        return 'cursor'


def key(url):
    kind=resource(url)
    if kind=='cursor':
        return 'cursor:'+urlsplit(url).path.split('/')[-2]+':'+dict(parse_qsl(urlsplit(url).query))['before']
    if kind in ('eleven','caps'):return kind+':'+url.rstrip('/').rsplit('-',1)[-1]
    if kind=='competition':return kind+':'+url.split('/')[4]+':'+url.split('=')[-1]
    if kind=='team':return kind+':'+url.split('/')[4]
    if kind=='directory':return kind+':'+url.split('/')[4]+':'+url.split('/')[-2]
    if kind=='official':return kind+':'+urlsplit(url).netloc+':'+url.split('/')[-1]
    if kind:return kind+':'+url.split('/')[-1]


def migrate(ledger,folder,task,before,denied,proof):
    """Keep all material history across task changes, start a separate credit book."""
    if ledger.get('task')==task:return
    if ledger.get('task'):
        ledger.setdefault('books',{})[ledger['task']]={
            k:json.loads(json.dumps(ledger[k])) for k in ('baseline','credited','changes','origin','yields','runs','outcomes','inheritance') if k in ledger}
    logs=ledger.setdefault('history',{})
    for k,r in ledger.get('attempts',{}).items():
        if k in logs:continue
        path=folder/'network'/r['run']/'source-budget.json'
        log=read(path)['log'] if path.is_file() else []
        hit=next((z for z in log if z['url']==r.get('actual',r['url'])),{})
        temp=bool(hit.get('error') or (hit.get('status') or 0)>=500)
        logs[k]=[dict(r,number=1,dependency=digest(r['questions']),version=k,
            retry=hit.get('time',0)+900 if temp and hit.get('time') else None,
            error=hit.get('error'),cost=[int(bool(hit)),hit.get('end',0)-hit.get('time',0)])]
    ledger['blocked']=sorted(set(ledger.get('blocked',[]))|{
        'pub.fotmob.com' for a in logs.values() for r in a
        if r['status']=='ROBOTS_DISALLOWED' and r['route']=='cursor'})
    ledger['inheritance']=proof
    ledger.update(task=task,paid_before=sorted(denied),baseline=before,credited={},changes=[],origin={})


def eligibility(item,ledger,now):
    k=item['key']
    if urlsplit(item['url']).netloc in ledger.get('blocked',[]):return 'RESTRICTED'
    prior=ledger.get('history',{}).get(k,[])
    if not prior:return 'OPEN'
    last=prior[-1]
    if last['status'] in ('HOST_LIMIT','CHALLENGE','ROBOTS_DISALLOWED','ROBOTS_UNAVAILABLE'):return 'RESTRICTED'
    if last['version']!=item['version']:return 'NEW_VERSION'
    if last['status']=='CAPTURED':
        return 'LOCAL' if last['dependency']!=item['dependency'] else 'USED'
    if last.get('retry'):
        if sum(1 for x in prior if x['version']==item['version'])>=2:return 'EXHAUSTED'
        return 'RETRY' if now>=last['retry'] else 'BACKOFF'
    if last['dependency']!=item['dependency'] and last.get('code') not in (404,410):return 'DEPENDENCY'
    return 'HELD'


MAX_PROBES=6
DISPATCHABLE=('OPEN','RETRY','DEPENDENCY','NEW_VERSION')


def choose(items,limit,requests=60,seconds=500):
    """Convert actionable evidence first, then alternate gaps and wider discovery."""
    selected=[];covered=set();hosts=set();picked=set()
    lanes=Counter();channels=Counter();surveyed=set()
    sampled_absence=False
    reports=Counter()
    def group_for(row,k):
        side=row['targets'][k].get('evidence',{}).get('side')
        pid=row.get('people',{}).get(k)
        return ('side',side) if side else ('person',pid) if pid else None
    while len(selected)<limit and min(requests,seconds)>0:
        best=None
        for item in items:
            probe=item.get('explore',False)
            if probe and sum(lanes.values())>=MAX_PROBES:continue
            if item['key'] in picked or item['state'] not in DISPATCHABLE:continue
            host=urlsplit(item['url']).netloc
            calls,delay=item['cost']
            if host not in hosts:calls+=1;delay+=item.get('rules_seconds',4)
            if calls>requests or delay>seconds or calls<=0 or delay<=0:continue
            bridges={g['target'] for g in item.get('backtrack',())}
            remaining={k for k,t in item['targets'].items() if k not in covered
                       and (probe or k in bridges or (t['minutes']>0 and t['probability']>0))}
            if not remaining:continue
            first=any(item['targets'][k]['primary'] for k in remaining)
            lane=None
            expected=None
            if probe:
                # Neither candidate count nor a speculative conversion rate can
                # crowd out a known gap. Rotate source families within each lane.
                fresh=remaining.difference(item.get('deferred',()))
                focused=bool((fresh or remaining).intersection(item.get('focus',()) or item.get('older',())))
                lane='gap' if focused else 'discovery'
                group=channel(item)
                # Within broad discovery prefer a demonstrated calendar hole
                # and spread personal probes across teams before repeating one.
                side=team(item.get('subject',''))
                repeat=not focused and group=='caps' and side and side in surveyed
                hole=group=='directory' and any(k.startswith('calendar:') for k in (fresh or remaining))
                transit=bool(bridges & fresh)
                rank=(1 if transit else 4,not fresh,lanes[lane],not focused,not hole,bool(repeat),channels[lane,group],
                      group!='directory',not first,
                      item.get('basis',{}).get('calls',0),calls,item['key'])
            else:
                calendar=item['route'] in ('directory','team','competition','official','caps')
                value=sum(item['targets'][k]['minutes']*item['targets'][k]['probability']
                          for k in sorted(remaining))
                expected=round(value,4)
                # A second XI solely for names absent from a substantial
                # lineup is a fallback sample. Re-evaluate after each pick.
                absence=not calendar and all(item['targets'][k].get('unseen') for k in remaining)
                if absence and sampled_absence:continue
                focused=bool(remaining.intersection(item.get('focus',())))
                # Recompute from uncovered beneficiaries. A weak team-only
                # link cannot borrow priority from an already served player.
                proof=[item['targets'][k].get('evidence',{}) for k in remaining
                       if not item['targets'][k].get('unseen')]
                direct=any(r.get('direct') for r in proof)
                supported=any(r.get('teammate') or r.get('same_competition') for r in proof)
                repeats=min((reports[group_for(item,k)] for k in remaining
                             if not item['targets'][k].get('unseen')),default=0)
                dry=bool(proof) and all(r.get('prior_misses',0)>=2 for r in proof)
                if absence:tier=6
                elif calendar:tier=3
                elif focused:tier=0 if remaining.intersection(item['focus'])-bridges else 1
                elif direct:tier=1
                elif not supported and (repeats or dry):tier=5
                else:tier=2
                rank=(tier,False,-value,not first,calls,item['key'])
                if tier in (2,5):
                    rank=(tier,bool(repeats or dry),not supported,repeats,-value,not first,calls,item['key'])
            if best is None or rank<best[0]:
                best=rank,item,host,calls,delay,remaining,lane,expected
        if not best:break
        rank,item,host,calls,delay,targets,lane,expected=best
        if rank[0]==6:sampled_absence=True
        if item['route']=='report':
            reports.update({group for k in targets if (group:=group_for(item,k))})
        if lane:
            lanes[lane]+=1
            if item['route'] in ('caps','directory'):surveyed.add(team(item.get('subject','')))
            channels[lane,channel(item)]+=1
        marginal=sorted(targets)
        selected.append(dict(item,reserved=[calls,delay],expected=expected,lane=lane,marginal=marginal))
        covered.update(targets);hosts.add(host);picked.add(item['key'])
        requests-=calls;seconds-=delay
    return selected


def dry_windows(ledger):
    """Only complete observed network windows count. Offline processing is not a miss."""
    dates = {}
    for history in ledger.get('history', {}).values():
        for row in history:
            if row.get('at') and row.get('run'):
                run = row['run']
                dates[run] = max(dates.get(run, ''), row['at'])
    dry = []
    for run in sorted(dates, key=lambda k: (dates[k], k), reverse=True):
        data = ledger.get('runs', {}).get(run, {})
        if (data.get('first') != 0 or not data.get('requests')
                or set(data.get('statuses', {})) != {'CAPTURED'}):
            break
        dry.append(run)
    return dry


def search_class(item):
    if item.get('focus') or item.get('backtrack') or item['state'] in ('RETRY','NEW_VERSION','DEPENDENCY'):
        return 'DIRECTED'
    fresh = set(item['targets']).difference(item.get('deferred', ()))
    if any(q.startswith('management:') for q in item.get('questions', ())):
        return 'DIRECTED'
    # Fresh calendar directions can pay off a batch later. Keep them and
    # player probes tied to a concrete fixture, even after several dry batches.
    if item.get('explore') and fresh and (
            item['route'] in ('directory','official','competition','team') or
            any(not k.startswith('scope:') for k in fresh)):
        return 'FOLLOW_THROUGH'
    targets = list(item['targets'].values())
    if any(t.get('verification') or t.get('evidence',{}).get('direct') for t in targets):
        return 'DIRECTED'
    if targets and all(t.get('unseen') for t in targets):
        return 'ABSENCE_CHECK'
    if item.get('explore') or (targets and all(t.get('covered_elsewhere') for t in targets)):
        return 'DISCOVERY'
    return 'FOLLOW_THROUGH'


def control(items, ledger):
    """Do not convert a low-yield stop into a negative football fact."""
    dry = dry_windows(ledger)
    active = [m for m in items if m['state'] in DISPATCHABLE]
    groups = Counter(search_class(m) for m in active)
    dry_routes = defaultdict(set)
    for history in ledger.get('history', {}).values():
        for row in history:
            if row.get('run') in dry:
                dry_routes[row['route']].add(row['run'])
    hold = sorted(m['key'] for m in active if len(dry) >= 2 and
                  search_class(m) in ('DISCOVERY','ABSENCE_CHECK') and
                  (len(dry_routes[m['route']]) >= 2 or
                   set(m['targets']).issubset(m.get('deferred', ()))))
    eligible = [m for m in active if m['key'] not in hold]
    action = ('CONTINUE' if choose(eligible, 12) else
              'CHANGE_EVIDENCE' if hold else 'NO_FEASIBLE_ROUTE')
    return dict(action=action, classes=dict(groups), dry=dry, held=hold,
                reopen='NEW_DIRECTION_OR_SOURCE_VERSION_OR_PRODUCTIVE_WINDOW')


def planned(plan, ledger, limit):
    # Recompute on legacy checkpoints too. The broker and receipt verifier share this gate.
    policy = control(plan['items'], ledger)
    hold = set(policy['held'])
    return choose([x for x in plan['items'] if x['key'] not in hold], limit)


def receive(folder,ledger,receipt,plan):
    if receipt['run'] in ledger.get('runs',{}):raise ValueError('DUPLICATE_RECEIPT')
    if receipt.get('origin')!=digest(plan) or not 1<=receipt['limit']<=12:raise ValueError('PLAN_CHANGED')
    chosen=planned(plan,ledger,receipt['limit'])
    if chosen!=receipt['plan']:raise ValueError('UNPLANNED_SELECTION')
    allowed={x['key']:x for x in chosen}
    seen=ledger.setdefault('attempts',{})
    wire={x['url']:x for x in receipt['wire']}
    from ..historical_feed import redirect
    permitted={'https://'+urlsplit(x['url']).netloc+'/robots.txt' for x in chosen}
    for row in chosen:permitted.add(row['url'])
    for row in receipt['records']:
        actual=row.get('actual')
        if not actual or actual==row['url']:continue
        if redirect(row['url'],actual)!=actual or wire.get(row['url'],{}).get('status') not in (301,302,303,307,308):
            raise ValueError('UNBOUND_REDIRECT')
        permitted.add(actual)
    if len(wire)!=len(receipt['wire']) or set(wire)-permitted:raise ValueError('UNPLANNED_WIRE')
    for item in receipt['records']:
        ident=key(item['url'])
        batch=ledger['history'].get(ident,[])
        if (ident not in allowed or not all(item.get(k)==v for k,v in allowed.pop(ident).items())
                or item['number']!=len(batch)+1 or not item['questions']):raise ValueError('STALE_REQUEST')
        obs=wire.get(item.get('actual',item['url']),{})
        if item['status']=='CAPTURED':
            if obs.get('status')!=200 or obs['sha256']!=item['sha256']:raise ValueError('NO_WIRE')
            path=safe(folder,folder/'network'/receipt['run']/'wire'/item['sha256'])
            if hashlib.sha256(path.read_bytes()).hexdigest()!=item['sha256']:raise ValueError('WIRE_DIGEST')
        temporary=obs.get('error') or obs.get('status') in (408,500,502,503,504)
        costs=[z for z in receipt['wire'] if z['url'] in (item['url'],item.get('actual'))]
        r=dict(item,run=receipt['run'],retry=obs['time']+900*item['number'] if temporary else None,
               error=obs.get('error'),reserved_cost=item['cost'],
               cost=[len(costs),round(sum(z.get('end',z['time'])-z['time'] for z in costs),3)],
               at=datetime.fromtimestamp(obs.get('end',0),timezone.utc).isoformat())
        ledger['history'].setdefault(ident,[]).append(r);seen[ident]=r
    ledger['blocked']=sorted(set(ledger.get('blocked',[]))|set(receipt['blocked']))


def overlay(folder,inp,state):
    from squad_pipeline.cloud.quality import sha
    if not state:return inp
    bodies=dict(inp['bodies']);captures=dict(inp['captures'])
    profiles=dict(inp['inventory']['profiles'])
    calendars=dict(inp['inventory'].get('catalogues',{}))
    links={}
    for r in state.get('attempts',{}).values():
        if r['status']!='CAPTURED':continue
        url,t=r['url'],r['sha256']
        path=safe(folder,folder/(t+'.response'))
        if not path.exists():
            origin=safe(folder,folder/'network'/r['run']/'wire'/t)
            raw=origin.read_bytes()
            if hashlib.sha256(raw).hexdigest()!=t:raise ValueError('WIRE_DIGEST')
            tmp=path.with_suffix('.new')
            tmp.write_bytes(raw);tmp.replace(path)
        if sha(path)!=t:raise ValueError('RESPONSE_CHANGED')
        dst=bodies if resource(url)=='eleven' else captures
        if resource(url) in ('team','official','directory','competition','caps'):
            links[url]=dict(r)
        if resource(url)=='competition':
            calendars[t]=dict(content_sha256=t,request=dict(url=url,
                expected_ids=dict(competition=url.split('/')[4]),context=dict(season=url.split('=')[-1])))
        dst[url]=t
        if resource(url) in ('profile','cursor'):
            profiles[url]=[r['at'],{},r['player'],t]
    return dict(inp,bodies=bodies,captures=captures,directory_sources=links,inventory=dict(inp['inventory'],profiles=profiles,catalogues=calendars))


def person_key(info,p,domain,m):
    g=info.get((domain,m),{})
    from .physical import event,stable
    identity=g.get('anchor') or (stable(event(domain,g)) if g.get('sides') else m)
    return digest([str(p),domain,identity])


class PersonKeys:
    """One resolver for the view, the one-time restatement and subsequent handoffs."""
    def __init__(self, info, aliases, players):
        self.info = info
        self.aliases = aliases
        self.players = players
        self.identities = {}

    @classmethod
    def context(cls, db, inp, views):
        from .view import occurrence_context, physical_keys, club_keys
        info, squads = occurrence_context(db, inp['snapshots'])
        return cls(info, {'C':club_keys(info,squads), 'N':physical_keys(info)},
                   {str(p) for group in views.values() for p in group})

    def key(self, p, t, m):
        if (type(p) not in (str, int) or not str(p).strip() or t not in ('C','N')
                or not isinstance(m, str) or not m):
            raise ValueError('INVALID_PERSON_GAME')
        # attach() projects registered redirects onto the relevant domain only.
        visited = set()
        while True:
            if (t,m) not in self.info or m in visited:
                raise ValueError('UNRESOLVED_PERSON_GAME')
            visited.add(m)
            targets = {v for v in (self.info[t,m].get('representative'),
                                   self.aliases[t].get(m)) if v is not None}
            if not targets:
                break
            if len(targets) != 1:
                raise ValueError('AMBIGUOUS_PERSON_GAME')
            m = targets.pop()
        k = person_key(self.info, p, t, m)
        if self.identities.setdefault(k, (t,m)) != (t,m):
            raise ValueError('AMBIGUOUS_PERSON_GAME')
        return k

    def normalize(self, entries, remap, known):
        if not isinstance(entries, list):
            raise ValueError('INVALID_HISTORY')
        result = []
        for row in entries:
            if isinstance(row, list) and len(row) == 3:
                if str(row[0]) not in self.players:
                    raise ValueError('UNKNOWN_HISTORICAL_PLAYER')
                k = self.key(*row)
            elif isinstance(row, str) and re.fullmatch('[a-f0-9]{64}', row):
                k = remap.get(row, row)
                if not isinstance(k, str) or not re.fullmatch('[a-f0-9]{64}', k) or k not in known:
                    raise ValueError('UNKNOWN_HISTORY_KEY')
                if (k != row and row in known) or remap.get(k, k) != k:
                    raise ValueError('AMBIGUOUS_HISTORY_KEY')
            else:
                raise ValueError('INVALID_HISTORY_KEY')
            result.append(k)
        return result


def inherit(ledger, folder, task, before, legacy, keys, remap):
    """Validate all old inputs before archiving. Withdrawals retain their first-use claim."""
    if ledger.get('task') == task:
        return
    old = ledger.get('task')
    if old in ledger.get('books', {}) or task in ledger.get('books', {}):
        raise ValueError('ARCHIVED_TASK')
    known = set(before) | set(remap.values())
    # An absent or withdrawn player-game may survive only in a historical book.
    for book in [ledger, *ledger.get('books', {}).values()]:
        known.update(remap.get(k,k) for k in book.get('baseline', {}))
        known.update(remap.get(k,k) for k in book.get('credited', {}))
        for change in book.get('changes', []):
            known.update(remap.get(r[0],r[0]) for r in change['rows'])
    def normalized(rows):
        return keys.normalize(rows, remap, known)
    history = normalized(legacy)
    denied = set(history) | set(normalized(ledger.get('paid_before', [])))
    denied.update(normalized(list(ledger.get('origin', {}))))
    for k, row in ledger.get('credited', {}).items():
        ident, = normalized([k])
        if keys.key(row[1], row[3], row[4]) != ident:
            raise ValueError('CREDIT_BINDING')
        denied.add(ident)
    denied.update(k for k,v in before.items() if v[5] is not None)
    proof = dict(previous=old, source=digest(legacy), normalized=digest(history),
                 count=len(history), distinct=len(set(history)), remap=digest(remap),
                 baseline=digest(before), excluded=digest(sorted(denied)))
    migrate(ledger, folder, task, before, denied, proof)


def restate(db,ledger,legacy,registry,keys):
    from .engine import persist
    key = keys.key
    def recode(row):
        u,p,day,t,m,n,r=row
        return key(p,t,m),[u,p,day,t,registry['links'].get(m,m),n,r]
    def convert(data):
        rows={}
        for k,r in data.items():
            dest,value=recode(r)
            if trans.setdefault(k,dest)!=dest:raise ValueError("AMBIGUOUS_REMAP")
            if dest not in rows or r[4]==value[4]:rows[dest]=value
        return rows
    trans={}
    baseline=convert(ledger.get('baseline',{}))
    earned=convert(ledger.get('credited',{}))
    changes=[]
    raw={k:ledger.get(k,{}) for k in ('runs','origin','yields','outcomes')}
    runs={k:dict(x) for k,x in ledger.get('runs',{}).items()}
    active=dict(baseline)
    removed=[]
    total=0
    for batch in ledger.get('changes',[]):
        rows=[]
        run=runs.get(batch['run'],{})
        for old,category,a,b in batch['rows']:
            new,_=recode(a or b)
            if trans.setdefault(old,new)!=new:raise ValueError("AMBIGUOUS_REMAP")
            if (a or b)[4] in registry['links'] and new in active:
                removed.append([batch['run'],old,new,a,b])
                continue
            before=active.pop(new,None)
            after=recode(b)[1] if b else None
            if after:active[new]=after
            if before!=after:rows.append([new,category,before,after])
        changes.append(dict(run=batch['run'],rows=rows))
        fresh=[r for k,c,l,r in rows if c in ('first','fill') and r]
        lost=[l for k,c,l,r in rows if c=='withdrawal' and l]
        gain=sum(x[5] for x in fresh)
        total+=gain-sum(x[5] for x in lost)
        run.update(first=gain,direct=sum(r[5] for r in fresh if any(
            trans.get(k)==recode(r)[0] and x.get('kind')=='wire' for k,x in raw['origin'].items())),
            added=fresh,lost=lost,total=total,net=sum(((b and b[5]) or 0)-((a and a[5]) or 0) for _,_,a,b in rows))
    known=set(trans.values())
    paid=set(keys.normalize(ledger.get('paid_before',[]),trans,known))
    paid.update(keys.normalize(legacy,trans,known))
    credit={k:r for k,r in earned.items() if k not in paid and k in active}
    origins={trans.get(k,k):z for k,z in raw['origin'].items() if trans.get(k,k) not in paid}
    stats={k:dict(v) for k,v in raw['yields'].items()}
    outcomes=dict(raw['outcomes'])
    for record in ledger.get('attempts',{}).values():
        route=record['route']
        if route not in stats:continue
        value=sum(r[5] for k,r in credit.items() if origins.get(k,{}).get('sources',[])[:1]==[record.get('sha256')])
        for k in record.get('marginal',[]):
            if 'dependency' in record:
                loc=digest([route,trans.get(k,k),record['dependency']])
                outcomes[loc]=dict(dry=0 if value or trans.get(k) in credit else 1)
    persist(db,'event-restatement',dict(original=raw,remap=trans,removed=removed))
    ledger.update(baseline=baseline,credited=credit,changes=changes,origin=origins,runs=runs,
                  paid_before=sorted(paid),yields=stats,outcomes=outcomes)
    ledger['profile_parents']={trans.get(k,k):v for k,v in ledger.get('profile_parents',{}).items()}
    route_yield(ledger,capture_owners(ledger))
    return sorted(paid)


def union(db,inp,views,*,keys=None):
    keys = keys or PersonKeys.context(db,inp,views)
    info = keys.info
    result={}
    for u,group in views.items():
        for p,x in group.items():
            for day,domain,m,minutes,role in x['included']:
                ident=keys.key(p,domain,m)
                representative=info.get((domain,m),{}).get('representative')
                if ident in result:
                    if representative:continue
                    if not info.get((domain,result[ident][4]),{}).get('representative'):
                        raise ValueError('DUPLICATE_PLAYER_GAME')
                result[ident]=[u,p,day,domain,m,minutes,role]
    return result


def channel(item):
    """Keep the wire protocol unchanged, even for older attempts."""
    if item.get('explore'):
        if item['route']=='directory':
            return 'directory' if any(k.startswith('calendar:') for k in item.get('targets',())) else 'opponent'
        if item['route']=='team':return 'national-team'
    return item['route']


def capture_owners(ledger):
    return {r['sha256']:r for r in ledger.get('attempts',{}).values() if r.get('status')=='CAPTURED'}


def profile_parents(spells,after,owners):
    """The current dated projection is the proof, not a shared target or a player name."""
    links=defaultdict(set)
    for spell,refs in spells:
        if not isinstance(refs,(list,tuple)) or len(refs) not in (3,4):continue
        club,p,start,end,token,*_=spell
        profile=owners.get(token,{})
        if profile.get('route')!='profile' or str(profile.get('player'))!=str(p):continue
        # A second match on the profile carries the original report as a nested anchor.
        anchor=refs[3] if len(refs)==4 else refs
        if not isinstance(anchor,(tuple,list)) or len(anchor)!=3 or not isinstance(refs[0],(str,int)):continue
        parent=anchor[1]
        if not isinstance(parent,str) or owners.get(parent,{}).get('route')!='club':continue
        links[str(club),str(p),refs[0]].add((start,end,token,parent))
    result={}
    for k,(unit,p,day,domain,match,n,role) in after.items():
        if domain!='C' or not n:continue
        candidates={(t,h) for a,b,t,h in links.get((unit.split(':')[0],str(p),match),()) if a<=day<b}
        if len(candidates)==1:
            t,h=candidates.pop()
            result[k]=dict(profile=t,report=h)
    return result


def contributions(ledger,owners):
    """Exactly one direct source and at most one upstream URL per credited person-game."""
    seen=set()
    for book in [ledger,*ledger.get('books',{}).values()]:
        for key,row in book.get('credited',{}).items():
            if key in seen:continue
            tokens=book.get('origin',{}).get(key,{}).get('sources',())
            token=next((t for t in tokens if t in owners),None)
            if token is None:continue
            seen.add(key)
            source=owners[token]
            parent=source.get('directory')
            link=ledger.get('profile_parents',{}).get(key)
            if link and link['profile']==token:
                parent=owners.get(link['report'],{}).get('url')
            yield book,key,row,source,parent


def calendar_yields(ledger):
    """Rebuild calendar costs and realized downstream credit, including old books."""
    stats={name:dict(calls=0,seconds=0,minutes=0,downstream=0)
           for name in ('directory','opponent','caps','team','national-team')}
    attempts=ledger.get('attempts',{})
    history=ledger.get('history',{})
    owners={};parents={}
    for key in sorted(set(attempts)|set(history)):
        for item in history.get(key) or ([attempts[key]] if key in attempts else []):
            group=channel(item)
            if item.get('status')=='CAPTURED':
                owners[item['sha256']]=item
                if group in stats:parents[item['url']]=group
            if group in stats:
                calls,seconds=item.get('cost',[0,0])
                stats[group]['calls']+=calls
                stats[group]['seconds']+=seconds
    for _,_,row,_,url in contributions(ledger,owners):
        parent=parents.get(url)
        if parent:stats[parent]['downstream']+=row[5]
    return stats


def exploration_cooldown(ledger):
    """Cool only repeated low-yield probes for the same target and route.
    A verified change in its evidence, or downstream credit, reopens the question.
    """
    attempts=ledger.get('attempts',{})
    owners={x['sha256']:x for x in attempts.values() if x.get('sha256')}
    winners=set()
    for _,_,_,src,parent in contributions(ledger,owners):
        winners.update([src.get('url'),parent])
    cold=defaultdict(set)
    for item in attempts.values():
        if not item.get('explore') or item.get('status')!='CAPTURED' or item['url'] in winners:continue
        for k in item.get('marginal',()):
            version=item.get('target_versions',{}).get(k)
            if version:cold[item['route'],k,version].add(item['url'])
    return {k for k,urls in cold.items() if len(urls)>=2}


def discovered_yield(stats):
    # Shrink towards a neutral prior. Track indirect credit outside the minute book.
    calls=stats.get('calls',0)
    if not calls:return 1.0
    earned=stats.get('minutes',0)+stats.get('downstream',0)
    return max(.25,min(2.,(earned+80)/(10*calls+80)))


def route_yield(ledger,owners):
    by_url={r['url']:r['route'] for r in owners.values() if 'url' in r}
    for book in [ledger,*ledger.get('books',{}).values()]:
        for stats in book.get('yields',{}).values():
            stats.update(minutes=0,downstream=0)
    for book,_,value,source,parent in contributions(ledger,owners):
        route=source['route']
        upstream=by_url.get(parent)
        stats=book.get('yields',{})
        if route in stats:stats[route]['minutes']+=value[5]
        if upstream and upstream!=route and upstream in stats:
            stats[upstream]['downstream']+=value[5]
    for task,book in ledger.get('books',{}).items():
        if not book.get('yields'):continue
        book['runs']={k:v for k,v in book.get('runs',{}).items() if k.startswith(task+'-')}
        for route,stats in book['yields'].items():
            if route in ledger.get('yields',{}):
                for field in ('minutes','downstream'):
                    ledger['yields'][route][field]+=stats[field]


def mirror_exclusions(ledger,views,keys):
    """Carry the first-use exclusion across a scoped reversal without merging team IDs."""
    paid=set(ledger.get('paid_before',()))
    # A disputed live clock may hide a known snapshot from union().
    # Restoring that clock never earns first-use credit on a new key.
    for group in views.values():
        for p,x in group.items():
            for _,kind,mid,minutes,_ in x.get('baseline',()):
                if minutes is not None:
                    paid.add(keys.key(p,kind,mid))
    prior=paid|set(ledger.get('credited',{}))|set(ledger.get('origin',{}))
    for group in views.values():
        for p,x in group.items():
            for review in x.get('overlaps',()):
                if review['reason']!='REVERSED_ORDER':continue
                new,old=(keys.key(p,r[1],r[2]) for r in (review['retained'],review['other']))
                if old in prior and new not in prior:paid.add(new)
    ledger['paid_before']=sorted(paid)


def account(ledger,before,after,receipt,views=None,*,spells=()):
    corrected={(p,d['match']) for g in (views or {}).values() for p,x in g.items()
               for d in x['clock_review'] if d.get('reason') in ('SKY_DERIVATION_REPLACED','CONFIRMED_SUBSTITUTION')}
    denied=set(ledger.setdefault('paid_before',sorted(k for k,v in before.items()if v[5] is not None)))
    denied.update(k for k,v in after.items() if (v[1],v[4]) in corrected)
    ledger['paid_before']=sorted(denied)
    prior=ledger.get('credited',{})
    current={k:v for k,v in after.items()if k not in denied and v[5] and v[5]>0}
    fresh={k:v for k,v in current.items()if k not in prior}
    removed={k:v for k,v in prior.items()if k not in current}
    ledger['credited']=current
    ever=ledger.setdefault('origin',{})
    restored={k for k in fresh if k in ever}
    new=sum(v[5] for k,v in fresh.items() if k not in restored)
    net=sum(v[5]or 0 for v in after.values())-sum(v[5]or 0 for v in before.values())
    direct=sum(v[5] for k,v in fresh.items() if k not in restored and k in receipt.get('proofs',{}))
    groups=sorted({r['route'] for r in receipt['records']})
    group=','.join(groups) or 'local'
    wire=receipt['wire'];seconds=sum(r.get('end',r['time'])-r['time'] for r in wire)
    origin=ledger.setdefault('origin',{})
    for k,row in fresh.items():
        sources=receipt.get('proofs',{}).get(k,[])
        origin.setdefault(k,dict(run=receipt['run'],sources=sources,kind='wire' if sources else 'stock'))
    for r in receipt['records']:
        stat=ledger.setdefault('yields',{}).setdefault(r['route'],dict(calls=0,minutes=0,seconds=0))
        count,sec=ledger['attempts'][r['key']]['cost']
        stat['calls']+=count;stat['seconds']+=sec
        earned={k for k in fresh if k not in restored and r.get('sha256') in origin[k]['sources']}
        for k in r['marginal']:
            loc=digest([channel(r),k,r['dependency']])
            prior_stat=ledger.setdefault('outcomes',{}).setdefault(loc,dict(dry=0))
            hit=k in earned or any(r.get('people',{}).get(k)==fresh[z][1] for z in earned)
            prior_stat['dry']=0 if hit else prior_stat['dry']+1
    # Reconcile yield even when a prior capture pays off in a later offline transaction.
    owners=capture_owners(ledger)
    # A migrated book can predate isolation of the statistics dictionaries.
    # Reconstruct its final yield from evidence ownership, including offline
    # benefits. The planner uses all historical costs and corrected returns.
    ledger['profile_parents']=profile_parents(spells,after,owners)
    route_yield(ledger,owners)
    changes=[]
    for k in sorted(before.keys()|after.keys()):
        a,b=before.get(k),after.get(k)
        if a==b:continue
        v=a[5] if a else None;w=b[5] if b else None
        category=('withdrawal' if k in removed else 'loss' if v and w is None else
            'reinstated' if k in restored else 'fill' if k in fresh and a and v is None else 'first' if k in fresh else
            'restore' if v is None and w and k in denied else 'correction' if v!=w else 'key_or_role')
        changes.append([k,category,a,b])
    ledger.setdefault('changes',[]).append(dict(run=receipt['run'],rows=changes))
    result=dict(route=group,requests=len(wire),seconds=round(seconds,2),eligible=receipt['eligible'],
        statuses=dict(Counter(r['status']for r in receipt['records'])),added=list(fresh.values()),
        lost=list(removed.values()),first=new,direct=direct,total=sum(x[5]for x in current.values()),net=net,
        holds=receipt['holds'],receipt=digest(receipt))
    ledger.setdefault('runs',{})[receipt['run']]=result
    return result
