"""Field evidence shared by all clubs. A URL or an empty row is never a decision."""
import json
import re
from collections import defaultdict
from datetime import date, timedelta
from urllib.parse import urlsplit

from . import instant, key, dump, repository, membership
from .sources import norm, article
from .documents import publication, academy
from .offers import ROOTS, VERSION
from .resolve import score
from .scope import PLAYED


def availability(text,name,opponent):
    # Require an affirmative, fixture-specific assertion. Never extend an estimate.
    if len(name.split())<2 or len(norm(opponent))<4:return
    for part in re.split(r'[.!?;\n]',text):
        if re.search(r'\b(may|might|could|likely|expected|doubt|if|questionable|returns?|back in|no longer|not injured|not suspended|pourrait|incertain|retour|devrait|forse|duda|podría|recupera)\b',part,re.I):continue
        line=norm(part)
        subject=norm(name)
        if subject not in line or norm(opponent) not in line:continue
        tail=line.split(subject,1)[1]
        for pattern in ('wasnotinthesquad','wasleftoutofthesquad','missedthegameagainst','missedthematchagainst',
                        'wasruledoutofthegame','wasunavailablefor','issuspendedfor','issidelinedfor',
                        'etaitabsentcontre','nestpasdanslegroupe','estforfaitpour','estsuspendupour',
                        'nofueconvocado','esbajapara','nonconvocatoper','erasqualificatoper'):
            if tail.startswith(pattern):return part.strip()[:450],pattern
    return None


def notices(flow):
    known=defaultdict(set)
    for c,club in flow.clubs.items():
        slug=club['canonical_slug']
        if slug in ROOTS:known[ROOTS[slug][0]].add(c)
        if slug=='bayern':known['fcbayern.com'].add(c)
        if slug=='manchestercity':known['www.premierleague.com'].add(c)
    if not hasattr(flow,'notices'):flow.notices={}
    for url,(r,b) in flow.bodies.items():
        h=urlsplit(url).netloc
        if h not in known or not re.search(r'/(content|news|notizie)/',url):continue
        token=(url,r['sha256'])
        if token not in flow.notices:
            flow.notices[token]=None
            if set(x.rstrip('/') for x in re.findall(r'<link[^>]+rel="canonical"[^>]+href="([^"]+)"',b))!={url.rstrip('/')}:continue
            try:stamp=publication(b)
            except ValueError:continue
            if not stamp or not flow.scope.start<=stamp<=min(flow.scope.end,r['acquired_at'][:10]):continue
            flow.notices[token]=stamp,article(b)
        if flow.notices[token]:
            stamp,text=flow.notices[token]
            yield known[h],r,stamp,text


def admitted(db,mid,routes,scope):
    for uid,raw in db.execute("""select b.claim,f.payload from wl_binding b join wl_claim f on b.claim=f.id
        where b.mid=? and b.domain='CLUB' and not exists(select 1 from wl_superseded where old=b.claim)""",(mid,)):
        f=json.loads(raw)
        if not f.get('final') or f.get('personal') or not f.get('source'):continue
        if f['source']['url'] in routes.wrong or not routes.admissible(dict(f,claim=uid)):continue
        at=f['source'].get('acquired_at')
        if not at or instant(at)>scope.until:continue
        yield uid,f


def unlisted(db,g,c,p,native,name,routes,scope):
    m=g['match_id']
    if db.execute('select 1 from squad_observations where match_id=? and player_id=?',(m,p)).fetchone():return []
    if db.execute("select 1 from wl_gap where id=? and state='OPEN'",(key('identity_review',[m,c,p]),)).fetchone():return []
    found=[]
    i=int(g['away_id']==c)
    for uid,f in admitted(db,m,routes,scope):
        if len(f['sides'])!=2:continue
        if (any(norm(r['name'])==norm(name) or f['provider']=='FotMob' and str(r.get('native')) in native
                for side in f['sides'] for r in side)):return []
        if not score(g['result']) or score(g['result'])!=score(f['score']):continue
        if instant(f['kickoff'])!=instant(g['kickoff']) or str(f['comp'])!=str(g['competition_id']):continue
        if f['provider']=='FotMob' and str(f['ids'][i])!=str(c):continue
        if f['provider'] not in ('FotMob','Sky','Torlytics','PSG'):continue
        if all(sum(r['role']=='starters' for r in side)==11 and len(side)>11 and
               len(set(norm(r['name']) for r in side))==len(side) and all(r['name'] for r in side)
               for side in f['sides']):found.append(uid)
    return sorted(found)


