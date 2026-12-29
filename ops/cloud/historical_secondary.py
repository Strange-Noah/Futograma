"""Closed tournament draws and cross-provider squad checks for historical intake."""
from collections import Counter
from datetime import datetime
import hashlib
import json
import re
import unicodedata

from .historical_batch import unit_window
from .historical_scope_replay import check

# Provider names are bound to the competition, never inferred from a result.
CUPS = {'74': ('uefa.super_cup', 1), '247': ('eng.charity', 1),
        '207': ('fra.super_cup', 1), '139': ('esp.super_cup', 3)}
LEAGUES = {'47':'eng.1', '87':'esp.1', '54':'ger.1', '42':'uefa.champions',
           '78':'fifa.cwc', 'DFL_SUPERCUP':'ger.super_cup'}
BASE = 'https://site.api.espn.com/apis/site/v2/sports/soccer/'
NAMES = (('Bayern München','Bayern Munich'),('GNK Dinamo','Dinamo Zagreb'),
         ('Inter','Inter Milan','Internazionale'),('1. FSV Mainz 05','Mainz'),
         ('Olympique de Marseille','Marseille'),('AS Monaco','Monaco'),('CA Osasuna','Osasuna'))


def key(name):
    return ''.join(ch for ch in unicodedata.normalize('NFKD', name.casefold()) if ch.isalnum())


def team(label):
    token = key(re.sub(r'^(?:A?FC )| FC$| CF$', '', label))
    return next((key(g[0]) for g in NAMES if token in map(key, g)), token)


def response(ref, raw):
    check(hashlib.sha256(raw).hexdigest() == ref['sha256'] and ref['status'] == 200
          and ref['url'] == ref['final'], 'SECONDARY_CAPTURE')
    return json.loads(raw)


def game(comp):
    check(comp['status']['type']['completed'] is True and len(comp['competitors']) == 2,
          'SECONDARY_UNFINISHED')
    sides = {x['homeAway']:x for x in comp['competitors']}
    timestamp = datetime.fromisoformat(comp['date'])
    check(timestamp.tzinfo and set(sides) == {'home','away'}, 'SECONDARY_ORDER')
    ordered = [sides[s] for s in ('home','away')]
    ids = [str(s['team']['id']) for s in ordered]
    check(len(set(ids)) == 2 and all(x.isdigit() for x in ids), 'SECONDARY_TEAM')
    names = [team(x['team']['displayName']) for x in ordered]
    result = tuple(int(x['score']) for x in ordered)
    return timestamp, ids, names, result


def bind(match, item):
    stamp, _, names, score = item
    start = datetime.fromisoformat(match['kickoff'])
    info = json.loads(match['metadata_json'])
    check(match['match_state'] == 'COMPLETED' and start.tzinfo
          and abs((stamp-start).total_seconds()) <= 1800, 'SECONDARY_CLOCK')
    check([team(info[k+'_team']) for k in ('home','away')] == names, 'SECONDARY_OPPONENT')
    check(tuple(map(int, re.split('[-:]',match['result']))) == score, 'SECONDARY_SCORE')


def edition(native, year, ref, raw):
    slug, count = CUPS[str(native)]
    obj = response(ref, raw)
    endpoint = BASE + slug + '/scoreboard?dates='
    month = ref['url'].removeprefix(endpoint)
    check(ref['url'].startswith(endpoint) and re.fullmatch(r'\d{6}',month)
          and len(obj['leagues']) == 1 and obj['leagues'][0]['slug'] == slug, 'CUP_PROVIDER')
    events = sorted(obj['events'],key=lambda v:v['date'])
    check(len(events) == count == len({v['id'] for v in events}), 'CUP_DRAW_SIZE')
    games = []
    for e in events:
        check(e['season']['year'] == year and len(e['competitions']) == 1, 'CUP_SEASON')
        comp, = e['competitions']
        item = game(comp)
        check(item[0].strftime('%Y%m') == month and
              f'{year}-07-01' <= item[0].date().isoformat() < f'{year+1}-07-01'
              and e['id'] == comp['id'] and e['date'] == comp['date'], 'CUP_GAME_DATE')
        check(sum(x.get('winner') is True for x in comp['competitors']) == 1,'CUP_WINNER')
        games.append(item)
    if count == 3:
        winners = {str(s['team']['id']) for e in events[:2]
                   for s in e['competitions'][0]['competitors'] if s.get('winner')}
        check(len(set(games[0][1]+games[1][1]))==4 and winners==set(games[2][1])
              and games[1][0]<games[2][0], 'CUP_BRACKET')
    return games


