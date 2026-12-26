"""Provider-specific extraction. These functions never grant management."""
import re
from functools import lru_cache
from datetime import date,datetime,timedelta
from urllib.parse import urlsplit
from .sources import article,norm


def publication(raw):
    days=set(re.findall(r'"datePublished"\s*:\s*"(\d{4}-\d\d-\d\d)',raw))
    if len(days)==1:return date.fromisoformat(days.pop()).isoformat()


@lru_cache(maxsize=512)
def academy(raw,club,name,day):
    """The youth annex and the 25-player senior list are different scopes."""
    season=int(day[:4])-(int(day[5:7])<7)
    stamp=re.search(fr'{season}/{str(season+1)[-2:]} Premier League squad lists (\d+ \w+ \d{{4}})',article(raw))
    if not stamp or datetime.strptime(stamp[1],'%d %b %Y').date().isoformat()>day:return
    for block in re.split(r'<h5\b[^>]*>',raw)[1:]:
        header,_,body=block.partition('</h5>')
        if norm(article(header))!=norm(club):continue
        parts=re.split(r'U21 players\s*\(Contract and Scholars[^)]*\)',body)
        if len(parts)!=2:continue
        found=[]
        for line in re.split(r'<br\s*/?>|</p>',parts[1]):
            last,sep,given=article(line).replace('*','').partition(',')
            if not sep or not given.strip():continue
            words=name.split()
            if norm(last)==norm(words[-1]) and norm(given.split()[0])==norm(words[0]):
                found.append(given.strip()+' '+last)
        if len(found)==1 and (len(name.split())==2 or norm(found[0])==norm(name)):
            return dict(kind='registered_youth',legal=found[0],published=stamp[1])


def contract(card,story,club,data,day,season):
    title,team,kind=card[1].split(' | ')[:3]
    name=data['name']
    if norm(title)!=norm(name) or norm(team)!=norm('FC '+club['name']) or kind!='Player Profile':return
    born=date.fromisoformat(data['birthDate']['utcTime'][:10])
    info=re.search(r'Shirt number (\d+) [^|]{1,55}Stats season '+season+'/'+str(int(season)+1)+r'.{0,130}?Nationality [^|]{1,45}?(\d\d\.\d\d\.\d{4})',card[1])
    if not info or info[2]!=born.strftime('%d.%m.%Y'):return
    report,body,published=story
    headline=norm(body.split('|')[0])
    if norm(name) not in headline or norm(club['sky_slug']) not in headline:return
    terms=re.search(r'\b(?:signing a professional contract|signed a contract extension|first professional deal)[^.]{0,110}?(?:until|through to) (?:\d+ )?(\w+) (\d{4})',body,re.I)
    if not terms or int(terms[2])<=int(day[:4]) or not re.search(r'(?:first|senior)[- ]team',body,re.I):return
    start=published
    dated=re.search(r'\b(January|February|March|April|May|June|July|August|September|October|November|December)\b'
                    r'[^0-9]{0,85}signed a contract extension on the (\w+) of the month',body)
    if dated:
        words='first second third fourth fifth sixth seventh eighth ninth tenth'.split()
        if dated[2] in words:
            start=date(int(published[:4]),datetime.strptime(dated[1],'%B').month,words.index(dated[2])+1).isoformat()
    if start<=published and start<=day:
        return info[1],[dict(source=card[0],locator=info.span(),birth=born.isoformat(),shirt=info[1]),
                        dict(source=report,locator=terms.span(),published=published,confirmed_by=start)]


def french_day(text,d):
    month='janvier février mars avril mai juin juillet août septembre octobre novembre décembre'.split()[d.month-1]
    return bool(re.search(fr'\b{d.day}(?:er)? {month}\b',text,re.I))


