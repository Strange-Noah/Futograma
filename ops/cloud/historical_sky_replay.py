"""Turn open senior obligations into shared directory, match and replay work."""
from collections import defaultdict
from datetime import datetime
import hashlib,json,re
from zoneinfo import ZoneInfo
from ops.cloud.historical_squad_material import SKY
from ops.cloud.historical_national_sheet import bind,normalized,require
from squad_pipeline.international_parse import parse_sky
from squad_pipeline.international_store import digest,evidence,put_appearance
from squad_pipeline.live_parse import Tree,canon,catalogs
from squad_pipeline.quality_pipeline import verify_participation
from squad_pipeline.minute_policy import select

LABELS={
    **{k:('UEFA Nations League',) for k in ('9806','9807','9808','9809','OFFICIAL_COMPETITION:UEFA_NATIONS_LEAGUE')},
    **{k:('International Match','International Friendly') for k in ('114','OFFICIAL_COMPETITION:SENIOR_FRIENDLY',
        'INTERNATIONAL_FRIENDLY','OFFICIAL_COMPETITION:INTERNATIONAL_FRIENDLY')},
    'OFFICIAL_COMPETITION:UEFA_EURO':('European Championships',),
    **{k:('Africa Cup of Nations Group',) for k in ('OFFICIAL_COMPETITION:CAF_AFCON','OFFICIAL_COMPETITION:AFCON')},
    'OFFICIAL_COMPETITION:COPA_AMERICA':('Copa America Group',),
    'OFFICIAL_COMPETITION:AFCON_QUALIFYING':('Africa Cup of Nations Qualifying',),
    'OFFICIAL_COMPETITION:FIFA_WCQ_CAF':('World Cup African Qualifying','World Cup Qualifying - African'),
    'OFFICIAL_COMPETITION:FIFA_WORLD_CUP':('World Cup Group','World Cup Round','World Cup Quarter','World Cup Semi','World Cup Final'),
    'OFFICIAL_COMPETITION:FIFA_WCQ_UEFA':('World Cup European Qualifying','World Cup Qualifying - European'),
    'OFFICIAL_COMPETITION:FIFA_WCQ_CONMEBOL':('World Cup South American Qualifying','World Cup Qualifying - South American')}
DIRECTORY=re.compile(r'https://www\.skysports\.com/([a-z0-9-]+)-(?:results|scores-fixtures)(/\d{4}-(?:0[1-9]|1[0-2])-01)?/?')


def directory_redirect(url,location):
    """Only observed, same-team Sky results/calendar transitions. Never follow a match redirect."""
    from urllib.parse import urljoin
    origin=DIRECTORY.fullmatch(url)
    if (not origin or not isinstance(location,str) or not location or
            not location.isascii() or re.search(r'[\x00-\x20\x7f\\%?#]',location)
            or '..' in location or location.startswith('//')):
        return None
    target=urljoin(url,location)
    dest=DIRECTORY.fullmatch(target)
    if dest and dest.groups()==origin.groups() and target!=url:
        return target


def needs_directory(job):
    return job.get('repair_labels') or not any(r.get('token') for r in job['refs'].values())


def context(db,mid):
    row=db.execute("""SELECT m.*,h.display_name home,a.display_name away
        FROM international_matches m JOIN football_teams h ON h.team_key=m.home_team_key
        JOIN football_teams a ON a.team_key=m.away_team_key WHERE m.match_id=?
        AND h.team_type='NATIONAL' AND a.team_type='NATIONAL' AND h.level='SENIOR' AND a.level='SENIOR'
        AND m.match_state IN ('COMPLETED','FINISHED')""",(mid,)).fetchone()
    if not row or row['duration_minutes'] not in (90,120) or row['competition_key'] not in LABELS:return
    return dict(row)