def confirm_cup(db, row, native, season, ref, raw):
    year = int(row['unit'][:4])
    check(season == f'{year}-{year+1}', 'CUP_WINDOW')
    games = edition(native, year, ref, raw)
    w = unit_window(row)
    cid = row['club_id']
    name = team(db.execute('SELECT name FROM clubs WHERE club_id=?',(cid,)).fetchone()[0])
    # Bind the entire playing season before splitting it into half-seasons.
    rows = [dict(x) for x in db.execute("""SELECT * FROM matches WHERE competition_id=?
        AND ? IN (home_id,away_id) AND local_date>=? AND local_date<?""",
        (native,cid,f'{year}-07-01',f'{year+1}-07-01'))]
    expected = [a for a in games if name in a[2]]
    check(len(rows)==len(expected), 'CUP_COVERAGE')
    confirmed = []
    for item in expected:
        day = item[0].date().isoformat()
        matches = [r for r in rows if r['local_date']==day]
        check(len(matches)==1, 'CUP_DAY')
        match, = matches
        bind(match,item)
        check(match[['home_id','away_id'][item[2].index(name)]]==cid, 'CUP_SIDE')
        if w['start']<=day<w['end_exclusive']:
            confirmed.append(match['match_id'])
    return dict(competition=str(native),season=season,source=ref['sha256'],
                matches=confirmed,participant=bool(expected),total=len(games))


def panel(match, cid, ref, raw):
    data = response(ref,raw)
    league = LEAGUES[str(match['competition_id'])]
    head = data['header']
    check(head['league']['slug']==league and head['id'].isdigit() and
          ref['url']==BASE+league+'/summary?event='+head['id'], 'SECONDARY_LEAGUE')
    comp, = head['competitions']
    item = game(comp)
    bind(match,item)
    check(cid in (match['home_id'],match['away_id']) and comp['id']==head['id'],'SECONDARY_MATCH')
    side = 0 if match['home_id']==cid else 1
    squad, = [x for x in data['rosters'] if x['homeAway']==('home','away')[side]]
    check(str(squad['team']['id'])==item[1][side], 'SECONDARY_SIDE')
    rows = squad['roster']
    check(len(rows)>11 and sum(r['starter'] is True for r in rows)==11
          and len({r['athlete']['id'] for r in rows})==len(rows)
          and sum(r['subbedIn'] is True for r in rows)==sum(r['subbedOut'] is True for r in rows),
          'SECONDARY_ROSTER')
    for r in rows:
        check(all(type(r[x]) is bool for x in ('starter','subbedIn','subbedOut'))
              and not (r['starter'] and r['subbedIn']) and r['athlete']['id'].isdigit(),
              'SECONDARY_STATUS')
        if not (r['starter'] or r['subbedIn']):
            check(not r['subbedOut'] and not any(a.get('substitution') for a in r.get('plays',[])),
                  'SECONDARY_BENCH')
    return rows


def role(row):
    return 'STARTER' if row['starter'] else 'SUBSTITUTE_USED' if row['subbedIn'] else 'UNUSED_SUBSTITUTE'


def human(label):
    return tuple(sorted(key(t) for t in label.replace('-',' ').split() if key(t)))


