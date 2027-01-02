"""Discovery, transport and local evaluation have different keys."""
from collections import defaultdict
from datetime import timedelta
import json
import re
from urllib.parse import urlsplit

from . import instant, key, dump
from .offers import VERSION, ROOTS, plan, safe, profile_id, article_url
from .fixture_links import address_terms, article_tasks, city_offers, fixture_terms
from .routing import Routes
from .calendar_articles import league_news
from .sources import norm

SECONDARY = {
    'www.realmadrid.com': ('/en-US/news/football/first-team/', '/es-ES/noticias/futbol/primer-equipo/'),
    'www.liverpoolfc.com': ('/news/',),
    'www.atleticodemadrid.com': ('/noticias/', '/postpartidos/'),
}

CATALOGUES = {
    'bayern': ('https://fcbayern.com/en/sitemap.xml',),
    'inter': ('https://www.inter.it/sitemap-news-detail-it.xml', '/it/notizie'),
    'barcelona': ('/en/sitemap/index.xml','/en/football/first-team/news','/en/football/first-team/players'),
    'manchestercity': ('/news/mens','/players/mens','/news/eds-academy'),
    'arsenal': ('/en/sitemap/news-1.xml','/en/sitemap/news-2.xml'),
    'parissaintgermain': ('/en/teams/first-team','/en/news'),
}


def fingerprint(stats):
    return {k:v for k,v in stats.items() if v and k in {
        'absence','service_day','duplicate_revision','peer_revision','external_day',
        'participation_fact','role_fact','identity_bound','event_fact'}}


def leads(flow,needs):
    # A lead is not an accepted identity. Even a known name cannot lift a hold.
    for uid,subject,dep,at in flow.db.execute("""select id,subject,dependency,first_seen
        from wl_gap where kind='actor' and state='OPEN' and reason='identity'"""):
        m,c,source,name,shirt=json.loads(subject)
        if c not in flow.clubs:continue
        needs[uid]=dict(id=uid,field='actor',subject=subject,dependency=dep,first_seen=at,
                        impact=0,affected=dump({dump(['CLUB',m,c,None]):[[source,name,shirt],2]}))


def dated_offers(flow, host, needs, ids):
    """An index modification date is a scheduling hint only. Read the actual page."""
    from datetime import date
    by_day = defaultdict(set)
    for uid in ids:
        day = date.fromisoformat(needs[uid]['first_seen'])
        for offset in (-1, 0, 1):
            by_day[(day + timedelta(days=offset)).isoformat()].add(uid)
    for url, (rec, body) in getattr(flow, 'bodies', {}).items():
        if urlsplit(url).netloc != host or not url.endswith('.xml'):
            continue
        if not hasattr(flow,'dated_index'):
            flow.dated_index = {}
        cache = url, rec['sha256']
        if cache not in flow.dated_index:
            candidates = []
            for block in re.findall(r'<url\b[^>]*>(.*?)</url>',body,re.S):
                loc = re.search(r'<loc>\s*([^<]+?)\s*</loc>',block)
                date_hint = re.search(r'<lastmod>\s*(\d{4}-\d\d-\d\d)',block)
                if not loc or not date_hint or not safe(loc[1],host):
                    continue
                path = urlsplit(loc[1]).path
                if not re.match(r'^/(?:content|news/(?:eds-academy|mens)|en/football/first-team/news)/',path):
                    continue
                if re.search(r'handball|feminin|women|photos?|videos?|tickets|highlights|integrale-',path):
                    continue
                if re.search(r'point-medical|medical-update|injur|absence|team-news|le-groupe-|squad-for|'
                             r'compte-rendu-.*(?:espoirs|u19)|(?:espoirs|u19).*compte-rendu|eds-academy/.*report',path):
                    candidates.append((article_url(loc[1]),date_hint[1]))
            flow.dated_index[cache] = candidates
        for addr, day in flow.dated_index[cache]:
            if day in by_day:
                yield addr,'calendar_index',rec['sha256'],by_day[day]