def apply_absence(flow,rows,games,native,roster,counts):
    inventory=list(notices(flow))
    db=flow.db
    for domain,m,c,p,field in rows:
        if domain!='CLUB' or field!='participation' or m not in games or not p or (m,c,p) in flow.disputed:continue
        g=games[m];day=g['local_date']
        if not membership.managed(roster.get((c,p),[]),day) or len(native[p])!=1:continue
        if repository.fact(db,domain,m,c,p):continue
        opp=json.loads(g['metadata_json']).get('away_team' if g['home_id']==c else 'home_team')
        name=flow.names.get(p)
        if not name or not opp:continue
        for clubs,rec,stamp,text in inventory:
            if c not in clubs:continue
            loc=medical_notice(rec,text,stamp,g,c,name)
            if not loc and day<=stamp<=(date.fromisoformat(day)+timedelta(days=1)).isoformat():
                loc=availability(text,name,opp)
            if not loc:continue
            sheets=unlisted(db,g,c,p,native[p],name,flow.live.routes,flow.scope)
            if not sheets:counts['missing_final_sheet']+=1;continue
            if membership.classify(db,p,day)[0]!='resolved':continue
            with repository.group(db):
                uid=repository.record(db,rec,'availability/'+m,dict(match=m,team=c,pid=p,day=day,locator=loc,sheets=sheets))
                repository.apply(db,domain,m,c,p,'NOT_IN_MATCHDAY_SQUAD',0,'exact_absence',[uid,*sheets],day,flow.scope.stamp)
                counts['absence']+=1
            break


def bridge(reg,team,mid,day,row,peers):
    """Match-specific alias. A shirt alone, an initial or a fuzzy edit cannot bind."""
    name=norm(row.get('name') or '')
    if not name or not isinstance(team,int):return
    ids={p for p,n,s in peers if n==name}
    if len(ids)!=1:return
    if not hasattr(reg,'verified_names'):
        reg.verified_names=defaultdict(set)
        for p,n in reg.db.execute('select player_id,source_name from verified_name_aliases'):reg.verified_names[n].add(p)
    aliases=reg.verified_names[row['name']]
    if len(ids)!=1 or ids!=aliases:return
    p=next(iter(ids))
    if not membership.managed(reg.members.get((team,p),[]),day):return
    if reg.names.get(name,set())-{p}:return
    if row.get('shirt') and any(s==row['shirt'] and q!=p for q,n,s in peers):return
    if any(q!=p and n==name for q,n,s in reg.sides[team,mid]):return
    return p


def active_spell(data,c,day,club):
    from .service_day import history
    active=history(data,club,day)
    rows=[x for x in active if x['teamId']==c]
    if len(rows)!=1 or not rows[0].get('startDate'):return
    if not rows[0].get('endDate') and rows[0].get('active') is not True:return
    moves=[x for x in data.get('transfers') or [] if not x.get('isRumour') and (x.get('transferDate') or '')[:10]<=day]
    if moves:
        latest=max(x['transferDate'] for x in moves)
        last=[x for x in moves if x['transferDate']==latest]
        if len(last)!=1 or last[0].get('hasUncertainData') or last[0].get('playerId',data['id'])!=data['id']:return
        if latest>=rows[0]['startDate'][:10] and not any(x['teamId']==last[0]['toClubId'] for x in active):return
    return active