def counterpart(rows, labels, shirt='', *, existing=False):
    def same(x):
        names = [x['athlete'].get(s) for s in ('displayName','fullName','shortName')]
        return any(human(a)==human(b) for a in labels if a for b in names if b)
    hits = [r for r in rows if same(r)]
    if not hits and existing:
        # Reconcile an existing complete name against a first/last rendering.
        hits = [r for r in rows if any(len(name.split())>=3 and
                human(name.split()[0]+' '+name.split()[-1]) == human(r['athlete']['displayName'])
                for name in labels if name)]
    if len(hits)>1 and shirt:
        hits = [r for r in hits if str(r.get('jersey'))==str(shirt)]
    check(len(hits)==1,'SECONDARY_AMBIGUOUS_PERSON')
    return hits[0]


def witnesses(db, cid, pairs):
    """Crosswalk a native ID only from another dated squad with the same club and role."""
    links = {}
    for mid, ref, raw in pairs:
        match = dict(db.execute('SELECT * FROM matches WHERE match_id=?',(mid,)).fetchone())
        rows = panel(match,cid,ref,raw)
        old = list(db.execute("""SELECT s.player_id,s.source_name,p.display_name,s.shirt_number,
            m.participation_status FROM squad_observations s JOIN players p USING(player_id)
            JOIN player_match_minutes m USING(player_id,club_id,match_id)
            WHERE match_id=? AND club_id=?""",(mid,cid)))
        for pid,label,canonical,number,status in old:
            labels = [label,canonical]
            if len(canonical.split())==2 and '-' in canonical.split()[1]:
                labels.append(canonical.split()[0]+' '+canonical.split()[1].split('-')[-1])
            try:
                hit = counterpart(rows,labels,number)
            except ValueError:
                continue
            if role(hit)!=status or (number and hit.get('jersey')!=str(number)):
                continue
            native = hit['athlete']['id']
            links.setdefault(native,{}).setdefault(pid,[]).append(
                [mid,match['local_date'],ref['sha256'],hit.get('jersey')])
    return links


def native_person(db,cid,match,entry,hit,ref,links):
    from squad_pipeline.source_player_registration import register_verified_entity
    native = hit['athlete']['id']
    label = hit['athlete']['displayName']
    check(human(label)==human(entry['name']) and role(hit)=='UNUSED_SUBSTITUTE'
          and (not entry['shirt'] or str(entry['shirt'])==hit.get('jersey')), 'SECONDARY_BENCH_NAME')
    known = {a[0] for a in db.execute("""SELECT player_id FROM verified_identity_links
        WHERE provider='ESPN' AND provider_player_id=?""",(native,))}
    anchors = {pid:[x for x in items if x[1]!=match['local_date'] and x[0]!=match['match_id']
                                      and x[3]==hit.get('jersey')]
               for pid,items in links.get(native,{}).items()}
    candidates = known | {pid for pid,items in anchors.items() if items}
    check(len(candidates)<=1,'SECONDARY_ID_CONFLICT')
    if candidates:
        pid, = candidates
        check(not db.execute("""SELECT 1 FROM verified_identity_links WHERE player_id=?
            AND provider='ESPN' AND provider_player_id!=?""",(pid,native)).fetchone(),'SECONDARY_LINK_CONFLICT')
        return pid,anchors.get(pid,[])
    pid = register_verified_entity(db,cid,dict(name=label),ref,'ESPN',native,'ESPN:'+native)
    return pid,[]