def calendar_order(jobs, needs):
    """Rank within each provider before assigning round-robin positions."""
    def relevance(job):
        url, info, active = job
        active_parsers = {p for p,_ in active}
        groups = {p:{i for i in ids if needs[i]['field']=='omission'}
                  for p,ids in info['bindings'].items() if p in active_parsers}
        dated = groups.get('calendar_index',set())
        if dated:
            medical = bool(re.search('medic|injur|absence',url))
            return (0 if medical else 1, -len(dated))
        if groups.get('parallel_sheet'):
            return (2,0)
        # A shared URL may document someone else's absence. Prefer explicit names and fixtures.
        if any(groups.get(p) for p in ('absence_report','availability','fixture_news')):
            terms = address_terms(urlsplit(url).path)
            ids = set().union(*groups.values())
            if any(needs[i].get('name') and norm(needs[i]['name']) in terms for i in ids):
                return (2,0)
            if any(fixture_terms(needs[i].get('opponent') or '') & terms for i in ids):
                return (3,0)
        return (4,0)
    counts = defaultdict(int)
    def turn(job):
        host = urlsplit(job[0]).netloc
        counts[host] += 1
        # Static league news frequently exposes only a masthead. Keep a fallback
        # but spend scarce review slots on body-capable sources first.
        return league_news(job[0]), counts[host], relevance(job)
    return sorted(sorted(jobs,key=relevance),key=turn)