def scene(rec,raw,name,club,day,opponent,competition,shirt):
    u=rec['url']
    if urlsplit(u).netloc=='www.premierleague.com':
        return academy(raw,club['name'],name,day)
    d=date.fromisoformat(day)
    published=inter_stamp(article(raw)) if u.startswith('https://www.inter.it/') else publication(raw)
    if not published or published>rec['acquired_at'][:10]:return
    text=article(raw)
    last=name.split()[-1]
    if u.startswith('https://www.psg.fr/content/'):
        if not re.search(r'(?:rel="canonical" href=|property="og:url" content=)"'+re.escape(u)+'"',raw):return
        text=text.split('Dans cet article')[0]
        if 'Football masculin' not in text:return
        if abs((date.fromisoformat(published)-d).days)>2 or not french_day(text,d):return
        if norm(competition) not in norm(text):return
        words=[norm(w) for w in opponent.split() if len(w)>2]
        if not words or not all(w in norm(text) for w in words):return
        if 'premières minutes avec l' in text and 'équipe première du Paris Saint-Germain' in text and name in text:
            return dict(kind='debut',offset=text.index(name),published=published)
        head,sep,squad=text.rpartition('LE GROUPE')
        if not sep:head,sep,squad=text.rpartition('Le groupe')
        if sep and 'retenu' in head and ('parisien' in head or 'Paris Saint-Germain' in head):
            hits=re.findall(r'\b(\d+) - '+re.escape(last)+r'(?= \d+ -|$|\s*$)',squad,re.I)
            if hits==[shirt]:return dict(kind='call_up',number=shirt,published=published)
    if u.startswith('https://www.inter.it/en/news/'):
        body=text.split('Italian version')[0]
        date_text=d.strftime('%b ')+str(d.day)+r'(?:st|nd|rd|th) '+str(d.year)
        if not re.search('First Team . '+date_text,body):return
        if not re.search(r'first-team debut.{0,95}\b'+re.escape(opponent)+r'\b',body,re.I):return
        hit=re.search(r'\bbrought on number '+re.escape(shirt)+r'\s*,\s*'+re.escape(name)+r'\b',body)
        if hit:return dict(kind='debut',locator=hit.span(),published=published)


def duty_statement(name,competition,side,opp,day,body,published):
    """A tournament section can cover multiple opponents. A match cannot."""
    if not published or published<day or published[:4]!=day[:4]:return
    name,competition,side,opp=map(str.lower,(name,competition,side,opp))
    low=body.lower()
    if competition in low and re.search(re.escape(name)+r',? who played all \d+ of '+re.escape(side)+r".s minutes at the tournament",low):
        parts=re.split(r'\b[A-Z][A-Z ]+ - GROUP [A-Z]\b',body)
        for match,block in zip(re.finditer(r'\b([A-Z][A-Z ]+) - GROUP [A-Z]\b',body),parts[1:]):
            if match[1].strip().lower()!=side:continue
            hit=re.search(re.escape(name)+r' was ever-present[^.]*',block.lower())
            if hit and re.search(r'\b'+re.escape(opp)+r'\b',block[:hit.end()].lower()):
                return dict(kind='tournament',section=match.start(),statement=hit[0])
    if day!=published:return
    for sentence in re.split(r'[.!?]',low):
        if all(re.search(r'\b'+re.escape(t)+r'\b',sentence) for t in [name,side,opp,competition]) and re.search(
            re.escape(name)+r' (?:was called up|played|started|featured|remained on the bench)',sentence):
            return dict(kind='fixture',statement=sentence)


def inter_stamp(body):
    hit=re.search(r'First Team — (\w{3}) (\d+)(?:st|nd|rd|th) (\d{4}) \d+ MIN',body)
    if hit:return datetime.strptime(' '.join(hit.groups()),'%b %d %Y').date().isoformat()
    hit=re.search(r'Squadra — (\d+) (\w{3}) (\d{4}) \d+ MIN',body)
    if hit:return date(int(hit[3]),'gen feb mar apr mag giu lug ago set ott nov dic'.split().index(hit[2])+1,int(hit[1])).isoformat()


def acquisition(raw,name,day):
    stamp=publication(raw)
    if not stamp or stamp>day:return
    t=article(raw)
    hit=re.search(r'FC Barcelona has informed [^.]{1,60} that it is exercising its purchase option for '+re.escape(name)+
                  r'\s*\. [^.]{0,100}join the club on a permanent basis[^.]{0,110}until (\d+ \w+ \d{4})',t)
    if hit and 'Barça Atlètic' in t and datetime.strptime(hit[1],'%d %B %Y').date().isoformat()>=day:
        return dict(kind='academy_purchase',locator=hit.span(),published=stamp)


def italian_fixture(raw,name,competition,side,opp,day):
    countries={'switzerland':'svizzera','germany':'germania','italy':'italia',
               'spain':'spagna','france':'francia','brazil':'brasile','england':'inghilterra'}
    if competition.lower()!='world cup' or inter_stamp(article(raw))!=day:return
    for match in re.finditer(r'<p\b[^>]*>(.*?)</p>',raw,re.S):
        paragraph=article(match[1]).lower()
        if not all(re.search(r'\b'+re.escape(countries.get(t,t))+r'\b',paragraph)
                   for t in [side.lower(),opp.lower(),'mondiale',name.lower()]):continue
        if re.search(r'\b'+re.escape(name.lower().split()[-1])+r' (?:è rimasto in campo|è subentrato|ha giocato|è rimasto in panchina)',paragraph):
            return dict(kind='fixture',locator=match.span())


