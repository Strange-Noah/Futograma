"""Prove external service only on the requested day. Never fill a hiatus."""
from datetime import date,timedelta
import re,json
from . import membership,dump
from .bounded import require
from .documents import inter_stamp
from .sources import article,norm


def released(raw,team,name,end):
    text=article(raw)
    if date.fromisoformat(end).strftime("contracts expire on %d %B %Y") not in text:return False
    first,_,last=name.rpartition(' ')
    if not first:return False
    hits=[]
    for block in raw.split('<h5>')[1:]:
        title,_,body=block.partition('</h5>')
        if norm(article(title))!=norm(team):continue
        for part in body.split('<h6>')[1:]:
            heading,_,names=part.partition('</h6>')
            if article(heading)!='Free transfers':continue
            hits.extend(norm(article(x)) for x in re.split(r'<br\s*/?>|</p>',names))
    return hits.count(norm(last+', '+first))==1


def documents(flow,prefix,after):
    for u,(r,b) in flow.bodies.items():
        if u.startswith(prefix) and r['url']==u and after<=r['acquired_at'][:10]<=flow.scope.end:
            yield r,b


def parent_club(flow,data,entry,move,day,stop):
    src=move['fromClubId']
    require(src>0 and src not in flow.clubs and norm(move['fromClub'])==norm(entry['team']),'prior_team')
    require(stop<=move['transferDate']<=(date.fromisoformat(stop)+timedelta(days=1)).isoformat()
            and day<stop and day<move['transferDate'],'boundary')
    name=data['name']
    birth=date.fromisoformat(data['birthDate']['utcTime'][:10])
    def french(d):
        months='- janv févr mars avr mai juin juil août sept oct nov déc'.split()
        return fr'{d.day} {months[d.month]}\.? {d.year}'
    for r,b in documents(flow,'https://www.psg.fr/joueurs/',move['transferDate']):
        text=article(b)
        if not re.search('Nom complet '+re.escape(name)+' Date de naissance '+french(birth)+r'.{1,140}Au club depuis le '+french(date.fromisoformat(stop)),text):continue
        if 'AS '+entry['team'] not in text or 'premier contrat professionnel' not in text:continue
        return dict(kind='previous_club',source=r,birth=str(birth),effective=stop)
    raise ValueError('prior_card')


def free_transfer(flow,data,prior,move,end,stop):
    name=data['name']
    require(move['fromClub']=='Free agent' and move['fromClubId']==2
            and move['fee']['localizedFeeText']=='transfer_type_free_transfer'
            and stop==move['transferDate'] and flow.clubs[prior['teamId']]['canonical_slug']=='manchestercity'
            and prior['team']=='Manchester City','free_transition')
    release=[r for r,b in documents(flow,'https://www.premierleague.com/en/news/',end)
             if 'released-lists' in r['url'] and released(b,prior['team'],name,end)]
    departure=[r for r,b in documents(flow,'https://www.mancity.com/news/mens/',stop)
               if name+' has joined Inter Milan after departing Manchester City' in article(b)
               and 'after the conclusion of his contract' in article(b)
               and date.fromisoformat(stop).strftime('%d %b %Y') in article(b)]
    signed=[r for r,b in documents(flow,'https://www.inter.it/en/news/',stop)
            if name+' joins Inter' in article(b) and inter_stamp(article(b))==stop
            and 'has signed a contract with the Nerazzurri' in article(b)]
    require(release and departure and signed,'release_or_signing')
    return dict(kind='free_agent',release=release[0],departure=departure[0],signed=signed[0])


