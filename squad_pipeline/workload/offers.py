"""Field work, catalogue expansion and request-level progress inside a phase."""
from collections import defaultdict
from datetime import timedelta
import json
import re
from urllib.parse import urlsplit,urljoin
from .visibility import visible
from . import key,dump,instant
from .sources import norm
from .routing import Routes
from . import gaps

# Approved catalogue roots, never article or fixture locators.
ROOTS={
    'realmadrid':('www.realmadrid.com',('/en-US/news/football/first-team','/es-ES/noticias/futbol/primer-equipo')),
    'atleticomadrid':('www.atleticodemadrid.com',('/noticias-primer-equipo/',)),
    'liverpool':('www.liverpoolfc.com',('/news','/sitemap-news.xml')),
    'arsenal':('www.premierleague.com',('/sitemap_index.xml','/en/players')),
    'inter':('www.inter.it',('/sitemap.xml','/it/squadra/under-23','/en/news','/en/news/category/team')),
    'bayern':('www.bundesliga.com',tuple('/sitemaps/en/sitemap-'+s+'.xml' for s in ('matches','news','player'))),
    'manchestercity':('www.mancity.com',('/sitemap.xml',)),
    'barcelona':('www.fcbarcelona.com',('/en/sitemap/articles/detailed.xml','/en/sitemap/articles/index.xml','/en/sitemap/players.xml','/en/football/barca-b/players')),
    'parissaintgermain':('www.psg.fr',('/sitemap.xml',)),
}
VERSION='ordinary/6'
CATALOGS=('/sitemap-news-detail-en.xml','/sitemap-general.xml',
          '/sitemap-news-archive-overview-en.xml','/sitemap-news-archive-overview-it.xml')


def archive_path(path,season):
    return path in ('/en/archive/'+season,'/it/archivio/'+season)


def retained_ready(seen):
    # Other languages, TV or unrelated seasonal indexes are not dependencies.
    return 'https://www.inter.it/sitemap.xml' in seen


def safe(url,host):
    u=urlsplit(url)
    return ('#' not in url and '?' not in url and u.scheme=='https' and u.netloc==host and not u.query and not u.fragment
        and re.fullmatch(r'/[a-zA-Z0-9_./-]+',u.path) and '..' not in u.path and '/api/' not in u.path)


def profile_id(url):
    match=re.fullmatch(r'https://www[.]fotmob[.]com/players/([0-9]+)(?:/[a-zA-Z0-9-]+)?/?',url)
    if match:return int(match[1])


def inventory(db):
    # No inference from a decision or its locator. Search all retained response
    # addresses separately from links obtained through current catalogues.
    return [r[0] for r in db.execute("SELECT DISTINCT url FROM wl_response ORDER BY url")]


def plan(needs,offers):
    jobs={}
    for u,capability,origin,ids in offers:
        item=jobs.setdefault(u,dict(bindings=defaultdict(set),origins=set(),keys={},age='9999',rank=4))
        item['origins'].add(origin)
        for uid in ids:
            n=needs[uid]
            item['bindings'][capability].add(uid)
            item['age']=min(item['age'],n['first_seen'])
            for k,(dep,rank) in json.loads(n['affected']).items():
                item['keys'][k]=max(item['keys'].get(k,0),(dep[0] or 0) if n['field']=='management' else 0)
                item['rank']=min(item['rank'],rank)
    for j in jobs.values():
        j['impact']=sum(j['keys'].values())
    return sorted(jobs.items(),key=lambda t:(t[1]['rank'],-t[1]['impact'],t[1]['age'],t[0]))


def article_url(url):
    # The club lists /content/ articles with a trailing slash but serves the
    # slash-free canonical path. Never follow a redirect to another resource.
    if (re.fullmatch(r'https://www\.psg\.fr/(?:[a-z]{2}/)?content/(?:[\w.-]+/)+', url)
            and safe(url, 'www.psg.fr')):
        return url[:-1]
    return url


def links(url,body):
    host=urlsplit(url).netloc
    for v in re.findall(r'<loc>\s*([^<]+?)\s*</loc>|href="([^"]+)"',body):
        u=urljoin(url,v[0] or v[1])
        if safe(u,host):
            yield article_url(u)


