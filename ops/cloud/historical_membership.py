"""Typed management evidence. Bind the provider ID before interpreting dates."""
from dataclasses import dataclass,asdict
from pathlib import Path
import datetime,hashlib,json,re
from squad_pipeline.source_interface import EvidenceStore,SourceRequest,SourceService
from squad_pipeline.live_parse import Tree
from squad_pipeline.identity_sources import key
from squad_pipeline.managed_roster import add_event, decision
from squad_pipeline.international_store import digest


@dataclass(frozen=True)
class MembershipEvidence:
    player_id:int
    club_id:int
    event_type:str
    effective_from:str
    end_exclusive:str
    source:str
    evidence_sha256:str
    counterpart_club_id:int|None=None


def profile_tasks(db,groups):
    for pid,items in sorted(groups.items(),key=lambda pair:(-len({x['unit'] for x in pair[1]}),int(pair[0]))):
        for provider,native in db.execute('SELECT provider,provider_player_id FROM verified_identity_links WHERE player_id=? ORDER BY provider,provider_player_id',(int(pid),)):
            if provider=='DFB' and str(native).isdigit():
                yield dict(player=int(pid),native=str(native),provider=provider,
                           url='https://datencenter.dfb.de/en/profile/'+str(native))


def acquire_profile(task,service):
    request=SourceRequest(task['provider'],'match',task['url'],'Verified player registration history',expected_ids={'player':task['native']},policy='LIVE_ALLOWED')
    result=service.acquire(request)
    return dict(task=task,outcome=result.outcome,reason=result.reason,
                artifact=asdict(result.artifact) if result.artifact else None)


def close_exact(holds,obligation,start,end):
    """Half-open subtraction, preserving all other parties, reasons and proof bindings."""
    fields=('player_id','club_id','obligation_type','evidence_binding')
    if not all(obligation.get(k) is not None for k in fields) or start>=end:
        raise ValueError('MISSING_OBLIGATION_KEY')
    for hold in holds:
        if any(hold.get(k)!=obligation[k] for k in fields) or hold.get('applicable_interval')!=obligation.get('applicable_interval'):
            yield hold
            continue
        left,right=hold['applicable_interval']
        if left>=end or right<=start:
            yield hold
            continue
        if left<start:yield dict(hold,applicable_interval=[left,start])
        if end<right:yield dict(hold,applicable_interval=[end,right])


def fetch_profile(service,task):
    import gzip,base64
    from squad_pipeline.source_redirects import fetch_public_redirects
    if task['url']!='https://datencenter.dfb.de/en/profile/'+task['native'] or not task['native'].isdigit():
        raise ValueError('INVALID_DIRECTORY')
    try:
        meta,body=fetch_public_redirects(service.client,task['url'],'verified historical registration',
                allowed_hosts={'datencenter.dfb.de'},path_allowed=lambda p:bool(re.fullmatch('/en/data-center/people/[a-z0-9-]+/player',p)))
    except (RuntimeError,ValueError) as exc:
        return dict(task=task,status='RETRY',reason=str(exc))
    if sum(r.get('size',0) for r in service.client.records)>service.max_bytes:
        return dict(task=task,status='RETRY',reason='BYTE_BUDGET')
    if meta.get('http_status')!=200 or meta.get('status')!='SUCCESS':
        code=meta.get('http_status')
        return dict(task=task,status='EXHAUSTED' if code in (403,404) or meta.get('error')=='ROBOTS_DISALLOWED' else 'RETRY',
                    reason=meta.get('error') or str(code))
    return dict(task=task,status='FOUND',url=meta['url'],observed=meta['response_timestamp'],
                body=base64.b64encode(gzip.compress(body,mtime=0)).decode(),
                sha256=hashlib.sha256(body).hexdigest(),
                origin=[dict(url=x['url'],location=x['location'],http_status=x['http_status'])for x in meta.get('redirect_chain',[])])


def dfb(db,record,cid):
    import gzip,base64
    from ops.cloud.historical_match_report import require
    task=record['task']
    body=gzip.decompress(base64.b64decode(record['body'],validate=True))
    if hashlib.sha256(body).hexdigest()!=record['sha256']:raise ValueError('PROFILE_DIGEST')
    chain=record['origin']
    require(len(chain)==1 and chain[0]['url']==task['url']=='https://datencenter.dfb.de/en/profile/'+task['native']
            and chain[0]['location']==record['url'] and chain[0]['http_status']in (301,302,307,308)
            and re.fullmatch('https://datencenter.dfb.de/en/data-center/people/[a-z0-9-]+/player',record['url']),'PROFILE_REDIRECT')
    links=db.execute("select player_id from verified_identity_links where provider='DFB' and provider_player_id=?",(task['native'],)).fetchall()
    require(len(links)==1 and links[0][0]==task['player'],'PROFILE_BINDING')
    name=db.execute('select display_name from players where player_id=?',(task['player'],)).fetchone()[0]
    club=db.execute('select name from clubs where club_id=?',(cid,)).fetchone()[0]
    tree=Tree(body.decode()).root
    require([key(x.txt().split(' - Player profile')[0])for x in tree.all(tag='title')]==[key(name)],'PROFILE_NAME')
    for row in tree.all(tag='tr'):
        if 'c-Table-dropdown-trigger' not in row.attrs.get('class',''):continue
        interval=re.fullmatch(re.escape(club)+r' \d+ (\d{4}-\d{2}-\d{2}) (\d{4}-\d{2}-\d{2})(?: \d+)+',' '.join(row.txt().split()))
        if not interval:continue
        first,last=map(datetime.date.fromisoformat,interval.groups())
        require(first<last,'INVALID_PERIOD')
        yield MembershipEvidence(task['player'],cid,'FIRST_TEAM',first.isoformat(),(last+datetime.timedelta(days=1)).isoformat(),record['url'],record['sha256'])


