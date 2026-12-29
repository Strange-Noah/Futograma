"""Replay complete senior calendars against their own dated squad reports.

A search is an investigation. It cannot generate an absence, a zero, a new
identity, a call-up, a management interval or a change to a canonical fixture.
"""
import base64
from datetime import datetime
import gzip
import hashlib
import json
import re

from squad_pipeline.identity_sources import next_data
from squad_pipeline.international_store import digest
from .historical_batch import local_path
from .historical_workload import facts
from .historical_workload.identity import team
from .historical_uefa_sheet import normalized, require
from . import historical_national as nt
from . import historical_secondary as secondary


# Exact city labels from venue rows. Never infer a timezone from the team.
ZONES = {city:zone for zone,names in (
    ('America/Sao_Paulo', ('Brasilia','Curitiba','São Paulo')),
    ('America/Bahia', ('Salvador',)),
    ('America/Santiago', ('Santiago',)),
    ('America/Asuncion', ('Asunción',)),
    ('America/Los_Angeles', ('Las Vegas','Oakland','San Diego CA','Inglewood CA')),
    ('America/Toronto', ('Toronto',)),
    ('America/Edmonton', ('Edmonton',)),
    ('America/Vancouver', ('Vancouver',)),
    ('America/Monterrey', ('Guadalupe',)),
    ('America/Mexico_City', ('Puebla',)),
    ('America/Chicago', ('San Antonio','Nashville','Chicago','Minneapolis','Austin','St Louis','Houston TX')),
    ('America/New_York', ('New York','Orlando','Orlando FL','Tampa FL','Columbus','Cincinnati','Atlanta GA','Harrison NJ','Miami Gardens FL',
                         'Philadelphia PA','Foxborough MA','East Rutherford NJ','Fort Lauderdale FL','Cleveland OH')),
    ('America/Guayaquil', ('Guayaquil',)),
    ('America/Argentina/Buenos_Aires', ('Buenos Aires',)),
    ('America/Jamaica', ('Kingston',)),
    ('America/Denver', ('Denver',)),
    ('Europe/Berlin', ('Stuttgart','Munich')),
    ('Asia/Dubai', ('Al Ain',)),
) for city in names}


def content(ref, withdrawn):
    token=ref['sha256']
    raw=local_path(ref['path']).read_bytes()
    require(token not in withdrawn and hashlib.sha256(raw).hexdigest()==token,'WINDOW_CAPTURE')
    return raw


def clock_match(mid, official, item, evidence, withdrawn):
    """Compare local clocks in UTC. Reversed publication order requires a third,
    independently ordered report and a tournament fixture. The DB stays ordered."""
    day,home,away,score,utc,competition=official
    if not utc or nt.madrid(utc)!=day:
        return False
    names=[team(home),team(away)]
    ordered=list(map(team,item['teams']))
    if ordered not in (names,names[::-1]) or len(set(names))!=2:
        return False
    flipped=ordered!=names
    pair=nt.normal_score(score).split('-')
    if (pair[::-1] if flipped else pair)!=nt.normal_score(item['score']).split('-'):
        return False
    ref=evidence.get('reports',{}).get(item['url'])
    if not ref or ref['url']!=item['url']:
        return False
    raw=content(ref,withdrawn)
    zones=nt.fixture_zones(item,ZONES,(),directory=True)
    if nt.detail_fields(raw)['labels'].get('Venue')==['PayPal Park, San Jose']:
        zones['San Jose']='America/Los_Angeles'
    try:
        event=nt.historical_detail(raw,item,zones)
    except ValueError as exc:
        event=getattr(exc,'witness',None)
        if not event:
            return False
    fixture=datetime.fromisoformat(utc)
    if abs((datetime.fromisoformat(event['kickoff'])-fixture).total_seconds())>1800:
        return False
    if not flipped:
        return True
    slug={'OFFICIAL_COMPETITION:UEFA_EURO':'uefa.euro',
          'OFFICIAL_COMPETITION:FIFA_WORLD_CUP':'fifa.world',
          'OFFICIAL_COMPETITION:AFCON':'caf.nations'}.get(event['competition'])
    third=evidence.get('ordered',{}).get(mid)
    if not slug or not third or event['competition']!=competition:
        return False
    header=secondary.response(third,content(third,withdrawn))['header']
    comp,=header['competitions']
    stamp,_,_,result=secondary.game(comp)
    participants=sorted(comp['competitors'],key=lambda x:x['homeAway']!='home')
    return (header['league']['slug']==slug and header['id']==comp['id'] and header['id'].isdigit()
            and third['url']==secondary.BASE+slug+'/summary?event='+header['id']
            and [team(x['team']['displayName']) for x in participants]==names
            and tuple(map(int,pair))==result and abs((stamp-fixture).total_seconds())<=1800)


