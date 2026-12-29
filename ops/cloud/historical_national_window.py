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
    ('Australia/Brisbane', ('Robina',)),
    ('Australia/Adelaide', ('Adelaide',)),
    ('Australia/Melbourne', ('Melbourne',)),
    ('Asia/Jakarta', ('Jakarta',)),
    ('Asia/Tokyo', ('Saitama',)),
    ('Asia/Bahrain', ('Riffa',)),
    ('America/New_York', ('Charlotte NC',)),
    ('America/Chicago', ('Houston',)),
    ('Africa/Accra', ('Accra',)),
    ('Africa/Abidjan', ('Abidjan',)),
    ('Africa/Lagos', ('Uyo',)),
    ('Africa/Bamako', ('Bamako',)),
    ('Africa/Johannesburg', ('Bloemfontein',)),
    ('Africa/Cairo', ('Ismailia',)),
    ('Africa/Banjul', ('Bakau',)),
    ('Africa/Algiers', ('Annaba',)),
    ('Africa/Kampala', ('Kampala',)),
    ('Africa/Dar_es_Salaam', ('Unguja','Dar es Salaam')),
    ('Africa/Nairobi', ('Nairobi',)),
    ('Africa/Casablanca', ('Casablanca',)),
    ('Europe/Copenhagen', ('Odense',)),
    ('Europe/Budapest', ('Debrecen',)),
    ('Europe/London', ('Gtech Community Stadium','Cardiff City Stadium')),
    ('Europe/Madrid', ('La Línea de la Concepción',)),
) for city in names}


def content(ref, withdrawn):
    token=ref['sha256']
    raw=local_path(ref['path']).read_bytes()
    require(token not in withdrawn and hashlib.sha256(raw).hexdigest()==token,'WINDOW_CAPTURE')
    return raw