def routes(db,targets,index,hints):
    """Never synthesize a provider match id or derive a football result from a URL."""
    jobs={}
    archived=defaultdict(list)
    for token,records in index[1].items():
        if token not in index[0]:continue
        for url in records:
            m=SKY.fullmatch(url)
            if m:archived[m[1]].append((url,token))
    for task in targets:
        mid=task['match']
        ctx=context(db,mid)
        if not ctx:continue
        bound=list(db.execute("""SELECT b.provider_match_id,p.source_url,p.body_sha256,p.payload_json
            FROM international_match_provider_ids b LEFT JOIN persistent_source_evidence p USING(evidence_id)
            WHERE b.match_id=? AND b.provider='Sky'""",(mid,)))
        ids={str(x[0]) for x in bound}
        # An older fixture may be indexed under a derived number. Prefer its own
        # retained detail URL when it carries a digest. The header and reverse
        # provider binding are still checked before using any row.
        pointed={SKY.fullmatch(url)[1] for _,url,token,_ in bound if url and SKY.fullmatch(url) and token}
        if len(pointed)==1 and not pointed & ids and not any(archived[n] for n in ids):
            ids=pointed
            bound=[(SKY.fullmatch(u)[1],u,t,p) for _,u,t,p in bound if u and SKY.fullmatch(u) and t]
        # A historical synthetic id can coexist with the source's actual match number.
        # Require one exact detail id with evidence. Never choose between multiple panels.
        if len(ids)>1:
            exact={str(n) for n,url,_,_ in bound if url and SKY.fullmatch(url) and SKY.fullmatch(url)[1]==str(n)}
            exact.update(str(x['native']) for x in hints.get(mid,[]) if str(x.get('native')) in ids
                         and SKY.fullmatch(x['url']) and SKY.fullmatch(x['url'])[1]==str(x['native']))
            exact.update(n for n in ids if archived.get(n))
            if len(exact)!=1:continue
            ids=exact
            bound=[x for x in bound if str(x[0]) in ids]
        refs={}
        for native,url,token,payload in bound:
            if not url or not SKY.fullmatch(url) or SKY.fullmatch(url)[1]!=str(native):continue
            refs[url]=dict(url=url,token=token if token in index[0] else None,
                           certificates=json.loads(payload or '{}').get('team_label_certificates') or {})
        for item in hints.get(mid,[]):
            url=item['url']
            if SKY.fullmatch(url) and SKY.fullmatch(url)[1] in ids and str(item['native']) in ids:
                refs.setdefault(url,dict(url=url))['token']=item['sha256']
        for native in ids:
            for url,token in archived[native]:
                v=refs.setdefault(url,dict(url=url))
                if not v.get('token'):v['token']=token
        jobs[mid]=dict(ctx=ctx,refs=refs,ids=sorted(ids),requests=task['requests'])
    return jobs


def month_navigation(raw,actual,months,seen):
    """Walk only observed links on this team's calendar. Do not guess month URLs."""
    from squad_pipeline.international_sky_fallback import month_links
    root=DIRECTORY.fullmatch(actual)
    if not months or not root:return []
    available=set(re.findall(r'/(20[0-9]{2}-(?:0[1-9]|1[0-2]))-01(?=["\'])',raw))
    todo={}
    for url in month_links(raw,actual,available):
        m=DIRECTORY.fullmatch(url)
        if not m or m[1]!=root[1] or not m[2] or m[2][1:8] in seen:continue
        todo.setdefault(m[2][1:8],url)
    direct=sorted(months & todo.keys())
    missing=months-set(direct)-seen
    # For past months beyond the navigation window the oldest linked month
    # can expose a new set of earlier links on the next page.
    bridge=[m for m in todo if missing and min(missing)<m<(root[2][1:8] if root[2] else '9999-12') and m not in direct]
    if bridge and not any(m<min(bridge) for m in seen|set(direct)):direct.append(min(bridge))
    return [todo[m] for m in direct]


