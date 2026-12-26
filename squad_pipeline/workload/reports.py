"""Bound official articles to observed facts before accepting an independent field."""
from collections import defaultdict,Counter
from datetime import date,timedelta
import json,re
from . import instant,key,dump,sources as src,membership,repository
from .resolve import Registry,score
from .offers import VERSION
from .. import managed_roster


def require(ok,reason):
    if not ok:raise ValueError(reason)


def align(names,teams):
    def words(s):
        return {src.norm(t) for t in s.split() if len(t)>3}
    return len(names)==len(teams)==2 and all(words(a)&words(b) and not words(a)&words(teams[1-i])
        for i,(a,b) in enumerate(zip(names,teams)))


def complete(db,g,c,p,native,teams,routes):
    mid=g['match_id']
    require(c in (g['home_id'],g['away_id']) and g['match_state']=='COMPLETED','side')
    require(not db.execute('select 1 from squad_observations where match_id=? and player_id=?',(mid,p)).fetchone(),'listed')
    require(not db.execute('select 1 from player_match_minutes where match_id=? and player_id=?',(mid,p)).fetchone(),'existing')
    require(not db.execute("select 1 from wl_gap where state='OPEN' and id=?",(key("identity_review",[mid,c,p]),)).fetchone(),'held')
    sheets=[]
    for uid,raw in db.execute("""select b.claim,f.payload from wl_binding b join wl_claim f on b.claim=f.id
            where b.mid=? and b.domain='CLUB' and b.source='FotMob'
            and not exists(select 1 from wl_superseded where old=b.claim)""",(mid,)):
        f=json.loads(raw)
        require(all(str(r.get('native'))!=native for side in f['sides'] for r in side),'listed')
        if f.get('personal') or not f.get('final') or not routes.admissible(dict(f,claim=uid)):continue
        if instant(f['kickoff'])!=instant(g['kickoff']) or not score(g['result']) or score(f['score'])!=score(g['result']):continue
        if str(f['comp'])!=str(g['competition_id']) or str(f['ids'][int(g['away_id']==c)])!=str(c):continue
        if teams and not align(f['names'],teams):continue
        if len(f['sides'])==2 and all(sum(x['role']=='starters' for x in s)==11 and len(s)>11 for s in f['sides']):
            sheets.append(uid)
    require(sheets,'complete_sheet')
    return sorted(sheets)


def interval(db,c,claim):
    start,end,n,loc=claim
    rows=list(db.execute("""select match_id,local_date from matches where local_date>? and local_date<?
        and (home_id=? or away_id=?) and match_state='COMPLETED'""",(start,end,c,c)))
    require(len(rows)==n,'count')
    scan=db.execute("""select items,proof from wl_scan where kind='club' and subject=? and verified=1
        and start<=? and stop>=? order by stamp desc limit 1""",(str(c),start,end)).fetchone()
    require(scan,'calendar')
    catalog={str(x['native']) for x in json.loads(scan[0]) if start<x['date']<end and x['catalog_completed']}
    binding={str(k):m for k,m in db.execute("""select provider_match_id,match_id from canonical_fixture_sources
            where domain='CLUB' and provider='FotMob'""")}
    require(len(catalog)==n and {binding.get(k) for k in catalog}=={m for m,d in rows},'calendar_mismatch')
    return [m for m,d in rows],scan[1]