def apply_periods(db,record,obligations):
    from ops.cloud.historical_match_report import require
    result=[]
    for cid in sorted({int(x['unit'].split(':')[0])for x in obligations}):
        provider=record['task']['provider']
        days=sorted({x['date'] for x in obligations if int(x['unit'].split(':')[0])==cid})
        adapter={'DFB':dfb,'FotMob':senior_periods}[provider]
        proofs=list(adapter(db,record,cid,days) if provider=='FotMob' else adapter(db,record,cid))
        for day in days:
            matches=[p for p in proofs if p.effective_from<=day<p.end_exclusive]
            if not matches:continue
            if len(matches)>1 and provider=='FotMob' and len({(p.club_id,p.event_type,p.evidence_sha256) for p in matches})==1:
                matches=[min(matches,key=lambda p:(p.end_exclusive,p.effective_from))]
            require(len(matches)==1,'OVERLAPPING_REGISTRATION')
            ev=matches[0]
            prior=decision(db,cid,ev.player_id,day)
            if prior['state']=='INCLUDED':continue
            from ops.cloud.historical_scope_policy import loan_scope
            ruling=loan_scope(db,cid,ev.player_id,day,prior)
            require(ruling['state']=='UNKNOWN' and ruling.get('status') not in
                    ('RETURN_UNVERIFIED','LOAN_CONFLICT'),'MANAGEMENT_CONFLICT')
            require(not db.execute("""SELECT 1 FROM club_management_events WHERE player_id=? AND club_id!=?
                AND status IN ('FIRST_TEAM','FIRST_TEAM_INJURED','LOAN_IN','CLUB_MANAGED_DEVELOPMENT') AND verification_status='VERIFIED'
                AND coalesce(effective_from,observed_on)<=? AND (end_exclusive IS NULL OR end_exclusive>?)""",
                (ev.player_id,cid,day,day)).fetchone(),'COUNTERPART_CONFLICT')
            # Attribute only applicable observations inside the documented retrospective senior period.
            end=(datetime.date.fromisoformat(day)+datetime.timedelta(days=1)).isoformat()
            eid=add_event(db,cid,ev.player_id,ev.event_type,day,record['observed'][:10],
                          [dict(asdict(ev),provider=provider,url=ev.source,sha256=ev.evidence_sha256,
                                dated_anchors=club_anchors(db,ev.player_id,cid,day) if provider=='FotMob' else [])],
                          'Dated senior team career record with verified federation identity',end_exclusive=end)
            require(decision(db,cid,ev.player_id,day)['state']=='INCLUDED','UNRESOLVED_REGISTRATION')
            result.append(dict(day=day,event=eid,proof=asdict(ev)))
    return result


def federation_transfer(pid,cid,url,body,person,profile,until):
    from urllib.parse import urlsplit
    from ops.cloud.historical_autonomy import loan_record
    host=urlsplit(url).netloc
    if host!='www.tff.org':return None
    dates=loan_record(body,host,person,profile,until)
    if not dates:return None
    return MembershipEvidence(pid,cid,'LOAN_OUT',*dates,url,hashlib.sha256(body).hexdigest())


def career_alias(data,native,label,canonical):
    """Recheck the ID and birth date pair behind an already admitted appearance."""
    try:
        who,link=data['person'],data['identity']
        if not native.isdigit() or not re.fullmatch(r'https://www\.fotmob\.com/players/'+native+r'/[a-z0-9-]+',link['url']):return False
        published=link['name'].split('# ')[-1]
        full=who['name'].split('】 ')[-1]
        tokens=lambda name:sorted(key(w) for w in re.findall(r'[^\W_]+',name))
        return bool(len(tokens(full))>=2 and tokens(full)==tokens(canonical) and key(label)==key(published)
            and (tokens(label)==tokens(full) or key(label)==key(canonical.split()[-1]))
            and datetime.datetime.strptime(who['birth'].split('| ')[-1],'%d %B %Y')==
                datetime.datetime.strptime(link['birth'].split(': ')[-1],'%b %d, %Y'))
    except (KeyError,IndexError,TypeError,ValueError,AttributeError):return False