def service(flow,g,c,p,ids,profile):
    """Classify one demanded day using a stable, dated spell with a second club anchor."""
    db=flow.db;club=flow.clubs[c];m=g['match_id'];day=g['local_date']
    name=flow.names.get(p,'')
    if not name or g['match_state']!='COMPLETED' or c not in (g['home_id'],g['away_id']):return
    if db.execute("select 1 from wl_gap where state='OPEN' and id=?",(key('identity_review',[m,c,p]),)).fetchone():return
    fact=repository.fact(db,'CLUB',m,c,p)
    if not fact:return
    proof=[]
    if profile:
        data,rec=profile
        if (ids!={str(data['id'])} or norm(name)!=norm(data['name']) or rec['url'] in flow.live.routes.held
                or not day<=rec['acquired_at'][:10]<=flow.scope.end):return
        active=active_spell(data,c,day,club)
        if not active:
            # A verified reserve spell can be in force before the first
            # senior selection. Require a dated native spell and independent
            # official club card with matching birthday.
            from .service_day import history
            entries=history(data,club,day)
            team=data.get('primaryTeam') or {}
            if len(entries)!=1 or entries[0]['teamId']!=team.get('teamId') or team.get('onLoan') is not False:return
            if not entries[0].get('active') or data.get('transfers'):return
            birth=date.fromisoformat(data['birthDate']['utcTime'][:10])
            for url,(card,html) in flow.bodies.items():
                if not re.fullmatch(r'https://www[.]fcbarcelona[.]com/en/football/barca-b/players/[0-9]+/[a-z0-9-]+',url):continue
                if club['canonical_slug']!='barcelona' or norm(entries[0]['team'])!=norm('Barça Atlètic'):continue
                if norm(name)!=norm(url.split('/')[-1]) or not day<=card['acquired_at'][:10]<=flow.scope.end:continue
                if url not in re.findall(r'<link[^>]+rel="canonical"[^>]+href="([^"]+)"',html):continue
                text=article(html)
                if 'Date of birth '+birth.strftime('%d/%m/%Y') not in text or norm(name) not in norm(text):continue
                link=db.execute("""select affiliation_id from player_affiliations where club_id=? and player_id=?
                    and verification_status='VERIFIED' and relationship_type='ACADEMY' and verified_as_of<=?""",(c,p,flow.scope.end)).fetchone()
                if link:
                    proof.append(dict(source=card,affiliation=link[0],birthday=birth.isoformat()))
                    active=entries
                    break
            if not active:return
        proof.append(dict(source=rec,spells=active,match=m,day=day,native=data['id']))
        # A roster without a date is identity corroboration only.
        anchor=db.execute("""select v.snapshot_id from verified_baseline_membership v
            join periods t using(period_id) join official_membership o using(snapshot_id)
            where v.club_id=? and v.player_id=? and t.start_date<=? and t.end_exclusive>?
            and cast(o.fotmob_player_id as text)=? and cast(v.player_id as text)=cast(o.fotmob_player_id as text)""",(c,p,day,day,str(data['id']))).fetchone()
        if anchor:proof[0]['roster']=anchor[0]
        listed=[]
        for uid,f in admitted(db,m,flow.live.routes,flow.scope):
            if f['provider'] not in ('FotMob','Sky','Torlytics') or str(f['comp'])!=str(g['competition_id']):continue
            if f['provider']=='FotMob' and str(f['ids'][int(g['away_id']==c)])!=str(c):continue
            if instant(f['kickoff'])!=instant(g['kickoff']) or score(f['score'])!=score(g['result']):continue
            side=f['sides'][int(g['away_id']==c)]
            hit=[r for r in side if norm(r['name'])==norm(name)]
            if len(hit)!=1 or flow.live.routes.protected(f,hit[0]):continue
            actor=hit[0]
            if f['provider']=='FotMob':
                if str(actor.get('native'))!=str(data['id']):continue
            elif len(name.split())<2 or sum(norm(n)==norm(name) for n in flow.names.values())!=1:continue
            # Listing is evidence of match-day membership only. An empty
            # event list is never promoted to an unused-substitute fact.
            if actor['state']==fact['participation_status'] or (actor['role']=='bench' and
                    fact['participation_status']=='UNUSED_SUBSTITUTE' and not actor['state'] and not actor['events']):
                listed.append(uid)
        if not listed and fact['participation_status'] in ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE'):
            for row in json.loads(fact['evidence_json']).get('evidence',[]):
                original=row.get('source') or {}
                if not original.get('sha256') or original.get('url') in flow.live.routes.network:continue
                if row.get('player_id')!=p or row.get('status')!=fact['participation_status']:continue
                if norm(row.get('name',''))!=norm(name) or not original.get('acquired_at'):continue
                if not day<=original['acquired_at'][:10]<=flow.scope.end:continue
                if not db.execute("select 1 from validation_player_aliases where provider_key=? and player_id=?",(row.get('provider_key'),p)).fetchone():continue
                listed.append(original['sha256'])
        if listed:proof[0]['final_sheet']=sorted(listed)
        if not (listed or anchor):
            links=[dict(v) for v in db.execute("""select affiliation_id,relationship_type,verified_as_of
                from player_affiliations where player_id=? and club_id=? and verification_status='VERIFIED'
                and verified_as_of between ? and ?""",(p,c,flow.scope.start,flow.scope.end))]
            if not links:return
            proof[0]['affiliations']=links
    else:
        if len(name.split())<2:return
        card=flow.cards.get(norm(name))
        if card and club['canonical_slug']=='bayern' and fact['participation_status'] in PLAYED|{'UNUSED_SUBSTITUTE'}:
            rec,text=card
            year=int(flow.scope.start[:4])
            number=re.search(r'Shirt number (\d+) ',text)
            academy_row=db.execute("""select affiliation_id from player_affiliations where club_id=? and player_id=?
                      and verification_status='VERIFIED' and relationship_type='ACADEMY'
                      and verified_as_of<=?""",(c,p,flow.scope.end)).fetchone()
            if (academy_row and number and text.startswith(name+' | FC Bayern München | Player Profile | Bundesliga')
                    and day<=rec['acquired_at'][:10]<=flow.scope.end and f'Stats season {year}/{year+1}' in text
                    and sum(norm(x)==norm(name) for x in flow.names.values())==1):
                for row in json.loads(fact['evidence_json']).get('evidence',[]):
                    original=row.get('source') or {}
                    if not original.get('url') or original['url'] in flow.live.routes.network or not original.get('sha256'):continue
                    if row.get('player_id')!=p or norm(row.get('name',''))!=norm(name) or str(row.get('shirt'))!=number[1]:continue
                    if row.get('status')!=fact['participation_status'] or not original.get('acquired_at') or instant(original['acquired_at'])>flow.scope.until:continue
                    if not db.execute("select 1 from squad_observations where match_id=? and player_id=? and club_id=? and source_name=? and shirt_number=?",(m,p,c,row['name'],number[1])).fetchone():continue
                    proof.append(dict(source=rec,season=year,match=m,sheet=original['sha256'],academy=academy_row[0]))
        for u,(rec,b) in flow.bodies.items():
            if not u.startswith('https://www.premierleague.com/en/news/') or 'squad-list' not in u:continue
            if not day<=rec['acquired_at'][:10]<=flow.scope.end:continue
            reg=academy(b,club['name'],name,day)
            if not reg or norm(reg['legal'])!=norm(name):continue
            if sum(norm(n)==norm(name) for n in flow.names.values())!=1:continue
            linked=db.execute("""select affiliation_id from player_affiliations where club_id=? and player_id=?
                and verification_status='VERIFIED' and relationship_type='ACADEMY'""",(c,p)).fetchone()
            if linked:proof.append(dict(source=rec,registration=reg,match=m,affiliation=linked[0]))
    if not proof:return
    from .service_day import accept
    accept(db,flow.scope,p,c,day,m,proof)
    return True


