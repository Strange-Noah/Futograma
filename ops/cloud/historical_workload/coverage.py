"""Coverage evidence belongs to one side and one field. Absence is not a zero."""
from collections import defaultdict


def side_index(packets,aliases,removed):
    out=defaultdict(list)
    for token,packet in packets.items():
        if token in removed:continue
        for row in packet['output']['observations']:
            match=row.get('match')
            if not match or not row.get('team') or row.get('sha256') in removed:continue
            if row.get('outcome') in ('TEAM_LABEL','MATCH_PENDING','OUTSIDE_SCOPE','OCCURRENCE_REVIEW'):continue
            out[aliases.get(match,match),row['team']].append(row)
    return out


def player_links(index,fields):
    """Only stable original anchors. Feed rechecks the actual href before any GET."""
    from .online import resource
    candidates=defaultdict(dict)
    if fields is None:return {}
    for (_,side),rows in index.items():
        for row in rows:
            if (row.get('source')!='11v11' or not row.get('player') or not row.get('side')
                    or row.get('outcome') not in ('ADD','EXISTING','RECONCILED','FILL')
                    or not row.get('unambiguous') or row.get('sha256') not in fields.paths):continue
            url='https://www.11v11.com/'+(row.get('location') or '').strip('/')+'/'
            if resource(url)!='caps':continue
            candidates[str(row['player']),side][url]=(url,row['sha256'],row['side'])
    return {key:next(iter(by_url.values())) for key,by_url in candidates.items() if len(by_url)==1}


def needs_sheet(index,match,sides,person,view,day,kind):
    """Check the target's field before consulting either side's coverage."""
    stage=view.get('stages',{}).get(match)
    if stage in ('PLAYED','NOT_PLAYED'):return None
    if kind=='minutes' or stage=='MINUTES':return 'minutes'
    if stage in ('LISTED','APPEARANCE_REVIEW'):return 'participation'
    expected={k for k,a,b,*_ in view.get('links',()) if k in sides and a<=day and (not b or day<b)}
    if len(expected)!=1:return 'side'
    rows=index.get((match,next(iter(expected))),())
    if not rows:return 'lineup'
    if any(str(person) in {str(p) for p in r.get('candidates') or ()} and not r.get('player')
           for r in rows):return 'identity'
    if not any(r.get('role')=='STARTER' for r in rows):return 'starters'
    if not any(r.get('closed_side') for r in rows):
        # An incomplete clock is important for someone who actually played.
        # It is a poor reason to seek the same absent name in another XI.
        if stage=='NOT_SEEN' and substantial_lineup(rows,person):return 'unseen'
        return 'events'
    # A closed participation timeline does not establish an unused player's
    # identity. It only stops another general XI request for an unseen name.
    return None


def substantial_lineup(rows,person):
    starters=defaultdict(set)
    bench=set()
    for row in rows:
        if str(row.get('player'))==str(person) or any(
                str(p)==str(person) for p in row.get('candidates') or ()):return False
        source=row.get('sha256')
        native=row.get('native') or row.get('location')
        if not source or not native:continue
        if row.get('role')=='STARTER':starters[source].add(str(native))
        if row.get('role')=='LISTED':bench.add(source)
    return any(len(starters[source])==11 for source in bench)


def likely_coverage(link,by_anchor,aliases):
    """Planning only. Never write a match alias or resolve an identity conflict."""
    from .identity import team
    from .physical import nearby
    pair=tuple(map(team,link['teams']))
    score=str(link.get('score') or '').replace(' ','').replace(':','-')
    if not score or not link.get('day') or len(pair)!=2 or not all(pair):return None
    # One exact ordered senior team, a longer form of the opposing
    # name, same score, nearby date, and no competing occurrence.
    from squad_pipeline.international_discovery import level
    if any(level(name)!='SENIOR' for name in link['teams']):return None
    hits=set()
    for i,side in enumerate(pair):
        for date,m,other in by_anchor.get((i,side,score),()):
            short,long=sorted((other,pair[1-i]),key=len)
            if len(short)>=5 and short!=long and long.startswith(short) and date and nearby({'day':date},link):
                hits.add(aliases.get(m,m))
    return next(iter(hits)) if len(hits)==1 else None


def management_summary(views,keys,known,active,spans,held):
    """Partition positive pending rows once per physical player-game, across units."""
    import collections
    counts=collections.defaultdict(lambda:dict(rows=0,minutes=0))
    def record(label,minutes):
        counts[label]['rows']+=1
        counts[label]['minutes']+=minutes
    reasons={(r['unit'],r['key']):r.get('reason','PROFILE') for group in spans for r in group}
    reasons.update({(r['unit'],r['key']):'EXTERNAL' for r in held})
    pending=collections.defaultdict(list)
    for u,g in views.items():
        for p,x in g.items():
            for _,domain,m,n,_ in x['unattributed']:
                if not n or n<=0:continue
                k=keys[p,domain,m]
                if k in known:record('PREVIOUSLY_ACCOUNTED',n)
                else:pending[k].append((u,n))
    priority={'PROFILE':0,'DATED_CLUB_EVIDENCE_REQUIRED':1,'IDENTITY_REQUIRED':2,
              'EXTERNAL':3,'INACTIVE':4}
    for k,rows in pending.items():
        if len({n for u,n in rows})!=1:
            for u,n in rows:record('CONFLICT',n)
            continue
        labels=[reasons.get((u,k),'UNRESOLVED') if u in active else 'INACTIVE' for u,n in rows]
        record(min(labels,key=lambda label:priority.get(label,1)),rows[0][1])
        for _,n in rows[1:]:record('DUPLICATE',n)
    return dict(counts)
