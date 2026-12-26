"""Shared physical comparison and independent identity evidence."""
from collections import defaultdict
from datetime import datetime
import re
from squad_pipeline.international_store import digest


def utc(value):
    from datetime import timezone
    if isinstance(value,dict):value=value.get('kickoff') or value.get('time')
    try:
        t=value if isinstance(value,datetime) else datetime.fromisoformat(value)
        if t.tzinfo:return t.astimezone(timezone.utc)
    except (ValueError,TypeError,OverflowError):
        pass


def clock_relation(a,b):
    left,right=utc(a),utc(b)
    if not left or not right:return 'UNKNOWN'
    return 'COMPATIBLE' if abs((left-right).total_seconds())<=1800 else 'OUTSIDE_WINDOW'


def nearby(a,b):
    if a.get('verified_event') and a['verified_event']==b.get('verified_event'):return True
    def day(x):
        return (utc(x) or datetime.fromisoformat(x['day'])).date()
    try:return abs((day(a)-day(b)).days)<=1
    except (KeyError,ValueError,TypeError):return True


def physical(a,b):
    """Order is significant, including at neutral venues. Time alone never joins games."""
    from .historical_workload.identity import team
    if a.get('domain')==b.get('domain')=='N':
        if any(a.get(k) and b.get(k) and a[k]!=b[k] for k in ('venue','duration')):return 'CONFLICT'
        a,b=(dict(x,teams=list(map(team,x['teams']))) if x.get('teams') else x for x in (a,b))
    if any(a.get(k)!=b.get(k) for k in ('level','domain')):
        return 'DISTINCT'
    if a.get('teams') and b.get('teams') and set(a['teams'])!=set(b['teams']):
        return 'DISTINCT'
    binding=a.get('verified_event') and a['verified_event']==b.get('verified_event')
    if not all(a.get(k) and b.get(k) for k in ('teams','level','domain','score','competition')):
        return 'INSUFFICIENT'
    if list(a['teams'])!=list(b['teams']) or a['score']!=b['score']:return 'CONFLICT'
    for field in ('edition','round','leg','fixture_number'):
        if a.get(field) and b.get(field) and a[field]!=b[field]:
            return 'CONFLICT' if binding else 'DISTINCT'
    for field in ('neutral','venue','duration','shootout','score_basis','state'):
        if None not in (a.get(field),b.get(field)) and a[field]!=b[field]:return 'CONFLICT'
    if not all(a['teams']):return 'INSUFFICIENT'
    rel=clock_relation(a,b)
    if rel!='COMPATIBLE' and not binding:
        times=[utc(a),utc(b)]
        delayed=all(times) and any(z.get('delay_minutes') and
            (times[i]-times[1-i]).total_seconds()==60*z['delay_minutes'] for i,z in enumerate((a,b)))
        if not delayed:return 'INSUFFICIENT' if rel=='UNKNOWN' else 'CONFLICT'
    def competition(x):
        from .historical_workload.identity import competition as category
        key=category(x['competition'],x.get('kickoff') or x.get('time'))
        if key in ('FIFA_WORLD_CUP_QUALIFYING:FIFA World Cup South America qualifying',
                   'OFFICIAL_COMPETITION:FIFA_WCQ_CONMEBOL'):
            return 'CONMEBOL_WCQ'
        if str(key)=='9806' or 'UEFA_NATIONS_LEAGUE' in str(key):
            return 'UEFA_NATIONS_LEAGUE'
        return key
    return 'ALIAS' if competition(a)==competition(b) else 'INSUFFICIENT'


def resolve(event,games):
    witnesses=[]
    for key,game in games.items():
        if not nearby(event,game):continue
        group=[game,*game.get('_observations',[])]
        votes={physical(event,x) for x in group}
        if votes=={'DISTINCT'}:continue
        if votes!={'ALIAS'}:return None
        witnesses.extend((key,x) for x in group)
    if witnesses:
        if any(physical(x,y)!='ALIAS' for _,x in witnesses for _,y in witnesses):return None
        key=min(k for k,_ in witnesses)
        if event is not games[key]:
            games[key].setdefault('_observations',[]).append({k:v for k,v in event.items() if k!='_observations'})
        return key
    if physical(event,event)!='ALIAS':return None
    from .historical_workload.physical import stable
    key='event:'+stable(event)
    if key in games:return None
    games[key]=dict(event)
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