def discover(jobs,fetch,read):
    """Fetch once per URL using the shared review budget, existing cooldowns and saved bytes."""
    if not jobs:return
    from squad_pipeline.international_sky_fallback import directory_team_labels
    from squad_pipeline.identity_pipeline import variants
    pending=defaultdict(list)
    for mid,job in jobs.items():
        for url,r in job['refs'].items():
            if not r.get('token'):r['token']=(fetch(url) or {}).get('sha256')
        if needs_directory(job):
            for side in ('home','away'):
                slug=variants(job['ctx'][side])['forms'].get('LATIN_TRANSLITERATION','').replace(' ','-')
                url='https://www.skysports.com/'+slug+'-results'
                if slug and DIRECTORY.fullmatch(url):pending[url].append(mid)
    for url,mids in sorted(pending.items(),key=lambda a:-sum(len(jobs[k]['requests']) for k in a[1])):
        if all(not needs_directory(jobs[mid]) for mid in mids):continue
        months={jobs[mid]['ctx']['madrid_date'][:7] for mid in mids}
        pages=[url]
        seen=set()
        for page in pages:
            ref=fetch(page)
            if not ref or not ref.get('sha256'):continue
            raw=read(ref['sha256']).decode('utf-8','replace')
            actual=ref.get('url',page)
            if actual!=page and directory_redirect(page,actual)!=actual:continue
            page_month=(DIRECTORY.fullmatch(actual)[2] or '')[1:8]
            if page_month:seen.add(page_month)
            for mid in mids:
                jobs[mid].setdefault('observed_directories',[]).append(actual)
            for u in month_navigation(raw,actual,months,seen):
                if u not in pages:pages.append(u)
            try:
                labels=directory_team_labels(raw)
                fixtures=catalogs(raw,'Sky',None,max(months)+'-28')
            except (ValueError,KeyError,IndexError,TypeError):continue
            for f in fixtures:
                dest=f['url']
                native=f['catalog_provider_id']
                if not f['catalog_completed'] or not SKY.fullmatch(dest) or SKY.fullmatch(dest)[1]!=native:continue
                pair=labels.get(native,{})
                if not all(k in pair for k in ('home','away')):continue
                for mid in mids:
                    job=jobs[mid]
                    ctx=job['ctx']
                    if job['ids'] and native not in job['ids']:continue
                    if [canon(ctx[s]) for s in ('home','away')]!=[f['catalog_home'],f['catalog_away']]:continue
                    if not any(x.casefold() in f['catalog_competition'].casefold() for x in LABELS[ctx['competition_key']]):continue
                    # Directory years can roll. Require exact year and instant on the match page.
                    if f['date'][5:] not in {ctx['madrid_date'][5:],ctx['kickoff_utc'][5:10]}:continue
                    certs={s:dict(pair[s],side=s,provider='Sky',provider_match_id=native,
                            directory_source_url=actual,directory_source_sha256=ref['sha256'],
                            source_locator='match/'+native+'/'+s) for s in ('home','away')}
                    same=[r for u,r in job['refs'].items() if SKY.fullmatch(u)[1]==native and r.get('token')]
                    if same:
                        for ref_row in same:ref_row['certificates']=certs
                        job['repair_labels']=False
                    else:
                        job['refs'][dest]=dict(url=dest,token=(fetch(dest) or {}).get('sha256'),certificates=certs)