def cross_check(db,cid,match,source,ref,raw,links):
    """Verify the pre-existing roles; supplement only explicit unused substitutions."""
    from .historical_scope_replay import store_unused
    from copy import deepcopy
    source = deepcopy(source)
    mid = match['match_id']
    check(db.in_transaction and source['match']==mid and not source['issues'],'SECONDARY_INPUT')
    secondary = panel(match,cid,ref,raw)
    existing = {str(p):(name,label,number,status,n) for p,name,label,number,status,n in db.execute(
        """SELECT s.player_id,p.display_name,s.source_name,s.shirt_number,m.participation_status,m.minutes
        FROM squad_observations s JOIN players p USING(player_id) JOIN player_match_minutes m
        USING(club_id,match_id,player_id) WHERE s.club_id=? AND s.match_id=?""",(cid,mid))}
    cited = {r['id'] for r in source['rows'] if r['id']}
    if source['partial']:
        for pid,(name,label,number,status,n) in existing.items():
            if pid in cited:
                continue
            check(status=='UNUSED_SUBSTITUTE' and n==0,'SECONDARY_PARTIAL_PLAYED')
            source['rows'].append(dict(id=pid,name=name,shirt=number,role='bench',status=status,minutes=n))
    check(len(source['rows'])==len(secondary),'SECONDARY_HEADCOUNT')
    seen = set()
    additions = []
    abbreviated = []
    for pos,r in enumerate(source['rows']):
        prev = existing.get(r['id'])
        labels = [r['name']]
        if prev:
            labels.extend(prev[:2])
        try:
            hit = counterpart(secondary,labels,r['shirt'],existing=bool(prev))
        except ValueError:
            # One residual abbreviation may confirm an existing record in a
            # bijective lineup. Never use this route to create a player.
            if not prev or not r['shirt'] or abbreviated:
                raise
            candidates = [a for a in secondary if a.get('jersey')==str(r['shirt'])
                          and role(a)==prev[3] and set(human(a['athlete']['displayName']))
                          & set(human(r['name']))]
            check(len(candidates)==1,'SECONDARY_REMAINDER')
            hit, = candidates
            abbreviated.append([r['id'],r['shirt'],hit['athlete']['id']])
        native = hit['athlete']['id']
        check(native not in seen,'SECONDARY_DUPLICATE')
        seen.add(native)
        status = role(hit)
        check((r['role']=='starters')==(status=='STARTER') and
              r['status'] in (None,status) and (not prev or prev[3]==status),'SECONDARY_APPEARANCE')
        if status!='UNUSED_SUBSTITUTE':
            check(prev and prev[4] is not None,'SECONDARY_MISSING_MINUTES')
            if not source['timed']:
                changes = [int(p['clock']['displayValue'].split("'")[0]) for p in hit.get('plays',[]) if p.get('substitution')]
                check(len(changes)==int(hit['subbedIn'])+int(hit['subbedOut']),'SECONDARY_TIMELINE')
                length = 120 if json.loads(raw)['header']['competitions'][0]['status']['type']['name']=='STATUS_FINAL_AET' else 90
                start = min(changes[0],length) if hit['subbedIn'] else 0
                end = min(changes[-1],length) if hit['subbedOut'] else length
                check(end>=start and abs(end-start-prev[4])<=5,'SECONDARY_MINUTES')
            continue
        check(not prev or prev[4]==0,'SECONDARY_NONZERO')
        if prev:
            continue
        bridges=[]
        if not r['id']:
            pid,bridges = native_person(db,cid,match,r,hit,ref,links)
            r['id']=str(pid)
        else:
            check(r.get('basis')=='CLUB_ALIAS_SHIRT' and r.get('witness') and
                  str(hit.get('jersey'))==str(r['shirt']),'SECONDARY_PRIOR_ID')
        witness = dict(primary=source['sha256'],position=pos,secondary=ref['sha256'],
                       native=native,anchors=bridges,original=r.get('witness'))
        r.update(basis='CROSS_PROVIDER_BENCH',witness=witness,status=status,minutes=0)
        proof = dict(ref,provider='ESPN',acquired_at=ref['observed'],player=r['name'],
                     witness=witness,shirt=r['shirt'],index=secondary.index(hit))
        store_unused(db,cid,match,r,pos,proof)
        additions.append([mid,r['id'],native,ref['sha256']])
    check(len({r['id'] for r in source['rows']})==len(secondary),'SECONDARY_COLLISION')
    source.update(partial=False,secondary=ref['sha256'],primary_partial=source['partial'],residual=abbreviated)
    return source,additions


