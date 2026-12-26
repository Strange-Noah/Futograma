"""Bind public registration and club reports to an individual service day."""
from datetime import date,timedelta
import json,re
from urllib.parse import urlsplit
from . import documents as doc, membership, instant, key, repository
from .bounded import require
from .sources import norm,article
from .resolve import score
from .offers import ROOTS
from .. import managed_roster


def accept(db,scope,p,c,day,mid,evidence,status='CLUB_MANAGED_DEVELOPMENT'):
    require(scope.start<=day<=scope.end and membership.classify(db,p,day)[0]=='insufficient','unresolved_only')
    require(not db.execute("select 1 from wl_gap where state='OPEN' and id=?",(key('identity_review',[mid,c,p]),)).fetchone(),'identity_hold')
    stop=(date.fromisoformat(day)+timedelta(days=1)).isoformat()
    observed=max(e['source']['acquired_at'][:10] for e in evidence)
    require(day<=observed<=scope.end,'observation')
    managed_roster.add_event(db,c,p,status,day,observed,evidence,'Dated service and independently bound identity',
                             end_exclusive=stop,precision='MATCH_DAY')
    require(membership.classify(db,p,day)[0]=='resolved','service_conflict')


def history(data,club,day):
    c=club['club_id']
    entries=[x for x in data['careerHistory']['careerItems']['senior']['teamEntries']
             if x['startDate'][:10]<=day<(x.get('endDate') or '9999')[:10]]
    allowed={norm(base+suffix) for base in (club['name'],club['canonical_slug']) for suffix in (' II',' U19',' U21',' U23')}
    if club['canonical_slug']=='barcelona':allowed.add(norm('Barça Atlètic'))
    require(all(x['participantId']==data['id'] and x['teamGender']=='male' and x['hasUncertainData'] is False
                and (x['teamId']==c or norm(x['team']) in allowed) for x in entries),'conflict')
    return entries


def movement(data,club,day):
    c=club['club_id']
    entries=history(data,club,day)
    moves=[x for x in data.get('transfers',[]) if not x.get('isRumour') and x['transferDate']<=day]
    if not moves:return None,entries
    last=max(x['transferDate'] for x in moves)
    rows=[x for x in moves if x['transferDate']==last]
    require(len(rows)==1 and not rows[0].get('hasUncertainData'),'transfer_conflict')
    move=rows[0]
    require(move.get('playerId',data['id'])==data['id'],'transfer_identity')
    if move['toClubId']!=c:
        require(any(x['teamId']==move['toClubId'] and x['startDate'][:10]==last for x in entries),'transfer_gap')
    if move.get('onLoan'):
        require(any(x['teamId']==move['toClubId'] and x['startDate'][:10]==last for x in entries),'loan_gap')
    return move,entries


def proof_for_day(club,profile,day,bodies):
    data,source=profile
    move,entries=movement(data,club,day)
    c=club['club_id']
    require(any(x['teamId']==c for x in entries),'senior_gap')
    for u,(rec,raw) in bodies.items():
        if club['canonical_slug']=='barcelona' and u.startswith('https://www.fcbarcelona.com/en/news/'):
            fact=doc.acquisition(raw,data['name'],day)
            if fact and move and move.get('onLoan') is False and move['transferDate']<=day and any(
                    x['teamId']==move['toClubId'] and norm(x['team'])==norm('Barça Atlètic') for x in entries):
                return [dict(source=rec,statement=fact),dict(source=source,move=move,entries=entries)]


