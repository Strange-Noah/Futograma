"""Windowed discovery and append-only isolated fact ledger shared by both domains."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
import hashlib, json, re, sqlite3
from .historical_dependencies import check,digest,sha

from .historical_workload.collect import venue_map

FIELDS=('raw','identity','periods','coverage','calendar','parser','cursor','prior')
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


def biographies(context):
    from .historical_workload import facts as f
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
            history=text.split('Club history Team')[-1].split('Club stats')[0]
            matches=set()
            for row in data['careerHistory']['careerItems']['senior']['teamEntries']:
                if str(row.get('participantId'))!=a['number'] or not row.get('startDate'):
                    continue
                joined=datetime.fromisoformat(row['startDate'][:10]).strftime('%d %b %Y')
                if normal(row['team']+' '+joined) in normal(history):
                    matches.add((row['team'],joined))
            same=bool(born and (int(born[1]),born[2][:3].lower(),int(born[3]))==(
                    date.day,date.strftime('%b').lower(),date.year))
            if len(matches)<2 or not a.get('link') or str(a['link']['player_id'])!=a['player']:
                continue
            if a['link']['provider_player_id']!=a['number'] or not b['url'].rstrip('/').endswith('-'+b['number']):
                continue
            out.append(dict(player=a['player'],side=b['side'],source=b['provider'],number=b['number'],
                method='BIOGRAPHY',basis=sorted(matches),date_conflict=bool(born and not same),
                birth=[dob,born[0] if born else None],name=b['name'],locator=b['url'],
                profile=text[text.find('Date of birth'):text.find('Club history Team')][:340],proof=[a['sha256'],b['sha256'],dob,a['link']]))
    return out