def verified_minutes(row, duration):
    """Compute minutes independently of the stored value; preserve stoppage-time entry."""
    status=role(row)
    check(duration in (90,120),'SECONDARY_DURATION')
    changes=[]
    for event in row.get('plays',[]):
        check(not event.get('redCard'),'SECONDARY_DISMISSAL')
        if event.get('substitution'):
            match=re.fullmatch(r"(\d+)'(?:\+\d+')?",event['clock']['displayValue'])
            check(match and int(match[1])<=duration,'SECONDARY_CLOCK')
            changes.append(int(match[1]))
    check(len(changes)==int(row['subbedIn'])+int(row['subbedOut'])
          and changes==sorted(changes),'SECONDARY_TIMELINE')
    if status=='UNUSED_SUBSTITUTE':
        return 0
    return (changes[-1] if row['subbedOut'] else duration)-(changes[0] if row['subbedIn'] else 0)


def senior_label(display,entry):
    """A country abbreviation on a national match may clarify a short rendering.
    Do not change club names or link provider identities from this comparison.
    """
    from .historical_workload.identity import team as national
    name=national(entry['displayName'])
    return (name==display or
            (display,name,entry.get('abbreviation'))==('chinapr','china','CHN'))


def national_panels(db,mid,ref,raw):
    from .historical_workload.identity import team as national
    row=db.execute("""SELECT home_team_key,away_team_key,kickoff_utc,score,duration_minutes,match_state
        FROM international_matches WHERE match_id=?""",(mid,)).fetchone()
    check(row and row[5] in ('COMPLETED','FINISHED'),'NATIONAL_FIXTURE')
    names=[]
    for team_id in row[:2]:
        entry=db.execute("""SELECT display_name FROM football_teams WHERE team_key=?
             AND level='SENIOR' AND team_type='NATIONAL'""",(team_id,)).fetchone()
        check(entry,'NATIONAL_TEAM')
        names.append(national(entry[0]))
    return national_ledger(row,names,ref,raw),row[4]


def national_ledger(row,names,ref,raw):
    """Check ordered team panels independently of any duration assumption."""
    data=response(ref,raw)
    head=data['header']
    league=head['league']['slug']
    check(league in {'uefa.nations','uefa.euro','fifa.friendly','fifa.world','fifa.worldq.afc',
          'fifa.worldq.uefa','fifa.worldq.conmebol','fifa.worldq.caf','conmebol.america','caf.nations_qual'}
          and head['id'].isdigit() and ref['url']==BASE+league+'/summary?event='+head['id'],'NATIONAL_URL')
    comp,=head['competitions']
    stamp,ids,_,score=game(comp)
    ordered=sorted(comp['competitors'],key=lambda x:x['homeAway']!='home')
    check(comp['id']==head['id'] and
          abs((stamp-datetime.fromisoformat(row[2])).total_seconds())<=1800 and
          len(ordered)==2 and len(set(names))==2 and
          all(senior_label(expected,a['team']) for expected,a in zip(names,ordered)) and
          tuple(map(int,re.split('[-:]',row[3])))==score,'NATIONAL_FIXTURE_BINDING')
    result={}
    for i,key_ in enumerate(row[:2]):
        side,=[s for s in data['rosters'] if s['homeAway']==('home','away')[i]]
        check(str(side['team']['id'])==ids[i], 'NATIONAL_SIDE')
        side_rows=side['roster']
        check(len(side_rows)>=16 and sum(r['starter'] is True for r in side_rows)==11 and
              len({r['athlete']['id']for r in side_rows})==len(side_rows) and
              sum(r['subbedIn']for r in side_rows)==sum(r['subbedOut']for r in side_rows)
              and any(role(r)=='UNUSED_SUBSTITUTE' for r in side_rows),'NATIONAL_INCOMPLETE_SIDE')
        for r in side_rows:
            check(r['athlete']['id'].isdigit() and all(type(r[x]) is bool for x in
                  ('subbedIn','subbedOut','starter')) and not (r['starter'] and r['subbedIn'])
                  and (r['starter'] or r['subbedIn'] or not r['subbedOut']),'NATIONAL_LEDGER')
        result[key_]=side_rows
    return result


