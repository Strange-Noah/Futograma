"""Historical discovery. Calendar rows are leads, never evidence of selection."""
from collections import defaultdict
import re

from squad_pipeline.international_store import digest
from .identity import madrid, team


def senior_ids(db):
    """Only unique, dated, explicitly evidenced national-team bindings."""
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    out=defaultdict(list)
    if not {'football_teams','football_team_provider_ids'} <= tables:
        return out
    for label,native,start,end in db.execute("""
        SELECT t.display_name,b.provider_team_id,b.valid_from,b.end_exclusive
        FROM football_team_provider_ids b JOIN football_teams t USING(team_key)
        WHERE t.team_type='NATIONAL' AND t.level='SENIOR'
          AND b.provider='FotMob' AND b.evidence_id IS NOT NULL
        ORDER BY t.team_key,b.provider_team_id"""):
        if re.fullmatch('[1-9][0-9]*',str(native)):
            out[team(label)].append((str(native),start or '',end or '9999'))
    return out


def dated_id(bindings,label,day):
    eligible={n for n,a,b in bindings.get(label,()) if a<=day<b}
    return next(iter(eligible)) if len(eligible)==1 else None


def team_horizon(index):
    """Seasonless team pages may show only recent fixtures. Never exclude older games."""
    starts={}
    for entries in index.values():
        for row in entries:
            if row.get('url') and row.get('day'):
                url=row['url']
                starts[url]=min(starts.get(url,row['day']),row['day'])
    return min(starts.values()) if len(starts)>=2 else None


def national_index(db,inputs,fields,removed):
    from .demand import team_fields
    bindings=senior_ids(db)
    index=defaultdict(list)
    seen=set()
    for label,items in sorted(bindings.items()):
        for native,start,end in items:
            url='https://www.fotmob.com/teams/'+native+'/fixtures'
            token=inputs.get('captures',{}).get(url)
            if not token or token in removed or token not in fields.paths:continue
            try:
                matches=fields.read('team-calendar',token,team_fields,native)['matches']
            except (ValueError,KeyError,TypeError,IndexError,AttributeError):
                continue
            for f in matches:
                try:day=madrid(f['kickoff'])
                except (ValueError,TypeError,KeyError):continue
                pair=[f['home'],f['away']]
                ids=[str(x['id']) for x in pair]
                names=[x['name'] for x in pair]
                if (not start<=day<end or ids.count(native)!=1 or
                        team(names[ids.index(native)])!=label or
                        len({n for n,a,b in items if a<=day<b})!=1):continue
                claim=dict(kind='calendar',day=day,ids=ids,teams=names,
                    competition=str(f['competition_key']),kickoff=f['kickoff'],native=str(f['provider_match_id']),
                    sha256=token,url=url,path=f['source_path'],score=f.get('score'))
                # A certified opponent calendar can also disclose our match.
                # Require its own dated ID on each side before reverse indexing.
                if len(set(ids))!=2:continue
                for name,n in zip(names,ids):
                    target=team(name)
                    if dated_id(bindings,target,day)!=n:continue
                    key=(target,digest(claim))
                    if key not in seen:
                        index[target].append(claim)
                        seen.add(key)
    return dict(index)


def national_questions(index,ranges,x,unit,rank,result):
    """Calendar assertions deliberately contain no player ID, role or minutes."""
    for label,periods in ranges.items():
        for c in index.get(label,()):
            d=c['day']
            if not any(a<=d<b for a,b in periods):continue
            if not any(a<=d<b and cohort=='FIRST_TEAM' for a,b,cohort,*_ in x['periods']):continue
            from .view import plus
            result['lineup','fotmob:'+c['native']].append(
                [unit,x['player'],rank,x['priority'],[[d,plus(d,1)]],digest(c),c])


def official_gaps(official,leads):
    """Cross-reference observed schedule rows without inventing native report IDs."""
    from ..historical_discovery import clock_relation
    from ..historical_official import equivalent
    missing=[]
    for unit,source,fixture in official:
        own=fixture['own']
        score=fixture['score']
        expected=str(score['home_score'])+'-'+str(score['away_score'])
        hits=[]
        for url,rows in leads.items():
            for r in rows:
                if r['unit']!=unit:continue
                f=r['fixture']
                pair=[f['home'],f['away']]
                if str(pair[own]['id'])!=unit.split(':')[0]:continue
                if clock_relation(f['kickoff'],fixture['time'])!='COMPATIBLE':continue
                if str(f.get('score') or '').replace(' ','').replace(':','-')!=expected:continue
                if not equivalent(pair[1-own].get('name') or '',fixture['names'][1-own]):continue
                hits.append((url,r))
        if len({u for u,r in hits})==1:
            for url,r in hits:
                if source not in r.setdefault('official',[]):r['official'].append(source)
        else:
            missing.append(dict(unit=unit,source=source,day=madrid(fixture['time']),
                                names=fixture['names'],score=expected,candidates=sorted({u for u,r in hits})))
    return missing


def peer_offers(db,calendar,views,senior,context,add,bindings=None):
    """One hop from an evidenced match. Never recurse into the opponent's fixtures."""
    from .collect import directory_label
    from ..historical_national import routes
    ids=bindings if bindings is not None else senior_ids(db)
    # Require a verified participation anchor on the corresponding side.
    anchors=defaultdict(set)
    for row in db.execute("""SELECT a.match_id,a.represented_team_key,a.player_id
                              FROM international_appearances a WHERE a.minutes>0"""):
        m,side,p=row
        if m not in senior:continue
        anchors[m,side].add(str(p))
    eligible=defaultdict(set)
    for m,left,right in db.execute('SELECT match_id,home_team_key,away_team_key FROM international_matches'):
        day=context.get(('N',m),{}).get('day')
        if not day or m not in senior:continue
        year=int(day[:4])+int(day[5:]>'06-30')
        for i,key in enumerate((left,right)):
            label=team(senior[m][i])
            for p in anchors[m,key]:
                eligible[label,year,p].add(directory_label(senior[m][1-i]))
    for side,items in sorted(calendar.items()):
        for u,p,spans,primary,name,dep in items:
            yr=int(u.split(':')[1][:4])+1
            windows=[(max(a,lo),min(b,hi)) for a,b in spans
                     for lo,hi,c,*_ in views[u][p]['periods']
                     if c=='FIRST_TEAM' and max(a,lo)<min(b,hi)]
            if not windows:continue
            target='scope:'+side+':'+str(yr)+':'+p
            proof=[u,p,side,windows,dep]
            native={n for n,a,b in ids.get(side,()) if any(a<hi and lo<b for lo,hi in windows)}
            if len(native)==1:
                n=next(iter(native))
                add('https://www.fotmob.com/teams/'+n+'/fixtures','team',name,target,
                    90,.06,primary,proof,subject=n,explore=True)
            for label in sorted(eligible[side,yr,p]):
                if team(label)==side:continue
                for url in routes(label,yr):
                    add(url,'directory',name,target,75,.04,primary,proof,
                        subject=label,year=yr,explore=True)
