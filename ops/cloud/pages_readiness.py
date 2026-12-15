"""Bounded read-only check before deploy. Do not repeat an ambiguous deployment."""
import json
import os
import time
import urllib.request
from pathlib import Path
from datetime import datetime, timezone
from squad_pipeline.production_reliability import freshness


def ready(rows):
    live = [a for a in rows if a['name']=='github-pages' and not a['expired']]
    if len(live)>1:
        raise ValueError('DUPLICATE_PAGES_ARTIFACT')
    return len(live)==1 and live[0]['size_in_bytes']>0


def main():
    pointer = json.loads(Path('private-pointer/current.json').read_bytes())['current']
    state = freshness(datetime.now(timezone.utc).isoformat(),pointer['created_at'])
    if state['state']!='FRESH':
        print('::warning::Production snapshot age exceeds normal schedule. Check collection and receipts.',state)
    url = ('https://api.github.com/repos/Strange-Noah/Futograma/actions/runs/'
           +str(int(os.environ['GITHUB_RUN_ID']))+'/artifacts?name=github-pages')
    for delay in (3,5,10,20,30):
        time.sleep(delay)
        try:
            with urllib.request.urlopen(url,timeout=10) as response:
                if ready(json.load(response)['artifacts']):
                    return
        except OSError as exc:
            print('::warning::Pages visibility query failed',type(exc).__name__)
    raise RuntimeError('PAGES_ARTIFACT_NOT_VISIBLE')


if __name__=='__main__':
    main()
