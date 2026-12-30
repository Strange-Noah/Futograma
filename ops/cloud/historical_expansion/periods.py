"""Bounded senior histories, corroborated using independent dated match and registration records."""
from collections import defaultdict
from datetime import date,datetime
import html
import json
import re
from urllib.parse import quote,unquote,urljoin
from .intake import data,previous,read,require
from .official import age,evidence,dated_players
from .tenure import text, date_value
from ops.cloud.historical_workload.identity import key
from ops.cloud.historical_workload.view import plus,active
from squad_pipeline.managed_roster import POSITIVE

DATES = re.compile(r'\b(\d{1,2} [A-Z][a-z]+ 20\d\d)\b')


def clean(source):
    return re.sub(r"""(?is)\sdata-(?:mw|parsoid)=(?:'[^']*'|"[^"]*")""",'',source)


def links(row,base):
    for href,name in re.findall(r'(?is)<a\b[^>]*?href="([^"]+)"[^>]*>(.*?)</a>',row):
        url=urljoin(base,html.unescape(href))
        if not url.startswith('https://en.wikipedia.org/wiki/') or '#' in url:
            continue
        yield quote(unquote(url),safe=':/_()-'),text(name)


def transfers(source,url):
    parts=re.split('(?is)<h[234][^>]*>(.*?)</h[234]>',clean(source))
    for i in range(1,len(parts),2):
        heading=text(parts[i])
        if heading not in ('Players','First-team squad','Reserve team','In','Out','Loans in','Loans out'):
            continue
        remaining=0
        inherited=None
        for row in re.findall('(?is)<tr\\b[^>]*>(.*?)</tr>',parts[i+1]):
            line=text(row)
            if not line or len(line)>260:
                continue
            dates=DATES.findall(line)
            day=None
            if heading in ('In','Out','Loans in','Loans out'):
                if remaining:
                    day=inherited
                    remaining-=1
                elif dates:
                    try:
                        day=datetime.strptime(dates[0],'%d %B %Y').date().isoformat()
                    except ValueError:
                        continue
                    inherited=day
                    for attrs,cell in re.findall('(?is)<td([^>]*)>(.*?)</td>',row):
                        span=re.search(r'rowspan="(\d+)"',attrs)
                        if span and dates[0] in text(cell):
                            remaining=int(span[1])-1
                if not day:
                    continue
            for route,name in links(row,url):
                if name:
                    yield route,name,heading,day,line


def profile(raw):
    page=clean(raw)
    births=set(re.findall('class="bday"[^>]*>(\\d{4}-\\d{2}-\\d{2})',page))
    chunks=re.split(r'(?i)>\s*Senior career',page,maxsplit=1)
    if len(births)!=1 or len(chunks)!=2:
        return None,[]
    section=re.split('(?is)International career|Managerial career|</table>',chunks[1])[0]
    spells=[]
    for tr in re.findall('(?is)<tr\\b.*?</tr>',section):
        cells=[text(c) for c in re.findall('(?is)<t[dh]\\b[^>]*>(.*?)</t[dh]>',tr)]
        if len(cells)<2:
            continue
        years=re.fullmatch(r'(\d{4})(?:[–-](\d{4})?)?',cells[0].replace(' ',''))
        if not years:
            continue
        team=cells[1].replace('→','').replace('(loan)','').strip()
        start=int(years[1])
        end=int(years[2]) if years[2] else start if len(cells[0])==4 else 9999
        spells.append([start,end,team,'(loan)' in cells[1] or '→' in cells[1]])
    return date.fromisoformat(next(iter(births))),spells


