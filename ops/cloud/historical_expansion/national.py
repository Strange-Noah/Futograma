"""Reuse bound international match evidence without importing old player workloads."""
from collections import defaultdict
import json
import sqlite3
from ops.cloud.historical_workload import facts
from .intake import previous, data, require, write


def prime(db,job):
    db.execute('attach database ? as original',(job.parent.as_uri()+'?mode=ro&immutable=1',))
    # Existing team and match identities remain authoritative. Copy only the
    # reference spine. All appearance rows below come from the new roster.
    db.executescript("""
      INSERT INTO football_teams SELECT * FROM original.football_teams
        WHERE team_type='NATIONAL' AND club_id IS NULL;
      INSERT INTO international_matches SELECT * FROM original.international_matches
        WHERE home_team_key IN (SELECT team_key FROM main.football_teams)
          AND away_team_key IN (SELECT team_key FROM main.football_teams);
      INSERT INTO persistent_source_evidence SELECT * FROM original.persistent_source_evidence
        WHERE evidence_id IN (SELECT evidence_id FROM original.football_team_provider_ids
                             UNION SELECT evidence_id FROM original.international_match_provider_ids);
      INSERT INTO football_team_provider_ids SELECT * FROM original.football_team_provider_ids
        WHERE team_key IN (SELECT team_key FROM main.football_teams);
      INSERT INTO international_match_provider_ids SELECT * FROM original.international_match_provider_ids
        WHERE match_id IN (SELECT match_id FROM main.international_matches);
    """)


def claims(reports):
    out = defaultdict(list)
    for pid, report in reports.items():
        for spell in report.get('careers') or []:
            for game in spell['games']:
                if game.get('conflicts') or not game.get('opponent_id') or not game.get('competition'):
                    continue
                ids = [spell['team_id'],game['opponent_id']]
                names = [spell['team'],game['opponent']]
                if not game['home']:
                    ids.reverse()
                    names.reverse()
                item = dict(native=game['provider_match_id'],ids=ids,teams=names,kickoff=game['kickoff'],
                            competition=game['competition'],provider_player=pid,pid=pid,
                            represented=spell['team_id'],minutes=game.get('minutes'),played=game.get('played'),
                            url=game['url'],sha256=game['page_sha256'],location=game['path'])
                out[item['native']].append(item)
    return out


def replay(db,job,reports,bindings):
    from .players import observed
    prime(db,job)
    allowed = {p for _,p in observed(db)}
    registry = {'verified':{('FotMob',pid):{pid} for pid in allowed}}
    cache,urls = job.archive()
    material = {}
    for key,panel in cache.items():
        if not isinstance(panel,dict) or not panel.get('players') or not panel.get('general',{}).get('homeTeamIsNationalTeam'):
            continue
        mid = panel['native']
        url = 'https://www.fotmob.com/match/'+mid
        token = urls.get(url)
        if not token or token not in key.split(':'):
            continue
        if not any(r['native'] in allowed for r in panel['players']):
            continue
        # Later decoders retain extra-time and substitution evidence.
        rank = (int('period_events' in panel),int('swaps' in panel),key.startswith('fields-v5:'),key)
        if mid not in material or rank>material[mid][0]:
            material[mid] = (rank,panel,dict(url=url,sha256=token,parse=key))
    evidence = claims(reports)
    prior_issues = {}
    sheets = json.loads(db.execute("select value from original.historical_workload_state where name='sheet-records'").fetchone()[0])
    for mid,(_,_,record) in material.items():
        origin = sheets.get(record['sha256'],{}).get('output',{})
        for panel in origin.get('panels',[]):
            if panel.get('native')==mid and panel.get('status')!='PARSED':
                prior_issues[mid] = panel.get('status')
            if (panel.get('native')==mid and panel.get('sha256')==record['sha256']
                    and panel.get('url')==record['url'] and panel.get('status')=='PARSED'):
                for ref in panel.get('claims',[]):
                    if ref.get('native')==mid and ref.get('sha256') and ref.get('url'):
                        evidence[mid].append(ref)
    root = job.work/'international'
    for link,record in previous(root).items():
        mid = link.split('/')[-1]
        require(link=='https://www.fotmob.com/match/'+mid and mid.isdigit(),'NATIONAL_URL')
        material[mid] = (None,facts.club_detail(data(record,root),mid),dict(url=link,sha256=record['sha256']))
    for mid,(_,panel,record) in sorted(material.items()):
        observations = []
        db.execute('savepoint sheet')
        try:
            facts.personal_sheet(db,panel,dict(claims=evidence.get(mid,[])),record,observations,
                                 registry=registry,permit=allowed)
            record['observations'] = [r for r in observations if r['native'] in allowed]
            state = 'PARSED'
        except (ValueError,KeyError,TypeError,sqlite3.IntegrityError) as exc:
            db.execute('rollback to sheet')
            reason = str(exc)[:120]
            if reason=='WINDOW' and prior_issues.get(mid):
                reason = prior_issues[mid]
            state = 'REVIEW:'+reason
            g=panel.get('general',{})
            record.update(kickoff=g.get('matchTimeUTCDate'),teams=[g.get(k,{}).get('name')
                          for k in ('homeTeam','awayTeam')],
                          targets=sorted({r['native'] for r in panel['players'] if r['native'] in allowed}))
        db.execute('release sheet')
        db.execute('insert into intake_national values(?,?,?)',(mid,state,json.dumps(record,ensure_ascii=False)))
    from .reuse import supplement
    from .linked import add
    bound = dict(urls)
    add(db,job,sheets,bound)
    supplement(db,sheets,bound,bindings,material)
    missing = {m:rows for m,rows in evidence.items() if m not in material and
               any(r['played'] or r['minutes'] or r['played'] is None for r in rows)}
    write(job.work/'national-queue.json',missing)
    print('national reports',len(material),'open',len(missing),list(map(tuple,db.execute(
        'select state,count(*) from intake_national group by state limit 8'))))


def collect(job,limit):
    """Consume only requests generated from exact disclosed national appearances."""
    from .intake import service, stopped, read
    from squad_pipeline.source_interface import SourceRequest
    root = job.work/'international'
    queue = read(job.work/'national-queue.json')
    good = previous(root)
    client = service(root,'www.fotmob.com',limit+2)
    for mid in sorted(queue,key=lambda k:(-len(queue[k]),k))[:limit]:
        require(mid.isdecimal() and queue[mid] and all(r['native']==mid and r['sha256'] for r in queue[mid]),
                'UNBOUND_NATIONAL_REQUEST')
        url = 'https://www.fotmob.com/match/'+mid
        if url in good:
            continue
        result = client.acquire(SourceRequest('FotMob','match',url,'Disclosed international appearance',
                                expected_ids={'match':mid},policy='LIVE_ALLOWED'))
        print('international',mid,result.outcome,result.reason,flush=True)
        if stopped(client,result,root):
            break
