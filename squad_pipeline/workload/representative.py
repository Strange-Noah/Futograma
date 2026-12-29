"""Independent senior match directory, not a shirt-number identity resolver."""
from collections import defaultdict
from datetime import datetime
import html
import json
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .visibility import visible
from . import instant, repository, sources, key, dump
from .sources import norm
from .resolve import score
from .scope import PLAYED
from .dimensions import sheet

ROOT='https://www.skysports.com'
LABELS={'77':('fifaworldcup','worldcup'),'9806':('uefanationsleague',),
        '9807':('uefanationsleague',),'114':('internationalfriendly','internationalfriendlies'),
        '10608':('africacupofnationsqualification','africacupofnationsqualifying'),
        '9821':('concacafnationsleague',)}


def country(label):
    # Provider-specific, senior national team synonyms only. Club teams,
    # women's and age-group suffixes deliberately remain distinct.
    token=norm(label)
    return {'turkiye':'turkey','czechrepublic':'czechia','unitedstates':'usa',
            'unitedstatesofamerica':'usa','korearepublic':'southkorea',
            'cotedivoire':'ivorycoast','republicofireland':'ireland'}.get(token,token)


def senior(db):
    if not db.execute("select 1 from sqlite_master where name='football_teams'").fetchone():return {}
    return {k:n for k,n in db.execute("""select team_key,display_name from football_teams
            where team_type='NATIONAL' and level='SENIOR' and verification_status='EVIDENCED_MATCH_PARTICIPANT'""")}


def offered(flow,needs):
    countries=senior(flow.db)
    requests=defaultdict(set)
    for uid,n in needs.items():
        for raw in json.loads(n['affected']):
            d,m,t,p=json.loads(raw)
            if d!='NATIONAL' or t not in countries:continue
            match=flow.db.execute('select * from international_matches where match_id=?',(m,)).fetchone()
            if not match or match['match_state'] not in ('COMPLETED','FINISHED') or match['competition_key'] not in LABELS:continue
            name=countries[t].lower().replace(' ','-')
            if country(name)=='turkey':name='turkey'
            if country(name)=='czechia':name='czech-republic'
            if not re.fullmatch('[a-z-]{3,40}',name):continue
            day=instant(match['kickoff_utc']).astimezone(ZoneInfo('Europe/London')).date().isoformat()
            u=ROOT+'/'+name+'-scores-fixtures/'+day[:7]+'-01'
            requests[u].add(uid)
            if u in flow.indices and not flow.international.get(m):
                other=countries.get(match['home_team_key'] if t==match['away_team_key'] else match['away_team_key'],'')
                slug=other.lower().replace(' ','-')
                if country(other)=='turkey':slug='turkey'
                if country(other)=='czechia':slug='czech-republic'
                if re.fullmatch('[a-z-]{3,40}',slug):
                    requests[ROOT+'/'+slug+'-scores-fixtures/'+day[:7]+'-01'].add(uid)
            for k,landing in flow.international.get(m,{}).items():
                yield k,'national_sheet',landing['digest'],{uid}
    for u,group in requests.items():yield u,'national_index','senior_calendar',group


def family(label,comp):
    return any(norm(label).startswith(k) for k in LABELS.get(str(comp),()))


def result(flow,game):
    # Legacy international matches may lack a canonical score. Use the
    # unanimously bound, admissible match-day reports, including player logs.
    mid=game['match_id']
    if not hasattr(flow,'final_scores'):flow.final_scores={}
    if mid not in flow.final_scores:
        scores={score(game['score'])}
        proof=[]
        for uid,raw in flow.db.execute("""select b.claim,c.payload from wl_binding b join wl_claim c on c.id=b.claim
                where b.mid=? and not exists(select 1 from wl_superseded where old=b.claim)""",(mid,)):
            f=json.loads(raw)
            if not f.get('national') or not f.get('final') or not f.get('source'):continue
            if not flow.live.routes.admissible(dict(f,claim=uid)):continue
            if not visible(flow.scope,f['source'].get('acquired_at')):continue
            if str(f.get('comp'))!=game['competition_key'] or instant(f['kickoff'])!=instant(game['kickoff_utc']):continue
            if not score(f.get('score')):continue
            scores.add(score(f['score']))
            proof.append(uid)
        scores.discard(None)
        flow.final_scores[mid]=(next(iter(scores)) if len(scores)==1 else None,sorted(proof))
    return flow.final_scores[mid]


