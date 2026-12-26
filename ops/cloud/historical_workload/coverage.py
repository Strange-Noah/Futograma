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
    if not any(r.get('closed_side') for r in rows):return 'events'
    # A closed participation timeline does not establish an unused player's
    # identity. It only stops another general XI request for an unseen name.
    return None
