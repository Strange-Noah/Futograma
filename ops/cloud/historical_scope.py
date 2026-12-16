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
