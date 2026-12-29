"""Replay a version-bound matchday decision against the original observations."""
from collections import defaultdict
import json
import re
from urllib.parse import urlsplit

from squad_pipeline import quality_pipeline
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_store import digest
from squad_pipeline.six_club_experiment import fact
from squad_pipeline.source_player_registration import register_verified_entity
from .historical_calendar_review import active_windows, capture, text
from .historical_integrity import refs
from .historical_panel_review import compare, labels, read_panel, recover_bench, shirt_history
from .historical_uefa_sheet import normalized
from .historical_workload.facts import require
from .historical_workload.view import plus


def register_identity(db,cid,day,p,body):
    identity=p['registration']
    provider,value=identity['provider'],identity['value']
    src=identity['source']
    link=urlsplit(identity['profile'])
    require(link.scheme=='https' and value.isdigit() and int(value)>0,'PROFILE_KEY')
    raw=body(src).decode()
    visible=text(raw)
    if provider=='11v11':
        require(link.netloc=='www.11v11.com' and
                re.fullmatch('/players/[a-z0-9-]+-'+value+'/',link.path) and
                src['url'].startswith('https://www.11v11.com/matches/') and
                'href="'+link.path+'">'+p['name']+'</a>' in raw and p['name']+' for ' in visible,'SUBSTITUTION_LINK')
        from datetime import date
        require(date.fromisoformat(day).strftime('%d %B %Y') in visible[:130],'REGISTERED_DAY')
    elif provider=='FCBarcelonaPlayers':
        require(link.netloc=='players.fcbarcelona.com' and link.path.startswith('/en/player/'+value+'-')
                and src['url'].startswith('https://www.fcbarcelona.com/') and
                p['name'] in visible and 'number '+p['shirt']+' shirt' in visible and
                'came on to replace' in visible and normalized(p['name']) in normalized(link.path),
                'CLUB_DEBUT_LINK')
    else:
        raise ValueError('UNKNOWN_IDENTITY_PROVIDER')
    key=provider+':'+value
    require(not db.execute('SELECT 1 FROM verified_identity_links WHERE provider=? AND provider_player_id=?',
                           (provider,value)).fetchone(),'EXISTING_PROFILE')
    return register_verified_entity(db,cid,dict(name=p['name'],json_path=identity['profile']),
        dict(src,response_timestamp=src['observed']),provider,value,key)


def bound_rows(db,mid,cid,panel):
    people={str(pid):dict(display_name=name,source_name=s,shirt_number=num,role=role)
            for pid,name,s,num,role in db.execute("""SELECT o.player_id,p.display_name,o.source_name,
            o.shirt_number,o.role FROM squad_observations o JOIN players p USING(player_id)
            WHERE o.match_id=? AND o.club_id=?""",(mid,cid))}
    ids=defaultdict(set)
    for pid,native in db.execute("SELECT player_id,provider_player_id FROM verified_identity_links WHERE provider='FotMob'"):
        ids[str(native)].add(str(pid))
    names=labels(db,cid)
    rows,_=compare(panel,people,names,ids)
    recover_bench(rows,panel,people,names,ids,shirt_history(db,cid),[mid])
    return rows


def check_decision(p,observed,*,secondary=False):
    require(p['role'] in ('STARTER','SUBSTITUTE_USED') and p['role']==observed.get('status'),'REVIEW_ROLE')
    n=observed.get('derived_minutes')
    require(type(p['minutes']) in (int,float) and n is not None and
            abs(n-p['minutes'])<=(5 if secondary else 0),'REVIEW_MINUTES')


