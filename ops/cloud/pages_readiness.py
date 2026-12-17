"""Bounded read-only check before deploy. Do not repeat an ambiguous deployment."""
import json
import os
import time
import urllib.request
from urllib.error import HTTPError
from http.client import IncompleteRead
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
    wait_visible(url, os.environ['GITHUB_TOKEN'])


def wait_visible(url, token):
    if not token:
        raise ValueError('PAGES_QUERY_TOKEN_REQUIRED')
    query = urllib.request.Request(url, headers={
        'Authorization':'Bearer '+token, 'Accept':'application/vnd.github+json',
        'X-GitHub-Api-Version':'2022-11-28'})
    retry_after = 0
    for attempt,delay in enumerate((3,5,10,20,30),1):
        delay = max(delay,retry_after)
        if delay>30:
            raise RuntimeError('PAGES_RETRY_AFTER_EXCEEDS_LIMIT')
        retry_after = 0
        time.sleep(delay)
        try:
            with urllib.request.urlopen(query,timeout=10) as response:
                if ready(json.load(response)['artifacts']):
                    return
                print('PAGES_ARTIFACT_NOT_YET_VISIBLE',attempt,response.status)
        except HTTPError as exc:
            header = exc.headers.get('Retry-After','') if exc.headers else ''
            retry_after = int(header) if header.isdecimal() else 0
            limited = bool(exc.headers and exc.headers.get('X-RateLimit-Remaining')=='0')
            print('::warning::Pages artifact lookup',attempt,'HTTP',exc.code,
                  'authenticated',True,'rate_limited',limited,'retry_after',retry_after)
            if exc.code not in (404,408,429,500,502,503,504) and not (
                    exc.code==403 and (limited or retry_after)):
                raise RuntimeError('PAGES_ARTIFACT_HTTP_'+str(exc.code)) from None
        except (OSError,IncompleteRead) as exc:
            print('::warning::Pages artifact transport',attempt,type(exc).__name__)
    raise RuntimeError('PAGES_ARTIFACT_NOT_VISIBLE')


if __name__=='__main__':
    main()