def clock_match(mid, official, item, evidence, withdrawn):
    """Compare local clocks in UTC. Reversed publication order requires a third,
    independently ordered report and matching competition. The DB stays ordered."""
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
    mismatch=abs((datetime.fromisoformat(event['kickoff'])-fixture).total_seconds())>1800
    if mismatch:
        from .historical_national_checks import independent_clock
        notice=evidence.get('clocks',{}).get(item['url'])
        if not notice or not independent_clock(content(notice,withdrawn),item,fixture,event):
            return False
    if not flipped and not mismatch:
        return True
    slug={'OFFICIAL_COMPETITION:UEFA_EURO':'uefa.euro',
          'OFFICIAL_COMPETITION:FIFA_WORLD_CUP':'fifa.world',
          'OFFICIAL_COMPETITION:AFCON':'caf.nations',
          'OFFICIAL_COMPETITION:AL_AIN_INTERNATIONAL_CUP':'fifa.friendly',
          'INTERNATIONAL_FRIENDLY':'fifa.friendly'}.get(event['competition'])
    third=evidence.get('ordered',{}).get(mid)
    compatible=event['competition']==competition or (slug=='fifa.friendly' and
                competition=='OFFICIAL_COMPETITION:SENIOR_FRIENDLY')
    if slug=='caf.nations' and competition in ('OFFICIAL_COMPETITION:CAF_AFCON','289'):
        compatible=True
    if not slug or not third or not compatible:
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
    nt.detail_context(fields,entry,roster_only=True)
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
    def __init__(self,db,refs,start,end,anchors=None):
        self.anchors=anchors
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
            raw=content(ref,self.withdrawn)
            try:
                roster=full_side(raw,entry,label)
                token=ref['sha256']
            except ValueError as exc:
                if str(exc)!='WINDOW_SUBSTITUTIONS':raise
                # The original names are still material: a replacement report
                # cannot silently discard a name from the disputed sheet.
                token,roster=self.alternate_side(raw,entry,party)
                proofs.append(ref['sha256'])
            result.append((entry,token,roster))
        return proofs,result

    def alternate_side(self,raw,entry,party):
        """Recover a broken substitution table for search only, never for minutes."""
        matches=[]
        for mid,day,h,a,score,stamp,cup,hk,ak in self.db.execute("""SELECT m.match_id,m.madrid_date,
                h.display_name,a.display_name,m.score,m.kickoff_utc,m.competition_key,m.home_team_key,m.away_team_key
                FROM international_matches m JOIN football_teams h ON h.team_key=m.home_team_key
                JOIN football_teams a ON a.team_key=m.away_team_key
                WHERE abs(julianday(m.madrid_date)-julianday(?))<=1""",(entry['day'],)):
            if clock_match(mid,(day,h,a,score,stamp,cup),entry,self.refs,self.withdrawn):
                matches.append((mid,hk if team(h)==party else ak))
        require(len(matches)==1,'WINDOW_ALTERNATE_BINDING')
        mid,own=matches[0]
        ref=self.refs['ordered'][mid]
        sides,_=secondary.national_panels(self.db,mid,ref,content(ref,self.withdrawn))
        result=[]
        for r in sides[own]:
            for field in ('displayName','fullName'):
                name=r['athlete'][field]
                require(name and tokens(name),'WINDOW_ALTERNATE_LABEL')
                result.append(('ESPN:'+r['athlete']['id'],name,secondary.role(r)))
        parsed=facts.eleven(raw)
        label,=[t for t in parsed['teams'] if team(t)==party]
        info=dict(timelines=parsed['tables'],duration=90)
        idx,_=facts.sheet_side(info,label,parsed['teams'][label])
        for native,rows in idx.items():
            require(len(rows)==1 and rows[0][0],'WINDOW_ALTERNATE_LABEL')
            result.append((native,rows[0][0],'UNRESOLVED_SUBSTITUTIONS'))
        return ref['sha256'],result

    def panels(self,party):
        if party not in self.cache:
            try:
                self.cache[party]=self.build(party)
            except (ValueError,TypeError,KeyError,IndexError,OSError) as exc:
                self.cache[party]=str(exc)[:90]
        return self.cache[party]

    def identity_route(self,pid,ref,provider):
        """A unique club identity can route a search, never prove a cap."""
        rows=list(self.db.execute("""SELECT p.display_name,i.provider_player_id,i.evidence_json
            FROM verified_identity_links i JOIN players p USING(player_id)
            WHERE i.player_id=? AND i.provider=?""",(pid,provider)))
        if len(rows)!=1:return None
        name,native,record=rows[0]
        source=json.loads(record)['source_record']
        url=ref['url']
        if (not name or len(tokens(name))<2 or source['provider_ids'][provider]!=str(native)
                or source['names']!=[name] or source['source_url']!=url
                or {i for i, in self.db.execute("""SELECT player_id FROM verified_identity_links
                    WHERE provider=? AND provider_player_id=?""",(provider,native))}!={pid}):return None
        raw=content(ref,self.withdrawn)
        if provider=='FCBarcelonaPlayers':
            if (not re.fullmatch(r'https://www[.]fcbarcelona[.]com/en/football/first-team/news/[0-9]+',url)
                    or source['source_sha256']!=ref['sha256']):return None
            text=nt.flatten(raw)
            if (text.startswith(name+' makes his Barça debut ') and
                    text.count('The defender is also a Spain U17 international.')==1):
                return name,'Spain',ref['sha256']
            return None
        if (not re.fullmatch('https://torlytics[.]de/spieler/[a-z0-9-]+',url) or url!=native
                or ref['final']!=url or ref['status']!=200 or ref['observed'][:10]<self.end):return None
        items=[json.loads(v) for v in re.findall(r'<script type="application/ld[+]json">(.*?)</script>',
                                               raw.decode(),re.S)]
        person,=[x for x in items if isinstance(x,dict) and x.get('@type')=='Person']
        if (person['name']!=name or person['url']!=url or not source['birth_date']
                or person['birthDate']!=source['birth_date']):return None
        country=person.get('nationality')
        if isinstance(country,str) and country.strip():return name,country,ref['sha256']
        fed=ref['federation']
        slug=url.rsplit('/',1)[1]
        if (fed['final']!=fed['url'] or fed['status']!=200 or fed['observed'][:10]<self.end
                or fed['url']!='https://datencenter.dfb.de/personen/'+slug+'/spieler'):return None
        club='FC Bayern München'
        page=nt.flatten(content(fed,self.withdrawn))
        if (page.startswith(name+' - Spielerprofil - DFB Datencenter ') and
                'Name: '+name+' Nation: Deutschland Aktueller Verein: '+club+' ' in page and
                'Start '+club+' '+name+' ' in nt.flatten(raw)):
            return name,'Germany',digest([ref['sha256'],fed['sha256']])
        return None

    def roster_route(self,pid):
        """Only suggest search countries from a verified source identity.
        A club sheet does not prove eligibility, participation, or an absence.
        """
        ref=self.refs.get('club_routes',{}).get(str(pid))
        if not ref:return None
        if ref.get('identity_provider') in ('FCBarcelonaPlayers','Torlytics'):
            return self.identity_route(pid,ref,ref['identity_provider'])
        url=ref['url']
        hit=re.fullmatch(r'https://www[.]fotmob[.]com/match/([1-9][0-9]*)',url)
        provider='FotMob' if hit else '11v11'
        if not hit:
            hit=re.fullmatch(r'https://www[.]11v11[.]com/players/[a-z0-9-]+-([1-9][0-9]*)/',url)
            if not hit:return None
        rows=list(self.db.execute("""SELECT p.display_name,i.provider_player_id,i.evidence_json
             FROM verified_identity_links i JOIN players p USING(player_id)
             WHERE i.player_id=? AND i.provider=?""",(pid,provider)))
        if len(rows)!=1:return None
        name,native,record=rows[0]
        ids={x for x, in self.db.execute('SELECT player_id FROM verified_identity_links WHERE provider=? AND provider_player_id=?',
                                         (provider,native))}
        if ids!={pid} or not name or len(tokens(name))<2:return None
        raw=content(ref,self.withdrawn)
        if provider=='11v11':
            if str(native)!=hit[1]:return None
            text=nt.flatten(raw)
            if not text.startswith(name+' Football Player Statistics | 11v11.com'):return None
            country=re.findall(r'\bNationality ([A-Za-z]+) (?:Height|Position)\b',text)
            if country!=['English']:return None
            return name,'England',ref['sha256']
        source=json.loads(record)['source_record']
        if source.get('source_url')!=url or source.get('source_sha256')!=ref['sha256']:return None
        page=next_data(raw.decode())
        if str(page['general']['matchId'])!=hit[1]:return None
        lineup=page['content']['lineup']
        found=[(lineup[k]['id'],a) for k in ('homeTeam','awayTeam') for role in ('subs','starters')
               for a in lineup[k][role] if str(a['id'])==str(native)]
        if len(found)!=1:return None
        club,item=found[0]
        stat=page['content']['playerStats'][str(native)]
        if (not item.get('countryName') or item['name']!=name or stat['name']!=name or
                stat['teamId']!=club or str(stat['id'])!=str(native)):return None
        return name,item['countryName'],ref['sha256']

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

    def anchor(self,native,party,exclude=None):
        """A second dated roster must support a unique native handle and player."""
        if not self.anchors or len(self.anchors.owners.get(native,()))!=1:return None
        pid,=self.anchors.owners[native]
        keys=[k for k,name in self.db.execute("SELECT team_key,display_name FROM football_teams WHERE level='SENIOR' AND team_type='NATIONAL'")
              if team(name)==party]
        matches=sorted({(mid,token) for own in keys for handle,mid,token in self.anchors.links.get((pid,own),())
                        if handle==native and mid!=exclude and token!=exclude and token not in self.withdrawn})
        if len({mid for mid,_ in matches})<2:return None
        # Proofs are replayed from JSON in a separate verifier process.
        return [pid,[list(row) for row in matches]]

    def fixture_panels(self,party,official,mid,zone):
        """Only this dated fixture is being checked. No season coverage is implied."""
        hits={}
        for ref in self.refs['calendars'].get(party+'/'+self.start,[]):
            label=ref['label']
            require(team(label)==party and ref['url'] in nt.routes(label,ref['year']),'WINDOW_TEAM')
            for e in nt.match_links(content(ref,self.withdrawn),label,self.start,self.end):
                if abs((datetime.fromisoformat(e['day'])-datetime.fromisoformat(official[0])).days)>1:continue
                row=[e['day'],*e['teams'],e['score']]
                if not (nt.local_pair(row,official[:5],zone) or
                        clock_match(mid,official,e,self.refs,self.withdrawn)):continue
                report=self.refs['reports'][e['url']]
                require(report['url']==e['url'],'WINDOW_LINK')
                side=full_side(content(report,self.withdrawn),e,label)
                require(hits.setdefault(e['url'],(report['sha256'],side,ref['sha256']))[:2]==
                        (report['sha256'],side),'WINDOW_AMBIGUOUS_DAY')
        return list(hits.values())

    def review_fixture(self,key,prior):
        pid,own,mid,day=key
        row=self.db.execute("""SELECT h.display_name,a.display_name,m.kickoff_utc,m.score,
          m.home_team_key,m.away_team_key,m.metadata_json,m.competition_key
          FROM international_matches m JOIN football_teams h ON h.team_key=m.home_team_key
          JOIN football_teams a ON a.team_key=m.away_team_key WHERE m.match_id=? AND m.madrid_date=?
          AND h.level='SENIOR' AND a.level='SENIOR' AND m.match_state IN ('FINISHED','COMPLETED')""",(mid,day)).fetchone()
        if not row or own not in row[4:6]:return None
        name=self.db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()[0]
        if not tokens(name):return None
        linked=secondary.compatible_listings(key,prior,name)
        if linked is None:return None
        party=team(row[row[4:6].index(own)])
        zone=json.loads(row[6] or '{}').get('local_zone')
        try:
            hits=self.fixture_panels(party,(day,*row[:2],row[3],row[2],row[7]),mid,zone)
        except (ValueError,TypeError,KeyError,IndexError,OSError):
            return None
        if len(hits)!=1:return None
        token,side,source=hits[0]
        candidates=[(n,role)for n,label,role in side if possible_person([name],label)
                    or (self.anchors and str(pid) in self.anchors.owners.get(n,()))]
        # A partial name shared with a different player can be disambiguated
        # only with repeated independent bindings on both sides of the comparison.
        if candidates and not linked:
            from .historical_national_checks import distinct_people
            proof=distinct_people(self,pid,name,[v for v in side if v[0] in {n for n,_ in candidates}])
            if proof:
                return [key,'VERIFIED_SHEET_NOT_LISTED',token,digest(side),[source],proof]
        if candidates and self.anchors and not linked:
            own_ids={n for n,m,t in self.anchors.links.get((str(pid),own),()) if m!=mid}
            if len(own_ids)==1:
                own_id,=own_ids
                binding=self.anchor(own_id,party,mid)
                labels={n:lab for n,lab,_ in side}
                others=[self.anchor(n,party,mid)for n,_ in candidates]
                if (binding and binding[0]==str(pid) and own_id not in labels and
                        all(normalized(name)!=normalized(labels[n]) and
                            n.split('-')[-1]!=own_id.split('-')[-1] for n,_ in candidates)
                        and all(r and r[0]!=str(pid) for r in others)):
                    return [key,'VERIFIED_SHEET_NOT_LISTED',token,digest(side),[source],binding,others]
        if candidates:
            if len(candidates)!=1 or not any(x['role']=='LISTED' for x in linked):return None
            native,role=candidates[0]
            binding=self.anchor(native,party,mid)
            if role!='LISTED' or not binding or binding[0]!=str(pid):return None
            if any(x.get('source')=='11v11' and x.get('native')!=native for x in linked):return None
            return [key,'VERIFIED_LISTING_AND_SUBSTITUTIONS',token,digest(side),[source],binding]
        if len(tokens(name))<2 or any(x['role']=='LISTED' for x in linked):return None
        return [key,'VERIFIED_SHEET_NOT_LISTED',token,digest(side),[source]]

    def investigate(self,pid,record,profile,prior,club=None):
        # Country can route an inquiry, never establish a national team identity.
        if not profile and not record:
            try:
                provider=self.secondary_profile(pid) or self.roster_route(pid)
            except (ValueError,TypeError,KeyError,IndexError,OSError):
                return None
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
        if not all(n and tokens(n) for n in names):return None
        if any(len(tokens(n))==1 for n in names):
            if not record or any(len(normalized(n))<5 for n in names):return None
        parties={party}
        if not record:
            parties.update(team(x)for x in self.refs.get('additional_searches',{}).get(str(pid),()))
        for t in prior:
            name,=self.db.execute('SELECT display_name FROM football_teams WHERE team_key=?',(t,)).fetchone()
            parties.add(team(name))
        for section in ('national team','nationalTeam','international','national','national team youth'):
            for row in career.get(section,{}).get('teamEntries',[]):
                label=row.get('team') or row.get('teamName')
                if not label:return None
                if (section!='national team youth' and not re.search(r' (?:Under |U)\d{2}$',label)
                        and row.get('appearances') and int(row['appearances'])>0
                        and self.start<=str(row.get('startDate') or '')[:10]
                        <=str(row.get('endDate') or '')[:10]<self.end):
                    # A positive senior spell inside the window contradicts
                    # an empty roster search, even if a calendar omits a game.
                    return None
                from .historical_workload.identity import national_label
                from squad_pipeline.international_discovery import level
                route=national_label(label,level(label))
                if not route:return None
                parties.add(route[1])
        notice=self.refs.get('transfers',{}).get(str(club)+'/'+str(pid))
        if notice and record and profile:
            from .historical_club_bulletin import before_departure
            try:
                return before_departure(self.db,club,pid,profile,notice,self.start,self.end,parties,self.refs['calendars'])
            except (ValueError,TypeError,KeyError,OSError,IndexError):
                pass
        reviews=[self.search(pid,names,label) for label in sorted(parties)]
        if not all(reviews):return None
        main=next(x for x in reviews if x['party']==party)
        return dict(main,player=pid,profile=token,scope='SENIOR_SQUAD_SEARCH_ONLY',
                    additional=[x for x in reviews if x is not main],
                    listings=[v for x in reviews for v in x['listings']])

    def search(self,pid,names,party):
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
        resolved=[]
        listings=[]
        for e,token,side in sheets:
            for native,label,role in side:
                known=self.anchors and str(pid) in self.anchors.owners.get(native,())
                if not known and not possible_person(names,label):continue
                binding=self.anchor(native,party,token)
                if not binding and not known:
                    from .historical_national_checks import distinct_people
                    proof=distinct_people(self,pid,next(iter(sorted(names))),[(native,label,role)])
                    if proof:
                        resolved.append([token,native,proof])
                        continue
                if not binding:return None
                if binding[0]!=str(pid):
                    if any(normalized(n)==normalized(label) for n in names):return None
                    resolved.append([token,native,binding])
                elif role=='LISTED':
                    listings.append([e['day'],token,native,binding])
                else:return None
        return dict(calendar=proofs,party=party,aliases=resolved,listings=listings,
                    supplements=sorted(supplements),dates=[[e['day'],t,digest(s)]for e,t,s in sheets])