def panel(ctx,ref,raw):
    token=ref['token']
    if hashlib.sha256(raw).hexdigest()!=token:raise RuntimeError('SKY_RAW_DIGEST')
    url=ref['url']
    native=SKY.fullmatch(url)[1]
    text=raw.decode()
    header=Tree(text).root.one('sdc-site-match-header')
    label=header.one('sdc-site-match-header__detail-fixture').txt()
    candidates=[x for x in LABELS[ctx['competition_key']] if x.casefold() in label.casefold()]
    require(len(candidates)==1,'SKY_COMPETITION')
    score=[s.txt().strip() for s in header.all('sdc-site-match-header__team-score-block')]
    require(len(score)==2 and all(s.isdigit() for s in score)
            and '-'.join(score)==re.sub(r'\s+','',ctx['score'] or '').replace(':','-'),'SKY_SCORE')
    status=header.attrs.get('data-status')
    extra=(status=='8' and ctx['duration_minutes']==120 and
           bool(re.search(r'\b(?:aet|after extra time)\b',label,re.I)))
    require(extra or (status=='4' and ctx['duration_minutes']==90
            and not re.search(r'\b(?:aet|extra time)\b',label,re.I)),'SKY_DURATION_REVIEW')
    source=dict(provider='Sky',url=url,sha256=token,provider_match_id=native)
    if ref.get('certificates'):source['team_label_certificates']=ref['certificates']
    fixture=dict(ctx,kickoff=ctx['kickoff_utc'],competition_label=candidates[0],level='SENIOR',
        evidence=dict(match_id=ctx['match_id'],native=native),team_label_certificates=ref.get('certificates',{}))
    if extra:
        fixture.update(verified_duration_minutes=120,duration_evidence=dict(
            scope='EXACT_MATCH_DURATION',sha256=token,accepted_match_id=ctx['match_id']))
    parsed=parse_sky(text,source,fixture)
    require(parsed['madrid_date']==ctx['madrid_date'] and parsed['duration_minutes']==ctx['duration_minutes'],'SKY_DAY')
    sides={}
    for sheet in parsed['sheets']:
        players=sheet['players']
        roster={str(p['shirt']):dict(name=p['name'],role=p.get('role'),status=p['participation_status'],minutes=p['derived_minutes']) for p in players}
        require(sheet['complete_squad'] and len(roster)==len(players) and all(k.isdigit() and int(k)>0 for k in roster)
                and len({normalized(p['name']) for p in players})==len(players)
                and all(p['derived_minutes'] is not None for p in players),'SKY_INCOMPLETE_PANEL')
        sides[sheet['side']]=roster
    require(set(sides)=={'home','away'},'SKY_SIDES')
    return source,sides


def shared_squad(db,team,mid,pid,day,token,roster,opponent):
    """Identify this side from independently evidenced teammates on a prior joint selection."""
    from ops.cloud.historical_national import exclusion_check
    if not opponent or len(roster)<11 or len(opponent)<11:return
    known=defaultdict(set)
    for p,label in db.execute('SELECT player_id,display_name FROM players WHERE display_name IS NOT NULL'):
        known[normalized(label)].add(p)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='verified_name_aliases'").fetchone():
        for p,label in db.execute('SELECT player_id,source_name FROM verified_name_aliases WHERE source_name IS NOT NULL'):
            known[normalized(label)].add(p)
    cohort={normalized(v['name']) for v in roster.values() if len(v['name'].split())>=2}
    other={normalized(v['name']) for v in opponent.values()}
    name=db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()[0]
    if not name or known[normalized(name)]!={pid} or exclusion_check(name,roster.values())!='NO_NAME_HIT':return
    all_names=other|{normalized(v['name']) for v in roster.values()}
    if any(pid in ids and (not alias or any(alias in x or x in alias for x in all_names))
           for alias,ids in known.items()):return
    # Require the person and at least two different, unambiguous positive teammates
    # in one independently verified fixture for this exact side.
    groups=defaultdict(dict)
    for match,p,label,body in db.execute("""SELECT a.match_id,a.player_id,p.display_name,s.body_sha256
        FROM international_appearances a JOIN international_matches m USING(match_id)
        JOIN players p USING(player_id) JOIN international_fact_evidence e USING(match_id,player_id)
        JOIN persistent_source_evidence s USING(evidence_id)
        WHERE a.represented_team_key=? AND a.match_id<>? AND e.accepted=1
        AND a.minutes>0 AND a.participation_status IN ('STARTER','SUBSTITUTE_USED')
        AND m.match_state IN ('FINISHED','COMPLETED') AND m.madrid_date<>?
        AND abs(julianday(m.madrid_date)-julianday(?))<=365 ORDER BY a.match_id,a.player_id,s.body_sha256""",
        (team,mid,day,day)):
        if not re.fullmatch('[a-f0-9]{64}',body or '') or body==token:continue
        key=normalized(label or '')
        if p==pid or (key in cohort and key not in other and known[key]=={p}):
            groups[match][p]=body
    for match,peers in groups.items():
        if pid in peers and len(peers)>=3:
            return dict(match=match,team=team,player=pid,prior_appearances=sorted(peers.items()))