def decide(db,game,body,state,views,revision):
    mid,day,u=game['match'],game['day'],game['unit']
    cid=int(u.split(':')[0])
    match=dict(db.execute('SELECT * FROM matches WHERE match_id=?',(mid,)).fetchone())
    require(match['local_date']==day and digest(match)==game['fixture'],'REVIEW_FIXTURE')
    registered=dict(refs(db,mid,match))
    leader=game['main']
    other=game['other']
    for ref in (leader,other,*game.get('others',())):
        if ref:
            require(all(registered[ref['sha256']][k]==v for k,v in ref.items()),'REVIEW_BINDING')
            body(ref)
    # The restricted worker has no PDF library. A signed PDF transcription
    # additionally needs a complete independent sheet for each participant.
    pdf=leader['provider']=='UEFA'
    if pdf:
        require(body(leader).startswith(b'%PDF') and other and other['provider']!='UEFA','PDF_WITNESS')
    src=other if pdf else leader
    panel=read_panel(body(src),registered[src['sha256']],match,cid)
    resolved=bound_rows(db,mid,cid,panel)
    require(all(x.get('derived_minutes') is not None for x in panel) and
            sum(x['derived_minutes'] for x in panel)==game['expected'],'INCOMPLETE_TIMELINE')
    seen=set()
    for event in game.get('disputes',()):
        require(leader['provider'] in ('BUNDESLIGA','PSG','LALIGA','UEFA') and
                event['sources'] and set(event['sources']) <= {r['sha256'] for r in
                (other,*game.get('others',())) if r and r['provider']!=leader['provider']},
                'UNBOUND_DISPUTE')
    for p in game['people']:
        if pdf:
            hits=[j for j,r in enumerate(resolved) if r['id']==p['player'] and r['shirt']==p['shirt']]
            require(len(hits)==1,'PDF_PLAYER')
            i=hits[0]
        else:
            i=p['index']
            require(resolved[i]['name']==p['name'] and resolved[i]['shirt']==p['shirt'],'REVIEW_NAME')
        require(i not in seen and resolved[i]['id']==p['player'],'REVIEW_PLAYER')
        seen.add(i)
        check_decision(p,panel[i],secondary=pdf)
        pid=int(p['player']) if p['player'] else register_identity(db,cid,day,p,body)
        key=(cid,mid,pid)
        old=db.execute('SELECT * FROM player_match_minutes WHERE club_id=? AND match_id=? AND player_id=?',key).fetchone()
        require((digest(dict(old)) if old else None)==p['before'],'REVIEW_PREIMAGE')
        role,n=p['role'],p['minutes']
        previous=[cid,old['participation_status'],old['minutes']] if old else None
        approved=[cid,role,n]
        proof=dict(leader,path=leader['sha256']+'.response',player=p['name'],shirt=p['shirt'],
                   index=p['index'],registration=p.get('registration'),witness=other)
        if previous!=approved:
            q=quality_pipeline.verify_participation(db,mid,dict(provider_player_id=str(pid),
                name=p['name'],minutes=n,participation_status=role),proof,day,'BACKFILL')
            require(q['decision']=='ACCEPT','REVIEW_QUALITY')
            row=dict(club_id=cid,match_id=mid,player_id=pid,status=role,minutes=n,derived_minutes=n,
                     minute_method='REVIEWED_MATCHDAY_TIMELINE',source_refs=[proof],
                     observations=[dict(verification=q,identity=resolved[i],previous=p['before'])])
            operation=fact(db,row,day,'REVIEWED_MATCHDAY_TIMELINE')
            if old:
                require(operation=='UPDATED','REVISION_WRITE')
                revision[mid,str(pid)]=(previous,approved)
            else:
                aid=db.execute('SELECT artifact_id FROM player_match_minutes WHERE club_id=? AND match_id=? AND player_id=?',key).fetchone()[0]
                db.execute('INSERT INTO squad_observations VALUES(?,?,?,?,?,?,?,?,?)',
                           (*key,panel[i]['role'],p['shirt'],p['name'],'lineup/'+str(p['index']),aid,
                            registered[leader['sha256']].get('response_timestamp') or registered[leader['sha256']].get('acquired_at')))
        person=views[u].get(str(pid),{})
        membership=[x[2] for x in person.get('periods',[]) if x[0]<=day<x[1]]
        if not membership or membership==['UNKNOWN']:
            state['days'].append([cid,pid,day,plus(day,1),leader['sha256'],'FIRST_TEAM'])
        else:
            require(membership==['FIRST_TEAM'],'REVIEW_MEMBERSHIP_CONFLICT')
        disputes=[x for x in game.get('disputes',()) if x['person']==str(pid)]
        state['facts'].setdefault(mid,{})[str(pid)]=dict(before=previous,after=approved,proof=proof,
                                                        disputes=disputes)
    total=db.execute('SELECT sum(minutes),sum(minutes is null) FROM player_match_minutes WHERE club_id=? AND match_id=?',(cid,mid)).fetchone()
    require(tuple(total)==(game['expected'],0),'REVIEW_TOTAL')


def apply_review(db,folder,inputs,removed):
    from .historical_workload.engine import resume,persist
    pack=inputs.get('_reviewed_calendar') or {}
    state=resume(db,'appearance-reviews')
    if pack.get('kind')=='appearance_review':
        inputs.pop('_reviewed_calendar')
        token=digest(pack)
        require(not removed.intersection(pack['bodies']),'REVIEW_WITHDRAWN')
        capture(folder,pack)
        if state.get('last')!=token:
            def body(ref):
                t=ref['sha256']
                path=folder/(t+'.response')
                require(t in pack['bodies'] and sha(path)==t,'REVIEW_BODY')
                return path.read_bytes()
            state=state or dict(days=[],facts={})
            views=resume(db,'views')
            active=active_windows(inputs)
            revision={}
            seen=set()
            for game in pack['games']:
                lo,hi=active[game['unit']]
                require(lo<=game['day']<hi and game['match'] not in seen,'REVIEW_SCOPE')
                seen.add(game['match'])
                decide(db,game,body,state,views,revision)
            inputs['_approved_revisions']=revision
            state.update(last=token,reference=pack['reference'])
            persist(db,'appearance-reviews',state)
    for group in state.get('facts',{}).values():
        for entry in group.values():
            proof=entry['proof']
            require(not removed.intersection(x['sha256'] for x in (proof,proof.get('witness'),
                    proof.get('registration',{}).get('source') if proof.get('registration') else None) if x),
                    'WITHDRAWN_DECISION')
    for day in state.get('days',[]):
        require(day[4] not in removed,'WITHDRAWN_DAY')
        if day not in inputs['spells']:
            inputs['spells'].append(day)
