"""Match official documents to delivered omissions independently of raw role gaps."""
from collections import defaultdict
from datetime import date, timedelta
import re
from urllib.parse import urlsplit

from .calendar_status import OUT
from .documents import publication
from .field_review import availability
from .offers import ROOTS, safe
from .sources import article, norm
from .visibility import visible

DEVELOPMENT = re.compile(r'\b(?:u-?(?:18|19|21|23)|youth league|eds|juvenil|primavera)\b', re.I)
SUSPENSION = {'issuspendedfor', 'estsuspendupour', 'erasqualificatoper'}
FIXTURE = ('club_id','match_id','match_day','home_team','away_team','kickoff','competition_code')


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
            for row in by_day.get((host,day),()):
                opponent = row['away_team'] if row['home_team']==row['club_name'] else row['home_team']
                name = row['player_name']
                mention = re.search(r'(?<!\w)'+re.escape(name)+r'(?!\w)',text,re.I)
                if not mention or len(name.split()) < 2:
                    continue
                statement = availability(text, name, opponent)
                if youth and not delta and norm(opponent) in norm(text):
                    kind = 'DEVELOPMENT_SHEET_REVIEW'
                elif statement:
                    kind = 'SUSPENSION_REVIEW' if statement[1] in SUSPENSION else 'ABSENCE_REVIEW'
                elif url in row['reports']:
                    kind = 'SHARED_REPORT_REVIEW'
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