def sheet(flow,g,c,p,ids):
    db=flow.db
    mid=g['match_id']
    require(c in (g['home_id'],g['away_id']) and score(g['result']),'side')
    side=int(g['away_id']==c)
    obs=list(db.execute("select shirt_number,source_name,json_path from squad_observations where club_id=? and match_id=? and player_id=?",(c,mid,p)))
    alias={x for x, in db.execute("select provider_key from validation_player_aliases where player_id=?",(p,))}
    name=flow.names[p]
    facts=[]
    for uid,provider,payload in db.execute("""select claim,source,payload from wl_binding join wl_claim on claim=id
      where mid=? and domain='CLUB' and source in ('Sky','FotMob') and not exists(select 1 from wl_superseded where old=claim)""",(mid,)):
        f=json.loads(payload)
        if f.get('personal') or not f.get('final') or not flow.live.routes.admissible(dict(f,claim=uid)):continue
        if instant(f['kickoff'])!=instant(g['kickoff']) or score(f['score'])!=score(g['result']):continue
        if not all(sum(r['role']=='starters' for r in y)==11 for y in f['sides']):continue
        if provider=='FotMob':
            if str(f['comp'])!=str(g['competition_id']) or str(f['ids'][side])!=str(c) or len(ids)!=1:continue
            candidates=[r for r in f['sides'][side] if str(r['native']) in ids and norm(r['name'])==norm(name)]
        else:
            if not obs or len(obs)!=1:continue
            if str(f['comp'])!=str(g['competition_id']):continue
            registered='sky:'+str(c)+':'+norm(obs[0][1]) in alias and any(x.startswith('pl-registered:'+str(c)+':') for x in alias)
            if not registered:
                if ids and norm(obs[0][1])==norm(name) and norm(f['names'][side]) in (norm(flow.clubs[c]['name']),flow.clubs[c]['canonical_slug']):
                    hits=[x for x in f['sides'][side] if norm(x['name'])==norm(name) and str(x['shirt'])==str(obs[0][0])]
                    if len(hits)==1 and not flow.live.routes.protected(f,hits[0]):
                        facts.append((uid,f['names'][1-side],str(obs[0][0])))
                        continue
                call=db.execute("select affiliation_id from player_affiliations where player_id=? and club_id=? and verification_status='VERIFIED' and relationship_type='ACADEMY_CALLED_UP' and start_date=? and end_date=? and json_extract(source_json,'$[0].match_id')=?",(p,c,g['local_date'],g['local_date'],mid)).fetchone()
                if call and norm(obs[0][1])==norm(name) and any(norm(x['name'])==norm(name) and str(x['shirt'])==str(obs[0][0]) for x in f['sides'][side]):
                    facts.append((uid,f['names'][1-side],str(obs[0][0])))
                continue
            if norm(f['names'][side])!=norm(flow.clubs[c]['name']):continue
            if 'side='+str(side)+';' not in obs[0][2]:continue
            url=obs[0][2].split(';')[0].removeprefix('source_url=')
            if url not in flow.bodies:continue
            from .sources import sky
            rec,raw=flow.bodies[url]
            old=sky(raw,url,{})
            if not old['final'] or old['names']!=f['names'] or old['comp']!=f['comp'] or score(old['score'])!=score(f['score']) or instant(old['kickoff'])!=instant(f['kickoff']):continue
            if not all(sum(x['role']=='starters' for x in y)==11 for y in old['sides']):continue
            if not any(str(r['shirt'])==str(obs[0][0]) and norm(r['name'].split()[-1])==norm(name.split()[-1]) for r in old['sides'][side]):continue
            candidates=[r for r in f['sides'][side] if str(r['shirt'])==str(obs[0][0]) and
                        norm(r['name'].split()[-1])==norm(name.split()[-1]) and
                        norm(name.split()[0]).startswith(norm(r['name'].split()[0])) and len(r['name'].split()[0])>=3]
        if len(candidates)!=1:continue
        row=candidates[0]
        if not db.execute("""select 1 from player_match_minutes where match_id=? and club_id=? and player_id=?
                            and participation_status=?""",(mid,c,p,row['state'])).fetchone():continue
        if flow.live.routes.protected(f,row):continue
        facts.append((uid,f['names'][1-side],str(row['shirt'])))
        if provider=='Sky':facts.append((rec['sha256'],f['names'][1-side],str(row['shirt'])))
    require(facts,'sheet_identity')
    return facts


