"""Provider-specific native editions and half-open playing windows."""
from datetime import date
import re


def season_year(season):
    if not re.fullmatch(r'\d{4}/\d{2}',season) or (int(season[:4])+1)%100!=int(season[-2:]):
        raise ValueError('INVALID_SEASON')
    return int(season[:4])


def native_season(native,season):
    year=season_year(season)
    return str(year+1) if str(native)=='78' else f'{year}-{year+1}'


def edition(provider,native,season,requested,label=None):
    if provider!='FotMob' or not re.fullmatch('[1-9][0-9]*',str(native)):
        raise ValueError('UNSUPPORTED_PROVIDER_COMPETITION')
    expected=native_season(native,season)
    if requested!=expected:raise ValueError('FOUNDATION_COMPETITION_SEASON_MISMATCH')
    native=int(native)
    year=season_year(season)
    if native==134 and (year not in (2024,2025) or label!='Coupe de France'):
        raise ValueError('UNPROVEN_COMPETITION_MAPPING')
    return dict(provider=provider,native_id=native,canonical_id=141 if native==134 else native,
                native_season=requested,canonical_edition=expected)


def applicability(days,start,end,complete,*,not_held=False):
    lo,hi=map(date.fromisoformat,(start,end))
    dates=list(map(date.fromisoformat,days))
    if hi<=lo or (not_held and dates):raise ValueError('EDITION_DATE_CONFLICT')
    if not complete:return 'UNPROVEN'
    if not_held:return 'NOT_HELD'
    if not dates:return 'UNPROVEN'
    return 'APPLICABLE' if any(lo<=day<hi for day in dates) else 'OUTSIDE_WINDOW'


# Competition rules apply only to the reviewed seasons. The annual
# Intercontinental Cup is a different tournament, never an alias for 78.
CYCLE_SOURCE='https://www.fifa.com/en/articles/fifa-club-world-cup-2025-dates-format-and-qualifiers'


def calendar_exception(native,season):
    y=season_year(season)
    if str(native)=='78' and 2025<=y<2028:
        return dict(native_id=78,provider='FotMob',status='NOT_HELD',year=y+1,
                    rule=dict(first=2025,period=4,source=CYCLE_SOURCE))
    return None


def describe(key,season,fixtures,window):
    native,requested=key
    if not fixtures or any(str(f['competition_key'])!=native for f in fixtures):
        raise ValueError('EMPTY_OR_CONFLICTING_EDITION')
    labels={f['competition_label'] for f in fixtures}
    meta=edition('FotMob',native,season,requested,next(iter(labels)) if len(labels)==1 else None)
    y=season_year(season)
    days=[f['kickoff'][:10] for f in fixtures]
    if native=='78':
        if calendar_exception(native,season) or any(int(d[:4])!=y+1 for d in days):
            raise ValueError('WRONG_DATES')
    elif not all(f'{y}-07-01'<=d<f'{y+1}-07-01' for d in days):
        raise ValueError('WRONG_DATES')
    if native=='207':
        if len(days)!=1:raise ValueError('AMBIGUOUS_EDITION')
        meta['canonical_edition']=str(y)
    meta.update(first=min(days),last=max(days),status=applicability(days,window['start'],window['end_exclusive'],True))
    return meta


def validate_chain(pages,window):
    """Validate linked raw pages, including the terminal marker and coverage interval."""
    if not pages:raise ValueError('MISSING_FIRST_PAGE')
    expected=None
    seen=set()
    rows=[]
    for i,page in enumerate(pages):
        if page.get('cursor')!=expected or (i and expected is None):
            raise ValueError('BROKEN_PAGE_CHAIN')
        if page.get('hasMore') is not False and page.get('hasMore') is not True:
            raise ValueError('PAGE_END_UNPROVEN')
        if page.get('hasMore')!=bool(page.get('nextCursor')):raise ValueError('PARTIAL_TEAM_CALENDAR')
        if page.get('cursor') in seen:raise ValueError('PAGINATION_LOOP')
        seen.add(page.get('cursor'))
        expected=page.get('nextCursor')
        if not page.get('fixtures'):raise ValueError('EMPTY_TEAM_PAGE')
        rows.extend(page['fixtures'])
    if expected:raise ValueError('PARTIAL_TEAM_CALENDAR')
    ids=[str(r['id']) for r in rows if window['start']<=r['status']['utcTime'][:10]<window['end_exclusive']]
    if len(set(ids))!=len(ids):raise ValueError('DUPLICATED_TEAM_FIXTURE')
    dates=[r['status']['utcTime'][:10] for r in rows]
    coverage=pages[0].get('coverage',{})
    if not (coverage.get('complete') is True and coverage.get('start','~')<=window['start']
            and coverage.get('endExclusive','')>=window['end_exclusive']):
        if min(dates)>window['start'] or max(dates)<window['end_exclusive']:
            raise ValueError('CLUB_PERIOD_TRUNCATED')
    return rows


def team_pages(ref,team,window):
    from pathlib import Path
    from urllib.parse import urlencode
    from squad_pipeline.cloud.quality import sha
    from squad_pipeline.international_discovery import team_payload
    pages=[]
    base='https://www.fotmob.com/teams/'+team+'/fixtures'
    for item in [ref,*ref.get('pages',[])]:
        path=Path(item['path'])
        url=base if not pages else base+'?'+urlencode({'cursor':pages[-1].get('nextCursor')})
        if item['url']!=url or sha(path)!=item['sha256']:raise ValueError('CLUB_SOURCE_MISMATCH')
        page=team_payload(path.read_text(),team)[0]['fixtures']['allFixtures']
        if not isinstance(page,dict):raise ValueError('PARTIAL_TEAM_CALENDAR')
        pages.append(page)
    return validate_chain(pages,window)