def retained_name(db,pid,native,label,canonical):
    from squad_pipeline.core import ROOT
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='international_fact_evidence'").fetchone():return False
    if {str(x[0]) for x in db.execute("SELECT provider_player_id FROM verified_identity_links WHERE player_id=? AND provider='FotMob'",(pid,))}!={native}:return False
    for meta,token in db.execute("""SELECT a.metadata_json,p.body_sha256 FROM international_appearances a
        JOIN international_fact_evidence e USING(match_id,player_id) JOIN persistent_source_evidence p USING(evidence_id)
        WHERE a.player_id=? AND a.minutes>0 AND e.accepted=1 AND a.evidence_scope='PLAYER_EVENT_TIMELINE'""",(pid,)):
        proof=json.loads(meta).get('source',{})
        if proof.get('provider')!='11v11' or proof.get('player')!=pid or not proof.get('asset') or proof.get('sha256')!=token:continue
        path=(ROOT/proof['asset']).resolve()
        if not path.is_relative_to((ROOT/'.cloud').resolve()) or not path.is_file():continue
        raw=path.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=token:raise ValueError('IDENTITY_ARCHIVE_CHANGED')
        packet=json.loads(raw)
        if packet['person']['url']==proof.get('identity') and career_alias(packet,native,label,canonical):return True
    return False


def profile_label(db,pid,native,label,canonical):
    if key(label)==key(canonical) and key(label):return True
    # A shorter published name must also have a verified ID in both directions
    # and positive club appearances. Ambiguous surnames alone never qualify.
    if retained_name(db,pid,native,label,canonical):return True
    # A reversed full name still needs the original provider ID and a unique person.
    tokens=lambda s:sorted(key(x) for x in s.replace('-',' ').split())
    if (len(tokens(label))>=2 and tokens(label)==tokens(canonical) and
        {str(x[0]) for x in db.execute("SELECT provider_player_id FROM verified_identity_links WHERE player_id=? AND provider='FotMob'",(pid,))}=={native}
        and not any(i!=pid and n and tokens(n)==tokens(label) for i,n in db.execute('SELECT player_id,display_name FROM players'))):
        return True
    short=label.split()
    full=canonical.split()
    if (len(short)==1 and len(full)>=2 and len(key(label))>=5 and key(label)==key(full[-1])
            and {str(x[0]) for x in db.execute("SELECT provider_player_id FROM verified_identity_links WHERE player_id=? AND provider='FotMob'",(pid,))}=={native}
            and not any(i!=pid and n and key(n.split()[-1])==key(label)
                        for i,n in db.execute('SELECT player_id,display_name FROM players'))):
        # The short provider name still needs independently dated full labels.
        return db.execute('''SELECT count(distinct m.local_date) FROM squad_observations s
            JOIN matches m USING(match_id) JOIN player_match_minutes p USING(match_id,player_id,club_id)
            WHERE s.player_id=? AND s.source_name=? AND p.minutes>0 AND m.match_state='COMPLETED' ''',
            (pid,canonical)).fetchone()[0]>=2
    if len(short)!=2 or len(full)<3 or min(map(len,short))<3:return False
    if [key(s) for s in short]!=[key(full[0]),key(full[-1])]:return False
    ids={str(r[0]) for r in db.execute("""SELECT provider_player_id FROM verified_identity_links
        WHERE provider='FotMob' AND player_id=?""",(pid,))}
    if ids!={native}:return False
    return not any(other!=pid and name and len(name.split())>=2 and
                   key(name.split()[0])==key(short[0]) and key(name.split()[-1])==key(short[-1])
                   for other,name in db.execute('SELECT player_id,display_name FROM players'))


def internal_spell(row,other,cid):
    """Only explicit same-club or named reserve entries, never loan spells."""
    if not other.get('teamId') or other.get('teamGender')!='male':return False
    if (str(row.get('participantId'))!=str(other.get('participantId')) or
        other.get('hasUncertainData') is not False or
        any(x.get(k) for x in (row,other) for k in ('onLoan','isLoan','loan','isOnLoan')) or
        any('loan' in str(x.get('transferType','')).lower() and
            not (isinstance(x.get('transferType'),dict) and
                 x['transferType'].get('localizationKey')=='transfer_type_back_from_loan'
                 and x['transferType'].get('text','').lower()=='back from loan') for x in (row,other))):return False
    if str(other['teamId'])==str(cid):
        return row==other or bool(row.get('teamName') and row.get('teamName')==other.get('teamName'))
    return reserve_name(row,other,cid)


def reserve_name(row,other,cid):
    """Exact name of an internal squad. This alone does not prove tenure."""
    from squad_pipeline.six_club_validation import CLUBS
    def norm(value):
        import unicodedata
        return ' '.join(''.join(c for c in unicodedata.normalize('NFKD',str(value).lower())
            if not unicodedata.combining(c)).split()).removeprefix('fc ')
    main=norm(CLUBS[cid][0])
    labels={main}
    if main=='barcelona':labels.add('barca')
    if main=='inter milan':labels.add('inter')
    name=norm(row.get('teamName') or row.get('team') or row.get('name') or '')
    if name and name not in labels:return False
    squad=norm(other.get('teamName') or other.get('team') or other.get('name') or '')
    return any(squad==label+' '+suffix for label in labels
               for suffix in ('b','ii','u17','u18','u19','u20','u21','u23','reserves','athletic','atletic'))