def interior(history,club,edges,lo,hi):
    """Leave transfer and loan boundary days open. Never assume a post-loan return."""
    own=[r for r in history if key(r[2])==key(club) and not r[3]]
    for year,last,_,_ in own:
        inbound=[d for h,d in edges if h=='In' and int(d[:4])==year]
        outbound=[d for h,d in edges if h in ('Out','Loans out') and int(d[:4])==last]
        a=plus(inbound[0],1) if len(set(inbound))==1 else f'{year+1:04}-01-01'
        b=outbound[0] if len(set(outbound))==1 else f'{last:04}-01-01'
        for first,end,other,loan in history:
            if key(other)==key(club) or end<year or first>last:
                continue
            if not loan:
                if end==year or first==last:
                    continue
                if end>=year and first<=last:
                    if end<last:
                        a=max(a,f'{end+1:04}-01-01')
                    else:
                        b=min(b,f'{first:04}-01-01')
                continue
            out=[d for h,d in edges if h in ('Out','Loans out') and int(d[:4])==first]
            back=[d for h,d in edges if h=='In' and int(d[:4])==end]
            left=out[0] if len(set(out))==1 else f'{first:04}-01-01'
            if left>=b:
                continue
            if len(set(back))==1 and back[0]>=left:
                a=max(a,plus(back[0],1))
            elif end<last and end<int(lo[:4]):
                a=max(a,f'{end+1:04}-01-01')
            else:
                b=min(b,left)
        for h,d in edges:
            if h in ('Out','Loans out') and a<d<b:
                b=d
            if h=='In' and a<d<b:
                a=plus(d,1)
        if max(a,lo)<min(b,hi):
            yield max(a,lo),min(b,hi)


def notices(work):
    index=work/'transfer-sources.json'
    if not index.is_file():
        return {}
    catalogue=read(index)
    found=defaultdict(list)
    for host in ('www.liverpoolfc.com','www.realmadrid.com','www.managingmadrid.com'):
        folder=work/('moves-'+host)
        for url,rec in previous(folder).items():
            if not url.startswith('https://'+host+'/') or url not in catalogue:
                continue
            page=data(rec,folder).decode()
            titles=re.findall('(?is)<title[^>]*>(.*?)</title>',page.split('</head>')[0])
            if len(titles)!=1:
                continue
            headline=text(titles[0])
            visible=text(re.sub(r'(?is)<(script|style).*?</\1>','',page))
            publication=re.search(r'"datePublished"\s*:\s*"(\d{4}-\d\d-\d\d)',page)
            for item in catalogue[url]:
                name=item['display'].replace('-',' ').split()
                if not name or key(name[-1]) not in key(headline) or len(key(name[-1]))<4:
                    continue
                proof=dict(url=url,sha256=rec['sha256'],title=headline,day=publication[1] if publication else None)
                claim=re.search(r'\b'+re.escape(name[-1])+r' spent the (\d{4})-(\d\d) season as a ([\w ]+?) player wearing number (\d+)',visible)
                if claim and 'register' in headline.lower() and 'first team' in headline.lower():
                    proof['reserve']=list(claim.groups())
                found[item['cid'],item['pid'],item['url'],item['label']].append(proof)
    return found


def expiry_articles(work,page,entries,club,history):
    """Only follow cached outbound links. Require the joining club, name, old club and an explicit expiry."""
    for folder in sorted(work.glob('notice-*')):
        for url,rec in previous(folder).items():
            if url not in page or not url.startswith('https://'+folder.name[len('notice-'):]+'/news/'):
                continue
            host=folder.name[len('notice-'):]
            if not any(key(n) in key(host.split('.')[1]) and len(key(n))>=6 for _,_,n,l in history if not l):
                continue
            raw=data(rec,folder).decode()
            visible=text(re.sub(r'(?is)<(script|style).*?</\1>','',raw))
            stamp=re.search(r'publication-date="(\d{4})-\d\d-\d\d"',raw)
            move=re.search(r'announce the signing of ([^.]{3,60})[.].{0,210}?will join the Club on (\d+ [A-Z][a-z]+) following the expiration of his contract at ([^.]+)[.]',visible)
            if not move or not stamp or key(move[1]) not in {key(x['name']) for x in entries} or key(move[3])!=key(club):
                continue
            day=datetime.strptime(move[2]+' '+stamp[1],'%d %B %Y').date().isoformat()
            if not any(year==int(stamp[1]) and key(n) in key(host.split('.')[1]) for year,z,n,l in history if not l):
                continue
            yield dict(day=day,url=url,sha256=rec['sha256'],location='Contract expiration',name=move[1])


