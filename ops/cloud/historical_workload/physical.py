"""Historical event identity shared by scheduling, ingestion, settlement and audit trails."""
from collections import defaultdict
import json
import re
from itertools import combinations
from squad_pipeline.international_store import digest
from ops.cloud.historical_discovery import nearby, physical, utc, clock_relation
from .identity import team,competition,madrid


def event(kind,r):
    stamp=r.get('kickoff') or r.get('time')
    youth=re.search(r'\bU[ -]?(\d{2})\b',str(r.get('competition')),re.I)
    return dict(r,domain=kind,level=r.get('level') or ('U'+youth[1] if youth else 'SENIOR'),
                teams=r['sides'],kickoff=stamp,score=re.sub(r'\s+','',str(r.get('score') or '')).replace(':','-'))


def stable(x):
    day=madrid(utc(x).isoformat()) if utc(x) else x.get('day')
    return digest([x['domain'],x['level'],day,competition(x.get('competition'),day),
                   [s or n for s,n in zip(x['teams'],x.get('names') or ['',''])],
                   *[x.get(k) for k in ('edition','round','leg','fixture_number')]])


def friendly_orientation(left,right):
    """Check the score by team without changing either source order."""
    for r in (left,right):
        if (r.get('level','SENIOR')!='SENIOR' or not r.get('kickoff') or r.get('duration')!=90
                or competition(r.get('competition'),r['kickoff']) not in ('SENIOR_FRIENDLY','114')
                or not re.fullmatch(r'\d+-\d+',r.get('score') or '')):return
    if clock_relation(left,right)!='COMPATIBLE':return
    a,b=left['sides'],right['sides']
    if len(a)!=2 or not all(a) or len(set(a))!=2 or len(b)!=2 or set(a)!=set(b):return
    if dict(zip(a,left['score'].split('-')))!=dict(zip(b,right['score'].split('-'))):return
    return 'ORDERED' if list(a)==list(b) else 'REVERSED'


def club_pair(a,b,roles=(),ma=None,mb=None):
    left,right=a['teams'][:],b['teams'][:]
    common=[x for x,y in zip(left,right) if x and x==y]
    if not common:
        return 'CONFLICT' if (set(left)&set(right))-{''} else 'DISTINCT'
    for i,(x,y) in enumerate(zip(left,right)):
        if x and y:
            if x!=y:return 'DISTINCT'
            continue
        n,m=[(g.get('names') or ['',''])[i] for g in (a,b)]
        if not n or n!=m:
            # Different display labels alone prove nothing. Require a complete
            # independent XI and substitutions when neither source has an ID.
            if not roles:return 'INSUFFICIENT'
            rows=[roles.get(('C',k,common[0]),{}) for k in (ma,mb)]
            xi=[{p for p,value in r.items() if value=='STARTER'} for r in rows]
            if xi[0]!=xi[1] or len(xi[0])<7:return 'INSUFFICIENT'
            if n and m and n!=m:
                if x or y:return 'CONFLICT'
                if not any(r=='SUBSTITUTE_USED' and rows[1].get(p)==r for p,r in rows[0].items()):
                    return 'INSUFFICIENT'
        left[i]=right[i]=x or y or n or 'verified-lineup'
    return physical(dict(a,teams=left),dict(b,teams=right))


def groups(context,kind,roles=None):
    edges=defaultdict(set)
    bins=defaultdict(set)
    events={}
    for (domain,m),r in context.items():
        if domain!=kind:continue
        g=events[m]=event(kind,r)
        for side in g['teams']:
            if side:bins[side].add(m)
    for a,b in {p for members in bins.values() for p in combinations(sorted(members),2)}:
        x,y=events[a],events[b]
        if not nearby(x,y):continue
        vote=physical(x,y) if kind=='N' else club_pair(x,y,roles,a,b)
        if vote=='ALIAS':
            edges[a].add(b)
            edges[b].add(a)
    result={}
    for mid,neighbors in edges.items():
        group=neighbors|{mid}
        if all(edges[m]|{m}==group for m in group):
            root=min(group,key=lambda k:(bool(events[k].get('representative')),not events[k].get('anchor'),not all(events[k]['teams']),k))
            if mid!=root:result[mid]=root
    return result