def corroborate(db,mid,pid,ref,raw):
    """Append corroboration only when the old observation and the new report agree."""
    from squad_pipeline.international_store import evidence,encoded
    old=db.execute("""SELECT a.represented_team_key,a.participation_status,a.minutes,p.display_name
              FROM international_appearances a JOIN players p USING(player_id)
              WHERE a.match_id=? AND a.player_id=?""",(mid,pid)).fetchone()
    check(db.in_transaction and old and old[2] is not None,'UNVERIFIED_PREIMAGE')
    own,status,minutes,label=old
    panels,length=national_panels(db,mid,ref,raw)
    hit=counterpart(panels[own],[label],existing=True)
    check(len(human(label))>=2 and role(hit)==status,'SECONDARY_IDENTITY')
    check(not db.execute("""SELECT 1 FROM international_appearances a JOIN players p USING(player_id)
        WHERE a.match_id=? AND a.player_id!=? AND p.display_name=?""",(mid,pid,label)).fetchone(),
        'SECONDARY_DUPLICATE_NAME')
    value=verified_minutes(hit,length)
    check((value==minutes==0 and status=='UNUSED_SUBSTITUTE') or
          (value>0 and minutes>0 and abs(minutes-value)<=5),'SECONDARY_MINUTES')
    proof=dict(url=ref['url'],sha256=ref['sha256'],acquired_at=ref['observed'],provider='ESPN',
               json_path='rosters/'+own+'/'+hit['athlete']['id'],provider_player_id=hit['athlete']['id'])
    scope='SECOND_PROVIDER_ROSTER_AND_SUBSTITUTIONS'
    eid=evidence(db,proof,scope,'RAW_RESPONSE_VERIFIED')
    claim=encoded(dict(match_id=mid,player_id=pid,represented_team_key=own,participation_status=status,
                     minutes=value,evidence_scope=scope))
    db.execute('INSERT OR IGNORE INTO international_fact_evidence VALUES(?,?,?,?,?,?,?)',
               (mid,pid,eid,'lineup_and_minutes',claim,1,'RAW_RESPONSE_VERIFIED'))
    check(db.execute("""SELECT 1 FROM international_fact_evidence WHERE match_id=? AND
          player_id=? AND evidence_id=? AND accepted=1 AND claim_json=?""",
          (mid,pid,eid,claim)).fetchone(),'SECONDARY_CLAIM')
    return eid


def compatible_listings(key, prior, label):
    """A unique candidate can corroborate a bound listing, never create it."""
    pid,team,mid,day=key
    related=[r for r in prior if str(pid) in {str(r.get('player')),*map(str,r.get('candidates') or [])}]
    def passive(row):
        return (row.get('role') in ('DID_NOT_PLAY','LISTED') and row.get('minutes') in (None,0)
                and not row.get('events') and not str(row.get('outcome','')).startswith(('CONFLICT','REVIEW')))
    if not all(map(passive,related)):
        return None
    bound=[r for r in related if str(r.get('player'))==str(pid)]
    for row in related:
        if row in bound:
            continue
        if (row.get('player') is not None or row.get('unambiguous') is not True
                or list(map(str,row.get('candidates',[])))!=[str(pid)]
                or len(human(label))<2 or human(row.get('name') or '')!=human(label)
                or (row.get('team'),row.get('match'),row.get('day'))!=(team,mid,day)
                or not any((r.get('team'),r.get('match'),r.get('day'))==(team,mid,day)
                           and r.get('source') and row.get('source') and r['source']!=row['source']
                           and r.get('role')==row.get('role') and human(r.get('name') or '')==human(label)
                           and r.get('sha256') and row.get('sha256') and r['sha256']!=row['sha256']
                           for r in bound)):
            return None
    return related