def observe(flow,rec,raw):
    url=rec['url']
    if not re.fullmatch(r'https://www\.skysports\.com/[a-z-]+-scores-fixtures/\d{4}-\d\d-01',url):return
    names=senior(flow.db)
    games=defaultdict(list)
    for row in flow.db.execute("""select * from international_matches where match_state in ('COMPLETED','FINISHED')
        and madrid_date between ? and ?""",(flow.scope.start,flow.scope.end)):
        if row['home_team_key'] not in names or row['away_team_key'] not in names:continue
        time=instant(row['kickoff_utc']).astimezone(ZoneInfo('Europe/London'))
        if time.date().isoformat()[:7]!=url[-10:-3]:continue
        games[tuple(country(names[row[k+'_team_key']]) for k in ('home','away'))].append(row)
    for blob in re.findall(r'data-state="([^"<>]*&quot;matchURL&quot;[^"<>]*)"',raw):
        try:
            j=json.loads(html.unescape(blob))
            if not j['isResult'] or j.get('isAbandoned') or j.get('isCancelled'):continue
            path=j['matchURL']
            if not re.fullmatch(r'/football/[a-z0-9-]+/[0-9]+',path) or path.split('/')[-1]!=str(j['id']):continue
            sides=[j['teams'][s] for s in ('home','away')]
            labels=[s['name']['full'] for s in sides]
            ids=[str(s['id']) for s in sides]
            if len(set(ids))!=2:continue
            comp=j['competition']['name']['full']
            for row in games[tuple(map(country,labels))]:
                at=instant(row['kickoff_utc']).astimezone(ZoneInfo('Europe/London'))
                if at.strftime('%H:%M')!=j['start']['time'] or not re.search(
                    r'\b'+str(at.day)+r'(st|nd|rd|th)?\s+'+at.strftime('%B')+r'\b',j['start']['date']):continue
                if not family(comp,row['competition_key']) or re.search('women|u[12][0-9]|under[- ]',comp,re.I):continue
                resolved,claims=result(flow,row)
                if resolved!='-'.join(str(s['score']['current']) for s in sides):continue
                target=ROOT+path.rsplit('/',1)[0]+'/teams/'+str(j['id'])
                flow.international[row['match_id']][target]=dict(digest=rec['sha256'],url=url,teams=labels,ids=ids,comp=comp,score=resolved,claims=claims)
        except (KeyError,ValueError,IndexError,TypeError,AttributeError):continue


