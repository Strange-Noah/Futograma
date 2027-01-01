"""Recheck fresh read-only checkouts against the immutable artifact."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo


def delivery(pointer,head,transport,staged,now):
    current=pointer['current']
    expected=dict(data_commit=head,data_version=current['version'],
                  sqlite_sha256=current['database']['sha256'],code_commit=current['code_commit'])
    local=ZoneInfo('Asia/Shanghai')
    created=datetime.fromisoformat(current['created_at']).astimezone(local)
    due=now.astimezone(local).replace(hour=8,minute=17,second=0,microsecond=0)
    if due>now:due-=timedelta(days=1)
    same=transport==staged and transport['version']==expected
    return dict(target=expected,staged=staged['version'],consistent=same,
                collection_since_due=created>=due,plan_date=due.date().isoformat(),
                next_action='WAIT_TRANSPORT' if transport['version']!=expected else
                    'NEXT_DEPLOYMENT' if not same else 'VERIFY_RUN_RECEIPT' if created>=due else 'WAIT_COLLECTION')


def check(phase):
    pointer=Path('pointer-'+phase)
    site=Path('transport-'+phase)/'data'
    head=subprocess.check_output(['git','-C',str(pointer),'log','-1','--format=%H','HEAD','--','current.json'],text=True).strip()
    transport=json.loads((site/'manifest.json').read_bytes())
    staged=json.loads(Path('.cloud/pages/data/manifest.json').read_bytes())
    state=delivery(json.loads((pointer/'current.json').read_bytes()),head,transport,staged,datetime.now(timezone.utc))
    if hashlib.sha256((site/'browser.json').read_bytes()).hexdigest()!=transport['browser_sha256']:
        raise ValueError('TRANSPORT_BYTES_CHANGED')
    from ops.cloud.club_pages import render
    assets = render(pointer/'database', json.loads((pointer/'current.json').read_bytes()))
    if any((Path('.cloud/pages')/name).read_bytes()!=raw for name,raw in assets.items()):
        raise ValueError('CLUB_DATA_OR_ASSETS_CHANGED')
    state.update(phase=phase,readback=phase=='after',delivered_latest=phase=='after' and state['consistent'])
    print(json.dumps(state))
    if not state['consistent']:
        raise RuntimeError('NEWER_GENERATION_PENDING_NEXT_SLOT')
    if not state['collection_since_due']:
        print('::warning::Consistent older pair. Daily delivery remains pending.')


if __name__=='__main__':
    check(sys.argv[1])