def verified_spellings(db,pid,label):
    """Retain exact dual spellings only when the linked source has a unique owner."""
    names={label}
    if len(human(label))<2 or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='verified_identity_links'").fetchone():
        return names
    for native,record in db.execute("""SELECT provider_player_id,evidence_json FROM verified_identity_links
            WHERE player_id=? AND provider='UEFA'""",(pid,)):
        source=json.loads(record or '{}').get('source_record',{})
        if (source.get('provider_ids',{}).get('UEFA')!=str(native) or not str(native).isdigit()
                or {p for p, in db.execute("""SELECT player_id FROM verified_identity_links
                    WHERE provider='UEFA' AND provider_player_id=?""",(native,))}!={pid}):
            continue
        for name in source.get('names',()):
            if (len(name.split())==len(label.split())==2 and name.split()[1]==label.split()[1]
                    and name.split()[0][:-1]==label.split()[0][:-1]
                    and name.split()[0].endswith('ei') and label.split()[0].endswith('ey')
                    and not db.execute('SELECT 1 FROM players WHERE display_name=? AND player_id<>?',
                                       (name,pid)).fetchone()):
                names.add(name)
    return names


class NationalReview:
    """Look for a call-up on a closed team sheet. Never generate a negative appearance."""
    def __init__(self,db,refs,withdrawn):
        from collections import defaultdict
        from .historical_batch import local_path
        self.owners=defaultdict(set)
        self.witness=defaultdict(dict)
        self.sides={}
        self.labels={}
        self.db=db
        self.manifest={}
        for mid,ref in sorted(refs.items()):
            if ref['sha256'] in withdrawn:
                continue
            raw=local_path(ref['path']).read_bytes()
            check(hashlib.sha256(raw).hexdigest()==ref['sha256'],'SECONDARY_DIGEST')
            try:
                sides,_=national_panels(db,mid,ref,raw)
            except (ValueError,TypeError,KeyError,IndexError):
                continue
            day,=db.execute('SELECT madrid_date FROM international_matches WHERE match_id=?',(mid,)).fetchone()
            self.manifest[mid]=[ref['sha256'],day]
            for own,side in sides.items():
                self.sides[mid,own]=side
            for pid,own,status,label in db.execute("""SELECT a.player_id,a.represented_team_key,
                  a.participation_status,p.display_name FROM international_appearances a JOIN players p
                  USING(player_id) WHERE match_id=?""",(mid,)):
                if own not in sides or not label:
                    continue
                try:
                    hit=counterpart(sides[own],verified_spellings(db,pid,label),existing=True)
                except ValueError:
                    continue
                if role(hit)!=status:
                    continue
                native=hit['athlete']['id']
                self.owners[native].add(pid)
                self.witness[pid,own][mid]=native
                self.labels[pid]=label

    def investigate(self,key,prior):
        pid,own,mid,day=key
        side=self.sides.get((mid,own))
        if not side or self.manifest[mid][1]!=day:
            return None
        matches=self.witness[pid,own]
        natives=set(matches.values())
        if len(natives)!=1:
            return None
        native,=natives
        if self.owners[native]!={pid}:
            return None
        dates={self.manifest[m][1] for m in matches if m!=mid and self.manifest[m][1]!=day}
        if not dates or (len(human(self.labels[pid]))<2 and len(dates)<2):
            return None
        hits=[a for a in side if a['athlete']['id']==native]
        linked=compatible_listings(key,prior,self.labels[pid])
        if linked is None or (not hits and any(r['role']=='LISTED' for r in linked)):
            return None
        if hits:
            if role(hits[0])!='UNUSED_SUBSTITUTE':
                return None
            status='VERIFIED_LISTING_AND_SUBSTITUTIONS'
        else:
            labels={human(n) for n in verified_spellings(self.db,pid,self.labels[pid])}
            if any(human(row['athlete'][name]) in labels
                   for row in side for name in ('displayName','fullName','shortName')
                   if row['athlete'].get(name)):
                return None
            status='VERIFIED_SHEET_NOT_LISTED'
        return [key,status,self.manifest[mid][0],native,
                sorted([m,*self.manifest[m]] for m in matches if self.manifest[m][1]!=day)]


