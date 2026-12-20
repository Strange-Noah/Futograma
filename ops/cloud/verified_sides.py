"""Isolated, evidence-bound club repair. No production transport or scheduling."""
import copy
import hashlib
import html
import json
import os
import re
import sqlite3
import traceback
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from squad_pipeline import canonical_fixture as cf, live_parse
from squad_pipeline.club_calendar import CLUB_FEEDS, SKY_LABELS, checked_result
from squad_pipeline.core import ROOT
from squad_pipeline.identity_pipeline import persist_verified_alias
from squad_pipeline.identity_registry import lookup
from squad_pipeline.identity_sources import key, next_data
from squad_pipeline.live_parse import canon, catalogs, sky_detail
from squad_pipeline.source_redirects import fetch_public_redirects, fetch_fixture_discovery
from . import club_reconciliation as cross, club_side_review as side
from .club_bound_identity import (known, observations, prepare_bound, independent_pattern,
                                  recover_binding, roster_identity)
from .club_gap_review import fingerprint, shortlist, verify, targets
from .club_identity_review import profiles


def covered(db,club,mid):
    from squad_pipeline.club_calendar import roster
    return mid and roster(db,mid,club)=='COMPLETE'


def empty(db, club, day):
    return not db.execute("SELECT 1 FROM player_match_minutes JOIN matches USING(match_id) WHERE club_id=? AND local_date=?",
                          (club, day)).fetchone()


def final_sheet(cat, catalog, rec, detail):
    result=checked_result(cat,rec,detail)
    if result['status']!='FT':raise ValueError('NO_FINAL_RESULT')
    label=cat['catalog_competition']
    # Make the parser's lookup local. Never update global competition policy.
    from types import FunctionType
    def scoped(func,ns):
        return FunctionType(func.__code__,ns,func.__name__,func.__defaults__,func.__closure__)
    ns=dict(vars(live_parse),COMP={**live_parse.COMP,label:SKY_LABELS[label]})
    ns['fixture']=scoped(live_parse.fixture,ns)
    ns['sky_competition']=scoped(live_parse.sky_competition,ns)
    fx,sheets=scoped(sky_detail,ns)(detail.decode(),dict(rec,catalog_candidate=dict(cat,catalog_source=catalog)))
    assert fx['match_date']==cat['date'] and fx['kickoff']==result['kickoff']
    assert [fx[k+'_team'] for k in ('home','away')]==[cat['catalog_home'],cat['catalog_away']]
    return fx,sheets




def observed_pair(db,units,scope,inputs,n):
    """Full participant cross-check for alias evidence. Never apply a partial squad."""
    unit=units[n-1];club=unit['club'];day=unit['date']
    [(fid,claims)]=shortlist(scope,club,day).items()
    sheets={};checks=[]
    for provider,parser in [('Sky',sky_detail),('Torlytics',live_parse.torly_detail)]:
        rec,body,row=inputs['sample',provider,n]
        original=json.loads(row['evidence_json'])['source']
        assert row['provider']==provider and row['club_id']==club and row['match_date']==day
        assert original['url']==row['url']==rec['url'] and rec['status']=='SUCCESS'
        assert hashlib.sha256(body).hexdigest()==original['sha256']==rec['sha256']
        fx,ss=parser(body.decode(),dict(rec,catalog_candidate=json.loads(row['candidate_json'])))
        [s]=[x for x in ss if x['club_id']==club]
        assert fx['match_date']==day
        assert all(str(fx['competition_id'])==x['competition_key'] and cross.instant(fx['kickoff'])==cross.instant(x['kickoff'])
                   and str(x['provider_match_id'])==str(fid) and all(canon(x[k]['name'])==fx[k+'_team'] for k in ('home','away'))
                   and str(x['home' if fx['home_id']==club else 'away']['id'])==str(club) for x in claims)
        checks.append((fx['home_team'],fx['away_team'],fx['score'],cross.instant(fx['kickoff'])))
        sheets[provider]=s
    assert checks[0]==checks[1]
    left,right=sheets['Sky'],sheets['Torlytics']
    def active(s):return [p for p in s['players'] if p['status'] in ('STARTER','SUBSTITUTE_USED')]
    primary=active(left)
    assert len(primary)==len(active(right))>=11
    secondary=[]
    for raw in active(right):
        [p]=[p for p in primary if str(p['shirt'])==str(raw['shirt']) and p['role']==raw['role']]
        assert (p['status'],p['derived_minutes'])==(raw['status'],raw['derived_minutes'])
        pid=lookup(db,club,raw)
        assert pid is not None and lookup(db,club,p) in (None,pid)
        [(native,)]=db.execute("select provider_player_id from verified_identity_links where provider='FotMob' and player_id=?",(pid,)).fetchall()
        assert known(db,'FotMob',native)==pid
        secondary.append(dict(provider_player_id=native,participation_status=raw['status'],minutes=raw['derived_minutes']))
    sample=observations(club,day,primary,secondary,claims,left['source']['sha256'],right['source']['sha256'])
    assert sample and len(set(sample['claims'])&{i[0] for i in sample['right']})>=2
    return sample

