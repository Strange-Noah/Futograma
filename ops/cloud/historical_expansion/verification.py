"""Reverse calendar checks and independent appearance reconciliation."""
from collections import defaultdict
from datetime import datetime
import html
import json
import re
from zoneinfo import ZoneInfo

from squad_pipeline.international_discovery import payload
from squad_pipeline.source_interface import SourceRequest
from .intake import data, previous, require, service, stopped


def seasons(job):
    for cid, team in job.teams.items():
        tid = str(team['directory_id'])
        for season in job.scope['seasons']:
            edition = str(job.scope['editions'][season])
            require(tid.isdecimal() and edition.isdecimal(), 'CALENDAR_ID')
            yield cid, team, f'https://www.soccerbase.com/teams/team.sd?team_id={tid}&teamTabs=results&season_id={edition}'


def collect(job):
    root = job.work/'independent'
    good = previous(root)
    client = service(root,'www.soccerbase.com',len(list(seasons(job)))+2)
    for cid, team, url in seasons(job):
        if url not in good:
            result = client.acquire(SourceRequest('Soccerbase','fixture_catalogue',url,
                                                   'Independent club calendar',policy='LIVE_ALLOWED'))
            print(cid,result.outcome,result.reason,flush=True)
            if stopped(client,result,root):
                break


def directory(body, team):
    """Read the date in the directory's own timezone, not a Madrid date string."""
    title = re.findall(r'(?is)<title>(.*?)</title>',body)
    require(len(title)==1 and 'Latest '+team['directory_label']+' Results' in title[0], 'DIRECTORY_TITLE')
    found = re.findall(r'(?is)<tr class="match"[^>]*>.*?</tr>',body)
    require(found, 'EMPTY_DIRECTORY')
    for row in found:
        names = [(key,html.unescape(name)) for key,name in re.findall(r'team_id=(\d+)[^>]*>([^<]*)</a>',row)]
        scores = re.findall(r'<em>(\d+)</em>',row)
        comp = re.findall(r'comp_id=\d+[^>]*>([^<]*)</a>',row)
        stamps = re.findall(r'<span class="hide">(\d{4}-\d\d-\d\d \d\d:\d\d)</span>',row)
        require(len(names)==len(scores)==2 and len(comp)==len(stamps)==1, 'DIRECTORY_ROW')
        own = (str(team['directory_id']),team['directory_label'])
        require(names.count(own)==1, 'DIRECTORY_CLUB')
        side = names.index(own)
        yield dict(names=names,score='-'.join(scores),competition=html.unescape(comp[0]),
                   kickoff=stamps[0],side=side,opponent=names[1-side])


def compare(entry, event, scope):
    issues = []
    opponent = event[['away','home'][entry['side']]]
    label = entry['opponent'][1]
    if scope['opponent_labels'].get(label,label) != opponent['name']:
        issues.append('OPPONENT')
    if event['competition_key'] not in scope['competition_bindings'].get(entry['competition'],[]):
        issues.append('COMPETITION')
    if event['score'].replace(' ','') != entry['score']:
        issues.append('SCORE')
    stamp = datetime.fromisoformat(event['kickoff'])
    reference = datetime.fromisoformat(entry['kickoff']).replace(tzinfo=ZoneInfo('Europe/London'))
    if abs((stamp-reference).total_seconds()) > 1800:
        issues.append('TIME')
    return issues