def club_day(flow,g,c,p,ids,profile):
    club=flow.clubs[c]
    day=g['local_date'];mid=g['match_id']
    db=flow.db
    evidence=None
    if profile:
        require(ids=={str(profile[0]['id'])} and norm(flow.names[p])==norm(profile[0]['name']),'native')
        move,active=movement(profile[0],club,day)
        require(any(x['teamId']==c for x in active),'service_gap')
        evidence=proof_for_day(club,profile,day,flow.bodies)
    if profile and club['canonical_slug']=='parissaintgermain':
        row=db.execute('select participation_status from player_match_minutes where club_id=? and match_id=? and player_id=?',(c,mid,p)).fetchone()
        if row:
            docs=doc.official_lineup(flow.bodies,g,flow.names[p],row[0])
            if docs:
                docs.append(dict(source=profile[1],match=mid,active=active))
                return accept(db,flow.scope,p,c,day,mid,docs)
    facts=sheet(flow,g,c,p,ids)
    if profile and not evidence and not move:
        for u,(rec,html) in flow.bodies.items():
            if not u.startswith(('https://www.inter.it/it/squadra/under-23/giocatore/','https://www.fcbarcelona.com/en/football/barca-b/players/')):continue
            card=doc.development_card(rec,html,club,profile[0],day,active)
            if card:
                evidence=[dict(source=rec,statement=card),dict(source=profile[1],active=active)]
                break
    if profile and not evidence and not move:
        for aid,raw in db.execute("select affiliation_id,source_json from player_affiliations where player_id=? and club_id=? and verification_status='VERIFIED' and relationship_type='ACADEMY' and verified_as_of between ? and ?",(p,c,flow.scope.start,day)):
            for original in json.loads(raw):
                url=original.get('url')
                if url not in flow.bodies:continue
                rec,html=flow.bodies[url]
                if not day<=rec['acquired_at'][:10]<=flow.scope.end:continue
                name=flow.names[p]
                if url=='https://www.inter.it/it/squadra/under-23':name=' '.join(reversed(name.split()))
                elif not url.startswith('https://www.fcbarcelona.com/en/football/barca-b/players/'):continue
                if norm(name) in norm(article(html)):
                    evidence=[dict(source=rec,prior=aid,academy=name),dict(source=profile[1],active=active)]
                    break
            if evidence:break
    if not evidence:
        host=ROOTS[club['canonical_slug']][0]
        for u,(rec,b) in flow.bodies.items():
            h=urlsplit(u).netloc
            if h!=host and not (h=='www.premierleague.com' and club['canonical_slug']=='manchestercity'):continue
            if h=='www.premierleague.com' and 'squad-list' not in u:continue
            if h!='www.premierleague.com' and not u.startswith(('https://www.psg.fr/content/','https://www.inter.it/en/news/')):continue
            if not profile and h!='www.premierleague.com':continue
            claim,opp,shirt=facts[0]
            statement=doc.scene(rec,b,flow.names[p],club,day,opp,json.loads(g['metadata_json'])['competition'],shirt)
            if statement:
                if statement['kind']=='registered_youth' and not profile and len(facts)<2:continue
                evidence=[dict(source=rec,statement=statement)]
                if profile:evidence.append(dict(source=profile[1],active=active,move=move))
                break
    require(evidence,'no_dated_management')
    evidence[0].update(match=mid,sheets=facts)
    accept(db,flow.scope,p,c,day,mid,evidence)


def duty(flow,p,c,mid,profile):
    db=flow.db;club=flow.clubs[c]
    data,proof=profile
    day,meta,opp,side=db.execute("""select madrid_date,b.metadata_json,f.display_name,g.display_name
        from international_appearances a join international_matches b using(match_id)
        join football_teams f on f.team_key in (home_team_key,away_team_key) and f.team_key<>a.represented_team_key
        join football_teams g on g.team_key=a.represented_team_key where match_id=? and player_id=?
        and match_state='FINISHED' and f.level='SENIOR' and g.level='SENIOR'""",(mid,p)).fetchone() or (None,)*4
    require(day,'fixture')
    hist=data['careerHistory']['careerItems']['senior']['teamEntries']
    spells=[x for x in hist if x['teamId']==c]
    if (club['canonical_slug'] in ('inter','parissaintgermain')
            and any(x['startDate'][:10]>day for x in spells)
            and not any(x['startDate'][:10]<=day<(x.get('endDate') or '9999')[:10] for x in spells)):
        from .transition import outside
        if outside(flow,p,c,mid,day,profile):return
    previous=(date.fromisoformat(day)-timedelta(days=1)).isoformat()
    if (club['canonical_slug']=='bayern' and any(x['startDate'][:10]==day for x in spells)
            and any((x.get('transferType') or {}).get('localizationKey')=='on_loan'
                    and (x.get('endDate') or '')[:10]==previous for x in spells)):
        from .transition import association_day
        evidence=association_day(flow,c,p,day,side,profile)
        evidence[0].update(match=mid,side=side,opponent=opp)
        return accept(db,flow.scope,p,c,day,mid,evidence,'FIRST_TEAM')
    move,active=movement(data,club,day)
    evidence=proof_for_day(club,profile,day,flow.bodies) if active else None
    status='CLUB_MANAGED_DEVELOPMENT'
    if not evidence:
        require(move and move['toClubId']==c,'no_effective_transfer')
        anchor=db.execute("""select event_id from club_management_events where club_id=? and player_id=? and status in ('FIRST_TEAM','LOAN_IN')
             and verification_status='VERIFIED' and coalesce(effective_from,observed_on)>? and observed_on<=?
             order by coalesce(effective_from,observed_on),event_id limit 1""",(c,p,day,flow.scope.end)).fetchone()
        require(anchor,'anchor')
        for u,(rec,raw) in flow.bodies.items():
            if urlsplit(u).netloc!=ROOTS[club['canonical_slug']][0] or not re.search('/(en/news|it/notizie|content|news/mens)/',u):continue
            body=article(raw)
            published=doc.inter_stamp(body) or doc.publication(raw)
            if not published or published>rec['acquired_at'][:10]:continue
            fact=doc.duty_statement(data['name'],json.loads(meta)['competition'],side,opp,day,body,published)
            if not fact and '/it/notizie/' in u:
                fact=doc.italian_fixture(raw,data['name'],json.loads(meta)['competition'],side,opp,day)
            if not fact:continue
            evidence=[dict(source=rec,statement=fact),dict(source=proof,move=move,anchor=anchor[0])]
            status='LOAN_IN' if move.get('onLoan') else 'FIRST_TEAM'
            break
    require(evidence,'duty_scope')
    evidence[0].update(match=mid,side=side,opponent=opp)
    accept(db,flow.scope,p,c,day,mid,evidence,status)

