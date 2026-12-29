"""Join typed league commentary to an ordered side by person, never by event order."""
from collections import defaultdict
import re

from squad_pipeline.live_parse import canon,field_conflict
from squad_pipeline.six_club_validation import CLUBS
from .historical_uefa_sheet import normalized,require,timeline


def league_sheet(data,side,club):
    team=data['match'][side+'_team']
    require(canon(team['slug'].replace('-',' '))==CLUBS[club][1] or
            canon(team['nickname'])==CLUBS[club][1],'LEAGUE_SIDE')
    group=data['data']['lineups'][side]
    people=[dict(name=p['person']['name'],alias=p['person']['nickname'],shirt=p['shirt_number'],
                 role=role) for key,role in [('starts','starters'),('subs','bench')] for p in group[key]]
    require(sum(p['role']=='starters' for p in people)==11 and len(people)>11,'LEAGUE_SQUAD')
    try:
        return resolve(people,data['data']['comments'],data['data']['stats'][side]['subs_made'],
                       {team['name'],team['nickname'],team['nickname'].removeprefix('FC ')})
    except (ValueError,KeyError,TypeError) as exc:
        return [dict(p,roster_only=True,issue=str(exc)) for p in people]


def resolve(people,comments,expected,labels):
    roster={str(i):p for i,p in enumerate(people)}
    aliases=defaultdict(set)
    for key,p in roster.items():
        for n in (p['name'],p.get('alias')):
            if n:
                aliases[normalized(n)].add(key)

    def person(label):
        hits=aliases.get(normalized(label),set())
        require(len(hits)==1,'PERSON_AMBIGUOUS')
        return next(iter(hits))

    swaps,cards,actions=[],[],defaultdict(list)
    for event in comments:
        text=event['content'].strip()
        minute=event.get('time')
        sub=(re.fullmatch(r'Substitution, (.+?)\. (.+?) replaces (.+?)(?: because of an injury)?\.',text)
             or re.fullmatch(r'Cambio en (.+?), entra al campo (.+?) sustituyendo a (.+?)(?: debido a una lesión)?\.',text))
        if sub and sub[1] in labels:
            require(type(minute)==int and 0<minute<=90,'SUB_TIME')
            swaps.append({'in':person(sub[2]),'out':person(sub[3]),'minute':minute})
            continue
        card=re.match(r'(Second yellow card to )?([^()]+) \(([^()]+)\)(.*)',text)
        if card and card[3] in labels and (card[1] or 'shown the red card' in card[4]):
            cards.append(dict(player=person(card[2]),minute=minute))
            continue
        # A shot/foul is evidence even if the substitution count balances.
        action=re.match(r'(?:Attempt (?:blocked|saved|missed)\. |Foul by |Falta de )([^()]+) \(([^()]+)\)',text)
        if action and action[2] in labels and type(minute)==int:
            actions[person(action[1])].append(('shot' if text.startswith('Attempt') else 'foul-committed',
                                                dict(base=minute)))
    require(type(expected)==int and expected==len(swaps),'SUB_COUNT')
    # Feeds run newest first. Reversing also respects a substitute taken off at the same minute.
    swaps.reverse()
    ledger=timeline(roster,swaps,90,cards)
    starts={s['in']:dict(base=s['minute']) for s in swaps}
    ends={s['out']:dict(base=s['minute']) for s in swaps}
    ends.update({c['player']:dict(base=c['minute']) for c in cards})
    for key,p in ledger.items():
        reason=field_conflict(p['role']=='bench',starts.get(key),ends.get(key),actions[key])
        require(not reason,reason)
    return [dict(p,derived_minutes=p['minutes'],entry=starts.get(k),exit=ends.get(k),
                 actions=actions[k]) for k,p in ledger.items()]