def reverse(panel, side, cid, stored):
    """Read XI, event entrants and player statistics independently of the ingest adapter."""
    line = panel['lineup'][side+'Team']
    require(str(line['id'])==str(cid), 'AUDIT_CLUB')
    xi = {int(p['id']) for p in line['starters']}
    bench = {int(p['id']) for p in line['subs']}
    entered = {int(e['swap'][0]['id']) for e in panel['matchFacts']['events']['events']
               if e['type']=='Substitution' and e['isHome'] == (side=='home')}
    require(len(xi)==11 and not (xi & bench) and entered <= bench, 'AUDIT_LEDGER')
    require(set(stored)==xi|bench, 'AUDIT_ROSTER')
    for pid,(role,minutes) in stored.items():
        if pid not in xi | entered:
            require(role=='UNUSED_SUBSTITUTE' and minutes==0, 'AUDIT_BENCH')
            continue
        require(role==('STARTER' if pid in xi else 'SUBSTITUTE_USED'), 'AUDIT_ROLE')
        stats = panel['playerStats'][str(pid)]
        values = {v['stat']['value'] for block in stats['stats'] for v in block.get('stats',{}).values()
                  if v.get('key')=='minutes_played'}
        require(int(stats['teamId'])==int(cid) and values=={minutes} and minutes>0, 'AUDIT_MINUTE')


def verify(db, job, catalog):
    db.executescript("""
        CREATE TABLE directory_audit(club_id INTEGER, native TEXT, source TEXT, digest TEXT, card TEXT, review TEXT);
        CREATE TABLE appearance_audit(unit TEXT, native TEXT, review TEXT, PRIMARY KEY(unit,native));
    """)
    by_day = defaultdict(list)
    for mid,g in catalog.items():
        event = g['event']
        day = datetime.fromisoformat(event['kickoff']).astimezone(ZoneInfo('Europe/London')).date()
        for cid in g['units']:
            by_day[cid,str(day),int(event['away']['id']==cid)].append(mid)
    root = job.work/'independent'
    good = previous(root)
    matched, aliases, inverse = set(), {}, {}
    def add(cid,mid,url,token,entry,errors):
        db.execute('insert into directory_audit values(?,?,?,?,?,?)',
                   (cid,mid,url,token,json.dumps(entry,ensure_ascii=False),json.dumps(errors)))
    for cid, team, url in seasons(job):
        if url not in good:
            add(cid,None,url,None,None,['MISSING_SEASON'])
            continue
        record = good[url]
        raw = data(record,root).decode('latin1')
        for card in directory(raw,team):
            options = by_day[cid,card['kickoff'][:10],card['side']]
            if len(options)!=1:
                add(cid,None,url,record['sha256'],card,['FIXTURE_REVIEW'])
                continue
            mid, = options
            event = catalog[mid]['event']
            errors = compare(card,event,job.scope)
            source = card['opponent'][0]
            native = event[['away','home'][card['side']]]['id']
            if not errors and (aliases.setdefault(source,native)!=native or inverse.setdefault(native,source)!=source):
                errors.append('OPPONENT_COLLISION')
            if (cid,mid) in matched:
                errors.append('DUPLICATE')
            matched.add((cid,mid))
            add(cid,mid,url,record['sha256'],card,errors)
    for n,g in catalog.items():
        for cid in g['units']:
            if (cid,n) not in matched:
                add(cid,n,None,None,None,['OUTSIDE_DIRECTORY'])
    captures = previous(job.work)
    for unit,n,cid,mid in db.execute('select unit,native,club_id,match_id from intake_sides'):
        ev = catalog[n]['event']
        review = []
        try:
            raw = data(captures[ev['url']],job.work)
            panel = payload(raw.decode())['content']
            side = 'home' if ev['home']['id']==str(cid) else 'away'
            rows = {p:(role,m) for p,role,m in db.execute(
                'select player_id,participation_status,minutes from player_match_minutes where club_id=? and match_id=?',
                (cid,mid))}
            reverse(panel,side,cid,rows)
        except (ValueError,KeyError,TypeError) as exc:
            review.append(str(exc)[:120])
        db.execute('insert into appearance_audit values(?,?,?)',(unit,n,json.dumps(review)))
    print('audit',[(name,list(map(tuple,db.execute('select review,count(*) from '+name+' group by review limit 8'))))
                   for name in ('directory_audit','appearance_audit')])
