"""Match official documents to delivered omissions independently of raw role gaps."""
from collections import defaultdict
from datetime import date, timedelta
import re
import unicodedata
from urllib.parse import urlsplit

from .calendar_articles import review_text
from .calendar_status import OUT
from .documents import publication
from .field_review import availability
from .offers import ROOTS, safe
from .sources import norm
from .visibility import visible

DEVELOPMENT = re.compile(r'\b(?:u-?(?:18|19|21|23)|youth league|eds|espoirs|juvenil|primavera)\b', re.I)
SUSPENSION = {'issuspendedfor', 'estsuspendupour', 'erasqualificatoper'}
FIXTURE = ('club_id','match_id','match_day','home_team','away_team','kickoff','competition_code')


CUE = re.compile(
    r'\b(?:rested|injur(?:ed|y)|ruled out|illness|suspended|unavailable|left out|'
    r'forfait|malade|choc|touché|en salle|absent[es]?|soins|repos|suspendu|blessé|baja|molestias|lesión|'
    r'descanso|sancionado|infortunio|squalificato|verletzt|geschont)\b', re.I)
SQUAD = re.compile(r'\b(?:le groupe|squad list|convocatoria|travelling squad)\b',re.I)


NAME_FOLD = str.maketrans('ØøŁł‐‑–', 'OoLl---')


def folded(text):
    # One output character per original code point, preserving review offsets.
    return ''.join(unicodedata.normalize('NFD', c)[0] if c not in '’‘' else "'" for c in text).translate(NAME_FOLD)


def mentions(text, names):
    """A short match is a locator only, never an assertion about identity."""
    owners = defaultdict(set)
    for row in names:
        parts = row['player_name'].split()
        if parts:
            owners[folded(parts[-1]).lower()].add(row['player_key'])
    plain = folded(text)
    for row in names:
        full = folded(row['player_name']).strip()
        if len(full)<4:
            continue
        last = full.split()[-1]
        terms = [full]
        if last != full and len(last)>=5 and len(owners[last.lower()])==1:
            terms.append(last)
        for term in terms:
            # A short surname is not the first or last component of another
            # player's compound surname on the opposing side.
            pattern = r'(?<!\w)'+re.escape(term)+r'(?!\w)'
            if term != full:
                pattern = r'(?<!-)' + pattern + r'(?!-\w)'
            mention = re.search(pattern,plain,re.I)
            if mention:
                yield row, mention, term!=full or len(full.split())==1
                break


def grouped_mentions(text, targets):
    """Locate each list locally, including short names. Never infer an absence from a label alone."""
    labels = r"absents?|out|choix de l['’]entraîneur|non convoqués(?: \(choix\))?"
    pattern = r"\b(?:" + labels + r")\s*[:–—-]\s*([^.;!?\n]{1,280})"
    for group in re.finditer(pattern, text, re.I):
        for row, mention, _ in mentions(group[1], targets):
            start = group.start(1) + mention.start()
            yield row, (start,start+len(mention[0]))


def report_day(url, body):
    """A league news page may expose only a dated visible masthead."""
    stamp = publication(body)
    if (not re.fullmatch(r'https://www\.premierleague\.com/en/news/\d+/[\w-]+/?', url)
            or '"datePublished"' in body and not stamp):
        return stamp
    markers = re.findall(r'<time\s+class="date\s*"\s+datetime="([^"]+)">\s*([^<]+?)\s*</time>', body)
    if not markers:
        return stamp
    if len(markers) != 1 or markers[0][0] != markers[0][1]:
        return None
    match = re.fullmatch(r'(\d{1,2}) ([A-Z][a-z]{2}) (\d{4})', markers[0][0])
    if not match:
        return None
    month = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split().index(match[2]) + 1
    day = date(int(match[3]), month, int(match[1])).isoformat()
    return day if not stamp or stamp == day else None