def outside(flow,p,c,mid,day,profile):
    data,proof=profile
    require(flow.scope.start<=day<=flow.scope.end and membership.classify(flow.db,p,day)[0]=='insufficient','scope')
    hist=data['careerHistory']['careerItems']['senior']['teamEntries']
    def start(t):return t['startDate'][:10]
    def end(t):return (t.get('endDate') or '9999')[:10]
    arrivals=[x for x in hist if x['teamId']==c and start(x)>day]
    require(len(arrivals)==1,'arrival')
    stop=start(arrivals[0])
    moves=[x for x in data['transfers'] if not x.get('isRumour') and x['toClubId']==c and x['transferDate']>=day]
    require(len(moves)==1,'movement')
    move=moves[0]
    require(move.get('playerId',data['id'])==data['id'] and move.get('onLoan') is False
            and not move.get('hasUncertainData') and move['transferDate']<=proof['acquired'][:10]<=flow.scope.end,'transfer')
    active=[x for x in hist if start(x)<=day<end(x)]
    slug=flow.clubs[c]['canonical_slug']
    if slug=='parissaintgermain':
        team=move['fromClubId']
        prior,=[x for x in active if x['teamId']==team]
        require(end(prior)==stop and all(end(x)==stop and (x==prior or
                (x['teamId']==-1 and norm(x['team'])==norm('AS '+prior['team']+' FC II'))) for x in active),'reserve_conflict')
        bound=day
        statement=parent_club(flow,data,prior,move,day,stop)
    elif slug=='inter':
        require(not active,'occupied')
        prior=max((x for x in hist if end(x)<day),key=end)
        bound=end(prior)
        statement=free_transfer(flow,data,prior,move,bound,stop)
        team=move['fromClubId']  # provider's free-agent marker, never a managed club
    else:return False
    require(all(x['participantId']==data['id'] and x['teamGender']=='male' and x['hasUncertainData'] is False
                for x in [prior,*active,*arrivals]),'uncertain_history')
    require(all(x in active or x==prior or x==arrivals[0] or end(x)<bound or start(x)>move['transferDate']
                for x in hist),'competing_spell')
    require(not any(x!=move and not x.get('isRumour') and bound<=x['transferDate']<=move['transferDate']
                    for x in data['transfers']),'competing_move')
    anchor=flow.db.execute("""select event_id from club_management_events where club_id=? and player_id=?
        and status='FIRST_TEAM' and verification_status='VERIFIED' and coalesce(effective_from,observed_on)>=?
        and observed_on<=? order by observed_on,event_id limit 1""",(c,p,stop,flow.scope.end)).fetchone()
    require(anchor,'anchor')
    statement.update(match=mid,profile=proof,prior=prior,active=active,arrival=arrivals[0],transfer=move,anchor=anchor[0])
    flow.db.execute("INSERT INTO wl_external_service VALUES(?,?,?,?,?)",
                    (p,team,day,(date.fromisoformat(day)+timedelta(days=1)).isoformat(),dump(statement)))
    require(membership.classify(flow.db,p,day)[0]=='outside','conflict')
    return True


def association_day(flow,c,p,day,side,profile):
    """A dated association history can corroborate service, not contract terms."""
    data,proof=profile
    club=flow.clubs[c]['name']
    birth=date.fromisoformat(data['birthDate']['utcTime'][:10]).isoformat()
    hist=data['careerHistory']['careerItems']['senior']['teamEntries']
    active=[x for x in hist if x['startDate'][:10]<=day<(x.get('endDate') or '9999')[:10]]
    require(len(active)==1 and active[0]['teamId']==c and active[0]['team']==club
            and active[0]['participantId']==data['id'] and active[0]['hasUncertainData'] is False
            and active[0]['teamGender']=='male','association_conflict')
    previous=(date.fromisoformat(day)-timedelta(days=1)).isoformat()
    old=[x for x in hist if (x.get('endDate') or '')[:10]==previous]
    require(len(old)==1 and old[0]['teamId']==c and old[0]['participantId']==data['id']
            and old[0]['hasUncertainData'] is False and old[0]['teamGender']=='male'
            and old[0]['transferType']['localizationKey']=='on_loan'
            and active[0]['startDate'][:10]==day,'loan_boundary')
    start=old[0]['startDate'][:10]
    moves=sorted([x for x in data['transfers'] if not x.get('isRumour') and start<=x['transferDate']<=proof['acquired'][:10]],
                 key=lambda x:x['transferDate'])
    require(len(moves)==2 and moves[0]['transferDate']==start and moves[0]['onLoan'] is True
            and moves[1]['onLoan'] is False and day<moves[1]['transferDate']
            and moves[0]['fromClubId']==moves[1]['fromClubId'] and all(x['toClubId']==c
            and x.get('playerId',data['id'])==data['id'] and not x.get('hasUncertainData') for x in moves),'loan_history')
    names={}
    for eid,raw in flow.db.execute("""select event_id,source_json from club_management_events where player_id=? and club_id=?
        and status='FIRST_TEAM' and verification_status='VERIFIED' and observed_on between ? and ? order by observed_on,event_id""",
        (p,c,moves[1]['transferDate'],flow.scope.end)):
        for item in json.loads(raw):
            if item.get('authority')=='OFFICIAL':
                for name in item.get('names',[]):names.setdefault(name,eid)
    matches=[]
    for r,b in documents(flow,'https://datencenter.dfb.de/en/data-center/people/',moves[1]['transferDate']):
        if not re.fullmatch(r'https://datencenter\.dfb\.de/en/data-center/people/\d+/player',r['url']):continue
        text=article(b)
        who=re.search(r'Personal information Name: (.+?) Date of birth: (\S+) Nation: (.+?) Current club: ',text)
        if not who or who[2]!=birth or who[1] not in names or norm(who[3])!=norm(side):continue
        table=text.partition('Club history for German teams')[2].partition('Performance data')[0]
        rows=re.findall(re.escape(club)+r' \d+ (\d{4}-\d\d-\d\d) (\d{4}-\d\d-\d\d)',table)
        if len(rows)!=1 or rows[0][0]!=start or rows[0][1]<=moves[1]['transferDate']:continue
        matches.append(dict(source=r,association=who[1],birth=birth,club=club,service=rows[0],anchor=names[who[1]]))
    require(len(matches)==1,'association_day')
    return [matches[0],dict(source=proof,entries=[old[0],active[0]],moves=moves)]