def loan_dates(raw,history,club):
    found=[]
    for node in re.findall(r'(?is)<p\b[^>]*>(.*?)</p>',clean(raw)):
        paragraph=text(node)
        for match in re.finditer(r'On (\d+ [A-Z][a-z]+ \d{4}), ([^.]{1,230})',paragraph):
            sentence=match[2]
            if not re.search(r'(?i)\bloan(?:ed)?\b',sentence) or not re.search(r'joined|was loaned|sent on a loan',sentence):
                continue
            try:
                stamp=datetime.strptime(match[1],'%d %B %Y').date().isoformat()
            except ValueError:
                continue
            for y,z,n,l in history:
                if l and y==int(stamp[:4]) and key(n)!=key(club) and len(key(n))>=4 and key(n) in key(sentence):
                    found.append([stamp,n,match[0]])
    return found


def apply(db,job,events):
    db.execute('create table intake_intervals(cid integer,pid integer,state text,body text,primary key(cid,pid))')
    inputs=job.work/'season-index.json'
    if not inputs.exists():
        return
    articles=notices(job.work)
    registry=defaultdict(set)
    born_index=defaultdict(set)
    names=defaultdict(set)
    for cid,pid,name in db.execute('select distinct club_id,player_id,source_name from squad_observations'):
        names[cid,key(name)].add(pid)
    for cid,pid,season,name,birth in db.execute("select club_id,pid,season,json_extract(proof,'$.name'),json_extract(proof,'$.row[2]') from intake_register"):
        try:
            born_index[cid,datetime.strptime(birth,'%d %b %Y').date()].add((pid,name))
        except (TypeError,ValueError):
            pass
        names[cid,key(name)].add(pid)
        registry[cid,pid].add(season)
    _,days=dated_players(db,job)
    docs=previous(job.work/'season-pages')
    people=previous(job.work/'person-pages')
    declarations=defaultdict(list)
    bindings=defaultdict(set)
    for spec in read(inputs):
        cid,url,season=spec['cid'],spec['url'],spec['season']
        cfg=job.teams[str(cid)]
        if url not in docs or season not in job.scope['seasons']:
            continue
        received=data(docs[url],job.work/'season-pages').decode()
        title=text(re.search('(?is)<title[^>]*>(.*?)</title>',received)[1])
        require(title.startswith(season.replace('/','–')+' '+spec['name']+' season') and
                key(spec['name']) in {key(cfg['name']+affix) for affix in ('',' F.C.',' CF')},'CLUB_SEASON_LABEL')
        for route,name,section,stamp,row in transfers(received,url):
            choices=names.get((cid,key(name)),set())
            if not choices and route in people and len(name.split())>=2:
                dob,_=profile(data(people[route],job.work/'person-pages').decode())
                candidates=born_index.get((cid,dob),set())
                choices={p for p,n in candidates if key(n.split()[-1])==key(name.split()[-1]) and
                         key(n)[:2]==key(name)[:2]}
            if route not in people or len(choices)!=1:
                continue
            pid,=choices
            bindings[route].add(pid)
            declarations[cid,pid].append(dict(url=url,sha256=docs[url]['sha256'],row=row,
                    section=section,day=stamp,profile=route,season=season,name=name,
                    notices=articles.get((cid,pid,url,row),[])))
    lo,hi=db.execute('select min(start),max(end_exclusive) from intake_units').fetchone()
    for (cid,pid),entries in sorted(declarations.items()):
        routes={a['profile'] for a in entries}
        if len(routes)!=1:
            continue
        route,=routes
        if bindings[route]!={pid}:
            continue
        person=people[route]
        raw=data(person,job.work/'person-pages').decode()
        born,history=profile(raw)
        samples=[x for x in days[cid,pid] if type(x[1])==int]
        confirmed={e['day'] for e in entries for n in e['notices'] if e['day'] and n['day']==e['day']}
        if not born or not samples or any(age(born,d)!=v for d,v,*_ in samples):
            continue
        if len(set(x[0] for x in samples))<2 and len(confirmed)<2:
            continue
        moves={(r['section'],r['day']) for r in entries if r['day']}
        senior={r['season'] for r in entries if r['section'] in ('First-team squad','Players')
                and 'on loan' not in r['row']}
        tagged=registry[cid,pid]|senior
        # Departures may have disappeared from the final squad page.
        if tagged:
            tagged.update(r['season'] for r in entries if r['section']=='Out' and
                          int(r['season'][:4])<=int(r['day'][:4]) and r['day']>=r['season'][:4]+'-07-01')
        club=job.teams[str(cid)]['name']
        proof=dict(url=route,sha256=person['sha256'],provider='Wikipedia',location='Senior career',
                   age_checks=[samples[0],samples[-1]],birth=born.isoformat(),history=history,
                   seasons=entries,corroborated=sorted(registry[cid,pid]),club=club)
        proof['dated_loans']=loan_dates(raw,history,club)
        proof['expiry']=list(expiry_articles(job.work,raw,entries,club,history))
        if len(proof['expiry'])==1:
            moves.add(('Out',proof['expiry'][0]['day']))
        # A later dated loan can bound earlier workload, never prove a return.
        for day,other,claim in proof['dated_loans']:
            if day>=hi and not any(k in ('Out','Loans out') and d[:4]==day[:4] for k,d in moves):
                moves.add(('Loans out',day))
        observed=person['response_timestamp'][:10]
        boundaries=[]
        if len(set(x[0] for x in samples))<2:
            tagged.clear()
        for start,end in interior(history,club,moves,lo,min(hi,observed)):
            for season in sorted(tagged):
                first=int(season[:4])
                a,b=max(start,f'{first}-07-01'),min(end,f'{first+1}-07-01')
                if a>=b or not any(a<=d<b for d,*_ in samples):
                    continue
                # A senior register or explicit senior squad plus matched age,
                # exact identity and an independently audited league appearance.
                if not db.execute("""select 1 from player_match_minutes p join matches m using(match_id)
                          where p.club_id=? and p.player_id=? and m.competition_id=? and p.minutes>0 and
                          m.local_date>=? and m.local_date<?""",(cid,pid,job.teams[str(cid)]['league'],a,b)).fetchone():
                    continue
                if any(r['season']==season and r['section']=='Reserve team' for r in entries):
                    continue
                if evidence(db,events,pid,cid,a,b,'FIRST_TEAM',observed,proof,'DAY','SENIOR_HISTORY_INTERIOR'):
                    boundaries.append([a,b])
        # Borrowing is separate from the parent contract. Require both a
        # dated inbound loan and a corroborating season register. The last
        # observed day bounds the proof, not the contractual end.
        for entry in entries:
            season=entry['season']
            if not (entry['section']=='In' and 'Loan' in entry['row'] and 'return' not in entry['row'].lower()
                    and 'End of loan' not in entry['row'] and season in registry[cid,pid]):
                continue
            if not any(l and y==int(entry['day'][:4]) and key(n)==key(club) for y,z,n,l in history):
                continue
            a=max(lo,plus(entry['day'],1))
            ceiling=min(hi,observed,str(int(season[:4])+1)+'-07-01',
                        min((d for k,d in moves if d>=a),default=hi))
            verified=[d for d,*_ in samples if a<=d<ceiling]
            if len(set(verified))<2 or any(k=='LOAN_IN' for c,x,y,k,t in events[str(pid)] if c==cid):
                continue
            b=plus(max(verified),1)
            if any(c==cid and x==a for c,x,y,k,t in events[str(pid)]):
                continue
            if evidence(db,events,pid,cid,a,b,'LOAN_IN',observed,proof,'DAY','DATED_LOAN_THROUGH_OBSERVATION'):
                boundaries.append([a,b])
        # A year-only exit is not an exact day. Bound the end by an
        # independent verified senior league appearance in that very year.
        for year,last,label,loan in history:
            if loan or key(label)!=key(club) or last>=int(hi[:4])+1:
                continue
            if any(k in ('Out','Loans out') and int(d[:4])==last for k,d in moves):
                continue
            if any(y<=last<=z and lk for y,z,_,lk in history):
                continue
            if not any(a<b==str(last)+'-01-01' for a,b in boundaries):
                continue
            for season in sorted(registry[cid,pid]):
                a=max(str(last)+'-01-01',season[:4]+'-07-01',lo)
                last_game=db.execute('''select max(m.local_date) from player_match_minutes p join matches m using(match_id)
                         join intake_sides s using(club_id,match_id)
                         where p.club_id=? and p.player_id=? and m.competition_id=? and p.minutes>0
                         and s.unit like ? and m.local_date>=? and m.local_date<?''',
                         (cid,pid,job.teams[str(cid)]['league'],'%:'+season+'-%',a,min(hi,observed,str(last+1)+'-01-01'))).fetchone()[0]
                if last_game and a==str(last)+'-01-01':
                    b=plus(last_game,1)
                    if evidence(db,events,pid,cid,a,b,'FIRST_TEAM',observed,dict(proof,last_game=last_game),
                                'DAY','SENIOR_HISTORY_THROUGH_VERIFIED_APPEARANCE'):
                        boundaries.append([a,b])
        db.execute('insert into intake_intervals values(?,?,?,?)',
                   (cid,pid,'INTERIOR' if boundaries else 'REVIEW',json.dumps(dict(proof,intervals=boundaries),ensure_ascii=False)))
    print('senior periods',list(map(tuple,db.execute('select state,count(*) from intake_intervals group by state'))))