def calendar_matches(db,mid,official,events,ref,raw,lo,hi):
    sources=ref.get('clock_evidence')
    if not sources:
        return []
    from .historical_workload.engine import resume
    withdrawn=set(resume(db,'withdrawn-proofs') or [])
    competition=db.execute('SELECT competition_key FROM international_matches WHERE match_id=?',(mid,)).fetchone()[0]
    candidates={}
    for page in [ref]+ref.get('adjacent',[]):
        body=raw if page is ref else content(page,withdrawn)
        require(page['sha256'] not in withdrawn,'WITHDRAWN_CALENDAR')
        for entry in nt.match_links(body,page['label'],lo,hi):
            row=[entry['day'],*entry['teams'],entry['score']]
            if row in events and clock_match(mid,(*official,competition),entry,sources,withdrawn):
                candidates[entry['url']]=row
    return list(candidates.values())


def tokens(label):
    return tuple(normalized(v) for v in re.findall(r'[^\W_]+',label) if normalized(v))


def possible_person(names, label):
    """A competing alias remains open. A shared given name alone is insufficient."""
    other=tokens(label)
    if not other:
        return True
    for full in names:
        parts=tokens(full)
        if not parts or normalized(full)==normalized(label):
            return True
        if set(other)<=set(parts) or set(parts)<=set(other):
            return True
        if len(parts)==1:
            if parts[0] in other:
                return True
        elif parts[-1]==other[-1]:
            if len(other)==1 or min(len(parts[0]),len(other[0]))<3 or other[0] in parts or parts[0] in other:
                return True
        elif parts[0]==other[0] and set(parts[1:])&set(other[1:]):
            return True
    return False


def full_side(raw,entry,label):
    """For name investigation, check the roster and account for every substitution.
    This does not prove the time played or a complete card ledger."""
    fields=nt.detail_fields(raw)
    nt.detail_context(fields,entry)
    parsed=facts.eleven(raw)
    parties=list(parsed['teams'])
    require(len(parties)==2 and list(map(team,parties))==list(map(team,entry['teams'])),'WINDOW_PAIR')
    own,=[a for a in parties if team(a)==team(label)]
    sections=parsed['teams'][own]
    info=dict(timelines=parsed['tables'],duration=120 if 'after extra time' in fields['text'].lower() else 90)
    idx,roles=facts.sheet_side(info,own,sections)
    steps=parsed['tables'][own].get('Substitutions',[])
    require(len(idx)>=16 and all(len(v)==1 for v in idx.values()) and
            len({v[0][0] for v in idx.values()})==len(idx) and
            sum(v[0][1]=='Starting lineup' for v in idx.values())==11 and
            all(re.search(r'-[1-9][0-9]*$',native) for native in idx),'WINDOW_ROSTER')
    require(steps and info['timed_changes'][own]==len(steps) and set(idx)==set(roles)
            and sum(v[0]=='SUBSTITUTE_USED' for v in roles.values())==len(steps),'WINDOW_SUBSTITUTIONS')
    return [(i,v[0][0],roles[i][0])for i,v in idx.items()]