def reconcile_preview(db,mid,pid,ref,raw,preview,article):
    """Resolve a single schedule-only clock discrepancy before replaying the full roster."""
    from datetime import timedelta
    from . import historical_national as nt
    from .historical_workload import facts
    from squad_pipeline.international_store import evidence, encoded
    from urllib.parse import urlsplit
    row=db.execute("""SELECT m.kickoff_utc,m.madrid_date,m.metadata_json,h.display_name,a.display_name,
                  i.represented_team_key,i.participation_status,i.minutes,p.display_name
                  FROM international_matches m JOIN football_teams h ON h.team_key=m.home_team_key
                  JOIN football_teams a ON a.team_key=m.away_team_key JOIN international_appearances i USING(match_id)
                  JOIN players p ON p.player_id=i.player_id WHERE m.match_id=? AND i.player_id=?""",(mid,pid)).fetchone()
    check(db.in_transaction and row and row[6]=='STARTER' and row[7] is None,'PREVIEW_TARGET')
    stored=json.loads(row[2])
    check(stored.get('source',{}).get('provider')=='11v11' and 'clock_review' not in stored,'PREVIEW_ORIGIN')
    head=response(ref,raw)
    comp,=head['header']['competitions']
    stamp,_,_,_=game(comp)
    day=nt.madrid(stamp.isoformat())
    original=datetime.fromisoformat(row[0])
    check(day==row[1] and stamp.date()==original.date() and abs(stamp-original)==timedelta(hours=1)
          and comp['status']['type']['name']=='STATUS_FULL_TIME','PREVIEW_CLOCK')
    link=urlsplit(preview['url'])
    check(preview['status']==200 and link.scheme=='https' and link.hostname=='wiwsport.com'
          and preview['url']==preview['final'] and hashlib.sha256(article).hexdigest()==preview['sha256']
          and link.path.startswith((stamp-timedelta(days=1)).strftime('/%Y/%m/%d/')),'PREVIEW_SOURCE')
    text=nt.flatten(article)
    venue=head['gameInfo']['venue']['fullName']
    month='janvier février mars avril mai juin juillet août septembre octobre novembre décembre'.split()[stamp.month-1]
    clock=f'{stamp.day} {month} à {stamp.hour}h GMT Lieu : {venue},'
    check(stamp.minute==stamp.second==0 and text.split(' : ',1)[0].count(' - ')==1
          and [key(t) for t in text.split(' : ',1)[0].split(' - ')]==[key(t) for t in row[3:5]]
          and text.casefold().count(clock.casefold())==1,'PREVIEW_VENUE')
    def amend():
        reviewed=dict(provider='Wiwsport',url=preview['url'],sha256=preview['sha256'],
                      location='Date et heure',acquired_at=preview['observed'])
        token=evidence(db,reviewed,'MATCH_PREVIEW_CLOCK','RAW_RESPONSE_VERIFIED')
        stored['clock_review']=dict(previous=row[0],preview=token,official_day=day,report=ref['sha256'])
        check(db.execute("""UPDATE international_matches SET kickoff_utc=?,metadata_json=?
            WHERE match_id=? AND kickoff_utc=? AND madrid_date=?""",
            (stamp.isoformat(),encoded(stored),mid,row[0],day)).rowcount==1,'PREVIEW_STALE')
        panel,length=national_panels(db,mid,ref,raw)
        hit=counterpart(panel[row[5]],[row[8]],existing=True)
        check(role(hit)==row[6] and len(human(row[8]))>=2 and length==90,'PREVIEW_ROLE')
        minutes=verified_minutes(hit,length)
        proof=dict(provider='ESPN',url=ref['url'],sha256=ref['sha256'],acquired_at=ref['observed'],
                   provider_match_id=comp['id'],player_key='ESPN:'+hit['athlete']['id'],
                   location='rosters/'+hit['athlete']['id'],label=hit['athlete']['displayName'],
                   preview=token,events=hit.get('plays',[]))
        check(facts.promote(db,mid,pid,row[5],day,row[6],minutes,proof)=='FILL','PREVIEW_FILL')
        return dict(match=mid,day=day,clock=stored['clock_review'],player=pid,minutes=minutes,source=ref['sha256'])
    return facts.atomic(db,amend)
