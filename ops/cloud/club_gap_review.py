"""Read-only secondary evidence proposals, independent of retry admission."""
from collections import Counter
from hashlib import sha256
import json
import re

from squad_pipeline.canonical_fixture import metadata
from squad_pipeline.live_parse import canon, CLUBS
from squad_pipeline.source_redirects import fetch_fixture_discovery
from .retained_scope import discover, records
from . import club_reconciliation as cross


def fingerprint(parts):
    return sha256(json.dumps(parts,sort_keys=True,default=str).encode()).hexdigest()


def shortlist(scope, club, day):
    result={}
    for fid,claims in scope.items():
        if any(c['kickoff'][:10]==day and c['represented_team_provider_id']==str(club)
               for c in claims):
            result[fid]=claims
    return result


def verify(claims, club, fixture, source, raw):
    claim=claims[0]
    if len({x['player_provider_id'] for x in claims})<2:
        raise ValueError('INSUFFICIENT_HISTORY')
    if any(c[k]!=claim[k] for c in claims for k in ('home','away','competition_key','kickoff','url')):
        raise ValueError('DISPUTED_HISTORY')
    if (source.get('status')!='SUCCESS' or source['url']!=claim['url']
            or sha256(raw).hexdigest()!=source['sha256']):
        raise ValueError('SOURCE_NOT_VERIFIED')
    fid=claim['provider_match_id']
    src=dict(source,provider='FotMob',provider_match_id=fid,acquired_at=source['response_timestamp'])
    match=cross.parse_public_club_match(raw.decode(),src,claim,claims)
    members=cross.bind(fixture,dict(club_id=club),claim,match)
    ids=[str(x.get('provider_player_id') or '') for x in members]
    slots=[(str(x.get('shirt')),x.get('role')) for x in members]
    if not all(i.isdigit() and int(i)>0 for i in ids) or len(ids)!=len(set(ids)) or len(set(slots))!=len(ids):
        raise ValueError('AMBIGUOUS_SECONDARY_ROSTER')
    return members


def targets(db,first,last):
    for mid,home,away in db.execute("SELECT match_id,home_key,away_key FROM canonical_fixtures WHERE domain='CLUB' ORDER BY match_id"):
        data=metadata(db,mid)
        fields=data['fields']
        if any(fields.get(k,{}).get('state')!='VERIFIED' for k in
               ('kickoff','home_score','away_score','match_status')):continue
        values={k:v['value'] for k,v in fields.items()}
        if values['match_status'] not in ('COMPLETED','FINISHED'):continue
        kickoff=values['kickoff']
        if not first<=kickoff[:10]<=last:continue
        for side,team in [('home',home),('away',away)]:
            if not team.startswith('club:') or not team[5:].isdigit():continue
            club=int(team[5:])
            if club not in CLUBS or db.execute('SELECT 1 FROM player_match_minutes WHERE match_id=? AND club_id=? LIMIT 1',(mid,club)).fetchone():continue
            f=dict(kickoff=kickoff,competition_id=data['competition_id'],
                   score=str(values['home_score'])+'-'+str(values['away_score']),
                   home_team=canon(data['home_team']),away_team=canon(data['away_team']))
            f[side+'_id']=club
            yield mid,club,f