def related(flow,club,needs,ids):
    slug=club['canonical_slug']
    host=ROOTS[slug][0]
    for path in CATALOGUES.get(slug,()):
        yield ('https://'+host+path if path.startswith('/') else path),'catalog','directory',ids
    if slug in ('manchestercity','arsenal'):
        yield 'https://www.premierleague.com/sitemap_index.xml','catalog','directory',ids
    hosts={host}
    if slug=='bayern':hosts.add('fcbayern.com')
    if slug=='manchestercity':hosts.add('www.premierleague.com')
    people=defaultdict(set)
    matches=defaultdict(set)
    native=defaultdict(set)
    subjects=defaultdict(set)
    if not hasattr(flow,'provider_ids'):
        from .resolve import Registry
        flow.provider_ids=defaultdict(set)
        for (provider,n),ps in Registry(flow.db,{}).ids.items():
            if provider=='FotMob' and len(ps)==1:flow.provider_ids[next(iter(ps))].add(n)
    calendar = bool(ids) and all(needs[i]['field']=='omission' for i in ids)
    seasons = defaultdict(set)
    if calendar:
        for uid in ids:
            day = needs[uid]['first_seen']
            start = int(day[:4]) - (int(day[5:7]) < 7)
            seasons[str(start)+str(start+1)].add(uid)
    for uid in sorted(ids):
        n=needs[uid]
        for k in json.loads(n['affected']):
            dom,m,c,p=json.loads(k)
            if dom=='CLUB' and c!=club['club_id']:continue
            if n['field']=='actor':
                name=json.loads(n['subject'])[3]
            elif n['field']=='omission':
                name=n['name']
            else:name=flow.names.get(p,'')
            if name:
                for word in (name,name.split()[-1]):
                    if len(norm(word))>=4:people[norm(word)].add(uid)
                for x in flow.provider_ids[p]:native[str(x)].add(uid)
            if n['field']!='omission':
                subjects[dom,m].add(uid)
            if dom!='CLUB':continue
            if n['field']=='omission':
                opponent=n['opponent']
            else:
                row=flow.db.execute('select home_id,metadata_json from matches where match_id=?',(m,)).fetchone()
                if not row:continue
                g=json.loads(row[1])
                opponent=g.get('away_team' if row[0]==c else 'home_team')
            if calendar and opponent:
                for word in fixture_terms(opponent):
                    matches[word].add(uid)
            elif opponent:
                for word in [opponent,*opponent.split()]:
                    if len(norm(word))>=4 and norm(word) not in ('paris','club','city','united','real','saint','athletic','bayern','munich','barcelona','inter','milan','london','football'):
                        matches[norm(word)].add(uid)
    season=int(flow.scope.start[:4])
    for u in sorted(flow.retained|flow.found.keys()):
        h=urlsplit(u).netloc
        origin=flow.found.get(u,'response_index')
        if h in hosts and origin=='registration_index' and safe(u,h) and any(needs[i]['field']=='management' for i in ids):
            yield u,'dated_registration',origin,ids
        if h=='www.bundesliga.com' and slug=='bayern' and '/de/bundesliga/spieltag/' in u and safe(u,h):
            if (not calendar and u.endswith('/liveticker') and str(season)+'-'+str(season+1) in u
                    and club['torlytics_slug'] in u):
                yield u,'match_report',origin,ids
        if h=='www.fotmob.com':
            pid=profile_id(u)
            if pid and str(pid) in native and u in flow.retained:
                yield u,'profile_fields',origin,native[str(pid)]
            continue
        if h not in hosts or not safe(u,h):continue
        path=urlsplit(u).path
        if re.search(r'/(?:women|feminine|handball|femenino|videos?|photos?|shop|tickets|podcast|category)(?:[-/]|$)',path):continue
        if re.fullmatch(r'/en/sitemap/(articles/[1-6]/sitemap|news-[1-6])\.xml',path):
            yield u,'catalog',origin,ids
            continue
        if h in SECONDARY and not path.startswith(SECONDARY[h]):
            continue
        if h in SECONDARY or re.search(r'/(?:en/news|news/mens|news/eds-academy|content|en/football/first-team/news|it/notizie|en/teams/first-team)/',path):
            # Academy paths serve dated delivery tasks, including prior seasons.
            # Do not pass them through the current-senior article filters.
            eligible = ids
            if calendar:
                tag = re.search(r'(20\d\d)[-/]?(20\d\d)',path)
                if tag and int(tag[2])==int(tag[1])+1:
                    eligible = seasons.get(tag[1]+tag[2],set())
                    if not eligible:
                        continue
                eligible = article_tasks(path, eligible, needs)
                if not eligible:
                    continue
                u = article_url(u)
            if re.search(r'eds-academy|u-?(?:19|21|23)s?-|youth-league|juvenil|primavera',path):
                token = norm(path.rstrip('/').rsplit('/',1)[-1])
                terms = address_terms(path) if calendar else token
                roster = {i for index in (people,matches) for word,group in index.items()
                          if word in terms for i in group if needs[i]['field']=='omission'}
                roster &= eligible
                if roster:
                    yield u,'parallel_sheet',origin,roster
                continue
            if not calendar and re.search(r'20\d\d[-/]20\d\d|20\d\d20\d\d',path) and str(season)+str(season+1) not in norm(path):continue
            yr=re.search(r'/news/(20\d\d)/(\d\d)/',path)
            if not calendar and yr and not flow.scope.start[:7]<=yr[1]+'-'+yr[2]<=flow.scope.end[:7]:continue
            token=norm(path.rsplit('/',2)[-2] if path.endswith('/') else path.split('/')[-1])
            if re.search(r'women|wsl-|feminin',path) or (calendar and re.search(r'[-/]wsl/?$',path)):
                continue
            if h=='www.premierleague.com':
                # This host also covers the opponents' unrelated fixtures.
                if calendar:
                    owner = {'manchestercity': {'mancity','manchestercity','guardiola'},
                             'arsenal': {'arsenal','arsenals','arteta'}}[slug]
                    if not owner.intersection(address_terms(path)):
                        continue
                elif not re.search(r'arsenal|man-city|manchester-city|guardiola|arteta|squad-list',path):
                    continue
            if not calendar and h=='fcbayern.com' and (not yr or int(yr[2])<7):continue
            if not calendar and h=='www.psg.fr' and str(season)+str(season+1) not in token:continue
            if h=='www.psg.fr' and not re.search('point-medical|medical-update|line-up|groupe-|onze-de-depart|contrat|signe|rejoint',path):continue
            terms = address_terms(path) if calendar else token
            who={i for w,group in people.items() if w in terms for i in group}
            games={i for w,group in matches.items() if w in terms for i in group}
            who &= eligible
            games &= eligible
            medical=re.search(r'medical|medico|parte-medico|convocatoria|baja-|no-estara|injur|ruled-out|sidelin|absen|out-with|suspensi|team-news|unavailable|squad-for|press-conference|misses|comeback|situation|condizioni|update-on|sustains|returns-to',path)
            if medical and (who or games or not calendar and (
                    'point-medical' in path or ('team-news' in path and h=='www.mancity.com'))):
                yield u,'availability',origin,who|games or ids
            if games and re.search(r'postpartidos|alineacion|once-inicial|convocatoria|line-?up|starting|match-report|formazioni|(?:^|-)xi-|groupe|onze-de-depart|press-conference|squad|team-news|convocati',path):
                yield u,'fixture_news',origin,games
            if who and any(needs[i]['field'] in ('management','actor','identity_review') for i in who) and re.search('academy|debut|first-team|contrat|contract|recrue|joins|loan|transfer|signs|squad|ceduto|accordo|prestito',path):
                yield u,'club_report',origin,who
    for (domain,mid),group in subjects.items():
        for u, in flow.db.execute("""select distinct r.url from wl_binding b join wl_claim f on f.id=b.claim
                    join wl_response r on f.response=r.id where b.domain=? and b.mid=?
                    and json_extract(f.payload,'$.personal') is not 1""",(domain,mid)):
            if u in flow.retained:
                yield u,'saved_sheet','fixture_binding',group