def duty(db,scope,p,c,mid,profile,documents):
    data,proof=profile
    day,n,length,meta,opp,side=db.execute("""select madrid_date,minutes,b.duration_minutes,b.metadata_json,
        f.display_name,g.display_name from international_appearances a join international_matches b using(match_id)
        join football_teams f on f.team_key in (home_team_key,away_team_key) and f.team_key<>a.represented_team_key
        join football_teams g on g.team_key=a.represented_team_key where match_id=? and player_id=?
        and match_state='FINISHED' and f.level='SENIOR' and g.level='SENIOR'""",(mid,p)).fetchone() or (None,)*6
    require(day and scope.start<=day<=scope.end and n==length and n in (90,120),'scope')
    moves=[x for x in data['transfers'] if x['transferDate']<=day and not x.get('isRumour')]
    require(moves,'transfer')
    move=max(moves,key=lambda x:x['transferDate'])
    require(move['toClubId']==c and move['onLoan'] is False and not move.get('hasUncertainData')
        and sum(x['transferDate']==move['transferDate'] for x in moves)==1,'transfer')
    require(not any(x['teamId']!=c and x['startDate'][:10]<=day<(x.get('endDate') or '9999')[:10]
            for x in data['careerHistory']['careerItems']['senior']['teamEntries']),'conflict')
    name=data['name'].lower()
    competition=json.loads(meta)['competition'].lower()
    for rec,body in documents:
        if not all(x in body for x in (name,competition,side.lower(),opp.lower())):continue
        summary=re.search(re.escape(name)+r"[^.]{0,90}(?:ever-present|played all \d+ of|every (?:one|minute))",body)
        if not summary:continue
        for other,text in documents:
            if other['sha256']==rec['sha256'] or other['url']==rec['url']:continue
            match=re.search(re.escape(name)+r".{0,195}?\b(?:tutti i|all|full) (?:90|120)(?:'| minutes)",text)
            if not match:continue
            if not re.search(r"\b"+re.escape(name.split()[-1])+r"\b.{0,28}(?:ha giocato|è rimasto in campo|played)",match[0]):continue
            observed=max(x['acquired_at'][:10] for x in (rec,other))
            require(day<=observed<=scope.end and membership.classify(db,p,day)[0]=='insufficient','prior')
            anchor=db.execute("""select event_id from club_management_events where club_id=? and player_id=? and status='FIRST_TEAM'
                and verification_status='VERIFIED' and coalesce(effective_from,observed_on)>? and observed_on<=?
                order by coalesce(effective_from,observed_on),event_id limit 1""",(c,p,day,observed)).fetchone()
            require(anchor,'anchor')
            evidence=[dict(source=r,locator=list(hit.span())) for r,hit in ((rec,summary),(other,match))]
            evidence.append(dict(profile=proof,move=move,anchor=anchor[0],match=mid,minutes=n,side=side,opponent=opp))
            stop=(date.fromisoformat(day)+timedelta(days=1)).isoformat()
            managed_roster.add_event(db,c,p,'FIRST_TEAM',day,observed,evidence,
                'Club duty summary, match report and verified transfer on this day',end_exclusive=stop,precision='MATCH_DAY')
            require(membership.classify(db,p,day)[0]=='resolved','ambiguous')
            return
    raise ValueError('duty_corroboration')