def joint_witness(db,team,mid,pid,day,token,roster,opponent):
    """For an exact listed full name, allow an independently verified joint appearance."""
    if not re.fullmatch('[a-f0-9]{64}',token or '') or min(len(roster),len(opponent))<11:return
    own=[normalized(p['name']) for p in roster.values()]
    away={normalized(p['name']) for p in opponent.values()}
    if not all(own) or len(set(own))!=len(own):return
    labels={normalized(x['name']) for x in roster.values()
            if sum(len(normalized(word))>1 for word in x['name'].split())>=2}-away
    by_name=defaultdict(set)
    query='SELECT player_id,display_name FROM players WHERE display_name IS NOT NULL'
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='verified_name_aliases'").fetchone():
        query+=' UNION ALL SELECT player_id,source_name FROM verified_name_aliases WHERE source_name IS NOT NULL'
    for p,label in db.execute(query):
        key=normalized(label)
        if key in labels:by_name[key].add(p)
    exclusive={next(iter(ids)) for ids in by_name.values() if len(ids)==1}
    if pid not in exclusive or len(exclusive)<3:return
    if db.execute("""SELECT 1 FROM international_appearances a JOIN international_matches m USING(match_id)
        WHERE a.player_id=? AND m.madrid_date=? AND a.match_id<>? AND a.minutes>0""",(pid,day,mid)).fetchone():return
    groups=defaultdict(dict)
    for match,p,body in db.execute("""SELECT a.match_id,a.player_id,s.body_sha256
        FROM international_appearances a JOIN international_matches m USING(match_id)
        JOIN international_fact_evidence e USING(match_id,player_id)
        JOIN persistent_source_evidence s USING(evidence_id)
        WHERE a.represented_team_key=? AND a.match_id<>? AND e.accepted=1
        AND a.minutes>0 AND a.participation_status IN ('STARTER','SUBSTITUTE_USED')
        AND m.match_state IN ('FINISHED','COMPLETED')
        AND abs(julianday(m.madrid_date)-julianday(?)) BETWEEN 1 AND 365
        ORDER BY abs(julianday(m.madrid_date)-julianday(?)),a.match_id,a.player_id,s.body_sha256""",
        (team,mid,day,day)):
        if p in exclusive and re.fullmatch('[a-f0-9]{64}',body or '') and body!=token:
            groups[match][p]=body
    for match,group in groups.items():
        if pid in group and len(group)>=3:
            return dict(match=match,team=team,player=pid,prior_appearances=sorted(group.items()))