def outside(proof,career,day,events,cid):
    """Day-specific exclusion. No conclusion from non-selection or the absence of a cap."""
    if active(events,day).get(cid):
        return None
    for other,a,b,k,token in events:
        if other!=cid and k in POSITIVE and a<=day<b and active(events,day).get(other)==k:
            return dict(status='OTHER_CLUB_ON_DAY',other=other,kind=k,sha256=token)
    club=key(proof.get('club'))
    own=[r for r in proof.get('history',[]) if key(r[2])==club]
    if len(own)!=1:
        return None
    start,last=own[0][:2]
    moves=[r for r in proof['seasons'] if r['day']]
    joins={r['day'] for r in moves if r['section']=='In' and int(r['day'][:4])==start
           and not any(w in r['row'].lower() for w in ('promotion','end of loan','return'))}
    exits={r['day'] for r in moves if r['section']=='Out' and int(r['day'][:4])==last
           and 'loan' not in r['row'].lower()}
    for row in career.get('history',[]):
        if len(row)==4 and key(row[0])==club and not row[3]:
            if row[1]:
                joins.add(date_value(row[1]))
            if row[2]:
                exits.add(date_value(row[2]))
    ref=dict(sha256=proof['sha256'],history=career.get('sha256'),club=proof['club'])
    if not own[0][3]:
        for r in moves:
            if r['section'] not in ('Loans out','Out') or day<=r['day']:
                continue
            later=[e for e in moves if e['day']>r['day'] and e['day']<=day]
            for y,z,n,l in proof['history']:
                if not l or y!=int(r['day'][:4]) or key(n) not in key(r['row']):
                    continue
                dates=DATES.findall(r['row'])
                notice=any('loan' in a['title'].lower() and key(n) in key(a['title']) for a in r['notices'])
                corroborated=[d for d,t,claim in proof['dated_loans'] if key(t)==key(n) and d==r['day']]
                if r['section']=='Loans out' and len(dates)==2 and not later and (notice or corroborated):
                    end=datetime.strptime(dates[1],'%d %B %Y').date().isoformat()
                    if day<end:
                        return dict(ref,status='MANAGEMENT_ENDED',reason='ON_LOAN_ON_DAY',
                                    day=day,borrower=n,departure=r['day'],scheduled_end=end,source=r['sha256'])
                # A loan followed by permanent registration at the borrower can
                # settle ownership without claiming when the purchase completed.
                if r['section']=='Out' and corroborated and not later and last==y and z==y and any(
                        t==n and not loan and y1==y+1 and int(day[:4])<y2 for y1,y2,t,loan in proof['history']):
                    return dict(ref,status='MANAGEMENT_ENDED',reason='LOAN_THEN_PERMANENT',
                                day=day,borrower=n,departure=r['day'],source=r['sha256'])
    if joins and day<min(joins) and any(c==cid and k=='FIRST_TEAM' and a>=min(joins) for c,a,b,k,t in events):
        return dict(ref,status='BEFORE_JOIN',joined=min(joins))
    if not own[0][3] and exits and day>max(exits) and not any(r['section']=='In' and r['day']>=max(exits) for r in moves):
        if any(key(n)!=club and not loan and y==last and day[:4]>=str(y) for y,z,n,loan in proof['history']):
            return dict(ref,status='TRANSFERRED_OUT',left=max(exits))
    return None