def club_anchors(db,pid,cid,day):
    """Return nearest anchors. The caller checks the actual tenure and competing periods.
    A fixed lookback can lose a valid anchor across a winter break or a long absence.
    An isolated match never establishes a management interval.
    """
    tables={x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {'player_match_minutes','matches'}<=tables:return []
    rows=db.execute("""SELECT m.local_date,p.club_id,p.match_id FROM player_match_minutes p
        JOIN matches m USING(match_id) WHERE p.player_id=? AND p.minutes>0
        AND p.participation_status IN ('STARTER','SUBSTITUTE_USED')
        AND m.match_state='COMPLETED' AND p.club_id IN (m.home_id,m.away_id)
        AND m.local_date IS NOT NULL
        ORDER BY m.local_date,p.match_id""",(pid,)).fetchall()
    before=[r for r in rows if r[0]<=day and r[1]==cid]
    after=[r for r in rows if r[0]>=day and r[1]==cid]
    if not before or not after:
        # A substitute can be under club management without playing. This
        # supplements a dated senior spell, never establishes a contract.
        if 'squad_observations' not in tables:return []
        selected=db.execute('''SELECT m.local_date,p.club_id,p.match_id FROM player_match_minutes p
            JOIN matches m USING(match_id) JOIN squad_observations s USING(match_id,player_id,club_id)
            WHERE p.player_id=? AND s.role='bench' AND p.minutes=0 AND p.participation_status='UNUSED_SUBSTITUTE'
            AND m.match_state='COMPLETED' AND p.club_id IN (m.home_id,m.away_id)
            AND m.local_date IS NOT NULL''',(pid,)).fetchall()
        rows=sorted([tuple(r) for r in [*rows,*selected]])
        before=[r for r in rows if r[0]<day and r[1]==cid]
        after=[r for r in rows if r[0]>day and r[1]==cid]
        if not before or not after:return []
    lo,hi=before[-1],after[0]
    if any(lo[0]<=r[0]<=hi[0] and r[1]!=cid for r in rows):return []
    return [tuple(x) for x in (lo,hi)]


def bracketed_day(db,pid,cid,day,start,end,periods,row):
    """A dated request strictly inside a documented spell and two independent appearances."""
    if not start<day<end:return False
    marks=club_anchors(db,pid,cid,day.isoformat())
    if not marks or len({m[2] for m in marks})!=2:return False
    left,right=[datetime.date.fromisoformat(m[0]) for m in marks]
    if not start<left<day<right<end:return False
    for a,b,other in periods:
        if other is row or a>right or (b is not None and b<left):continue
        if not internal_spell(row,other,cid):return False
    return True


def continuous_club(periods,row,start):
    """Prove a same-club transition without guessing a return to the parent club."""
    yesterday=start-datetime.timedelta(days=1)
    prior=[r for a,b,r in periods if b==yesterday and a<b and
           r.get('teamId')==row.get('teamId') and r.get('participantId')==row.get('participantId')
           and r.get('hasUncertainData') is False and str(r.get('appearances','')).isdigit()
           and int(r['appearances'])>0 and r.get('active') is False]
    return len(prior)==1 and not any(r is not row and a<=start and (not b or b>=start)
                                     for a,b,r in periods)


def senior_periods(db,record,cid,days=None):
    """Retrospective senior-team intervals only. Never infer a return or a departure."""
    import gzip,base64
    from ops.cloud.historical_match_report import require,Hold
    from squad_pipeline.identity_sources import next_data
    task=record['task']
    pid,native=task['player'],task['native']
    require(native.isdigit() and re.fullmatch(r'https://www.fotmob.com/players/'+native+r'(?:/[A-Za-z0-9-]+)?/?',record['url']),'PROFILE_URI')
    raw=gzip.decompress(base64.b64decode(record['body'],validate=True))
    if hashlib.sha256(raw).hexdigest()!=record['sha256']:raise ValueError('PROFILE_DIGEST')
    try:
        data=next_data(raw.decode())['data']
        history=data['careerHistory']['careerItems']['senior']['teamEntries']
    except (KeyError,ValueError,TypeError) as e:raise Hold('NO_SENIOR_RECORD') from e
    players=db.execute("""SELECT p.player_id,p.display_name FROM verified_identity_links i JOIN players p USING(player_id)
                         WHERE provider='FotMob' AND provider_player_id=?""",(native,)).fetchall()
    require(len(players)==1 and players[0][0]==pid and str(data.get('id'))==native and data.get('gender') in ('male',None)
            and not data.get('isCoach') and data.get('name') and profile_label(db,pid,native,data['name'],players[0][1]),'PROFILE_IDENTITY_CONFLICT')
    # The local club ID must also be independently bound in the same provider's canonical fixtures.
    from squad_pipeline.six_club_validation import CLUBS
    require(cid in CLUBS,'UNVERIFIED_CLUB_KEY')
    if key(data['name'])!=key(players[0][1]):
        require(db.execute("""SELECT count(DISTINCT match_id) FROM player_match_minutes
                WHERE player_id=? AND club_id=? AND minutes>0""",(pid,cid)).fetchone()[0]>=2,
                'PROFILE_CLUB_CONFLICT')
    periods=[]
    for row in history:
        if not row.get('startDate'):continue
        try:
            start=datetime.datetime.fromisoformat(row['startDate']).date()
            end=datetime.datetime.fromisoformat(row['endDate']).date() if row.get('endDate') else None
        except ValueError as e:raise Hold('AMBIGUOUS_SENIOR_PERIOD')from e
        if not any(r==row for _,_,r in periods):
            periods.append((start,end,row))
    targets=None if days is None else {datetime.date.fromisoformat(d) for d in days}
    for start,end,row in periods:
        if row.get('teamId')!=cid:continue
        # Filter only the tenure being proved. Every competing interval below
        # still participates, including open loans and the two boundary days.
        extension = bool(targets and start in targets and continuous_club(periods,row,start))
        if targets is not None and not extension and not any(start<d and (end is None or d<end) for d in targets):
            continue
        current=end is None
        if current:
            primary=data.get('primaryTeam') or {}
            if (row.get('active') is not True or not isinstance(primary,dict) or
                str(primary.get('teamId',primary.get('id')))!=str(cid)):continue
            # Only retrospective dates strictly inside a documented, still active tenure.
            # No end-of-contract event or future management is inferred.
            end=datetime.date.fromisoformat(record['observed'][:10])
        require(str(row.get('participantId'))==native and row.get('teamGender') in ('male',None) and row.get('hasUncertainData')is False
                and row.get('active') is current and str(row.get('appearances','')).isdigit() and int(row['appearances'])>0
                and start<end<=datetime.date.fromisoformat(record['observed'][:10]),'AMBIGUOUS_SENIOR_PERIOD')
        # Retain only dates strictly inside the documented spell and outside
        # every competing spell, including both of its transition days.
        # A different club's end cannot restart the original tenure. A new
        # independent spell can still qualify on its own evidence.
        step=datetime.timedelta(days=1)
        floor=start if extension else start+step
        spans=[(floor,end)] if floor<end else []
        for a,b,other in periods:
            if other is row:continue
            require(b is None or b>=a,'AMBIGUOUS_SENIOR_PERIOD')
            if targets and internal_spell(row,other,cid):
                if b and all(b<day for day in targets) and reserve_name(row,other,cid):
                    # A past development-team overlap cannot truncate an ongoing
                    # evidenced senior spell. The transition day remains open.
                    continue
                # This only resolves the requested date, not an implied return or a whole contract.
                anchored=set()
                for day in targets:
                    if not start<day<end:continue
                    marks=club_anchors(db,pid,cid,day.isoformat())
                    if marks and all(start.isoformat()<m[0]<end.isoformat() for m in marks):
                        anchored.add(day)
                if anchored==targets:continue
            keep=[]
            for lo,hi in spans:
                if a>=hi or (b is not None and b<lo):
                    keep.append((lo,hi))
                    continue
                if lo<a:keep.append((lo,a))
                if other.get('teamId')==cid and b is not None and b<hi-step:
                    keep.append((b+step,hi))
            spans=keep
        for d in sorted(targets or ()):
            if not any(lo<=d<hi for lo,hi in spans) and bracketed_day(db,pid,cid,d,start,end,periods,row):
                spans.append((d,d+step))
        if not spans or (targets and not any(lo<=d<hi for lo,hi in spans for d in targets)):
            error=Hold('OVERLAPPING_CLUB_PERIOD')
            if targets:
                error.periods=[
                    [r.get('teamId'),r.get('teamName') or r.get('name'),a.isoformat(),
                     b.isoformat() if b else None,r.get('active'),r.get('hasUncertainData'),
                     r.get('transferType'),r.get('onLoan') or r.get('isLoan'),r.get('appearances')]
                    for a,b,r in periods if any(a<=d and (not b or b>=start) for d in targets)]
                error.anchor_dates={d.isoformat():club_anchors(db,pid,cid,d.isoformat()) for d in targets}
            raise error
        for lo,hi in spans:
            yield MembershipEvidence(pid,cid,'FIRST_TEAM',lo.isoformat(),hi.isoformat(),
                                     record['url'],record['sha256'])


def registered_profiles(db,groups,assets,store,work,service):
    """Choose archived captures by verified native ID and exact SQLite evidence digest."""
    from ops.cloud.historical_delivery import download
    import gzip,base64,tarfile
    result={}
    native={str(n):int(p) for n,p in db.execute("SELECT provider_player_id,player_id FROM verified_identity_links WHERE provider='FotMob'") if str(p) in groups}
    eligible={}
    for url,proof,tag,stamp in db.execute("""SELECT source_url,body_sha256,retained_asset_ref,fetched_at
        FROM persistent_source_evidence WHERE provider='FotMob' OR provider IS NULL ORDER BY fetched_at DESC"""):
        m=re.fullmatch(r'https://www.fotmob.com/players/([0-9]+)(?:/[A-Za-z0-9-]+)?/?',url or '')
        if m and m[1]in native and tag in assets and proof:
            eligible.setdefault(tag,{})[proof]=(native[m[1]],m[1],url,stamp)
    def capture(pid,n,url,stamp,body,ref):
        result[str(pid)]=dict(task=dict(player=pid,native=n,provider='FotMob'),status='FOUND',url=url,observed=stamp,
                      body=base64.b64encode(gzip.compress(body,mtime=0)).decode(),sha256=hashlib.sha256(body).hexdigest(),origin=ref)
    if eligible:
        tag=max(eligible,key=lambda k:(len(set(row[0] for row in eligible[k].values())),k))
        if assets[tag]['size']>64000000:raise ValueError('PROFILE_ARCHIVE_LIMIT')
        # The same immutable input may serve several batches in this runner.
        # Verify its bytes again, reuse the path and only retain one transport.
        from squad_pipeline.cloud.quality import sha
        cache=getattr(service,'_historical_profiles',{})
        record=assets[tag]
        archive=cache.get(record['sha256'])
        if archive is None:
            archive=download(store,record,work/'directory.tar.gz')
            cache[record['sha256']]=archive
            service._historical_profiles=cache
        elif archive.stat().st_size!=record['size'] or sha(archive)!=record['sha256']:
            raise ValueError('PROFILE_ARCHIVE_CHANGED')
        total=0
        with tarfile.open(archive,'r|gz')as package:
            for item in package:
                total+=item.size
                if total>600000000:raise ValueError('ARCHIVE_EXPANSION_LIMIT')
                if not item.isfile()or not item.name.endswith('.response') or item.size>5000000:continue
                b=package.extractfile(item).read()
                token=hashlib.sha256(b).hexdigest()
                if token in eligible[tag]:
                    pid,n,url,stamp=eligible[tag][token]
                    if str(pid)not in result or result[str(pid)]['observed']<stamp:capture(pid,n,url,stamp,b,tag)
    for n,pid in sorted(native.items(),key=lambda row:(list(groups).index(str(row[1])),row[0])):
        if (service.client.calls>=getattr(service,'profile_limit',10)
                or ('profile_bytes' in vars(service) and service.bytes>=service.profile_bytes)):break
        if str(pid)in result:continue
        url='https://www.fotmob.com/players/'+n
        dates=[item['date']for item in groups[str(pid)]]
        req=SourceRequest('FotMob','player_history',url,'Verified senior history',
                expected_ids=dict(player=n),context=dict(start=min(dates),cutoff=max(dates),include_club=True),policy='LIVE_ALLOWED')
        before=len(service.client.records)
        got=service.acquire(req)
        from ops.cloud.historical_queue import transport_count
        sent=transport_count(service.client.records[before:])
        if got.outcome=='FOUND':
            meta=got.artifact.metadata
            body=service.store.read(got.artifact)
            capture(pid,n,meta.get('returned_resource_url')or url,meta['response_timestamp'],body,'PUBLIC_PROFILE')
            result[str(pid)]['target_requests']=sent
        else:
            result[str(pid)]=dict(task=dict(player=pid,native=n,provider='FotMob'),status='RETRY' if got.outcome in
                    ('TEMPORARILY_FAILED','RATE_LIMITED','BUDGET_EXHAUSTED') or not sent else 'EXHAUSTED',reason=got.outcome,target_requests=sent)
            if got.outcome in ('ACCESS_RESTRICTED','ROBOTS_DISALLOWED','RATE_LIMITED','BUDGET_EXHAUSTED'):break
    return result


def linked_profiles(db,groups):
    """Only addressable players compete for a batch slot. Leave other obligations open."""
    owners={}
    ids={}
    for pid,native in db.execute("""SELECT player_id,provider_player_id
            FROM verified_identity_links WHERE provider='FotMob'"""):
        key=str(pid)
        owners.setdefault(str(native),set()).add(key)
        if key in groups:ids.setdefault(key,set()).add(str(native))
    return {pid:rows for pid,rows in groups.items() if len(ids.get(pid,()))==1
            and all(re.fullmatch('[1-9][0-9]*',n) and len(owners[n])==1 for n in ids[pid])}


def profile_batches(db,groups,archives,store,work,service,handoff,release_id):
    """Acquire small reusable batches. No candidate writes before origin and body readback."""
    from ops.cloud.historical_delivery import download
    from ops.cloud.historical_batch import write
    from squad_pipeline.cloud.quality import sha
    import time
    entries=list(groups)
    remaining=dict(groups)
    output={}
    receipts=[]
    version=sha(Path(__file__))
    assets={}
    for page in range(1,11):
        rows=store.api('GET',store.base+'/releases/'+str(release_id)+'/assets?per_page=100&page='+str(page))
        assets.update({a['name']:a for a in rows})
        if len(rows)<100:break
    else:raise ValueError('CHECKPOINT_LIST_TRUNCATED')
    while (remaining and service.client.calls<getattr(service,"profile_limit",10)
           and service.bytes<vars(service).get('profile_bytes',service.max_bytes)
           and time.monotonic()<vars(service).get('deadline',float('inf'))):
        requested={}
        for pid in entries:
            if pid in remaining:requested[pid]=remaining[pid]
            if len(requested)==2:break
        binding=digest([handoff['database_sha256'],version,requested,archives])
        path=work/('senior-'+binding+'.json')
        before=service.client.calls
        item=assets.get(path.name)
        if item:
            if not item.get('digest','').startswith('sha256:') or item['size']>16000000:
                raise ValueError('INVALID_PROFILE_BATCH')
            download(store,dict(item,sha256=item['digest'][7:]),path)
            saved=json.loads(path.read_bytes())
            if saved['binding']!=binding:raise ValueError('PROFILE_BATCH_CONFLICT')
            result=saved['records']
            for v in result.values():v['target_requests']=0
        else:
            directory=work/binding
            directory.mkdir()
            result=registered_profiles(db,requested,archives,store,directory,service)
            if not result:
                # No addressable profile in this pair. No attempt or closure is implied.
                for pid in requested:remaining.pop(pid)
                continue
            if any(v['status']=='FOUND'for v in result.values()):
                write(path,dict(binding=binding,records=result))
                item=store.upload(release_id,path)
                if store.download(item['id'],None)!=(path.stat().st_size,sha(path)):
                    raise ValueError('PROFILE_BATCH_READBACK')
        if not result or not set(result)<=set(requested):raise ValueError('PROFILE_BATCH_SCOPE')
        for pid,v in result.items():
            if str(v['task']['player'])!=pid:raise ValueError('PROFILE_BATCH_IDENTITY')
            if v['status']=='RETRY':v['retry_after']=int(time.time())+3600
            remaining.pop(pid)
        output.update(result)
        receipts.append(dict(binding=binding,asset=item['id']if item else None,sha256=sha(path)if item else None,
                       requests=service.client.calls-before,players=sorted(result),
                       verified_responses=sum(v['status']=='FOUND' for v in result.values())))
        if any(v.get('reason')in ('ACCESS_RESTRICTED','ROBOTS_DISALLOWED','RATE_LIMITED','BUDGET_EXHAUSTED')for v in result.values()):break
    return output,receipts


def replay_profiles(db, inventory, capture):
    """Recover existing inputs by exact URL, native identity, timestamp and payload."""
    import base64, gzip
    from collections import defaultdict
    owners=defaultdict(set)
    for pid,native in db.execute("SELECT player_id,provider_player_id FROM verified_identity_links WHERE provider='FotMob'"):
        owners[str(native)].add(pid)
    records=defaultdict(list)
    for url,(observed,_,canonical,sha) in inventory.items():
        link=re.fullmatch(r'https://www.fotmob.com/players/([1-9][0-9]*)(?:/[A-Za-z0-9-]+)?/?',url)
        if not link or not observed:
            continue
        native=link[1]
        if len(owners[native])!=1:
            continue
        pid,=owners[native]
        if str(pid)!=str(canonical):
            continue
        raw=capture(sha)
        if not raw:
            continue
        if hashlib.sha256(raw).hexdigest()!=sha:
            raise ValueError('PROFILE_DIGEST')
        datetime.date.fromisoformat(observed[:10])
        records[str(pid)].append(dict(task=dict(native=native,player=pid,provider='FotMob'),url=url,
            observed=observed,status='FOUND',sha256=sha,
            body=base64.b64encode(gzip.compress(raw,compresslevel=1,mtime=0)).decode()))
    return {k:v[0] for k,v in records.items() if len(v)==1}


def retained_inventory(db, original):
    """The inventory stores canonical IDs. Native IDs come only from provider URLs."""
    from .historical_workload.engine import resume
    material=resume(db,'http')
    withdrawn=set(resume(db,'withdrawn-proofs'))
    inputs={url:row for url,row in original.items() if row[3] not in withdrawn}
    for pid,entry in material.get('pages',{}).items():
        for url,ref in entry.get('captures',{}).items():
            stamp=ref.get('metadata',{}).get('response_timestamp')
            token=ref.get('content_sha256')
            if not token or token in withdrawn or not stamp:
                continue
            if url in inputs:
                if str(inputs[url][2])!=pid:
                    raise ValueError('RETAINED_PROFILE_OWNER')
                if stamp<=inputs[url][0]:
                    continue
            inputs[url]=(stamp,entry.get('binding'),pid,token)
    return inputs


def apply_scoped_profiles(db, profiles, requests):
    """Isolate each player and date. An unrelated overlap cannot invalidate the entire batch."""
    from .historical_match_report import Hold
    if not db.in_transaction:
        raise ValueError('REQUIRES_SCRATCH_TRANSACTION')
    added=[]
    held=[]
    for pid,unit,day in sorted(set(requests)):
        record=profiles.get(str(pid))
        if not record:
            held.append([pid,unit,day,'MISSING_PROFILE'])
            continue
        if record['task']['player']!=pid or record['task']['provider']!='FotMob':
            raise ValueError('PROFILE_WRONG_PLAYER')
        db.execute('SAVEPOINT dated_profile')
        try:
            result=apply_periods(db,record,[dict(unit=unit,date=day)])
        except Hold as exc:
            db.execute('ROLLBACK TO dated_profile')
            held.append([pid,unit,day,str(exc)])
        else:
            if result:
                added.extend(dict(x,unit=unit) for x in result)
            else:
                held.append([pid,unit,day,'NO_ADDITIONAL_COVERAGE'])
        finally:
            db.execute('RELEASE dated_profile')
    return dict(added=added,held=held)


def other_club_day(db,record,cid,pid,day,events):
    """Require provider-bound evidence for exactly one *other* senior club that day."""
    import base64,gzip
    from squad_pipeline.identity_sources import next_data
    from .historical_workload.view import active
    from .historical_national import survey
    if not record or not survey(db,pid,record,day,day):
        return None
    current=active(events,day)
    if cid in current or 'CONFLICT' in current.values():
        return None
    managed=[c for c,s in current.items() if s in ('FIRST_TEAM','LOAN_IN')]
    if len(managed)!=1:
        return None
    other,=managed
    data=next_data(gzip.decompress(base64.b64decode(record['body'])).decode())['data']
    rows=data['careerHistory']['careerItems']['senior']['teamEntries']
    spans=[]
    for r in rows:
        lo=(r.get('startDate') or '')[:10]
        end=(r.get('endDate') or '')[:10]
        if not lo or (end and end<lo) or day in (lo,end):
            return None
        if lo<day and (not end or day<end):
            spans.append(r)
    if len(spans)==2 and current[other]=='LOAN_IN':
        # A concurrent ownership record with no appearances is not a second
        # destination. Only an explicit active borrowing spell is decisive.
        loans=[x for x in spans if x.get('teamId')==other and
               (x.get('transferType') or {}).get('localizationKey')=='on_loan']
        owners=[x for x in spans if x.get('teamId')==cid and x.get('appearances') in (None,0,'0')
                and x.get('hasUncertainData') is False and str(x.get('participantId'))==str(data['id'])]
        if len(loans)==len(owners)==1:
            spans=loans
    if len(spans)!=1:
        return None
    r,=spans
    if (r.get('teamId')!=other or str(r.get('participantId'))!=str(data['id'])
        or r.get('hasUncertainData') is not False or r.get('teamGender') not in (None,'male')
        or not r.get('endDate') and (not r.get('active') or
            str((data.get('primaryTeam') or {}).get('teamId',(data.get('primaryTeam') or {}).get('id')))!=str(other))):
        return None
    if not any(c==other and lo<=day and (not hi or day<hi) and status==current[other]
               and proof==record['sha256'] for c,lo,hi,status,proof in events):
        return None
    if db.execute("""SELECT 1 FROM squad_observations s JOIN matches m USING(match_id)
        WHERE s.player_id=? AND s.club_id=? AND m.local_date=?""",(pid,cid,day)).fetchone():
        return None
    return dict(day=day,club=cid,player=pid,other=other,kind=current[other],url=record['url'],
                sha256=record['sha256'],native=record['task']['native'])


def day_key(cid,pid,day):
    return f'outside/{cid}/{pid}/{day}'


def confirm_outside(db,cid,pid,day,withdrawn=None):
    from .historical_workload.engine import resume
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='historical_workload_state'").fetchone():
        return None
    k=day_key(cid,pid,day)
    if not db.execute("SELECT 1 FROM historical_workload_state WHERE name=?",(k,)).fetchone():
        return None
    r=resume(db,k)
    if withdrawn is None:
        withdrawn=resume(db,'withdrawn-proofs')
    if (r['day']!=day or r['club']!=cid or r['player']!=pid or r['other']==cid
        or r['kind'] not in ('LOAN_IN','FIRST_TEAM') or r['sha256'] in withdrawn):
        return None
    if db.execute("""SELECT 1 FROM club_management_events WHERE player_id=?
        AND verification_status='VERIFIED' AND club_id!=? AND status IN
        ('FIRST_TEAM','LOAN_IN','FIRST_TEAM_INJURED','CLUB_MANAGED_DEVELOPMENT')
        AND coalesce(effective_from,observed_on)<=? AND (end_exclusive IS NULL OR end_exclusive>?)""",
        (pid,r['other'],day,day)).fetchone():
        return None
    return r