def announcement(flow,g,c,p):
    """Corroborate dated separation against an existing verified exit.
    The bulletin is a known-by bound, never a contract start date.
    """
    import re
    from datetime import datetime
    from .sources import article
    from .. import managed_roster
    db=flow.db;day=g['local_date']
    if flow.clubs[c]['canonical_slug']!='barcelona':return
    if not db.execute("select 1 from player_match_minutes where player_id=? and match_id=? and club_id=? and participation_status='NOT_IN_MATCHDAY_SQUAD' and minutes=0",(p,g['match_id'],c)).fetchone():return
    name=flow.names[p]
    if len(name.split())<2 or sum(norm(x)==norm(name) for x in flow.names.values())!=1:return
    for aid,stop,items in db.execute("""select affiliation_id,verified_as_of,source_json from player_affiliations
         where club_id=? and player_id=? and relationship_type='TRANSFERRED_OUT' and verification_status='VERIFIED'
         and verified_as_of between ? and ?""",(c,p,day,flow.scope.end)):
        for original in json.loads(items):
            u=original.get('url','')
            if not re.fullmatch(r'https://www[.]fcbarcelona[.]com/en/news/[0-9]+/agreement-with-[a-z0-9-]+-for-the-transfer-of-[a-z0-9-]+(?:/amp)?',u):continue
            if u not in flow.bodies or u in flow.live.routes.network:continue
            r,b=flow.bodies[u]
            if not stop<=r['acquired_at'][:10]<=flow.scope.end:continue
            if set(re.findall(r'<link[^>]+rel="canonical"[^>]+href="([^"]+)"',b))!={u.removesuffix('/amp')}:continue
            text=article(b)
            found=re.findall(r'First Team Published date (\d{2} [A-Z][a-z]{2} \d{2}) ',text)
            if len(found)!=1:continue
            stamp=datetime.strptime(found[0],'%d %b %y').date().isoformat()
            if not flow.scope.start<=stamp<day:continue
            intro=text.split('Barça and the transfer market')[0]
            if not re.search('FC Barcelona have reached an agreement for the transfer of '+re.escape(name)+r'[.]',intro):continue
            if not ('his time with the Club' in intro and 'future sale' in intro):continue
            if re.search('pending|subject to|conditional|on loan|effective from|next season|if approved',intro,re.I):continue
            if db.execute("""select 1 from player_match_minutes a join matches using(match_id)
                     where club_id=? and player_id=? and local_date>? and participation_status!='NOT_IN_MATCHDAY_SQUAD'""",(c,p,stamp)).fetchone():continue
            if db.execute("""select 1 from club_management_events where club_id=? and player_id=? and verification_status='VERIFIED'
                   and status!='TRANSFERRED_OUT' and coalesce(end_exclusive,'9999')>?""",(c,p,stamp)).fetchone():continue
            proof=dict(source=r,existing=aid,known_by=stamp,locator=found[0])
            managed_roster.add_event(db,c,p,'TRANSFERRED_OUT',stamp,r['acquired_at'][:10],[proof],
                                    'Confirmed exit, club announcement and existing transfer evidence',precision='ANNOUNCED_BY')
            return True