def omission_offers(flow, needs):
    """Read-only leads, disjoint from raw participation tasks and their retry policy."""
    grouped = defaultdict(set)
    for (club, mid, player), item in getattr(flow.live, 'omissions', {}).items():
        if club not in flow.clubs or (flow.scope.clubs and club not in flow.scope.clubs):
            continue
        slug = flow.clubs[club]['canonical_slug']
        if slug not in ROOTS:
            continue
        uid = key('omission', club, mid, player)
        urgent = item['run_games'] >= 2 and item['season_starts'] >= 15 and not item['known_goalkeeper']
        opponent = item['away_team'] if item['home_team']==item['club_name'] else item['home_team']
        needs[uid] = dict(field='omission', first_seen=item['match_day'], name=item['player_name'],
                          opponent=opponent,
                          dependency=key(uid, item['match_day'], item['evidence_ids'], item['reports']),
                          affected=dump({dump(['CLUB',mid,club,player]): [[], 2 if urgent else 4]}))
        host, _ = ROOTS[slug]
        grouped[club].add(uid)
        for u in item['reports']:
            if not safe(u, host):
                continue
            path = urlsplit(u).path
            if (path.startswith(SECONDARY.get(host, ())) or
                    re.match(r'^/(?:en/news|news/mens|news/eds-academy|content|en/football/first-team/news|it/notizie|en/teams/first-team|en/bundesliga/news)/',path)):
                yield article_url(u), 'absence_report', 'calendar', {uid}
    for club, ids in grouped.items():
        entry = flow.clubs[club]
        host, paths = ROOTS[entry['canonical_slug']]
        for path in paths:
            yield 'https://'+host+path, 'catalog', 'directory', ids
        if entry['canonical_slug'] == 'manchestercity':
            yield from city_offers(flow, needs, ids)
        yield from dated_offers(flow,host,needs,ids)
        yield from related(flow,entry,needs,ids)