def listed(db,ctx,source,sides,team,pid,side,hits):
    """Positive identification on a verified complete ledger. Never turn ambiguity into absence."""
    from ops.cloud.historical_national import write_fact
    mid=ctx['match_id']
    require(len(hits)==1 and hits[0][0]==side,'SHEET_SIDE_OR_ALIAS_CONFLICT')
    _,number,person=hits[0]
    name=person['name']
    require(len([word for word in name.split() if len(normalized(word))>1])>=2,'AMBIGUOUS_PLAYER_NAME')
    key=normalized(name)
    owners={p for p,label in db.execute('SELECT player_id,display_name FROM players WHERE display_name IS NOT NULL')
            if normalized(label)==key}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='verified_name_aliases'").fetchone():
        owners.update(p for p,label in db.execute('SELECT player_id,source_name FROM verified_name_aliases WHERE source_name IS NOT NULL')
                      if normalized(label)==key)
    require(owners=={pid},'NONUNIQUE_PANEL_NAME')
    native={str(n) for n, in db.execute("SELECT provider_player_id FROM verified_identity_links WHERE provider='FotMob' AND player_id=?",(pid,))}
    require(len(native)==1 and re.fullmatch('[1-9][0-9]*',next(iter(native))),'UNPROVED_PLAYER_ID')
    native=next(iter(native))
    require({p for p, in db.execute("SELECT player_id FROM verified_identity_links WHERE provider='FotMob' AND provider_player_id=?",
                                  (native,))}=={pid},'NONUNIQUE_ID')
    previous=db.execute("""SELECT a.match_id FROM international_appearances a JOIN international_fact_evidence e
        USING(match_id,player_id) JOIN international_matches m USING(match_id)
        WHERE a.player_id=? AND a.represented_team_key=? AND a.match_id<>? AND a.minutes>0
        AND a.participation_status IN ('STARTER','SUBSTITUTE_USED') AND e.accepted=1
        ORDER BY abs(julianday(m.madrid_date)-julianday(?)),a.match_id LIMIT 1""",
        (pid,team,mid,ctx['madrid_date'])).fetchone()
    require(previous,'PLAYER_TEAM_SCOPE')
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='national_affiliation_events'").fetchone():
        contrary=db.execute("""SELECT 1 FROM national_affiliation_events e JOIN football_teams t USING(team_key)
            WHERE e.player_id=? AND e.evidence_id IS NOT NULL AND t.level='SENIOR' AND t.team_key<>?
            AND e.effective_from IS NOT NULL AND substr(e.effective_from,1,10)<=?
            AND (e.end_exclusive IS NULL OR substr(e.end_exclusive,1,10)>?)""",(pid,team,ctx['madrid_date'],ctx['madrid_date'])).fetchone()
        require(not contrary,'CONFLICTING_TEAM_INTERVAL')
    roster={normalized(p['name']):p for p in sides[side].values()}
    peers={}
    for other,label,status,minutes,token in db.execute("""SELECT a.player_id,p.display_name,a.participation_status,
            a.minutes,s.body_sha256 FROM international_appearances a JOIN players p USING(player_id)
            JOIN international_fact_evidence e USING(match_id,player_id)
            JOIN persistent_source_evidence s USING(evidence_id)
            WHERE a.match_id=? AND a.represented_team_key=? AND e.accepted=1 AND a.player_id<>?""",(mid,team,pid)):
        label=normalized(label or '')
        peer=roster.get(label)
        if not peer:continue
        require(status==peer['status'] and minutes is not None and abs(minutes-peer['minutes'])<=5,'TEAMMATE_CONTRADICTION')
        if minutes>0 and token and token!=source['sha256']:
            require(peers.setdefault(label,other)==other,'AMBIGUOUS_TEAMMATE')
    # A second independent same-team match can replace the second peer, not a contradictory peer.
    history=[]
    if len(peers)==1:
        history=list(db.execute("""SELECT DISTINCT a.match_id FROM international_appearances a
            JOIN international_fact_evidence e USING(match_id,player_id)
            JOIN persistent_source_evidence s USING(evidence_id)
            JOIN international_matches m USING(match_id)
            WHERE a.player_id=? AND a.represented_team_key=? AND a.match_id<>? AND e.accepted=1
            AND a.participation_status IN ('STARTER','SUBSTITUTE_USED') AND a.minutes>0
            AND s.body_sha256 IS NOT NULL AND s.body_sha256<>? AND
            abs(julianday(m.madrid_date)-julianday(?))<=365 ORDER BY a.match_id""",
            (pid,team,mid,source['sha256'],ctx['madrid_date'])))
        if len(history)>=2:source=dict(source,independent_appearances=[x[0] for x in history])
    if not peers or (len(peers)==1 and len(history)<2):
        group=joint_witness(db,team,mid,pid,ctx['madrid_date'],source['sha256'],sides[side],
                            sides['away' if side=='home' else 'home'])
        require(group,'UNCONFIRMED_TEAMMATES')
        source=dict(source,joint_witness=group)
    require(person['status'] in ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE') and
            type(person['minutes']) is int and 0<=person['minutes']<=ctx['duration_minutes'],'SKY_PANEL_MINUTES')
    proof=dict(source,location='Final teams/'+side+'/'+str(number),match_id=mid,team=team,
               selection=digest(sides),team_appearance=previous[0],teammates=sorted(peers.values()),
               player=pid,identity=native,entry=person)
    result=write_fact(db,mid,pid,team,ctx['madrid_date'],native,person['status'],person['minutes'],
                      proof,'COMPLETE_MATCHDAY_SQUAD')
    require(result,'UNEXPECTED_EXISTING_APPEARANCE')
    return result[:3]