def apply_reports(flow,profiles):
    db,scope=flow.db,flow.scope
    reg=Registry(db,{})
    reasons=Counter()
    native=defaultdict(set)
    for (srcname,uid),people in reg.ids.items():
        if srcname=='FotMob' and len(people)==1:native[next(iter(people))].add(str(uid))
    open_rows=[json.loads(x) for x, in db.execute("select subject from wl_gap where state='OPEN' and kind='field'")]
    games={g['match_id']:g for g in db.execute("select * from matches where match_state='COMPLETED'")}
    names=flow.names
    names.update(db.execute("SELECT player_id,display_name FROM players"))
    from .bounded import development_day
    for domain,mid,c,p,field in open_rows:
        if domain!='CLUB' or field!='management' or p not in profiles or mid not in games:continue
        if c not in flow.clubs or flow.clubs[c]['canonical_slug']!='bayern':continue
        card=flow.cards.get(src.norm(names[p]))
        if not card or native[p]!={str(profiles[p][0]['id'])}:continue
        for story in flow.stories.values():
            if src.norm(names[p]) not in src.norm(story[1].split('|')[0]):continue
            try:
                with repository.group(db):
                    development_day(db,scope,flow.clubs[c],p,games[mid],profiles[p],card,story,flow.live.routes)
                reasons['service_day']+=1
                break
            except (ValueError,KeyError,TypeError,IndexError,AttributeError) as exc:reasons[str(exc)[:45]]+=1
    roster=membership.roster(db,scope.start,(date.fromisoformat(scope.end)+timedelta(days=1)).isoformat())
    docs=[]
    for u,(r,raw) in flow.bodies.items():
        if u.startswith(('https://www.inter.it/en/news/','https://www.inter.it/it/notizie/')):
            docs.append((r,src.article(raw).lower()))
    if len(docs)>=2:
        for domain,mid,team,p,field in open_rows:
            if domain!='NATIONAL' or field!='management' or p not in profiles:continue
            data,proof=profiles[p]
            if native[p]!={str(data['id'])} or src.norm(data.get('name'))!=src.norm(names.get(p)):continue
            for c,club in flow.clubs.items():
                if club['canonical_slug']!='inter' or (c,p) not in roster:continue
                try:
                    with repository.group(db):duty(db,scope,p,c,mid,profiles[p],docs)
                    reasons['service_day']+=1
                except (TypeError,KeyError,ValueError,IndexError) as e:reasons[str(e)[:45]]+=1
    for u,(r,raw) in flow.bodies.items():
        if not u.startswith('https://www.bundesliga.com/en/bundesliga/'):continue
        is_game=u.endswith('/liveticker')
        if not is_game and '/news/' not in u:continue
        try:
            text=src.article(raw)
            at,teams=src.ticker(raw,u) if is_game else (None,None)
        except (ValueError,KeyError,TypeError) as e:
            reasons[str(e)]+=1
            continue
        for domain,mid,c,p,field in open_rows:
            if domain!='CLUB' or field!='participation' or mid not in games or not p:continue
            if flow.clubs.get(c,{}).get('canonical_slug')!='bayern' or len(native[p])!=1:continue
            g=games[mid]
            day=g['local_date']
            if not scope.start<=day<=min(scope.end,r['acquired_at'][:10]) or not membership.managed(roster.get((c,p),[]),day):continue
            if at and (abs((instant(g['kickoff'])-at).total_seconds())>90 or
                    json.loads(g['metadata_json'])['competition'].lower() not in ('bundesliga','german bundesliga')):continue
            signature=key(VERSION,u,r['sha256'],c,mid,p,day,roster.get((c,p)),sorted(native[p]),
                          sorted(flow.live.routes.held),g['kickoff'],g['result'])
            if signature in flow.processed:continue
            flow.processed.add(signature)
            full=names[p]
            surname=src.norm(full.split()[-1])
            unique=sum(src.norm(names[q].split()[-1])==surname for club,q in roster if club==c and q in names)==1
            try:
                proof=None
                if is_game:
                    loc=src.explicit_absence(text,full,unique)
                    require(loc,'no_statement')
                else:
                    run=src.series(text,full,raw)
                    require(run and run[0]<day<run[1]<=r['acquired_at'][:10],'no_span')
                    ids,proof=interval(db,c,run)
                    require(mid in ids,'wrong_span')
                    loc=run[-1]
                require(membership.classify(db,p,day)[0]=='resolved','service')
                sheets=complete(db,g,c,p,next(iter(native[p])),teams,flow.live.routes)
                dep=key(VERSION,c,mid,p,sheets,proof,loc)
                with repository.group(db):
                    uid=repository.record(db,r,'article/'+str(loc[0]),dict(side=c,mid=mid,player=str(p),
                        location=loc,day=day,sheets=sheets,calendar=proof,article=r['sha256']))
                    repository.apply(db,'CLUB',mid,c,p,'NOT_IN_MATCHDAY_SQUAD',0,
                        'explicit_unavailability',[uid],day,scope.stamp)
                    db.execute('insert or ignore into wl_observed values(?,?,?,?,?)',(u,r['sha256'],'absence',dep,uid))
                reasons['absence']+=1
            except (ValueError,KeyError,TypeError,IndexError) as exc:reasons[str(exc)[:45]]+=1
    return reasons