def advance(flow):
    db,scope,live=flow.db,flow.scope,flow.live
    live.routes=Routes(db)
    needs={r['id']:r for r in db.execute('select * from wl_need')}
    leads(flow,needs)
    offers = list(flow.discover(needs))
    offers.extend(omission_offers(flow,needs))
    jobs=plan(needs,offers)
    pending=[]
    out=[]
    policy=key(sorted(live.routes.network),sorted(live.routes.held))
    for url,j in jobs:
        if url in live.routes.network or url in live.routes.held:continue
        active=[]
        for parser,ids in sorted(j['bindings'].items()):
            dep=key(VERSION,policy,sorted(needs[i]['dependency'] for i in ids))
            row=db.execute("select retry from wl_attempt where url=? and capability=? and dependency=?",(url,parser,dep)).fetchone()
            if not row or instant(row[0])<=scope.until:active.append((parser,dep))
        if url not in flow.cursors:
            flow.cursors.add(url)
            for meta,body in live.retained_versions(url):
                if (url,meta['sha256']) not in flow.raw_seen:
                    out.append((meta,body))
                    flow.raw_seen.add((url,meta['sha256']))
        if url in flow.indices:
            index=flow.indices[url]
            for parser,ids in sorted(j['bindings'].items()):
                group=[]
                for uid in sorted(ids):
                    dep=key(url,index['sha256'],VERSION,parser,uid,needs[uid]['dependency'],policy)
                    if dep in flow.evaluated:continue
                    flow.evaluated.add(dep)
                    group.append(uid)
                    if parser in ('saved_sheet','profile_fields') and uid not in flow.rechecked:
                        flow.rechecked.add(uid)
                        for subject in json.loads(needs[uid]['affected']):
                            flow.dirty.add(json.loads(subject)[1])
                    flow.reasons[uid].add(parser+':located')
                if group:flow.ledger.append([url,index['sha256'],parser,group])
        if (not active or url in live.seen or url in flow.history or
                all(p in ('saved_sheet','profile_fields') for p,_ in active)):continue
        if url in flow.indices and not any(p=='catalog' for p,_ in active):continue
        if profile_id(url) in flow.seen_profiles:continue
        pending.append((url,j,active))
    if out or flow.dirty:return out
    # Empty or denied groups cannot end a phase with work still available.
    # Detail requests own their attempts. Do not submit them again below.
    # Give a newly discovered official index a first pass before more old detail.
    primary = {'https://'+host+paths[0] for host,paths in ROOTS.values()}
    roots = [x for x in pending if 'catalog' in x[1]['bindings']
             and (urlsplit(x[0]).netloc in SECONDARY or
                  x[0] in primary and any(needs[i]['field']=='omission'
                                          for i in x[1]['bindings']['catalog']))]
    # Do not spend the official reserve on older detail before reading the articles.
    # Only direct calendar bindings compete here. Retain general work as a fallback.
    articles = [job for job in pending if any(
        parser in ('absence_report','parallel_sheet','availability','fixture_news','calendar_index')
        and any(parser==p for p,_ in job[2])
        and any(needs[i]['field']=='omission' for i in ids)
        for parser,ids in job[1]['bindings'].items())]
    # Keep some room for deferred raw work when many historic links resurface.
    slots = min(20,live.client.budget//10) - getattr(flow,'calendar_calls',0)
    preferred = (roots or articles) if slots > 0 else []
    if preferred:
        # One pass per host before using a second article from the same provider.
        pending = calendar_order(preferred,needs)[:slots]
    else:
        out.extend(live.targeted())
    if out:return out
    for url,j,active in pending:
        if live.client.calls>=live.client.budget:break
        if url in live.seen:continue
        count=live.client.calls
        pair=live.route(url,'official_'+active[0][0])
        if preferred:
            flow.calendar_calls = getattr(flow,'calendar_calls',0) + max(1,live.client.calls-count)
        flow.history.add(url)
        digest=pair[0]['sha256'] if pair else None
        flow.trace.append([url,sorted(j['origins']),j['impact'],digest])
        issued=live.client.calls>count or bool(pair)
        for parser,ids in j['bindings'].items():
            for uid in ids:
                flow.reasons[uid].add(parser+(':received' if digest else ':unavailable' if issued else ':not_issued'))
        if issued:
            for parser,dep in active:
                db.execute("INSERT OR REPLACE INTO wl_attempt VALUES(?,?,?,?,?,?,?)",
                    (url,parser,dep,scope.stamp,'received' if pair else 'unavailable',digest,
                     (scope.until+timedelta(hours=24)).isoformat()))
        if pair:out.append(pair)
    if preferred and not out and live.client.calls < live.client.budget:
        # These URLs are now in history. Continue with non-index work after denials.
        return advance(flow)
    return out