def review_leads(flow):
    """Produce locators for review only. Publication time is not the match date."""
    tasks = getattr(flow.live, 'omissions', {})
    by_day = defaultdict(list)
    for (club, mid, player), row in tasks.items():
        if club not in flow.clubs or (flow.scope.clubs and club not in flow.scope.clubs):
            continue
        slug = flow.clubs[club]['canonical_slug']
        if slug not in ROOTS:
            continue
        hosts = {ROOTS[slug][0]}
        if slug == 'bayern':
            hosts.add('fcbayern.com')
        if slug == 'manchestercity':
            hosts.add('www.premierleague.com')
        for host in hosts:
            by_day[host, row['match_day']].append(row)
    found, documents = [], []
    nearby, readable = set(), set()
    for url, (rec, body) in sorted(flow.bodies.items()):
        host = urlsplit(url).netloc
        if (not safe(url,host) or url in flow.live.routes.held or url in flow.live.routes.wrong
                or not visible(flow.scope, rec['acquired_at'])
                or not re.search(r'/(?:content|news|notizie|noticias|postpartidos)/', url)):
            continue
        if {v.rstrip('/') for v in re.findall(
                r'<link[^>]+rel="canonical"[^>]+href="([^"]+)"',body)} != {url.rstrip('/')}:
            continue
        try:
            stamp = report_day(url, body)
        except ValueError:
            continue
        if not stamp or stamp > min(flow.scope.end, rec['acquired_at'][:10]):
            continue
        windows = {}
        for delta in (0, 1, -1):
            day = (date.fromisoformat(stamp)+timedelta(days=delta)).isoformat()
            if (host, day) in by_day:
                windows[delta] = by_day[host, day]
        if not windows:
            continue
        keys = {(r['club_id'], r['match_id'], r['player_key'])
                for rows in windows.values() for r in rows}
        nearby.update(keys)
        text, route = review_text(url, body)
        documents.append(dict(url=url, published=stamp, digest=rec['sha256'],
                              extraction=route, chars=len(text), nearby=len(keys)))
        if not text:
            continue
        readable.update(keys)
        youth = DEVELOPMENT.search(text)
        for delta, targets in windows.items():
            grouped = {r['player_key']:span for r,span in grouped_mentions(text, targets)}
            for row, mention, short in mentions(text, targets):
                offset = mention.span()
                opponent = row['away_team'] if row['home_team']==row['club_name'] else row['home_team']
                name = row['player_name']
                statement = None if short else availability(text, name, opponent)
                fixture = len(norm(opponent))>=4 and norm(opponent) in norm(text)
                if youth and not delta and fixture and not short:
                    kind = 'DEVELOPMENT_SHEET_REVIEW'
                elif (youth and re.search(r'compte-rendu|match-report|line-?up',url)
                      and (not short or re.search(r'onze de départ|starting (?:xi|eleven)',text[:mention.start()],re.I))):
                    # Publication can be later than kickoff, and the development
                    # team may face another club. Verify the side and date separately.
                    kind = 'PARALLEL_ROSTER_REVIEW'
                elif statement:
                    kind = 'SUSPENSION_REVIEW' if statement[1] in SUSPENSION else 'ABSENCE_REVIEW'
                elif fixture and row['player_key'] in grouped:
                    kind = 'GROUPED_ABSENCE_REVIEW'
                    offset = grouped[row['player_key']]
                elif not short and url in row['reports']:
                    kind = 'SHARED_REPORT_REVIEW'
                elif fixture and CUE.search(text[max(0,mention.start()-75):mention.end()+100]):
                    kind = 'CONTEXT_REVIEW'
                elif (fixture and not delta and SQUAD.search(text)
                      and re.search(r'\b\d{1,3}\s*[-–]\s*$',text[max(0,mention.start()-10):mention.start()])):
                    # A travelling list can differ from the final team sheet.
                    kind = 'SQUAD_LIST_REVIEW'
                else:
                    continue
                found.append(dict(**{k:row[k] for k in FIXTURE},player_key=row['player_key'],
                                  name=name,kind=kind,published=stamp,url=url,digest=rec['sha256'],
                                  offset=list(offset)))
    # A host/date window is an upper bound, not proof of a fixture or a name.
    window = dict(nearby=len(nearby), with_text=len(readable), documents=documents)
    return dict(tasks=len(tasks), fixtures=len({k[:2] for k in tasks}), leads=found,
                window=window)