def panel_hits(db,pid,sides):
    names={normalized(db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()[0])}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='verified_name_aliases'").fetchone():
        names.update(normalized(x[0]) for x in db.execute("SELECT source_name FROM verified_name_aliases WHERE player_id=?",(pid,)))
    hits=[(s,n,p) for s,r in sides.items() for n,p in r.items() if normalized(p['name']) in names]
    return hits


def positive_only(db,ctx,source,sides,team,pid):
    require(set(sides)=={'home','away'} and all(sides.values()),'SKY_INCOMPLETE_PANEL')
    require(team in (ctx['home_team_key'],ctx['away_team_key']),'SKY_SIDE')
    side='home' if team==ctx['home_team_key'] else 'away'
    hits=panel_hits(db,pid,sides)
    require(hits,'LISTED_IDENTITY_NOT_RESOLVED')
    return listed(db,ctx,source,sides,team,pid,side,hits)


def exclude(db,ctx,source,sides,team,pid,reports):
    mid=ctx['match_id']
    day=ctx['madrid_date']
    require(team in (ctx['home_team_key'],ctx['away_team_key']),'SKY_SIDE')
    side='home' if team==ctx['home_team_key'] else 'away'
    # Partition before exclusion. Any possible listed identity must stay on the listed path.
    hits=panel_hits(db,pid,sides)
    if hits:return listed(db,ctx,source,sides,team,pid,side,hits)
    native,peers,distinct=bind(db,team,mid,pid,sides[side],ctx[side],day,reports,
                              opponent=sides['away' if side=='home' else 'home'],
                              alternative=lambda:shared_squad(db,team,mid,pid,day,source['sha256'],sides[side],
                                                               sides['away' if side=='home' else 'home']))
    require(db.execute("""SELECT count(DISTINCT player_id) FROM verified_identity_links
           WHERE provider='FotMob' AND provider_player_id=?""",(native,)).fetchone()[0]==1,'NONUNIQUE_ID')
    proof=dict(source,location='Final teams/'+side,match_id=mid,team=team,selection=digest(sides),
               teammates=peers,distinctions=distinct)
    claim=dict(match_id=mid,player_id=pid,represented_team_key=team,minutes=0,
               participation_status='NOT_IN_MATCHDAY_SQUAD',evidence_scope='COMPLETE_MATCHDAY_SQUAD',
               minutes_precision='EXPLICIT_NONPARTICIPATION',verification_status='VERIFIED_FULL_REPORT',
               revision=1,metadata_json=json.dumps(dict(source_provider='Sky',source=proof),sort_keys=True))
    require(select([dict(status=claim['participation_status'],minutes=0,provider='Sky')])['accepted'],'MINUTE_POLICY')
    require(verify_participation(db,mid,dict(claim,provider_player_id=native),proof,day,'BACKFILL')['decision']=='ACCEPT','NATIONAL_QUALITY')
    eid=evidence(db,proof,'COMPLETE_MATCHDAY_SQUAD','RAW_RESPONSE_VERIFIED')
    require(put_appearance(db,claim),'UNEXPECTED_EXISTING_APPEARANCE')
    db.execute('INSERT INTO international_fact_evidence VALUES(?,?,?,?,?,?,?)',
               (mid,pid,eid,'lineup_and_minutes',json.dumps(claim,sort_keys=True),1,'VERIFIED_SKY_MATCHDAY_EXCLUSION'))
    require(not put_appearance(db,claim),'NON_IDEMPOTENT_EXCLUSION')
    return [mid,pid,eid]