def catalogue(db):
    result={}
    cursor=db.execute('SELECT * FROM matches')
    for raw in cursor:
        r=dict(zip([x[0] for x in cursor.description],raw))
        meta=json.loads(r.get('metadata_json') or '{}')
        result[r['match_id']]=event('C',dict(
            sides=[str(r.get(s+'_id') or '') for s in ('home','away')],
            names=[meta.get(s+'_team') for s in ('home','away')],
            day=r.get('local_date'),score=r.get('result'),competition=r.get('competition_id'),
            kickoff=r.get('kickoff') or r.get('scheduled_kickoff')))
    return result


def locate(f,index):
    sides=[f[s] for s in ('home','away')]
    obs=event('C',dict(kickoff=f.get('kickoff') or f.get('kickoff_utc'),
        sides=[str(s.get('id') or '') for s in sides],names=[s.get('name') for s in sides],
        score=f.get('score') or (str(f.get('home_score'))+'-'+str(f.get('away_score')) if f.get('home_score') is not None else ''),
        competition=f['competition_key']))
    hits=set()
    pending=set()
    for mid,g in index.items():
        if not set(obs['teams']).intersection(g['teams']) or not nearby(obs,g):continue
        # An unscored schedule is a discovery lead only.
        if not obs['score'] and clock_relation(obs,g)=='OUTSIDE_WINDOW':continue
        vote=club_pair(obs if obs['score'] else dict(obs,score=g['score']),g)
        if vote=='ALIAS':hits.add(mid)
        elif vote!='DISTINCT' or clock_relation(obs,g)=='COMPATIBLE':pending.add(mid)
    return hits|pending,bool(pending or len(hits)>1)


def attach(db,context):
    from .engine import resume
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='historical_workload_state'").fetchone():return
    book=resume(db,'event-registry')
    for (kind,mid),r in context.items():
        if mid in book.get('keys',{}):r['anchor']=book['keys'][mid]
    for alias,target in book.get('links',{}).items():
        for kind in ('N','C'):
            if (kind,target) in context:
                source=book['archive'][alias]['matches' if kind=='C' else 'international_matches'][0]
                context[kind,alias]=dict(context[kind,target],representative=target,
                    alternate=source.get('kickoff') or source.get('kickoff_utc'))


def witnesses(records,ids,withdrawn):
    """Corroborate a clock outside the window with both team sheets and substitutions."""
    from .identity import person
    by_mid=defaultdict(lambda:defaultdict(set))
    for token,packet in records.items():
        if token in withdrawn:continue
        for x in packet['output']['observations']:
            if x.get('match') not in ids or not x.get('name') or not x.get('side'):continue
            seq=tuple(sorted((op,at.get('base')) for op,at in x.get('events',[])
                             if op in ('sub-on','sub-off') and at.get('base')))
            by_mid[x['match']][token].add((team(x['side']),person(x['name'],x['side']),x.get('role'),seq))
    for t,a in by_mid[ids[0]].items():
        for u,b in by_mid[ids[1]].items():
            common=a&b
            starters={s for s,p,r,z in common if r=='STARTER'}
            changes={(s,p,z) for s,p,r,z in common if z}
            if (t!=u and len(starters)==2 and {s for s,p,z in changes}==starters
                    and len(changes)>=4 and len({z for _,_,z in changes})>=3):
                return dict(sources=[t,u],roles=len(common),changes=len(changes))


