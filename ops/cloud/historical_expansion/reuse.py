"""Revisit retained national reports with newly identified club players."""
from collections import Counter,defaultdict
import json
import re
import sqlite3
from ops.cloud.historical_workload import facts, identity
from .intake import require


def eligible_detail(event,row,token,urls):
    return (event.get('status')=='BOUND' and event.get('scope')!='EXISTING_PLAYER_ONLY'
            and event.get('sha256')==token==row.get('sha256')==urls.get(event.get('url'))
            and event.get('match')==row.get('match') and row.get('source')=='11v11'
            and event.get('day')==row.get('day') and row.get('team') in event.get('teams',[])
            and row.get('closed_side') and row.get('unambiguous') and row.get('native')
            and row.get('location')=='players/'+row['native'] and row['name']
            and row.get('role') in ('STARTER','SUBSTITUTE_USED') and row.get('minutes')
            and row.get('outcome') in ('NO_NAME_MATCH','DATED_EVIDENCE_REQUIRED','EXISTING','ADD','RECONCILED'))


def anchors(db,links):
    """A same-game exact role and accepted minute comparison must accompany an exact full name."""
    names = defaultdict(set)
    for player,label in db.execute('select distinct player_id,source_name from squad_observations'):
        names[identity.key(label)].add(str(player))
    panel = {}
    for packet, in db.execute("select data from intake_national where state='PARSED'"):
        for r in json.loads(packet)['observations']:
            if r.get('outcome') not in ('ADD','FILL','RECONCILED','EXISTING') or not r.get('player'):
                continue
            if r['native']!=r['player'] or len(r['name'].split())<2:
                continue
            stored = db.execute('select represented_team_key,participation_status,minutes from international_appearances '
                'where match_id=? and player_id=?',(r['match'],int(r['player']))).fetchone()
            if not stored or tuple(stored)!=(r['team'],r['role'],r['minutes']):
                continue
            panel[r['match'],r['team'],r['player']] = r
    proofs = defaultdict(list)
    for r,ev in links:
        if len(r['name'].split())<2:
            continue
        choices = names[identity.key(r['name'])]
        if len(choices)!=1:
            continue
        pid, = choices
        other = panel.get((r['match'],r['team'],pid))
        if (not other or not other['minutes'] or abs(other['minutes']-r['minutes'])>5
                or other['role']!=r['role'] or other['sha256']==r['sha256']
                or identity.key(other['name'])!=identity.key(r['name'])):
            continue
        number = r['native'].rsplit('-',1)[-1]
        if not re.fullmatch('[1-9][0-9]*',number):
            continue
        proofs[number].append(dict(source='11v11',number=number,player=pid,match=r['match'],side=r['side'],
            represented=r['team'],day=r['day'],role=r['role'],locator=r['location'],
            method='CROSS_SOURCE',proof=[r['sha256'],other['sha256'],'FotMob']))
    return proofs,names


def clock(pid,selected,alternative,role,other_role,home,swaps):
    if selected is None or role!=other_role:
        return 'REVIEW'
    if abs(selected-alternative)<=5:
        return 'COMPATIBLE'
    incoming,outgoing = [],[]
    for item in swaps:
        ids = item.get('players') or []
        if item.get('home')!=home or len(ids)!=2 or type(item.get('minute'))!=int:
            continue
        if ids[0]==str(pid):
            incoming.append(item['minute'])
        if ids[1]==str(pid):
            outgoing.append(item['minute'])
    if role=='SUBSTITUTE_USED' and len(incoming)==len(outgoing)==1:
        delta = outgoing[0]-incoming[0]
        if delta>0 and abs(selected-delta)<=5 and abs(alternative-delta)>5:
            return 'INTERRUPTED_SHIFT'
    return 'REVIEW'


