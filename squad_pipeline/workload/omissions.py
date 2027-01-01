"""Match official documents to delivered omissions independently of raw role gaps."""
from collections import defaultdict
from datetime import date, timedelta
import re
import unicodedata
from urllib.parse import urlsplit

from .calendar_status import OUT
from .documents import publication
from .field_review import availability
from .offers import ROOTS, safe
from .sources import article, norm
from .visibility import visible

DEVELOPMENT = re.compile(r'\b(?:u-?(?:18|19|21|23)|youth league|eds|espoirs|juvenil|primavera)\b', re.I)
SUSPENSION = {'issuspendedfor', 'estsuspendupour', 'erasqualificatoper'}
FIXTURE = ('club_id','match_id','match_day','home_team','away_team','kickoff','competition_code')


CUE = re.compile(
    r'\b(?:rested|injur(?:ed|y)|ruled out|illness|suspended|unavailable|left out|'
    r'forfait|malade|choc|touché|en salle|absent[es]?|soins|repos|suspendu|blessé|baja|molestias|lesión|'
    r'descanso|sancionado|infortunio|squalificato|verletzt|geschont)\b', re.I)
SQUAD = re.compile(r'\b(?:le groupe|squad list|convocatoria|travelling squad)\b',re.I)


def folded(text):
    # One output character per original code point, preserving review offsets.
    return ''.join(unicodedata.normalize('NFD', c)[0] if c not in '’‘' else "'" for c in text)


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
            mention = re.search(r'(?<!\w)'+re.escape(term)+r'(?!\w)',plain,re.I)
            if mention:
                yield row, mention, term!=full or len(full.split())==1
                break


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
    found = []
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
            stamp = publication(body)
        except ValueError:
            continue
        if not stamp or stamp > min(flow.scope.end, rec['acquired_at'][:10]):
            continue
        text = article(body)
        youth = DEVELOPMENT.search(text)
        for delta in (0, 1, -1):
            day = (date.fromisoformat(stamp)+timedelta(days=delta)).isoformat()
            targets = by_day.get((host,day))
            if not targets:
                continue
            for row, mention, short in mentions(text, targets):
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
                                  offset=list(mention.span())))
    return dict(tasks=len(tasks), fixtures=len({k[:2] for k in tasks}), leads=found)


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