def review(db,client,captures,first,last,limit=4,*,evaluate=None,supplied=None):
    before=client.calls
    scope,_=discover(captures,db,first,last) if supplied is None else supplied
    cached={r['url']:(r,b.encode()) for r,b in records(captures)
            if r['url'].startswith('https://www.fotmob.com/matches/')}
    previous=db.execute("SELECT payload_json FROM live_runs WHERE finished_at IS NOT NULL ORDER BY finished_at DESC LIMIT 1").fetchone()
    prior=json.loads(previous[0]).get('club_recovery',{}).get('discovery',{}) if previous else {}
    identities=fingerprint([tuple(r) for r in db.execute("SELECT provider_player_id,player_id FROM verified_identity_links WHERE provider='FotMob' ORDER BY 1,2")])
    if evaluate:
        import inspect
        from . import club_bound_identity, club_side_review
        identities=fingerprint([identities,inspect.getsource(club_bound_identity),inspect.getsource(club_side_review),
            [tuple(r) for r in db.execute("SELECT provider,provider_player_id,player_id,verified_at FROM verified_identity_links ORDER BY 1,2")],
            [tuple(r) for r in db.execute("SELECT player_id,club_id,start_date,end_date,verification_status FROM player_affiliations ORDER BY 1,2,3,4,5")]])
    old={x['side']:x for x in prior.get('items',[])}
    items=[]
    attempts=0
    # Rotate the bounded discovery slots across sides, without touching retry ages.
    # A permanently unavailable first URL must not starve the rest of the season.
    def wait_rounds(side):
        prior_item=old.get(side,{})
        return prior_item.get('deferred_rounds',1) if prior_item.get('status')=='DEFERRED' else 0

    def priority(target):
        mid,club,_=target
        return -wait_rounds(mid+'/'+str(club))

    for mid,club,f in sorted(targets(db,first,last),key=priority):
        day=f['kickoff'][:10]
        known=list(db.execute("SELECT provider,provider_match_id FROM canonical_fixture_sources WHERE match_id=? ORDER BY provider,provider_match_id",(mid,)))
        links=[i for p,i in known if p=='FotMob']
        choices=shortlist(scope,club,day)
        row=dict(side=mid+'/'+str(club),binding=links,candidates=sorted(choices),
                 primary=any(p=='Sky' for p,i in known),status='NO_VALID_HISTORY')
        items.append(row)
        if not choices:
            row['status']='BOUND_WITHOUT_HISTORY' if links else 'NO_VALID_HISTORY'
            continue
        if len(choices)!=1:
            row['status']='MULTIPLE_SAME_DAY'
            continue
        fid,claims=next(iter(choices.items()))
        c=claims[0]
        url=c['url']
        existing=db.execute("SELECT match_id FROM canonical_fixture_sources WHERE provider='FotMob' AND domain='CLUB' AND provider_match_id=?",(fid,)).fetchall()
        queued=db.execute("SELECT state FROM match_retry_queue WHERE provider='FotMob' AND provider_match_id=? AND club_id=?",(fid,club)).fetchall()
        saved=cached.get(url)
        row.update(queue=[r[0] for r in queued],archived=bool(saved))
        dependencies=[]
        if evaluate:
            dependencies=[tuple(t) for t in db.execute("SELECT match_key,state,last_error,match_completion_at,evidence_json FROM match_retry_queue WHERE provider='Sky' AND canonical_match_id=? AND club_id=? ORDER BY match_key",(mid,club))]
        signature=fingerprint([identities,dependencies,f,[tuple(x) for x in known],
            sorted(fingerprint([x.get(k) for k in ('provider_match_id','player_provider_id',
                   'represented_team_provider_id','home','away','competition_key','kickoff','url')])
                   for x in claims),row,
            saved[0]['sha256'] if saved else None,[x[0] for x in existing]])
        row['fingerprint']=signature
        prev=old.get(row['side'],{})
        if prev.get('fingerprint')==signature and prev['status'] not in ('DEFERRED','UNAVAILABLE') and not prev.get('retry_evidence'):
            row.update(prev,reused=True)
            continue
        if (not row['primary'] or (links and links!=[fid]) or any(x[0]!=mid for x in existing)
                or not fid.isdigit() or not re.fullmatch(r'https://www[.]fotmob[.]com/matches/[A-Za-z0-9/-]+#'+fid,url)):
            row['status']='BINDING_OR_SCOPE_CONFLICT'
            continue
        if not saved and (attempts>=limit or client.calls>=client.budget):
            row['status']='DEFERRED'
            row['deferred_rounds']=wait_rounds(row['side'])+1
            continue
        try:
            if not saved:attempts+=1
            src,raw=saved or fetch_fixture_discovery(client,url,'independent_club_directory')
            if src.get('status')!='SUCCESS':
                row['status']='UNAVAILABLE'
                continue
            row['digest']=src['sha256']
            players=verify(claims,club,f,src,raw)
            ids=[str(p['provider_player_id']) for p in players]
            bound=[db.execute("SELECT player_id FROM verified_identity_links WHERE provider='FotMob' AND provider_player_id=?",(i,)).fetchall() for i in ids]
            if any(len(v)>1 for v in bound) or len({v[0][0] for v in bound if v})!=sum(bool(v) for v in bound):
                raise ValueError('CONFLICTING_PLAYER_BINDINGS')
            row.update(bound=sum(bool(v) for v in bound),players=len(players),minutes=sum(p['minutes'] or 0 for p in players),
                       unknown_minutes=sum(p['minutes'] is None for p in players),
                       status='REVIEW_CANDIDATE' if all(canon(c[k]['name'])==f[k+'_team'] for k in ('home','away')) else 'TEAM_ALIAS_REVIEW')
            if evaluate:
                evaluate(row,mid,club,f,claims,src,players)
        except (KeyError,ValueError,TypeError,IndexError,StopIteration) as exc:
            row.update(status='INVALID_EVIDENCE',reason=str(exc).split(';')[0].split(':')[0][:80])
        except (RuntimeError,OSError):
            row['status']='UNAVAILABLE'
    return dict(items=items,history_fixtures=len(scope),attempts=attempts,counts=dict(Counter(r['status'] for r in items)),requests=client.calls-before)