def retained_pair(db,club,fx,sheet,claims,record,body,row):
    """Pair original Torlytics links with native player histories, never a mismatched detail."""
    from squad_pipeline.pending_matches import key as retry_key
    cand=json.loads(row['candidate_json'])
    original=json.loads(row['evidence_json'])['source']
    assert row['provider']=='Torlytics' and row['club_id']==club and row['match_key']==retry_key(cand)
    assert row['state']=='QUARANTINED' and row['match_date']==fx['match_date']
    assert record['url']==row['url']==original['url'] and record['status']=='SUCCESS'
    assert record['sha256']==hashlib.sha256(body).hexdigest()==original['sha256']
    assert record['sha256']!=sheet['source']['sha256']
    match,sides=live_parse.torly_detail(body.decode(),dict(record,catalog_candidate=cand))
    [other]=[s for s in sides if s['club_id']==club]
    assert all(fx[k]==match[k] for k in ('home_team','away_team','score','match_date'))
    assert str(fx['competition_id'])==str(match['competition_id'])
    assert cross.instant(fx['kickoff'])==cross.instant(match['kickoff'])
    assert len(other['players'])==len(sheet['players'])>=11
    c=claims[0]
    assert all(str(fx['competition_id'])==x['competition_key'] and cross.instant(x['kickoff'])==cross.instant(fx['kickoff'])
               and x['provider_match_id']==c['provider_match_id'] and x['home']==c['home'] and x['away']==c['away']
               for x in claims)
    assert all(canon(c[k]['name'])==fx[k+'_team'] for k in ('home','away'))
    assert str(c['home' if fx['home_id']==club else 'away']['id'])==str(club)
    native={str(x['player_provider_id']) for x in claims if str(x['represented_team_provider_id'])==str(club)}
    result=[];seen=set()
    for raw in other['players']:
        [p]=[p for p in sheet['players'] if (p['role'],str(p['shirt']))==(raw['role'],str(raw['shirt']))]
        assert (p['status'],p['derived_minutes'])==(raw['status'],raw['derived_minutes'])
        pid=lookup(db,club,raw)
        assert pid is not None and pid not in seen and known(db,'Torlytics',raw['provider_key']) in (None,pid)
        seen.add(pid)
        [(fid,cert)]=db.execute("SELECT provider_player_id,evidence_json FROM verified_identity_links WHERE provider='FotMob' AND player_id=?",(pid,)).fetchall()
        assert known(db,'FotMob',fid)==pid
        names=json.loads(cert)['source_record']['names']
        assert names and str(fid).isdigit()
        result.append(dict(name=names[0],provider_player_id=str(fid),role=raw['role'],shirt=raw['shirt'],
                           participation_status=raw['status'],minutes=raw['derived_minutes'],torlytics=raw['provider_key']))
    assert len(native & {r['provider_player_id'] for r in result if r['minutes']})>=2
    return dict(record,provider='Torlytics',provider_match_id=row['provider_match_id'],
                history_match=c['provider_match_id'],history_support=sorted(native),
                roster_keys=[x['torlytics'] for x in result]),result

