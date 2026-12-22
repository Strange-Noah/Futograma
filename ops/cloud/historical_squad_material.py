"""Discover digest-bound squad material before freezing a historical unit."""
from collections import Counter, defaultdict
from dataclasses import asdict
import json
from pathlib import Path
import re

from squad_pipeline.cloud.quality import sha
from squad_pipeline.live_parse import canon
from squad_pipeline.source_interface import SourceRequest
from ops.cloud.historical_batch import unit_window

SKY = re.compile(r'https://www\.skysports\.com/football/[a-z0-9-]+/teams/(\d+)')


def index(root,*,required=None):
    bodies = {}
    records = defaultdict(dict)
    for path in sorted(root.rglob('*')):
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix in ('.response','.html','.pdf') and re.fullmatch('[0-9a-f]{64}', path.stem):
            if required is not None:
                if path.stem not in required:
                    continue
                if sha(path)!=path.stem:
                    raise ValueError('BODY_DIGEST')
            bodies.setdefault(path.stem, path)
        if path.parent.name == 'artifacts' and path.suffix == '.json':
            value = json.loads(path.read_bytes())
            if not isinstance(value, dict) or not value.get('request'):
                continue
            request = value['request']
            if request.get('provider') in ('Sky','FotMob','PSG','Torlytics') and value.get('content_sha256'):
                records[value['content_sha256']][request['url']] = value
    return bodies, records


def sky_request(url, live=False):
    found = SKY.fullmatch(url)
    if not found:
        raise ValueError('INVALID_SQUAD_ROUTE')
    return SourceRequest('Sky','match',url,'Ordered full-time match sheet',
                         expected_ids={'match': found[1]}, context={'accepted_source_url':url},
                         policy='LIVE_ALLOWED' if live else 'ARCHIVE_ONLY')


def ordered(db, row, fixture, mapping):
    for side in ('home','away'):
        key = row[side+'_key']
        native = mapping[side+'_club_id']
        if native is not None and key == 'club:'+str(native):
            continue
        labels = db.execute("SELECT name FROM canonical_entities WHERE kind='TEAM' AND entity_id=?", (key,)).fetchall()
        if len(labels)!=1 or not labels[0][0] or canon(labels[0][0])!=canon(fixture['source_team_names'][side]):
            return False
    return True


