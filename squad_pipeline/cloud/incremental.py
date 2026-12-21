"""Compatibility for the cloud driver. No legacy business selection."""
from datetime import datetime,timezone,timedelta

def bounds(last_completed,at,lookback=72):
    current=at.astimezone(timezone.utc);start=current-timedelta(hours=lookback)
    if last_completed:start=min(start,datetime.fromisoformat(last_completed.replace('Z','+00:00')))
    return start,current


def run(database,work,isolated=False,at=None,**context):
    from ops.cloud.production_entry import with_audits
    from ..workload.production import process
    def execute(database,work,isolated=False,at=None):
        return process(database,work,isolated=isolated,at=at,**context)
    return with_audits(execute)(database,work,isolated=isolated,at=at)