def roster_opportunities(db,ctx,sides,scope,blocked):
    """A complete retained sheet may also prove listed facts outside the initial absence queue."""
    day=ctx['madrid_date']
    people={int(pid) for f in scope.values() if f['unit']['start']<=day<f['unit']['end_exclusive']
            for pid in f['player_ids']}
    labels=defaultdict(set)
    for side,roster in sides.items():
        for person in roster.values():
            labels[normalized(person['name'])].add(ctx[side+'_team_key'])
    if not labels or not people:return []
    hits=defaultdict(set)
    query='SELECT player_id,display_name FROM players WHERE display_name IS NOT NULL'
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='verified_name_aliases'").fetchone():
        query+=' UNION ALL SELECT player_id,source_name FROM verified_name_aliases WHERE source_name IS NOT NULL'
    for pid,label in db.execute(query):
        if pid in people and pid not in blocked:
            hits[pid].update(labels.get(normalized(label),()))
    return [(next(iter(v)),p) for p,v in sorted(hits.items()) if len(v)==1]


def replay(db,jobs,requested,held,reports,read,scope=None):
    result=[]
    review=[]
    reasons={(x[0],x[1]):x[2] for x in held if isinstance(x,(tuple,list)) and len(x)==3 and isinstance(x[1],int)}
    for mid,job in jobs.items():
        people=[(team,pid) for (team,m,day),ids in requested.items() if m==mid and day==job['ctx']['madrid_date']
                for pid in sorted(ids) if reasons.get((m,pid),'').startswith('NO_REPORT_BINDING:')
                or reasons.get((m,pid)) in ('POSSIBLE_SHEET_PLAYER','UNCONFIRMED_TEAMMATES','AMBIGUOUS_PLAYER_NAME')]
        if not people and not (scope and any(v.get('token') for v in job['refs'].values())):continue
        try:
            refs=[r for r in job['refs'].values() if r.get('token')]
            require(len(refs)==1,'SKY_NOT_UNIQUE' if refs else 'SKY_NO_BODY')
            ref=refs[0]
            native=SKY.fullmatch(ref['url'])[1]
            require(not db.execute("""SELECT 1 FROM international_match_provider_ids WHERE provider='Sky'
                        AND provider_match_id=? AND match_id<>?""",(native,mid)).fetchone(),'SKY_NATIVE_CONFLICT')
            source,sides=panel(job['ctx'],ref,read(ref['token']))
        except (ValueError,TypeError,KeyError,IndexError,AttributeError) as exc:
            review.append([mid,None,str(exc)[:120]])
            continue
        if scope:
            blocked={p for m,p in reasons if m==mid}|{p for _,p in people}
            people.extend(roster_opportunities(db,job['ctx'],sides,scope,blocked))
        for team,pid in people:
            if db.execute('SELECT 1 FROM international_appearances WHERE match_id=? AND player_id=?',(mid,pid)).fetchone():continue
            db.execute('SAVEPOINT sky_appearance')
            try:
                if reasons.get((mid,pid),'').startswith('NO_REPORT_BINDING:'):
                    result.append(exclude(db,job['ctx'],source,sides,team,pid,reports))
                else:
                    result.append(positive_only(db,job['ctx'],source,sides,team,pid))
            except (ValueError,TypeError,KeyError,IndexError,AttributeError) as exc:
                db.execute('ROLLBACK TO sky_appearance')
                review.append([mid,pid,str(exc)[:120]])
            finally:db.execute('RELEASE sky_appearance')
    return result,review