def supplement(db,sheets,urls,bindings,material):
    rows = []
    for token,packet in sheets.items():
        bundle = packet['output']
        for event in bundle.get('fixtures',[]):
            for row in bundle.get('observations',[]):
                if eligible_detail(event,row,token,urls):
                    rows.append((row,event))
    proofs,names = anchors(db,rows)
    for number,extra in bindings.items():
        proofs[number].extend(extra)
    for number,pid,raw in db.execute("select number,player_id,proof from intake_careers where state='DATED_INTERIOR'"):
        proof = json.loads(raw)
        if not proof.get('anchors') or len(proof['anchors'])<2:
            continue
        from urllib.parse import unquote
        slug = unquote(proof['url']).rstrip('/').split('/')[-1]
        if slug.rsplit('-',1)[-1]!=number or names[identity.key(proof['name'])]!={str(pid)}:
            continue
        proofs[number].append(dict(source='11v11',number=number,player=str(pid),match=None,day=None,
            represented=None,locator='players/'+slug,method='DATED_TRANSFER_AND_PANEL_AGE',
            proof=[proof['sha256']],registration=proof))
    groups = defaultdict(set)
    for number,items in proofs.items():
        for item in items:
            groups[item['player']].add(number)
    db.executescript("""
        CREATE TABLE intake_clock(match_id TEXT,player_id INTEGER,selected INTEGER,other INTEGER,action TEXT,proof TEXT);
        CREATE TABLE intake_number(number TEXT PRIMARY KEY, pid INTEGER, proof TEXT);
        CREATE TABLE intake_replay(match_id TEXT,player_id INTEGER,source TEXT,state TEXT,details TEXT);
    """)
    for number,items in proofs.items():
        people = {i['player'] for i in items}
        if len(people)!=1:
            continue
        pid, = people
        if len(groups[pid])==1:
            db.execute('insert into intake_number values(?,?,?)',(number,int(pid),json.dumps(items)))
    counts = Counter()
    for row,event in rows:
        marker = row['native'].rsplit('-',1)[-1]
        if marker not in proofs:
            continue
        choices = names[identity.key(row['name'])]
        if len(choices)!=1:
            continue
        pid, = choices
        if groups[pid]!={marker} or {p['player'] for p in proofs[marker]}!={pid}:
            continue
        if row.get('candidates') and set(map(str,row['candidates']))!={pid}:
            continue
        mid,team,day = row['match'],row['team'],row['day']
        witnesses = [a for a in proofs[marker] if a['match']!=mid and a['day']!=day and
                     a['locator']==row['location'] and row['sha256'] not in a['proof'] and
                     (a['represented'] is None or a['represented']==team)]
        game = db.execute("""select m.home_team_key,m.away_team_key,m.madrid_date,m.duration_minutes
            from international_matches m join football_teams t on t.team_key=?
            where m.match_id=? and t.level='SENIOR' and m.match_state in ('COMPLETED','FINISHED')""",(team,mid)).fetchone()
        if not game or list(game[:2])!=event['teams'] or day!=game[2] or game[3]!=event['duration']:
            continue
        existing = db.execute("select represented_team_key,minutes,participation_status,metadata_json "
                              "from international_appearances where match_id=? and player_id=?",(mid,pid)).fetchone()
        if existing:
            prior = json.loads(existing[3])['source']
            native = prior.get('provider_match_id')
            panel = material.get(native)
            swaps = []
            if panel and panel[2]['sha256']==prior.get('sha256'):
                swaps = panel[1].get('swaps') or []
            decision = clock(pid,existing[1],row['minutes'],existing[2],row['role'],game[0]==team,swaps)
            if existing[0]!=team:
                decision = 'REVIEW'
            proof = dict(source=prior.get('sha256'),alternative=row,changes=[e for e in swaps if pid in e['players']])
            db.execute('insert into intake_clock values(?,?,?,?,?,?)',
                       (mid,pid,existing[1],row['minutes'],decision,json.dumps(proof)))
            continue
        if not witnesses:
            continue
        if db.execute("""select 1 from player_match_minutes p join matches m using(match_id)
                         where p.player_id=? and m.local_date=? and p.minutes>0""",(pid,day)).fetchone():
            state = 'CLUB_DAY_REVIEW'
        elif db.execute("""select 1 from international_appearances a join international_matches m using(match_id)
                where a.player_id=? and abs(julianday(m.madrid_date)-julianday(?))<=1""",(pid,day)).fetchone():
            state = 'NEARBY_REVIEW'
        else:
            proof = dict(provider='11v11',url=event['url'],sha256=row['sha256'],location=row['location'],
                         identity_proof=witnesses,label=row['name'],events=row['events'],provider_match_id=event['native'],
                         player_key='11v11:'+marker,closed_side=row['closed_side'])
            try:
                state = facts.atomic(db,lambda:facts.promote(db,mid,int(pid),team,day,row['role'],row['minutes'],proof))
            except (ValueError,KeyError,TypeError,sqlite3.IntegrityError) as err:
                state = 'REVIEW:'+str(err)[:100]
        counts[state]+=1
        db.execute('insert into intake_replay values(?,?,?,?,?)',
                   (mid,int(pid),row['sha256'],state,json.dumps(row,ensure_ascii=False)))
    print('number bindings',db.execute('select count(*) from intake_number').fetchone()[0],'replay',dict(counts))