def medical_notice(rec,text,stamp,game,c,name):
    # A treatment forecast, a precaution or an individual training report alone
    # is not a suspension or an unavailable player.
    u=rec['url']
    if not u.startswith('https://www.psg.fr/content/point-medical-avant-'):return
    if 'Football masculin' not in text or 'Le point médical avant' not in text:return
    day=date.fromisoformat(game['local_date'])
    if not 0<=(day-date.fromisoformat(stamp)).days<=1:return
    meta=json.loads(game['metadata_json'])
    opp=norm(meta.get('away_team' if game['home_id']==c else 'home_team') or '')
    if len(opp)<4 or opp in {'paris','saintgermain'}:return
    if opp not in norm(text.split('Football masculin')[0]) or opp not in norm(u):return
    if str(game['competition_id'])!='53' or 'ligue-1' not in u:return
    section=text.split('Football masculin',1)[1].split('Dans cet article')[0]
    for sentence in re.split(r'[.!?]',section):
        if re.search('précaution|reprise|repris|pourrait|prévu|sauf|incertain|espère|individuel|collectif|groupe|doute|n’est pas',sentence,re.I):continue
        found=re.search(r'\b(restera en soins ces prochains jours|est forfait)\b',sentence,re.I)
        if not found:continue
        persons=re.split(r',| et |•| - ',sentence[:found.start()])
        if norm(name) not in [norm(p) for p in persons]:continue
        if len(name.split())<2:return
        return sentence.strip(),found[1]