class Feedback:
    def __init__(self,db,scope,live):
        self.db,self.scope,self.live=db,scope,live
        self.index=inventory(db)
        # Search response addresses only. Fetch and bind the original bytes as usual.
        client=getattr(live,'client',None)
        self.retained=set(self.index).union(getattr(client,'by_url',{}),getattr(client,'previous',{}),getattr(client,'index',{}))
        self.seen_profiles=set()
        self.found={}
        # Previously verified public response addresses, not prior adjudications.
        for (raw,) in db.execute("SELECT DISTINCT source_json FROM player_affiliations WHERE verification_status='VERIFIED' AND relationship_type in ('ACADEMY','TRANSFERRED_OUT')"):
            for item in json.loads(raw or '[]'):
                if not isinstance(item,dict):continue
                u=item.get('url') or ''
                if safe(u,urlsplit(u).netloc) and (item.get('sha256') or item.get('evidence_channel')=='FRESH_WEB_TOOL_OFFICIAL_NOT_LOCAL_HTTP'):
                    self.found[u]='registration_index'
        self.trace=[]
        self.bodies={}
        self.history=set()
        self.reasons=defaultdict(set)
        self.processed=set()
        self.evaluated=set()
        self.raw_seen=set()
        self.ledger=[]
        self.indices={}
        self.rechecked=set()
        self.cursors=set()
        self.dirty=set()
        self.exhausted=set()
        self.international=defaultdict(dict)
        self.intl_processed=set()
        self.cards={}
        self.stories={}
        self.names=dict(db.execute("select player_id,display_name from players"))
        from ..core import ROOT
        self.clubs={c['club_id']:c for c in json.loads((ROOT/'ops/cloud/clubs.json').read_text()) if c['enabled']}

    def observe(self,rec,body):
        url=rec['url']
        pid=profile_id(url)
        if not visible(self.scope,rec.get('acquired_at')):return
        if url in self.live.routes.held or url in self.live.routes.wrong:return
        if pid:self.seen_profiles.add(pid)
        self.raw_seen.add((url,rec['sha256']))
        if url in self.indices and (self.indices[url]['acquired_at'],self.indices[url]['sha256'])>(rec['acquired_at'],rec['sha256']):return
        self.indices[url]=rec
        if url.startswith('https://www.skysports.com/') and 'scores-fixtures/' in url:
            from .representative import observe
            observe(self,rec,body)
        if url.startswith('https://www.skysports.com/football/') and '/teams/' in url and visible(self.scope,rec.get('acquired_at')):
            self.bodies[url]=(rec,body)
            return
        if urlsplit(url).netloc not in {x[0] for x in ROOTS.values()} | {'datencenter.dfb.de','www.uefa.com','fcbayern.com','www.laliga.com'}:return
        if visible(self.scope,rec.get('acquired_at')):
            self.bodies[url]=(rec,body)
            from .sources import article
            if url.startswith('https://www.bundesliga.com/') and set(re.findall(r'<link rel="canonical" href="([^"]+)"',body))=={url}:
                if '/en/player/' in url:
                    text=article(body)
                    self.cards[norm(text.split('|')[0])]=(rec,text)
                if '/en/bundesliga/news/' in url:
                    days=set(re.findall(r'"datePublished":"(\d{4}-\d\d-\d\d)',body))
                    if len(days)==1:self.stories[url]=(rec,article(body),days.pop())
            for u in links(url,body):
                self.found.setdefault(u,rec['sha256'])

    def discover(self,needs):
        from .representative import offered
        yield from offered(self,needs)
        from .field_review import actor_profiles
        yield from actor_profiles(self,needs)
        targets=defaultdict(set)
        membership=defaultdict(set)
        for p,c in self.db.execute("select distinct player_id,club_id from club_management_events where verification_status='VERIFIED'"):
            membership[p].add(c)
        for uid,n in needs.items():
            for k in json.loads(n['affected']):
                domain,m,c,p=json.loads(k)
                for cid in ([c] if domain=='CLUB' else membership[p]):
                    if cid in self.clubs and (not self.scope.clubs or cid in self.scope.clubs):
                        targets[cid].add(uid)
        for c,ids in targets.items():
            club=self.clubs[c]
            slug=club['canonical_slug']
            if slug not in ROOTS:continue
            host,paths=ROOTS[slug]
            for path in paths:
                yield 'https://'+host+path,'catalog','directory',ids
            from .paths import related
            yield from related(self,club,needs,ids)
            if slug=='manchestercity':
                yield 'https://www.premierleague.com/sitemap_index.xml','catalog','directory',ids
            by_name=defaultdict(set)
            first_names=defaultdict(set)
            opponents=defaultdict(set)
            for uid in ids:
                for k in json.loads(needs[uid]['affected']):
                    dom,mid,side,p=json.loads(k)
                    if dom!='CLUB' or side!=c:continue
                    for raw, in self.db.execute('select metadata_json from matches where match_id=?',(mid,)):
                        g=json.loads(raw)
                        opponent=g.get('away_team' if g.get('home_id')==c else 'home_team')
                        if opponent:opponents[norm(opponent)].add(uid)
            service=set()
            for uid in ids:
                n=needs[uid]
                if n['field']=='management':service.add(uid)
                if n['field'] in ('management','participation','identity_review'):
                    for k,(dep,rank) in json.loads(n['affected']).items():
                        p=json.loads(k)[3]
                        if p in self.names :
                            words=self.names[p].split()
                            by_name[norm(self.names[p])].add(uid)
                            if words:first_names[norm(words[0])].add(uid)
                            if len(words)>2:by_name[norm(words[0]+words[-1])].add(uid)
                            if len(words)>1 and len(norm(words[-1]))>=5:by_name[norm(words[-1])].add(uid)
            national=defaultdict(set)
            for uid in service:
                for k in json.loads(needs[uid]['affected']):
                    domain,mid,side,p=json.loads(k)
                    if domain=='NATIONAL' and p in self.names:
                        words=self.names[p].split()
                        national[norm(self.names[p])].add(uid)
                        if len(words)>1:national[norm(words[0]),norm(words[-1])].add(uid)
            if national:
                for u in sorted(self.retained | self.found.keys()):
                    if re.fullmatch(r'https://datencenter[.]dfb[.]de/en/data-center/people/[0-9]+/player',u):
                        yield u,'association_history','response_index',set().union(*national.values())
                        continue
                    if (safe(u,'www.premierleague.com') and '/en/news/' in u and 'released-lists' in u):
                        yield u,'release_register','response_index',set().union(*national.values())
                        continue
                    prefixes={'inter':('https://www.inter.it/en/news/','https://www.mancity.com/news/mens/'),
                              'parissaintgermain':('https://www.psg.fr/joueurs/',),
                              'bayern':('https://www.bundesliga.com/en/player/','https://www.bundesliga.com/en/bundesliga/news/')}
                    if not u.startswith(prefixes.get(slug,())) or not safe(u,urlsplit(u).netloc):continue
                    token=norm(urlsplit(u).path.split('/')[-1])
                    for name,keys in national.items():
                        if isinstance(name,tuple):
                            if not (token.startswith(name[0]) and token.endswith(name[1])):continue
                        elif len(name)<5 or name not in token:continue
                        yield u,'service_record','response_index',keys
            season=int(self.scope.start[:4])
            number=self.db.execute("""select count(*) from matches where (home_id=? or away_id=?)
                and match_state='COMPLETED' and competition_id in
                (select distinct competition_id from matches where lower(json_extract(metadata_json,'$.competition')) in ('bundesliga','german bundesliga'))
                and local_date between ? and ?""",(c,c,self.scope.start,self.scope.end)).fetchone()[0]
            if ids:
                profile_links=sorted(u for u in self.retained|self.found.keys()
                                     if u.startswith(('https://www.fotmob.com/players/', 'https://www.uefa.com/uefachampionsleague/clubs/players/')))
                for uid in sorted(ids):
                    if needs[uid]['field'] not in ('identity_review','actor','management'):continue
                    for k in json.loads(needs[uid]['affected']):
                        domain,mid,side,p=json.loads(k)
                        if domain!='CLUB' or side!=c or p not in self.names:continue
                        # A held positive native key is not necessarily in today's roster.
                        # Revisit the exact retained profile even during the fixture retry interval.
                        for u in profile_links:
                            if (p not in self.seen_profiles and profile_id(u)==p and u in self.index
                                    and u not in self.live.routes.held):
                                yield u,'identity_profile','response_index',{uid}
                            if (re.fullmatch(r'https://www[.]uefa[.]com/uefachampionsleague/clubs/players/[0-9]+--[a-z0-9-]+/',u)
                                    and norm(u.split('--')[-1])==norm(self.names[p])):
                                yield u,'official_identity','response_index',{uid}
                for uid in ids:
                    for k in json.loads(needs[uid]['affected']):
                        domain,mid,side,p=json.loads(k)
                        if domain!='CLUB' or side!=c:continue
                        for link, in self.db.execute("select json_path from squad_observations where match_id=? and club_id=? and player_id=?",(mid,c,p)):
                            u=(link or '').split(';')[0].removeprefix('source_url=')
                            if safe(u,'www.skysports.com') and re.fullmatch(r'https://www.skysports.com/football/[a-z0-9-]+/teams/\d+',u):
                                yield u,'sheet_review','lineup_index',{uid}
            for u,origin in sorted(self.found.items()):
                path=urlsplit(u).path
                if slug in ('arsenal','manchestercity') and safe(u,'www.premierleague.com'):
                    if re.fullmatch('/en/sitemap/news-[12][.]xml',path):yield u,'catalog',origin,ids
                    if re.fullmatch('/en/news/[0-9]+/[^/]+',path) and 'squad-list' in path and str(season)+str(season+1)[2:] in path:
                        yield u,'registration',origin,ids
                    continue
                if not safe(u,host):continue
                if host=='www.fcbarcelona.com' and re.fullmatch(r'/en/football/barca-b/players/\d+/[a-zA-Z-]+',path):
                    short=norm(path.rsplit('/',1)[-1])
                    if len(short)>=3 and short in first_names and first_names[short]&service:
                        yield u,'reserve_card',origin,first_names[short]&service
                if host=='www.fcbarcelona.com' and re.fullmatch('/en/sitemap/articles/[123]/sitemap[.]xml',path):
                    yield u,'catalog',origin,ids
                if host in ('www.psg.fr','www.fcbarcelona.com','www.mancity.com','www.inter.it') and service:
                    if re.search(r'^/(content/|en/(football/|news/)|players/|it/squadra/|news/mens/)',path):
                        token=norm(path)
                        match=set().union(*(v for name,v in by_name.items() if len(name)>4 and name in token))
                        period=str(season)+str(season+1) in token
                        if host=='www.psg.fr' and period and re.search('groupe|onze-de-depart|stats-facts',path):
                            for opp,v in opponents.items():
                                if len(opp)>3 and (opp in token or opp[-7:] in token):match.update(v)
                        if match & service and not re.search('handball|feminine|/category/|/video/',path):
                            yield u,'club_report',origin,match & service
                if host=='www.inter.it' and (path in CATALOGS or archive_path(path,f'{season}-{season+1}')):
                    yield u,'catalog',origin,ids
                elif host=='www.bundesliga.com':
                    m=re.fullmatch('/en/bundesliga/matchday/'+str(season)+'-'+str(season+1)+r'/(\d+)/([^/]+)/liveticker',path)
                    if m and int(m[1])<=number and club['torlytics_slug'] in m[2]:
                        yield u,'match_report',origin,ids
                    if path.startswith('/en/player/') and norm(path.split('/')[-1]) in by_name:
                        yield u,'player_index',origin,by_name[norm(path.split('/')[-1])]
                    if path.startswith('/en/bundesliga/news/') and re.search('injur|comeback|sidelin|ruled-out',path) and slug in path:
                        yield u,'absence',origin,ids
                    if path.startswith('/en/bundesliga/news/') and slug in path:
                        matched=set().union(*(v for name,v in by_name.items() if name and name in norm(path))) & service
                        if matched:yield u,'development',origin,matched
                elif re.search(r'^/(en/news|news/mens|content|it/notizie)/',path):
                    if not re.search('contract|debut|academy|first-team|youth|squad|transfer|recrue|rejoint|contrat|international-duty|world-?cup|mondiali|call-?up',path):continue
                    if '/category/' in path or 'club-world-cup' in path:continue
                    if host!='www.inter.it' and not re.search('contract|academy|transfer|rejoint|contrat|debut',path):continue
                    selected=set().union(*(v for name,v in by_name.items() if name and name in norm(path)))
                    if selected & service:yield u,'club_report',origin,selected & service
                    if host=='www.inter.it' and service and re.search('world-?cup|mondiali|call-?up',path):
                        yield u,'duty',origin,service
        # The current directory is attempted first. Reuse the raw response
        # inventory independently of unrelated subsections and their failures.
        if retained_ready(self.live.seen):
            for u in self.index:
                if safe(u,'www.inter.it') and re.search(r'/(en/news|it/notizie)/[^/]*(world-?cup|mondiali|international|call-?up)',u):
                    ids={i for c in targets if self.clubs[c]['canonical_slug']=='inter' for i in targets[c] if needs[i]['field']=='management' and any(json.loads(k)[0]=='NATIONAL' for k in json.loads(needs[i]['affected']))}
                    if ids:yield u,'duty','retained_index',ids

    def next(self):
        from .paths import advance
        return advance(self)