def reserve(proof,record,day):
    for move in proof.get('seasons',[]):
        if move['section']!='In' or 'Promotion' not in move['row'] or not day<move['day']:
            continue
        for news in move.get('notices',[]):
            if 'reserve' not in news:
                continue
            y,z,label,number=news['reserve']
            if str(int(y)+1)[-2:]!=z or not y+'-07-01'<=day<str(int(y)+1)+'-07-01':
                continue
            if not any(r['season']==y+'/'+z and r['row'].startswith(number+' ') for r in proof['seasons']):
                continue
            periods=record.get('career',[])
            if len(periods)<2 or key(periods[1][0])!=key(label):
                continue
            bounds=re.fullmatch(r'(\d{4})[-–](\d{4})',periods[1][1])
            if bounds and bounds[1]<=y and bounds[2]>=move['day'][:4]:
                return dict(status='YOUTH',club=record['url'],career=periods[1],
                            news=news,season=move['sha256'],registration=move['day'])
    return None


def allocation(db,club,national,events):
    db.execute('''create table intake_assignment(cid integer,pid integer,day text,domain text,mid text,
                 minutes integer,state text,proof text,primary key(cid,pid,domain,mid))''')
    periods={(cid,str(pid)):json.loads(body) for cid,pid,body in db.execute('select cid,pid,body from intake_intervals')}
    careers={(cid,str(pid),k):json.loads(body) for cid,pid,k,body in db.execute(
                'select club_id,player_id,state,proof from intake_careers')}
    reviewed={(c,str(p),d):json.loads(t) for c,p,d,t in db.execute('select cid,pid,day,proof from intake_decisions')}
    notes=defaultdict(dict)
    for cid,pid in sorted(club):
        signals=defaultdict(list)
        for row in club[cid,pid]+national.get(pid,[]):
            signals[row[0]].append(row)
        proof=periods.get((cid,pid),{})
        spans=events[pid]
        for day,rows in sorted(signals.items()):
            state=active(spans,day).get(cid,'UNKNOWN')
            decision=None
            if state in POSITIVE:
                state='INCLUDED'
            elif state=='UNKNOWN':
                decision=reviewed.get((cid,pid,day))
                if not decision and all(x[1]=='N' for x in rows):
                    decision=outside(proof,careers.get((cid,pid,'DATED_INTERIOR'),{}),day,spans,cid)
                if not decision:
                    decision=reserve(proof,careers.get((cid,pid,'SENIOR_MATCHDAYS'),{}),day)
                if decision:
                    state=decision['status']
                    notes[cid,pid][day]=dict(signals=rows,review=decision)
            for _,kind,mid,n,role in rows:
                db.execute('insert into intake_assignment values(?,?,?,?,?,?,?,?)',
                           (cid,pid,day,kind,mid,n,state,json.dumps(decision,ensure_ascii=False)))
    return notes