def actor_profiles(flow,needs):
    for uid,n in needs.items():
        if n['field']!='actor':continue
        m,c,provider,name,shirt=json.loads(n['subject'])
        if provider!='FotMob' or len(name.split())<2:continue
        game=flow.db.execute('select * from matches where match_id=?',(m,)).fetchone()
        if not game or c not in (game['home_id'],game['away_id']) or game['match_state']!='COMPLETED':continue
        if not flow.scope.start<=game['local_date']<=flow.scope.end:continue
        identifiers=set()
        for ref,f in admitted(flow.db,m,flow.live.routes,flow.scope):
            if f['provider']!=provider or f['source']['url'] in flow.live.routes.network:continue
            side=int(c==game['away_id'])
            if str(f['ids'][side])!=str(c) or instant(f['kickoff'])!=instant(game['kickoff']):continue
            if str(f['comp'])!=str(game['competition_id']) or not score(f['score']) or score(f['score'])!=score(game['result']):continue
            rows=[r for r in f['sides'][side] if norm(r['name'])==norm(name)]
            if len(rows)!=1 or flow.live.routes.protected(f,rows[0]):continue
            native=str(rows[0].get('native') or '')
            if re.fullmatch('[1-9][0-9]{0,11}',native):identifiers.add(native)
        if len(identifiers)!=1:continue
        native=identifiers.pop()
        u='https://www.fotmob.com/players/'+native
        if any(x.rstrip('/')==u or x.startswith(u+'/') for x in flow.live.routes.network):continue
        yield u,'actor_profile','admitted_native',{uid}


def match_anchor(db,scope,routes,native,team,name):
    # Identity is local to one provider and side. A bench listing cannot
    # establish a nonappearance, minutes or a service interval.
    for raw, in db.execute("select subject from wl_gap where kind='actor' and reason='identity' and state='OPEN'"):
        m,c,src,n,shirt=json.loads(raw)
        if src!='FotMob' or str(c)!=team or norm(n)!=norm(name) or len(n.split())<2:continue
        g=db.execute("select * from matches where match_id=? and match_state='COMPLETED'",(m,)).fetchone()
        if not g or c not in (g['home_id'],g['away_id']) or not scope.start<=g['local_date']<=scope.end:continue
        i=int(c==g['away_id'])
        for uid,f in admitted(db,m,routes,scope):
            if f['provider']!=src or str(f['ids'][i])!=team or f['source']['url'] in routes.network:continue
            if instant(f['kickoff'])!=instant(g['kickoff']) or str(f['comp'])!=str(g['competition_id']):continue
            if not score(g['result']) or score(g['result'])!=score(f['score']):continue
            rows=[r for r in f['sides'][i] if str(r.get('native'))==native or norm(r['name'])==norm(name)]
            if len(rows)!=1 or routes.protected(f,rows[0]):continue
            if str(rows[0].get('native'))==native and norm(rows[0]['name'])==norm(name):
                return name,uid
