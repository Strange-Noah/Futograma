"""Receipt times are evidence, never a source of authority for the clock."""
from . import instant


def limit(scope):
    clock=getattr(scope,'evidence_clock',None)
    value=clock() if clock else scope.until
    if value.utcoffset() is None:
        raise ValueError('naive_clock')
    return value


def classify(scope,row,cap=None):
    stamps=[row.get(k) for k in ('response_timestamp','acquired_at','observed_at') if row.get(k)]
    if not stamps:return 'missing_time'
    try:
        times={instant(x) for x in stamps}
        if len(times)!=1:return 'conflicting_time'
        at=times.pop()
        if row.get('request_timestamp') and instant(row['request_timestamp'])>at:return 'conflicting_time'
    except (ValueError,TypeError,AttributeError,OverflowError):
        return 'invalid_time'
    if at>limit(scope) or cap is not None and at>cap:return 'future'
    return None


def visible(scope,stamp):
    return classify(scope,dict(acquired_at=stamp)) is None
