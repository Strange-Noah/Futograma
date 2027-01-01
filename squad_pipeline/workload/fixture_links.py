"""Calendar-only discovery from official result catalogues and match centres."""
from collections import defaultdict
from datetime import date, timedelta
from html import unescape
import re
from urllib.parse import urlsplit

from .offers import ROOTS, safe


def fixture_terms(opponent):
    """Only distinctive whole words or full aliases can identify the other side."""
    from .sources import norm
    words = [norm(w) for w in opponent.split()]
    generic = {'paris','club','city','united','real','saint','athletic','bayern','munich',
               'inter','milan','london','football','manchester','borussia','olympique'}
    aliases = {'manchesterunited': {'manutd','manunited','manchesterutd'},
               'tottenhamhotspur': {'spurs'}, 'wolverhamptonwanderers': {'wolves'}}
    full = ''.join(words)
    terms = {w for w in words if len(w) >= 4 and w not in generic}
    if len(words) > 1 or full in ('bayern', 'inter', 'milan', 'paris'):
        terms.add(full)
    return terms | aliases.get(full, set())


def address_terms(path):
    from .sources import norm
    words = [norm(w) for w in re.split(r'[-_.]+', path.rstrip('/').rsplit('/', 1)[-1])]
    return {''.join(words[i:j]) for i in range(len(words))
            for j in range(i+1, min(len(words), i+4)+1)}


def article_tasks(path, ids, needs):
    """Use the same date tolerance as review_leads, including month boundaries."""
    stamp = re.search(r'/news/(20\d\d)/(0[1-9]|1[0-2])/', path)
    if not stamp:
        return ids
    month = stamp[1] + '-' + stamp[2]
    return {i for i in ids if any(
        (date.fromisoformat(needs[i]['first_seen']) + timedelta(days=d)).isoformat()[:7] == month
        for d in (-1, 0, 1))}


def match_days(needs, ids):
    # Use the fixture slug, never the sitemap update or article publication day.
    days = defaultdict(set)
    months = 'jan feb mar apr may jun jul aug sep oct nov dec'.split()
    for uid in ids:
        d = date.fromisoformat(needs[uid]['first_seen'])
        days[f'{d.day}-{months[d.month-1]}-{d.year}'].add(uid)
    return days


def academy_links(body):
    # A results page has many kickoffs. Do not carry links across time blocks.
    parts = re.split(r'<time\b[^>]*\bdatetime="([^"]*)"', body, flags=re.I)
    for stamp, section in zip(parts[1::2], parts[2::2]):
        try:
            day = date.fromisoformat(stamp[:10])
        except ValueError:
            continue
        for url in re.findall(r'href="([^"]+)"', section):
            yield day, unescape(url)


def city_offers(flow, needs, ids):
    """All bindings are discovery hints. Never use them as evidence of selection."""
    host = ROOTS['manchestercity'][0]
    blocked = getattr(flow.live, 'routes', None)
    held = getattr(blocked, 'held', set()) | getattr(blocked, 'wrong', set())
    days = match_days(needs, ids)
    nearby = defaultdict(set)
    for uid in ids:
        day = date.fromisoformat(needs[uid]['first_seen'])
        for offset in (-1, 0, 1):
            nearby[day + timedelta(days=offset)].add(uid)
    bodies = getattr(flow, 'bodies', {})
    for part in ('eds', 'academy'):
        url = 'https://' + host + '/results/' + part
        if url in held:
            continue
        yield url, 'calendar_index', 'directory', ids
        if url in bodies:
            rec, body = bodies[url]
            for day, link in academy_links(body):
                if (day in nearby and link.startswith('https://' + host + '/news/eds-academy/')
                        and link not in held and safe(link, host)):
                    yield link, 'parallel_sheet', rec['sha256'], nearby[day]
    for url in sorted(set(flow.retained).union(flow.found, bodies)):
        if not url.startswith('https://' + host + '/matchday/fixtures/mens/'):
            continue
        suffix = re.search(r'-0?(\d{1,2}-[a-z]{3}-\d{4})/?$', url)
        if not suffix or suffix[1] not in days or url in held or not safe(url, host):
            continue
        group = days[suffix[1]]
        yield url, 'fixture_news', flow.found.get(url, 'response_index'), group
        if url not in bodies:
            continue
        rec, body = bodies[url]
        # Old pages use HTML-escaped JSON. New commentary embeds the article URL.
        links = re.findall(r'"url"\s*:\s*"([^"]+)"', unescape(body))
        for link in sorted(set(links)):
            if (link.startswith('https://' + host + '/news/mens/')
                    and link not in held and safe(link, host)
                    and re.fullmatch(r'/news/mens/[\w-]*match-(?:report|preview)[\w-]*/?',
                                     urlsplit(link).path)):
                yield link, 'calendar_index', rec['sha256'], group