def official_lineup(bodies,g,name,state):
    """Two independent club documents, no reliance on a quarantined match feed."""
    import json
    meta=json.loads(g['metadata_json'])
    own='parissaintgermain'
    if own not in (meta['home_team'],meta['away_team']):return
    opponent=meta['home_team'] if meta['away_team']==own else meta['away_team']
    day=date.fromisoformat(g['local_date'])
    lineup=report=None
    for u,(rec,raw) in bodies.items():
        if not u.startswith('https://www.psg.fr/content/'):continue
        if not re.search(r'(?:rel="canonical" href=|property="og:url" content=)"'+re.escape(u)+'"',raw):continue
        stamp=publication(raw)
        if not stamp or stamp>rec['acquired_at'][:10] or not 0<=(date.fromisoformat(stamp)-day).days<=2:continue
        t=article(raw).split('Dans cet article')[0]
        if 'Football masculin' not in t or norm(meta['competition']) not in norm(t):continue
        tokens=norm(re.sub(r'\bSt\b','Saint',re.sub(r'\bde\b','',t)))
        if norm(opponent) not in tokens:continue
        if stamp==day.isoformat() and 'PARIS SAINT-GERMAIN :' in t:
            first,sep,bench=t.split('PARIS SAINT-GERMAIN :',1)[1].partition('Les remplaçants parisiens :')
            group=first if state=='STARTER' else bench if state=='SUBSTITUTE_USED' else ''
            if sep and len(first.split(','))==11 and len(re.findall(r'\b'+re.escape(name.split()[-1])+r'\b',group))==1:
                lineup=dict(source=rec,kind='team_sheet',role=state)
        result=g['result'].replace(' ','').split('-')
        if meta['away_team']==own:result.reverse()
        if 'victoire '+'-'.join(result)+' du Paris Saint-Germain' in t and re.search(
                r'joueurs formés au Paris Saint-Germain ont participé[^.]{0,220}\b'+re.escape(name)+r'\b',t):
            report=dict(source=rec,kind='academy_participation',locator=t.index(name))
    if lineup and report:return [lineup,report]


def development_card(rec,raw,club,data,day,active):
    """Require a bound reserve team and a signed-off senior sheet at the caller."""
    u=rec['url']
    if not day<=rec['acquired_at'][:10] or data.get('transfers'):return
    if not re.search(r'(?:rel="canonical" href=|property="og:url" content=)"'+re.escape(u)+'"',raw):return
    birth=date.fromisoformat(data['birthDate']['utcTime'][:10])
    name=data['name']
    text=article(raw)
    year=int(day[:4])-int(int(day[5:7])<7)
    reserve=[r for r in active if r['teamId']!=club['club_id'] and r['teamId']==data['primaryTeam']['teamId']]
    if len(reserve)!=1 or data['primaryTeam'].get('onLoan') is not False:return
    if club['canonical_slug']=='barcelona' and re.fullmatch(r'https://www.fcbarcelona.com/en/football/barca-b/players/\d+/[\w-]+',u):
        if norm(reserve[0]['team'])!=norm('Barça Atlètic') or birth.strftime('%d/%m/%Y') not in text:return
        hit=re.search(r'\b'+re.escape(name)+r'\b[^.]{0,100}\.[^.]{0,120}Barça Atlètic[^.]{0,40}'+
                      str(year)+'/'+str(year+1)[2:]+r' season\b',text)
        if hit:return dict(kind='reserve_season',born=birth.isoformat(),locator=hit.span())
    if club['canonical_slug']=='inter' and u.startswith('https://www.inter.it/it/squadra/under-23/giocatore/'):
        slug=u.rsplit('/',1)[-1]
        if norm(name)!=norm(slug) or not text.startswith(name+':') or norm(reserve[0]['team'])!=norm('Inter U23'):return
        hit=re.search(r'"slug":"'+re.escape(slug)+r'"[^{}]{0,170}"dateOfBirth":"'+birth.isoformat()+r'T',raw)
        if hit:return dict(kind='reserve_identity',born=birth.isoformat(),locator=hit.span())