def discover(db, row, archive, service, leads=(), directory=None):
    from ops.cloud.foundation_acceptance import check_replayed_squad
    from squad_pipeline.roster_initialization import PeriodUnit
    from ops.cloud.historical_unit import artifact
    unit=PeriodUnit(season=row['unit'][:-3],half=row['unit'][-2:],**unit_window(row))
    bodies,records=archive
    data=[]
    captures={}
    total=0
    for match in db.execute("""SELECT m.*,f.home_key,f.away_key FROM matches m JOIN canonical_fixtures f USING(match_id)
             WHERE f.domain='CLUB' AND ? IN (f.home_key,f.away_key) AND m.local_date>=? AND m.local_date<?
             ORDER BY m.local_date,m.match_id""",('club:'+str(unit.club_id),unit.start,unit.end_exclusive)):
        mid=match['match_id']
        players=list(db.execute("""SELECT o.player_id,o.role,o.source_name,o.shirt_number,p.participation_status,
              p.minutes,a.sha256,a.path,s.url FROM squad_observations o LEFT JOIN player_match_minutes p
              USING(club_id,match_id,player_id) LEFT JOIN raw_artifacts a ON a.artifact_id=o.artifact_id
              LEFT JOIN acquisition_sources s ON s.source_id=a.source_id WHERE o.club_id=? AND o.match_id=?""",
              (unit.club_id,mid)))
        total+=len(players)
        tokens=Counter(p['sha256'] for p in players)
        refs=[(provider,json.loads(raw)) for provider,raw in db.execute(
            "SELECT provider,evidence_json FROM canonical_fixture_sources WHERE domain='CLUB' AND match_id=?",(mid,))]
        if any(v.get('complete_squad')==1 and v.get('sha256') in tokens for _,v in refs):
            continue
        urls=defaultdict(set)
        for provider,v in refs:
            if v.get('url') and v.get('sha256'):
                urls[v['sha256']].add(v['url'])
        for p in players:
            if p['url']:
                urls[p['sha256']].add(p['url'])
            rel=Path(p['path'] or '.')
            if not rel.is_absolute() and rel.parts and rel.parts[0]=='.cloud' and '..' not in rel.parts:
                from squad_pipeline.core import ROOT
                path=ROOT/rel
                if path.resolve().is_relative_to((ROOT/'.cloud').resolve()) and path.is_file() and sha(path)==p['sha256']:
                    bodies[p['sha256']]=path
        for token in tokens:
            urls[token].update(records.get(token,{}))
        located=sum(n for token,n in tokens.items() if token in bodies and sha(bodies[token])==token)
        info=dict(match=mid,date=match['local_date'],rows=len(players),located=located,errors=[],
                  providers=sorted(set(k for k,v in refs)),sources=sorted({u for us in urls.values() for u in us if SKY.fullmatch(u)}))
        data.append(info)
        for url,token in leads:
            if url in info['sources']:
                urls[token].add(url)
        for token in sorted(urls,key=lambda x:(x not in tokens,str(x))):
            if token not in bodies or not urls[token]:
                continue
            for url in sorted(urls[token]):
                raw=records.get(token,{}).get(url)
                official=None
                if SKY.fullmatch(url):
                    request=sky_request(url)
                elif re.fullmatch(r'https://www\.fotmob\.com/match/\d+',url) and directory:
                    exact=[v['fixture'] for v in directory['bound'] if v['match']==mid and v['fixture']['url']==url]
                    if len(exact)!=1:continue
                    f=exact[0]
                    request=SourceRequest('FotMob','match',url,'Verified competition fixture',
                        expected_ids=dict(match=f['provider_match_id']),context=dict(domain='CLUB',
                        home_id=f['home']['id'],away_id=f['away']['id'],competition_id=f['competition_key'],kickoff=f['kickoff']))
                    ref=directory.get('official_calendar')
                    if ref and any(v.get('sha256')==ref['sha256'] and v.get('url')==ref['url'] for _,v in refs):
                        official={k:v for k,v in ref.items() if k!='path'}
                        path=Path(ref['path'])
                        if sha(path)!=ref['sha256']:raise ValueError('CHANGED_CLUB_CALENDAR')
                        service.store.import_body(SourceRequest(ref['provider'],'fixture_catalogue',ref['url'],
                            'Official calendar'),path.read_bytes(),{})
                elif raw and raw['request']['category'] in ('match','match_squad'):
                    request=artifact(dict(raw,request=dict(raw['request'],policy='ARCHIVE_ONLY'))).request
                else:
                    continue
                if sha(bodies[token])!=token:
                    raise ValueError('SQUAD_CAPTURE_CHANGED')
                obj=service.store.import_body(request,bodies[token].read_bytes(),(raw or {}).get('metadata',{}))
                capture=dict(artifact=asdict(obj),exact_workload=True,reuse_unit_shirt_bindings=True)
                if official:
                    from ops.cloud.historical_scope import edition,native_season
                    identity=edition('FotMob',str(f['competition_key']),row['unit'][:-3],
                        native_season(f['competition_key'],row['unit'][:-3]),f['competition_label'])
                    capture.update(official_fixture=official,canonical_competition=identity['canonical_id'])
                try:
                    proof=check_replayed_squad(db,unit,match,players,capture,service)
                except (KeyError,ValueError,IndexError,TypeError) as exc:
                    info['errors'].append([request.provider,token[:12],str(exc)[:110]])
                    continue
                info['verified']=proof['sha256']
                captures[mid]=capture
                break
            if mid in captures:
                break
    return captures,dict(rows=total,required=len(data),passed=len(captures),observations=sum(x['rows'] for x in data),
                         located=sum(x['located'] for x in data),details=data)


def peer_identity(db,unit,mid,player,players):
    """An unambiguous repeated full name and number, scoped to this club and half."""
    number=str(player.get('shirt') or '')
    if not number.isdigit():raise ValueError('SQUAD_NUMBER_REQUIRED')
    other=list(db.execute("""SELECT o.match_id,o.player_id,o.source_name,a.sha256 FROM squad_observations o
        JOIN matches m USING(match_id) JOIN raw_artifacts a ON a.artifact_id=o.artifact_id
        WHERE o.club_id=? AND o.match_id<>? AND m.local_date>=? AND m.local_date<?
        AND cast(o.shirt_number AS TEXT)=? ORDER BY o.match_id""",(unit.club_id,mid,unit.start,unit.end_exclusive,number)))
    proven=[x for x in other if x[3] and canon(x[2])==canon(player['name'])]
    if len({x[1] for x in other})==1 and len({x[3] for x in proven})<2:
        # Compound surnames and transliterated given names need a second independent
        # identifier, not a fuzzy edit-distance threshold.
        from ops.cloud.historical_uefa_sheet import normalized
        parts={normalized(v) for v in player['name'].split() if len(normalized(v))>=4}
        def tokens(name):return {normalized(v) for v in name.split()}
        names=[p for p in players if parts & tokens(p['source_name'])]
        if (len(names)==1 and names[0]['player_id']==other[0][1] and
            str(names[0]['shirt_number'])==number and player['status']==names[0]['participation_status']
            and player['derived_minutes']==names[0]['minutes']):
            proven=[x for x in other if x[3] and parts & tokens(x[2])]
    if len({x[1] for x in other})!=1 or len({x[3] for x in proven})<2:
        raise ValueError('SQUAD_PEER_BINDING_REQUIRED:'+player['name'])
    pid=proven[0][1]
    own=[x for x in players if x['player_id']==pid and x['role']==player['role']
         and str(x['shirt_number'] or number)==number]
    if len(own)!=1:raise ValueError('SQUAD_PEER_ROLE_CONFLICT:'+player['name'])
    return pid,dict(player=pid,shirt=number,observed=player['name'],matches=[[x[0],x[3]] for x in proven[:3]])