def expand(tasks, reports):
    """Fan a reviewed source out only to explicitly identified, still-open targets."""
    for report in reports:
        if not report['players'] or not report['basis'].strip() or not report['urls']:
            raise ValueError('empty_review')
        code = report['code']
        youth = code == 'DEVELOPMENT_SQUAD'
        if youth and (report.get('source_day') != report['match_day']
                      or not report.get('squad','').strip()):
            raise ValueError('development_scope')
        for player in report['players']:
            k = report['club_id'],report['match_id'],player['player_key']
            target = tasks.get(k)
            if (not target or target['role_code'] != OUT or target['reason_basis']=='CONFLICT'
                    or target['player_name'] != player['name']
                    or any(target[f] != report[f] for f in FIXTURE)):
                raise ValueError('review_binding')
            if youth and player.get('selection') not in ('STARTER','BENCH','APPEARED'):
                raise ValueError('development_selection')
            basis = report['basis']
            if youth:
                basis += ' / '+report['squad']+' / '+player['selection']
            yield dict(match_id=k[1], club_id=k[0], player_key=k[2], name=player['name'],
                       day=target['match_day'], urls=report['urls'], code=code, basis=basis,
                       evidence_type='PARALLEL_SHEET' if youth else 'MATCH_REPORT')


def development_matches(tasks, appearances):
    """Join reviewed reserve appearances by club, player and local day, independent of opponent.

    Return exact-day reports separately from adjacent scheduling leads. An offset is
    never a claim that a player was unavailable or assigned to a particular role.
    """
    by_player = defaultdict(list)
    for ident, row in tasks.items():
        by_player[ident[0], ident[2]].append(row)
    reports, nearby, used = [], [], set()
    for item in appearances:
        day = date.fromisoformat(item['day'])
        club, player = item['club_id'], item['player_key']
        if ((club, player, day) in used or item['selection'] not in ('STARTER', 'APPEARED', 'BENCH')
                or not (DEVELOPMENT.search(item['squad'])
                        or re.fullmatch(r'.+ (?:II|B|Atl[eèé]tic|Reserves)', item['squad'], re.I))
                or not item['opponent'].strip()
                or not item['basis'].strip() or not item['urls']
                or any(urlsplit(u).scheme != 'https' or not urlsplit(u).hostname for u in item['urls'])):
            raise ValueError('development_appearance')
        used.add((club, player, day))
        rows = [r for r in by_player[club, player]
                if r['player_name']==item['name'] and r['club_name']==item['club_name']]
        matches = [r for r in rows if r['match_day']==item['day']]
        if len(matches) > 1:
            raise ValueError('ambiguous_development_day')
        if matches:
            row, = matches
            fixture = {k:row[k] for k in FIXTURE}
            reports.append(dict(fixture, code='DEVELOPMENT_SQUAD', urls=item['urls'],
                                source_day=item['day'], basis=item['basis'],
                                squad=item['squad']+' v '+item['opponent'],
                                players=[dict(player_key=player, name=item['name'],
                                              selection=item['selection'])]))
        else:
            for r in rows:
                offset = (day-date.fromisoformat(r['match_day'])).days
                if abs(offset)==1:
                    nearby.append(dict(match_id=r['match_id'],match_day=r['match_day'],
                                       offset=offset,observation=item))
    return reports, nearby


def boundaries(tasks, items):
    """Use verified dates beyond the fixture feed only as interval evidence."""
    for item in items:
        target = tasks.get((item['club_id'], item['match_id'], item['player_key']))
        if (not target or target['player_name'] != item['name']
                or any(item[k] != target[k] for k in FIXTURE)
                or not item['basis'].strip() or not item['urls']):
            raise ValueError('boundary_target')
        day = date.fromisoformat(item['day'])
        match = date.fromisoformat(item['match_day'])
        if item['kind'] == 'DATED_UPDATE':
            if day > match or item['code'] != 'INJURY':
                raise ValueError('boundary_injury')
        elif (item['kind'] != 'EXTERNAL_SELECTION' or day <= match
              or item['code'] not in ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE')
              or not item['team'].strip() or not item['opponent'].strip()
              or item['team'] in (item['opponent'],target['club_name'])):
            raise ValueError('boundary_selection')
        locator = item['basis']
        if item['kind'] == 'EXTERNAL_SELECTION':
            locator += ' / '+item['team']+' v '+item['opponent']+' / '+item['code']
        for url in sorted(set(item['urls'])):
            if not url.startswith('https://') or not urlsplit(url).hostname:
                raise ValueError('boundary_source')
            yield dict(player_key=item['player_key'],club_id=item['club_id'],match_id=None,
                       evidence_type=item['kind'],anchor_day=item['day'],code=item['code'],
                       source=urlsplit(url).hostname,source_url=url,locator=locator)