def transfer(db,kind,old,target,archive):
    """Retire an alias transactionally. Preserve rejected assertions and original source bindings."""
    parent,players=('matches','player_match_minutes') if kind=='C' else ('international_matches','international_appearances')
    fields=('club_id' if kind=='C' else 'represented_team_key','participation_status','minutes')
    tables=('canonical_fixture_sources','canonical_observations','canonical_field_claims','canonical_field_values',
            'canonical_reconciliation_events','quality_fixture_acceptance','squad_observations',
            'international_match_provider_ids','international_fact_evidence','minute_policy_decisions',
            'international_acquisition_queue','international_reference_bridge','validation_match_aliases',
            players,'canonical_fixtures',parent)
    present={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in tables:
        if table not in present:continue
        records=[dict(x) for x in db.execute('SELECT * FROM '+table+' WHERE match_id=?',(old,))]
        if not records:continue
        archive[table]=records
        if table==players:
            for row in records:
                bound=db.execute('SELECT * FROM '+players+' WHERE match_id=? AND player_id=?',
                                 (target,row['player_id'])).fetchone()
                if not bound:continue
                if bound[fields[0]]!=row[fields[0]] or bound[fields[1]]!=row[fields[1]]:
                    archive.setdefault('review',[]).append(row['player_id'])
                elif bound['minutes'] is None and row['minutes'] is not None:
                    db.execute('UPDATE '+players+' SET minutes=? WHERE match_id=? AND player_id=?',
                               (row['minutes'],target,row['player_id']))
                elif bound['minutes'] is not None and row['minutes'] is not None and abs(bound['minutes']-row['minutes'])>5:
                    archive.setdefault('review',[]).append(row['player_id'])
        if table not in (parent,'canonical_fixtures'):
            db.execute('UPDATE OR IGNORE '+table+' SET match_id=? WHERE match_id=?',(target,old))
        db.execute('DELETE FROM '+table+' WHERE match_id=?',(old,))


def repair(db,inp,views,ledger):
    from .view import occurrence_context
    from .engine import persist,resume
    if resume(db,'event-registry') or not views:return {}
    context,roles=occurrence_context(db,inp['snapshots'])
    members=defaultdict(set)
    for g in views.values():
        for p,x in g.items():
            for day,t,m,n,r in x['included']:members[t,m].add(p)
    records=resume(db,'sheet-records')
    older={r[4] for r in ledger.get('baseline',{}).values()}
    registry=dict(version=1,keys={},links={},support={},archive={})
    for kind in ('C','N'):
        matches=groups(context,kind,roles)
        if kind=='N':
            same=defaultdict(list)
            for (t,m),r in context.items():
                if t==kind and all(r['sides']):same[tuple(r['sides'])].append(m)
            for ids in same.values():
                for a,b in combinations(sorted(ids),2):
                    if not members[kind,a]&members[kind,b]:continue
                    x,y=[event(kind,context[kind,m]) for m in (a,b)]
                    if not nearby(x,y) or clock_relation(x,y)=='COMPATIBLE':continue
                    proof=witnesses(records,[a,b],inp.get('withdrawn',[]))
                    if proof and physical(dict(x,verified_event=proof),dict(y,verified_event=proof))=='ALIAS':
                        matches[b]=a
                        registry['support'][b]=proof
        for a,b in sorted(matches.items()):
            if not members[kind,a]&members[kind,b]:continue
            table='matches' if kind=='C' else 'international_matches'
            if db.execute('SELECT count(*) FROM '+table+' WHERE match_id IN (?,?)',(a,b)).fetchone()[0]!=2:continue
            if a in older and b not in older:a,b=b,a
            registry['links'][a]=b
            transfer(db,kind,a,b,registry['archive'].setdefault(a,{}))
    links=registry['links']
    for (t,mid),r in context.items():
        target=links.get(mid,mid)
        registry['keys'][mid]=stable(event(t,context[t,target]))
    if db.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('EVENT_FOREIGN_KEY')
    def redirect(x):
        if isinstance(x,list):return [redirect(y) for y in x]
        if isinstance(x,dict):return {k:redirect(y) for k,y in x.items()}
        return links.get(x,x) if isinstance(x,str) else x
    if links:
        from .adjudicate import index
        for name in ('assignment-facts','history-observations','sheet-records','typed-bindings'):
            prior=resume(db,name)
            if prior:persist(db,name,redirect(prior))
        removed=set(inp.get('withdrawn',()))
        observations=[redirect(x) for t,z in records.items() if t not in removed
                      for x in z['output']['observations']]
        # The ordinary cycle also includes typed history. Keep it on the very
        # first projection so that a disputed clock cannot reopen as credit.
        observations.extend(x for x in resume(db,'history-observations') or []
                            if x.get('sha256') not in removed)
        persist(db,'sheet-index',index(observations,resume(db,'physical-aliases')))
    persist(db,'event-registry',registry)
    return registry


def calendar_bindings(db, leads):
    """Build a non-recursive label index from independently bound matches."""
    from ops.cloud.historical_official import name_key
    result=_calendar_pass(db,leads)
    if not result:
        return result
    labels=defaultdict(lambda:defaultdict(set))
    for proof in result.values():
        mid=proof['match']
        raw=db.execute('SELECT metadata_json FROM matches WHERE match_id=?',(mid,)).fetchone()
        printed=json.loads(raw[0] or '{}').get(proof['side']+'_team') or ''
        if printed:
            labels[name_key(printed.replace('&',' and '))][proof['native']].add(mid)
    result.update(_calendar_pass(db,leads,labels,result))
    return result


def _calendar_pass(db, leads, labels=None, skip=()):
    """Use the official cross-provider bridge for routing, never as a fact writer.

    Scope each proof to its own directory edition and canonical match. A
    different score, opponent ID, or competing physical hit remains open.
    """
    from ops.cloud.historical_official import fixture_bridge
    from ops.cloud.historical_scope import describe
    from ops.cloud.historical_batch import unit_window
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {'canonical_fixture_sources','canonical_entities','canonical_fixtures',
            'canonical_provider_entities'} <= tables:
        return {}
    rows = db.execute("""SELECT m.*,f.home_key,f.away_key FROM matches m
        JOIN canonical_fixtures f USING(match_id) WHERE f.domain='CLUB'""")
    scope = defaultdict(list)
    for data in rows:
        row = dict(zip([x[0] for x in rows.description], data))
        for side in ('home','away'):
            if row[side+'_id'] is not None:
                scope[str(row[side+'_id'])].append(row)
    editions = defaultdict(dict)
    rejected = set()
    for url, group in leads.items():
        for r in group:
            source, f = r.get('source',{}), r['fixture']
            if not source.get('edition') or not source.get('sha256') or not f.get('score'):
                continue
            if not all(f.get(k,{}).get('name') for k in ('home','away')):
                continue
            if url != 'https://www.fotmob.com/match/'+str(f['provider_match_id']):
                continue
            stamp = (source['sha256'],str(f['competition_key']),source['edition'])
            if url in editions[stamp] and editions[stamp][url]!=f:
                rejected.add(stamp)
            editions[stamp][url] = f
    result = {}
    for url, group in leads.items():
        if url in skip or len({digest(r['fixture']) for r in group})!=1:
            continue
        proofs = []
        for r in group:
            source, f = r.get('source',{}),r['fixture']
            stamp = (source.get('sha256'),str(f.get('competition_key')),source.get('edition'))
            if stamp in rejected or url not in editions.get(stamp,{}):
                break
            club, period = r['unit'].split(':')
            w = unit_window(dict(club_id=int(club),unit=period))
            fixtures = list(editions[stamp].values())
            try:
                meta = describe(stamp[1:],period[:-3],fixtures,w)
                date = madrid(f['kickoff'])
            except (ValueError,TypeError,KeyError):
                break
            if not w['start']<=date<w['end_exclusive']:
                break
            matches = [row for row in scope[club] if row['local_date']==date
                       and row['competition_id']==meta['canonical_id']]
            if len(matches)!=1:
                break
            row = matches[0]
            if not row.get('kickoff') or not row.get('home_key') or not row.get('away_key'):
                break
            others = db.execute("""SELECT DISTINCT match_id FROM canonical_fixture_sources
                WHERE domain='CLUB' AND provider='FotMob' AND provider_match_id=?""",
                (str(f['provider_match_id']),))
            if any(x[0]!=row['match_id'] for x in others):
                break
            proof = fixture_bridge(db,row,f,source,fixtures=fixtures,scope=scope[club],routing=True,route_labels=labels)
            if not proof:
                break
            proofs.append(proof)
        else:
            if len({p['match'] for p in proofs})==1:
                result[url]=dict(proofs[0], observation=digest(group[0]['fixture']))
    return result


def calendar_locate(f, index, bindings):
    hits, ambiguous = locate(f,index)
    proof = bindings.get(f.get('url'))
    if (ambiguous and proof and proof.get('observation') == digest(f)
            and hits == {proof['match']}
            and str(proof['fixture']) == str(f['provider_match_id'])):
        return hits, False
    return hits, ambiguous