def batch(db,cl,units,plan,inputs,scope,retained,first,last,show,*,active=None,save=None):
    if not __debug__ or db.in_transaction:raise RuntimeError('REVIEW_RUNTIME')
    def rows(sql,args=()):return [tuple(x) for x in db.execute(sql,args)]
    target={(mid,club):f for mid,club,f in targets(db,first,last)}
    cfg=json.loads((ROOT/'ops/cloud/runtime.json').read_text())['club_recovery']['identity_directories']
    attested={fid:(url,h) for fid,url,h in plan['profiles']}
    seen_profiles={}
    accepted=[]
    verified={};observation={};directory={};trials=[]
    cache={};descriptors={}
    def attach(pp,mm,day,club):
        fid=str(mm['provider_player_id'])
        pid=known(db,'FotMob',fid)
        srcs=roster_identity(db,club,pid,fid,day)
        official=[s for s in srcs if s.get('authority')=='OFFICIAL' and s.get('provider_ids')]
        assert official and any(s.get('provider')=='FotMob' and s.get('birth_date') and (key(mm['name']) in {key(q) for q in s['names']} or (len(pp['name'].split())==1 and any(key(pp['name']) in set(map(key,name.split())) for name in s['names']))) for s in srcs)
        assert len(set(s['provider'] for s in srcs if s.get('birth_date')))>=2
        evidence=dict(fid=fid,pid=str(pid),label=pp['name'],certificates=sorted(set(s['source_sha256'] for s in srcs)),day=day)
        links=[item for item in plan.get('club_cards',[]) if item['club']==club and item['fid']==fid]
        if links:
            from .club_card import verify_card
            [item]=links
            evidence.update(verify_card(db,club,pid,fid,day,pp['name'],mm['name'],item,cl))
        elif fid in attested:
            url,prior=attested[fid]
            assert known(db,'Torlytics',url)==pid
            if url not in seen_profiles:seen_profiles[url]=cl.fetch(url,'identity_profile',conditional=False)
            rec,b=seen_profiles[url]
            assert rec['status']=='SUCCESS' and rec['url']==url and re.fullmatch('https://torlytics[.]de/spieler/[a-z0-9-]+',url) and rec['sha256']==hashlib.sha256(b).hexdigest()
            page=html.unescape(re.sub('<[^>]+>',' ',b.decode()))
            assert key(pp['name']) in key(page) and len(pp['name'].split())>=2
            evidence.update(rule='VERIFIED_PROVIDER_FULL_NAME',url=url,digest=rec['sha256'],prior=prior)
        else:
            if len(pp['name'].split())==1:
                pattern=independent_pattern(club,pp,fid,day,list(observation.values()))
                assert pattern and len(pattern)>=5 and any(key(pp['name']) in set(map(key,name.split())) for s in official for name in s['names'])
                evidence.update(rule='VERIFIED_CROSS_MATCH_MONONYM',pattern=pattern)
                pp['original_provider_key']=pp['provider_key']
                pp['provider_key']='fotmob:'+fid
                return evidence
            if not any(s.get('birth_date') for s in official):
                from urllib.parse import urlsplit
                assert club==8636
                catalog='https://www.inter.it/en/teams/first-team'
                def get_card(url):
                    r,b=fetch_public_redirects(cl,url,'official_identity',allowed_hosts={'www.inter.it'},path_allowed=lambda p:p==urlsplit(url).path)
                    assert r['status']=='SUCCESS' and r['url']==url and hashlib.sha256(b).hexdigest()==r['sha256']
                    return r,next_data(b.decode())
                if 'catalog' not in directory:
                    directory['catalog']=get_card(catalog)
                origin,doc=directory['catalog']
                assert doc['page']['slug']=='first-team'
                if 'card'+fid not in verified:
                    stable=[r for r in srcs if r.get('provider')=='Torlytics']
                    options={key(n) for r in srcs for n in r['names']}
                    def display(p):return (p['firstName']+' '+p['lastName']).strip()
                    cards=[p for p in doc['players'] if (p.get('team') or {}).get('slug')=='first-team']
                    relevant=[p for p in cards if key(display(p)) in options or key(p['slug'].replace('-',' ')) in options]

                    assert len(relevant)==1
                    [card]=relevant
                    assert re.fullmatch('[a-z0-9-]+',card['slug'])
                    url=catalog+'/player/'+card['slug']
                    rec,details=get_card(url)
                    bio=details['player']
                    uid=bio['sys']['id']
                    assert uid and uid==card['sys']['id'] and bio['slug']==card['slug'] and display(bio)==display(card)
                    assert key(display(card)) in options and known(db,'Inter',uid) in (None,pid)
                    dob=date.fromisoformat(bio['dateOfBirth'][:10]).isoformat()
                    assert {dob}=={s['birth_date'] for s in srcs if s.get('birth_date')}
                    verified['card'+fid]=dict(official=uid,dob=dob,official_hash=rec['sha256'],url=url,catalog=origin['sha256'])
                evidence.update(verified['card'+fid])
            selected=[];disagreements=[]
            token=hashlib.sha256((str(club)+'|'+key(pp['name'])).encode()).hexdigest()
            for sample in observation.values():
                if not sample or sample['club']!=club:continue
                left={n:(s,m) for n,s,m in sample['left']}
                right={n:(s,m) for n,s,m in sample['right']}
                if token not in left:continue
                a,b=left[token],right[fid]
                if a==b:selected.append(sample)
                else:
                    assert a[0]==b[0] and abs(a[1]-b[1])==1
                    disagreements.append([sample['day'],a,b])

            assert len(disagreements)<=1 and len(selected)>=3
            pattern=independent_pattern(club,pp,fid,day,selected)
            assert pattern
            evidence.update(rule='VERIFIED_CROSS_MATCH',pattern=pattern,disagreements=disagreements)
        pp['original_provider_key']=pp['provider_key']
        pp['provider_key']='fotmob:'+fid
        return evidence

    def prior_person(club,day,pp,mm,native):
        if native not in cache:cache[native]=directory[club](pp['name'],native)
        person,card,proof=cache[native]
        assert key(pp['name'])==key(mm['name']) and person.birth_date and str(club) in map(str,card.official_clubs)
        [(pid,url)]=rows("select p.player_id,v.provider_player_id from players p join verified_identity_links v using(player_id) where p.display_name=? and v.provider='Torlytics'",(pp['name'],))
        assert known(db,card.provider,proof['card']) in (None,pid)
        assert re.fullmatch('https://torlytics[.]de/spieler/[a-z0-9-]+',url) and known(db,'Torlytics',url)==pid
        if url not in cache:cache[url]=cl.fetch(url,'identity_profile',conditional=False)
        rec,b=cache[url]
        assert rec['status']=='SUCCESS' and rec['url']==url and rec['sha256']==hashlib.sha256(b).hexdigest()
        body=html.unescape(b.decode()).replace(chr(92)+'"', '"')
        found=re.findall(r'.{0,38}'+re.escape(person.birth_date)+r'.{0,20}',body)

        assert any(re.search('birth|geburt|born',part,re.I) for part in found)
        assert key(pp['name']) in key(re.sub('<[^>]*>',' ',body))
        assert not rows("select 1 from verified_identity_links where player_id=? and provider='FotMob'",(pid,))
        assert not rows("select 1 from player_affiliations where player_id=? and club_id!=? and verification_status='VERIFIED' and coalesce(start_date,'')<=? and coalesce(end_date,'9999')>=?",(pid,club,day,day))
        outcome=dict(identity_status='VERIFIED',player_id=str(pid),identity_proof=proof['proofs'],prior_sha256=[rec['sha256']],no_management_assertion=True)
        for source in (person,card):persist_verified_alias(db,source,dict(outcome,source_record=source.evidence()),day)
        return dict(fid=native,card=proof['card'],previous=str(pid),sha=rec['sha256'],profile=person.source_sha256,official=card.source_sha256)

    def obtain(n,club,day,mid,fx,sheet,entry,f):
        [(fid,claims)]=[(i,v) for i,v in shortlist(scope,club,day).items()
                        if cross.instant(v[0]['kickoff'])==cross.instant(fx['kickoff'])]
        claim=claims[0]
        detail=retained.get((claim['url'],str(fid)))
        alternate=inputs.get(('Torlytics',n))
        if not alternate:src,raw=detail or fetch_fixture_discovery(cl,claim['url'],'independent_club_directory')
        mapping=None
        if str(f['competition_id'])!=claim['competition_key']:
            assert not alternate
            from squad_pipeline.international_fotmob import payload
            general=payload(raw.decode())['general']
            comp=str(general.get('parentLeagueId') or general.get('leagueId'))
            mapping=[str(f['competition_id']),comp,fx['competition']]
            assert mapping in plan['namespace'] and comp==claim['competition_key']
            assert fx['competition']==general.get('leagueName')
            f=dict(f,competition_id=comp)
        if alternate:
            src,players=retained_pair(db,club,fx,sheet,claims,*alternate)
            sheet['source']['retained_support']=src
        else:players=verify(claims,club,f,src,raw)
        aliases=[k for k in ('home','away') if f[k+'_team']!=canon(claim[k]['name'])]
        digest=sheet['source']['sha256']
        if not aliases and not mapping:
            observation[club,day]=observations(club,day,sheet['players'],players,claims,digest,src['sha256'])
        if n in plan['observations'] or n is None or (active is not None and n not in active):return
        if entry is None:assert not aliases and not mapping
        issue=dict(n=n,club=club,day=day,fid=fid,primary=digest,secondary=src['sha256'],
                   mapping=mapping,aliases=aliases,retained=bool(detail or alternate),secondary_provider='Torlytics' if alternate else 'FotMob')
        trials.append((n,club,day,mid,entry,fx,sheet,src,players,claims,issue))

    def problem(n,err):
        show('HOLD',n=n,reason=type(err).__name__+':'+str(err)[:210],
             lines=[(x.name,x.lineno) for x in traceback.extract_tb(err.__traceback__)[-4:]])
    for n in plan['targets']+plan['observations']:
        try:
            u=units[n-1];club=u['club'];mid=u['fixture'];day=u['date']
            if active is not None and n not in active:
                # Other missing sides can depend on an already admitted match.
                # Reparse source bytes for observation only, never read its facts as evidence.
                rec,b,row=inputs['original',n]
                candidate=json.loads(row['candidate_json'])
                if rec['url']!=candidate['url'] or rec['sha256']!=hashlib.sha256(b).hexdigest():
                    raise ValueError('OBSERVATION_SCOPE')
                fx,sheets=sky_detail(b.decode(),dict(rec,catalog_candidate=candidate))
                [sheet]=[x for x in sheets if x['club_id']==club]
                assert fx['match_date']==day and str(fx['home_id'] if fx['home_id']==club else fx['away_id'])==str(club)
                obtain(n,club,day,mid,fx,sheet,None,fx)
                continue
            if covered(db,club,mid):
                show('PRESENT',n=n)
                continue
            f=target[mid,club]
            entry=side.primary(db,mid,club,f)
            rec,b=inputs[n]
            fx,sheet=side.inspect_sheet(db,mid,club,f,entry,rec,b)
            obtain(n,club,day,mid,fx,sheet,entry,f)
        except (ValueError,AssertionError,LookupError,RuntimeError,OSError,TypeError,AttributeError) as err:problem(n,err)

    extra={(u['club'],u['day']):u for u in plan['calendar']}
    for club,day in sorted(set(extra)|set(map(tuple,plan['samples']))):
        n=extra.get((club,day),{}).get('id')
        try:
            mid=extra.get((club,day),{}).get('fixture')
            if active is not None and n not in active:n=None
            if n is not None and covered(db,club,mid):
                show('PRESENT',n=n)
                continue
            _,slug=CLUB_FEEDS[club]
            month=day[:7]+'-01'
            if (club,month) not in descriptors:
                url='https://www.skysports.com/'+slug+'-scores-fixtures/'+month
                sr,b=cl.fetch(url,'season_directory',conditional=False)
                assert sr['status']=='SUCCESS' and sr['url']==url and sr['sha256']==hashlib.sha256(b).hexdigest()
                descriptors[club,month]=(sr,list(catalogs(b.decode(),'Sky',club,month)))
            sr,entries=descriptors[club,month]
            choices=[x for x in entries if x['date']==day]
            if len(choices)>1 and mid:
                choices=[x for x in choices if all(x['catalog_'+k]==target[mid,club][k+'_team']
                                                   for k in ('home','away'))]
            [cat]=choices
            rec,detail=cl.fetch(cat['url'],'match_detail',conditional=False)
            fx,ss=final_sheet(cat,sr,rec,detail)
            [sheet]=[s for s in ss if s['club_id']==club]
            if n is not None:
                refs=rows("select match_id from canonical_fixture_sources where domain='CLUB' and provider='Sky' and provider_match_id=?",(cat['catalog_provider_id'],))
                assert refs==([(mid,)] if mid else [])
                assert not mid or mid in side.registered_on(db,club,day)
                if mid:
                    f=target[mid,club]
                    assert all(f[k]==fx[k] for k in ('home_team','away_team','score'))
                    assert str(f['competition_id'])==str(fx['competition_id']) and cross.instant(f['kickoff'])==cross.instant(fx['kickoff'])
            obtain(n,club,day,mid,fx,sheet,None,fx)
        except (ValueError,AssertionError,LookupError,RuntimeError,OSError,TypeError,AttributeError) as err:problem(n or day,err)

    for n in plan.get('support',[]):
        try:
            obs=observed_pair(db,units,scope,inputs,n)
            observation[obs['club'],obs['day']]=obs
            show('SUPPORT',n=n,count=len(obs['left']),primary=obs['primary'],secondary=obs['secondary'])
        except (ValueError,LookupError,AssertionError) as err:problem('support-'+str(n),err)

    for n,club,day,mid,entry,fx,sheet,src,players,claims,issue in trials:
        try:
            db.execute('BEGIN IMMEDIATE')
            assert not covered(db,club,mid)
            previous={r[0]:r[1:] for r in rows('select player_id,minutes,participation_status from player_match_minutes where club_id=? and match_id=?',(club,mid))}
            bridges=[]
            for pp in sheet['players']:
                [mm]=[x for x in players if (x['role'],str(x['shirt']))==(pp['role'],str(pp['shirt']))]
                native=str(mm['provider_player_id'])
                if known(db,'FotMob',native) is None:
                    if club not in directory:directory[club]=profiles(cl,cfg[str(club)],club)
                    def proof_for(name,fid):
                        if (club,fid) not in verified:verified[club,fid]=directory[club](name,fid)
                        return verified[club,fid]
                    if lookup(db,club,pp) is None and rows("select 1 from players p join verified_identity_links v using(player_id) where p.display_name=? and v.provider='Torlytics'",(pp['name'],)):
                        bridges.append(prior_person(club,day,pp,mm,native))
                    else:
                        bridges.append(recover_binding(db,club,pp,mm,proof_for,day))
            proof,issues=prepare_bound(db,club,day,sheet['players'],players,claims)
            if issues:
                for pp in sheet['players']:
                    if lookup(db,club,pp) is not None:continue
                    [mm]=[x for x in players if (x['role'],str(x['shirt']))==(pp['role'],str(pp['shirt']))]
                    try:bridges.append(attach(pp,mm,day,club))
                    except (ValueError,AssertionError,KeyError) as err:
                        show('IDENTITY',n=n,player=pp['name'],fid=mm['provider_player_id'],why=str(err)[:65],line=traceback.extract_tb(err.__traceback__)[-1].lineno)
                more,issues=prepare_bound(db,club,day,sheet['players'],players,claims)
                proof+=more
            if issues:raise ValueError(str(issues))
            if issue['aliases'] or issue['mapping']:
                issue['scope']=side.isolated_scope(db,mid,club,fx,sheet,players,claims)
            sheet['source']['identity_bridges']=proof+bridges
            sheet['source']['fixture_check']=dict(issue)
            if active is not None:sheet['source']['reviewed_bundle']=cl.digest
            fid=issue['fid']
            q=rows("SELECT state FROM match_retry_queue WHERE provider='FotMob' AND provider_match_id=? AND club_id=?",(fid,club))
            if q:raise ValueError('INDEPENDENT_QUEUE_REVIEW')
            if entry:
                k=entry[0]['match_key']
                report=dict(status='REVIEW_CANDIDATE',capture='ORIGINAL',issues=issues,queue=q,candidates=[fid],
                            primary_digest=issue['primary'],digest=src['sha256'],
                            fingerprint=fingerprint([issue,entry,proof,bridges]))
                out=side.disposition(db,mid,fx,sheet,players,src,entry,datetime.now(timezone.utc),report,club_backfill_key=k)
                issue.update(key=k,clock=report['clock'],review=report['review'])
            elif mid:
                out=side.apply_verified(db,mid,fx,sheet,players,src,last)
            else:
                side.require_distinct(db,club,fx)
                c=claims[0];s=sheet

                other='away' if fx['home_id']==club else 'home'
                peer=c[other]
                assert str(peer['id']).isdigit() and str(peer['id'])!=str(club)
                assert canon(peer['name'])==fx[other+'_team']
                assert len(set(item['player_provider_id'] for item in claims if str(item['represented_team_provider_id'])==str(club)))>=2

                import uuid
                ev=dict(sha256=src['sha256'],primary=s['source']['sha256'],match=fid,source=src['url'],status='VERIFIED_EXACT_PAIR')
                alias=(fx.get('source_team_names') or {}).get(other,fx[other+'_team'])
                entity=cf.resolve_entity(db,'TEAM','FotMob',alias=peer['name'],provider_id=str(peer['id'])) or cf.resolve_entity(db,'TEAM',s['provider'],alias)
                if not entity:
                    entity='team_'+uuid.uuid4().hex
                    cf.entity(db,'TEAM',entity,peer['name'])
                cf.assert_alias(db,'TEAM','FotMob',peer['name'],entity,ev,provider_id=str(peer['id']))
                cf.assert_alias(db,'TEAM',s['provider'],alias,entity,ev)

                out=cross.reconcile(db,fx,sheet,players,src,os.environ['GITHUB_RUN_ID'],last,{}, {},cross.official_fetcher(None,{},{}))
                mid=out['match_id']
                assert out['status']=='NEW_MATCH'
            assert db.in_transaction and out['repeat']=='UNCHANGED' and out['match_id']==mid and not out['updated_rows']
            assert mid in side.registered_on(db,club,day)
            roster={lookup(db,club,x):(x['derived_minutes'],x['status']) for x in sheet['players']}
            assert None not in roster and len(roster)==len(players)
            facts=rows('select player_id,minutes,participation_status from player_match_minutes where club_id=? and match_id=?',(club,mid))
            for pid,m,status in facts:
                assert (m,status)==roster.pop(pid,(0,'NOT_IN_MATCHDAY_SQUAD'))
            assert not roster and len(facts)==len(previous)+out['inserted_rows']
            assert previous.items()<={p:(m,s) for p,m,s in facts}.items()
            issue.update(mid=mid,rows=out['inserted_rows'],minutes=sum(x[1] for x in facts if x[0] not in previous),squad=len(players),
                         outside=len(facts)-len(players),repeat=out['repeat'],certificates=proof+bridges)
            if save:save(issue)
            db.commit()
            accepted.append(issue)
            show('ACCEPT',**{k:v for k,v in issue.items() if k!='certificates'})
        except (ValueError,AssertionError,LookupError,RuntimeError,OSError,TypeError,AttributeError) as err:
            db.rollback()
            problem(n,err)
        except (cross.IdentityError,cross.Conflict) as err:
            db.rollback()
            if str(err)=='NON_IDEMPOTENT_REPLAY':raise
            problem(n,err)
    return accepted