def final_rows(flow,games,needs,natives,counts):
    db=flow.db
    candidates=defaultdict(list)
    if not flow.international:return
    if not hasattr(flow,"lineups"):flow.lineups={}
    aliases=defaultdict(set)
    for pid,name in db.execute('select player_id,source_name from verified_name_aliases union select player_id,display_name from players'):
        if name:aliases[norm(name)].add(pid)
    for d,m,t,p,field in needs:
        if d!='NATIONAL' or field not in ('participation','role','minutes') or m not in flow.international:continue
        if len(natives[p])!=1:continue
        match=db.execute('select * from international_matches where match_id=?',(m,)).fetchone()
        side=int(match['away_team_key']==t)
        if match['home_team_key']!=t and not side:continue
        for url,landing in flow.international[m].items():
            if url not in flow.bodies or url in flow.live.routes.network:continue
            rec,raw=flow.bodies[url]
            dep=key(rec['sha256'],landing,m,t,p,field,sorted(natives[p]),
                    sorted(name for name,ids in aliases.items() if ids=={p}),sorted(flow.live.routes.held))
            if dep in flow.intl_processed:continue
            flow.intl_processed.add(dep)
            try:
                token=(url,rec['sha256'])
                if token not in flow.lineups:
                    flow.lineups[token]=sources.sky(raw,url,{},representative=True)
                page=flow.lineups[token]
                if not page['final']:raise ValueError('result_status')
                if page['duration']==120 and match['duration_minutes']!=120:raise ValueError('extra_time')
                if instant(page['kickoff'])!=instant(match['kickoff_utc']):raise ValueError('time')
                if [norm(n) for n in page['names']]!=[norm(n) for n in landing['teams']]:raise ValueError('teams')
                if score(page['score'])!=landing['score']:raise ValueError('score')
                if instant(rec['acquired_at'])<instant(page['kickoff']):raise ValueError('acquired')
                if not family(page['fixture_label'].split('. ',1)[-1],match['competition_key']):raise ValueError('competition')
                actors=page['sides'][side]
                hit=[r for r in actors if aliases[norm(r['name'])]=={p}]
                # A mononym requires a verified full alias on the same
                # established international appearance.
                if any(len(r['name'].split())<2 for r in hit):
                    if not repository.fact(db,'NATIONAL',m,t,p):raise ValueError('name')
                    if not db.execute('select 1 from verified_name_aliases where player_id=? and source_name=?',(p,hit[0]['name'])).fetchone():
                        raise ValueError('short_alias')
                if len(hit)!=1:raise ValueError('named_actor')
                row=hit[0]
                if flow.live.routes.protected(dict(source=rec),row):raise ValueError('held')
                if row['state'] not in PLAYED:raise ValueError('bench_not_proved')
                bound=repository.fact(db,'NATIONAL',m,t,p)
                # For a new key require an individual match bridge, not just the
                # team selection window. A role can use the existing appearance.
                if not bound:
                    # Full name plus independent, stable senior identity on
                    # this team. Never promote a calendar link into a cap.
                    previous=db.execute('''select match_id from international_appearances join international_matches using(match_id)
                         where represented_team_key=? and player_id=? and match_id<>? and madrid_date between ? and ?
                         and participation_status in ('STARTER','SUBSTITUTE_USED','APPEARED')''',
                         (t,p,m,flow.scope.start,match['madrid_date'])).fetchall()
                    if not previous:raise ValueError('match_identity')
                    if db.execute("select 1 from international_appearances where match_id=? and player_id=? and represented_team_key<>?",(m,p,t)).fetchone():
                        raise ValueError('opponent')
                    landing=dict(landing,previous_matches=sorted(a[0] for a in previous))
                    bound=dict(participation_status='APPEARED',minutes=None)
                    if (match['duration_minutes'] in (90,120) and page['duration']==match['duration_minutes']
                            and sheet(actors,page['duration']) is not None):
                        bound['minutes']=row.get('derived')
                if bound['participation_status']!='APPEARED':continue
                if not row['name']:raise ValueError('name')
                if row['state']==sources.START and sum(r['role']=='starters' for r in actors)!=11:raise ValueError('xi')
                if row['state']==sources.SUB and sum(a=='in' for a,_ in row['events'])!=1:raise ValueError('sub')
                if 'sequence' in row['issues'] or row['shirt'] and sum(r['shirt']==row['shirt'] for r in actors)!=1:raise ValueError('event')
                candidates[m,t,p,match['madrid_date']].append((rec,landing,row,bound['minutes']))
            except (KeyError,ValueError,TypeError,IndexError,AttributeError,StopIteration) as exc:
                counts['international:'+str(exc)[:38]]+=1
    for (m,t,p,day),rows in candidates.items():
        if len({r[2]['state'] for r in rows})!=1:counts['role_conflict']+=1;continue
        with repository.group(db):
            claims=[repository.record(db,rec,'international_role/'+m,dict(actor=row,team=t,pid=p,match=m,directory=landing))
                    for rec,landing,row,n in rows]
            rec,landing,row,n=rows[0]
            mode='interval' if n is not None and not repository.fact(db,'NATIONAL',m,t,p) else 'verified_role'
            if repository.apply(db,'NATIONAL',m,t,p,row['state'],n,mode,claims,day,flow.scope.stamp)!='same':
                counts['role_fact']+=1