class WindowReview:
    """Index original evidence once per team and review window."""
    def __init__(self,db,refs,start,end):
        from .historical_workload.engine import resume
        self.db=db
        self.refs=refs
        self.withdrawn=set(resume(db,'withdrawn-proofs') or [])
        self.start,self.end=start,end
        self.cache={}

    def build(self,party):
        lo,hi=self.start,self.end
        calendar=self.refs['calendars'].get(party+'/'+lo,[])
        entries={}
        proofs=[]
        main=False
        for ref in calendar:
            year,label=ref['year'],ref['label']
            require(team(label)==party and ref['url'] in nt.routes(label,year),'WINDOW_TEAM')
            raw=content(ref,self.withdrawn)
            if year==int(hi[:4]):
                rows=nt.season_rows(raw,label,year,lo,hi)
                main=True
            else:
                require(lo.endswith('-07-01') and year==int(lo[:4]),'WINDOW_BOUNDARY')
                _,rows=nt._season_table(raw,label,year,lo,hi)
            links=nt.match_links(raw,label,lo,hi)
            require(rows and sorted([x['day'],*x['teams'],x['score']]for x in links)==sorted(rows),
                    'WINDOW_DIRECTORY')
            proofs.append(ref['sha256'])
            for x in links:
                require(entries.setdefault(x['day'],x)==x,'WINDOW_AMBIGUOUS_DAY')
        require(main and entries,'WINDOW_COVERAGE')
        result=[]
        for d,entry in sorted(entries.items()):
            ref=self.refs['reports'][entry['url']]
            require(ref['url']==entry['url'],'WINDOW_LINK')
            roster=full_side(content(ref,self.withdrawn),entry,label)
            result.append((entry,ref['sha256'],roster))
        return proofs,result

    def panels(self,party):
        if party not in self.cache:
            try:
                self.cache[party]=self.build(party)
            except (ValueError,TypeError,KeyError,IndexError,OSError) as exc:
                self.cache[party]=str(exc)[:90]
        return self.cache[party]

    def secondary_profile(self,pid):
        ref=self.refs.get('profiles',{}).get(str(pid))
        if not ref:return None
        url=ref['url']
        hit=re.fullmatch(r'https://www[.]espn[.]com/soccer/player/_/id/([1-9][0-9]*)',url)
        if not hit or ref['final']!=url or ref['status']!=200 or ref['observed'][:10]<self.end:
            return None
        native=hit[1]
        rows=list(self.db.execute("""SELECT i.player_id,p.display_name,i.provider_player_id
             FROM verified_identity_links i JOIN players p USING(player_id)
             WHERE provider='ESPN' AND (i.player_id=? OR i.provider_player_id=?)""",(pid,native)))
        if len(rows)!=1 or rows[0][0]!=pid or str(rows[0][2])!=native:return None
        name=rows[0][1]
        raw=content(ref,self.withdrawn)
        text=raw.decode()
        marker='"prtlCmnApiRsp":{"athlete":'
        if text.count(marker)!=1 or not nt.flatten(raw).startswith(name+' - '):
            return None
        item=json.JSONDecoder().raw_decode(text.split(marker,1)[-1])[0]
        if item.get('id')!=native or item.get('playerId')!=native or not item.get('citizenship'):
            return None
        return name,item['citizenship'],ref['sha256']

    def review_fixture(self,key,prior):
        pid,own,mid,day=key
        row=self.db.execute("""SELECT h.display_name,a.display_name,m.kickoff_utc,m.score,
          m.home_team_key,m.away_team_key,m.metadata_json,m.competition_key
          FROM international_matches m JOIN football_teams h ON h.team_key=m.home_team_key
          JOIN football_teams a ON a.team_key=m.away_team_key WHERE m.match_id=? AND m.madrid_date=?
          AND h.level='SENIOR' AND a.level='SENIOR' AND m.match_state IN ('FINISHED','COMPLETED')""",(mid,day)).fetchone()
        if not row or own not in row[4:6]:return None
        if any(str(pid) in {str(x.get('player')),*map(str,x.get('candidates') or [])} and
               x.get('role')!='DID_NOT_PLAY' for x in prior):return None
        name=self.db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()[0]
        if len(tokens(name))<2:return None
        party=team(row[row[4:6].index(own)])
        data=self.panels(party)
        if isinstance(data,str):return None
        proofs,panels=data
        zone=json.loads(row[6] or '{}').get('local_zone')
        ref=dict(reports=self.refs['reports'])
        hits=[]
        for entry,token,side in panels:
            event=[entry['day'],*entry['teams'],entry['score']]
            official=[day,*row[:2],row[3],row[2]]
            if (nt.local_pair(event,official,zone) or
                clock_match(mid,(*official,row[7]),entry,ref,self.withdrawn)):
                hits.append((token,side))
        if len(hits)!=1:return None
        token,side=hits[0]
        if any(possible_person([name],label)for _,label,_ in side):return None
        return [key,'VERIFIED_SHEET_NOT_LISTED',token,digest(side),proofs]

    def investigate(self,pid,record,profile,prior):
        # Country can route an inquiry, never establish a national team identity.
        if not profile and not record:
            provider=self.secondary_profile(pid)
            if not provider:return None
            name,label,token=provider
            names={name}
            party=team(label)
            career={}
        else:
            if not record or not profile or record.get('sha256')!=profile.get('sha256'):
                return None
            if record['sha256'] in self.withdrawn or record.get('player')!=pid:
                return None
            token=record['sha256']
            obj=next_data(gzip.decompress(base64.b64decode(profile['body'])).decode())['data']
            country=[v for v in obj['playerInformation'] if v.get('title')=='Country']
            if len(country)!=1 or not country[0].get('value',{}).get('fallback'):return None
            party=team(country[0]['value']['fallback'])
            names={obj['name'], self.db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()[0]}
            career=obj['careerHistory']['careerItems']
        if not all(n and len(tokens(n))>=2 for n in names):
            return None
        for t in prior:
            name,=self.db.execute('SELECT display_name FROM football_teams WHERE team_key=?',(t,)).fetchone()
            if party!=team(name):
                return None
        for section in ('national team','nationalTeam','international','national','national team youth'):
            for row in career.get(section,{}).get('teamEntries',[]):
                label=row.get('team') or row.get('teamName')
                if not label or party!=team(re.sub(r' (?:Under |U)\d{2}$','',label)):
                    return None
        panels=self.panels(party)
        if isinstance(panels,str):
            return None
        proofs,sheets=panels
        # Check for a missing page or a report outside the enumerated calendar.
        supplements=[]
        official=self.db.execute("""SELECT h.display_name,a.display_name,m.madrid_date,m.score,
            m.match_id,m.kickoff_utc,m.competition_key,m.home_team_key,m.away_team_key FROM
            international_matches m JOIN football_teams h ON h.team_key=m.home_team_key
            JOIN football_teams a ON a.team_key=m.away_team_key WHERE h.level='SENIOR' AND a.level='SENIOR'
            AND m.madrid_date>=? AND m.madrid_date<?""",(self.start,self.end))
        for home,away,d,score,mid,utc,competition,hid,aid in official:
            ordered=[team(home),team(away)]
            if party not in ordered:continue
            matches=[]
            for e,_,_ in sheets:
                if (list(map(team,e['teams']))==ordered and nt.normal_score(score)==e['score'] and d==e['day']
                        or clock_match(mid,(d,home,away,score,utc,competition),e,self.refs,self.withdrawn)):
                    matches.append(e['url'])
            if len(matches)==1:
                continue
            if matches:
                return None
            # Search the additional event independently. A conflicting local
            # clock never binds a fixture or removes a day from either source.
            ref=self.refs.get('ordered',{}).get(mid)
            if not ref:return None
            try:
                sides,_=secondary.national_panels(self.db,mid,ref,content(ref,self.withdrawn))
                side=sides[hid if party==ordered[0] else aid]
                labels=[(r['athlete']['id'],r['athlete']['fullName'],r['athlete']['displayName'])
                        for r in side]
                if any(not label or possible_person(names,label)
                       for _,full,display in labels for label in (full,display)):
                    return None
            except (KeyError,ValueError,TypeError,IndexError,OSError):
                return None
            supplements.append([mid,d,ref['sha256'],digest(labels)])
        if any(possible_person(names,label) for _,_,side in sheets for _,label,_ in side):
            return None
        return dict(player=pid,profile=token,calendar=proofs,party=party,
                    scope='SENIOR_SQUAD_SEARCH_ONLY',supplements=sorted(supplements),
                    dates=[[e['day'],t,digest(s)]for e,t,s in sheets])
