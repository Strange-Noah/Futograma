"""Independent, read-only fact comparison for retained sheets. Never synthesize live sheets."""
from collections import Counter
import gzip
import hashlib
import json
import os
import zlib
import re

from squad_pipeline import canonical_fixture as cf, club_calendar as cal
from squad_pipeline.identity_registry import lookup
from .verified_sides import final_sheet

RULE='independent-club-side-v1'


def require(ok,why):
    if not ok:
        raise ValueError(why)


def fingerprint(db,club,mid):
    if not cf.exists(db,'validation_match_sheets'):
        return None
    args=(club,mid)
    sheets=[tuple(r) for r in db.execute("""select provider,source_sha256,payload_json from validation_match_sheets
        where club_id=? and match_id=? order by provider,source_sha256""",args)]
    if not sheets:
        return None
    facts=[tuple(r) for r in db.execute("""select player_id,participation_status,minutes from player_match_minutes
        where club_id=? and match_id=? order by player_id""",args)]
    identity=[]
    for row in db.execute("""select source_name,player_id,evidence_json from verified_name_aliases
            where player_id in (select player_id from player_match_minutes where club_id=? and match_id=?)
            order by player_id,source_name,evidence_json""",args):
        identity.append(tuple(row))
    dependencies=[]
    for table,where in [('live_sheets','match_id=? AND club_id=?'),
                        ('minute_policy_decisions',"match_id=? AND domain='CLUB'"),
                        ('validation_fact_revisions','match_id=? AND club_id=?')]:
        if cf.exists(db,table):
            dependencies.extend(sorted(cf.encoded(tuple(r)) for r in db.execute(
                'SELECT * FROM '+table+' WHERE '+where,(mid,club) if 'club_id' in where else (mid,))))
    return cf.digest([RULE,club,mid,cf.metadata(db,mid),sheets,facts,identity,dependencies])


def check(db,club,mid,entry,catalog,rec,raw,*,review=None):
    from squad_pipeline.minute_policy import select
    differences=[]
    bridges=[]
    providers=set()
    f,gs=final_sheet(entry,catalog,rec,raw)
    [sheet]=[g for g in gs if g['club_id']==club]
    m=cf.metadata(db,mid)
    fields=m['fields']
    require(cf.instant(f['kickoff'])==cf.instant(fields['kickoff']['value']) and
            fields['kickoff']['state']=='VERIFIED','KICKOFF')
    require(str(f['competition_id'])==m['competition_id'] and
            cal.ordered_names([f[k+'_team'] for k in ('home','away')],
                              [cal.canon(m[k+'_team']) for k in ('home','away')]), 'ORDER')
    require(all((f[k+'_id']==club)==(m[k+'_team_id']=='club:'+str(club))
                for k in ('home','away')), 'SIDE')
    scores=cf.score_fields(f['score'])
    require(set(scores)=={'home_score','away_score'} and all(
        fields[k]['value']==v and fields[k]['state']=='VERIFIED' for k,v in scores.items()), 'SCORE')
    facts={x[0]:tuple(x[1:]) for x in db.execute("""select player_id,participation_status,minutes
        from player_match_minutes where match_id=? and club_id=?""",(mid,club))}
    def slots(players):
        result={(str(p['shirt']),p['role']):p for p in players}
        require(len(result)==len(players)>11 and sum(p['status']=='STARTER' for p in players)==11
                and all(k[0].isdigit() for k in result), 'PARTIAL')
        return result
    require(sheet['complete_squad'] and sheet['complete_events'] and not sheet.get('issues'),'PARTIAL')
    new=slots(sheet['players'])
    previous=[]
    from squad_pipeline.club_calendar import effective_sheets
    for digest,provider,value in effective_sheets(db.execute("""select source_sha256,provider,payload_json
            from validation_match_sheets where match_id=? and club_id=?""",(mid,club))):
        legacy=json.loads(value)
        providers.add(provider)
        require(legacy['match_id']==mid and legacy['club_id']==club and legacy['provider']==provider
                and legacy['complete_squad'] and legacy['complete_events'] and not legacy.get('issues'),'PARTIAL')
        require(legacy['source']['sha256']==digest and legacy['source'].get('path') and db.execute(
            'select 1 from raw_artifacts where sha256=?',(digest,)).fetchone(), 'OLD_LOCATOR')
        previous.append(digest)
        old=slots(legacy['players'])
        require(old.keys()==new.keys(),'BENCH')
        ids=set()
        for slot,p in old.items():
            z=new[slot]
            pid=p['player_id']
            identity=lookup(db,club,z)
            if identity is None and review is not None:
                link=review(db,club,p,z,mid)
                if link:
                    identity=link['pid']
                    bridges.append(link)
            require(pid is not None and pid not in ids and identity==pid,'IDENTITY')
            ids.add(pid)
            require(p['status']==z['status'] and z['derived_minutes'] is not None
                    and pid in facts and facts[pid][0]==z['status'] and facts[pid][1] is not None,'FACT_CONFLICT')
            minutes=p.get('reported_minutes')
            if minutes is None:
                minutes=p.get('derived_minutes')
            if p['status']=='UNUSED_SUBSTITUTE':
                require(minutes in (None,0) and z['derived_minutes']==0 and facts[pid][1]==0,'UNUSED_CONFLICT')
                continue
            else:
                require(minutes is not None,'OLD_MINUTES_UNKNOWN')
            values=(minutes,z['derived_minutes'],facts[pid][1])
            if len(set(values))>1:
                decision=select([dict(status=z['status'],minutes=v,provider=k) for v,k in
                                 zip(values,(provider,'DERIVED_CLOCK','RETAINED_ACCEPTED'))])
                require(review is not None and decision['accepted'] and
                        decision['minutes']==facts[pid][1] and z['status']!='UNUSED_SUBSTITUTE' and
                        (z.get('entry') or z.get('exit')),'MINUTES')
                differences.append(dict(player=pid,minutes=values,entry=z.get('entry'),exit=z.get('exit'),
                                        rule=decision['reason']))
        require(all(v==('NOT_IN_MATCHDAY_SQUAD',0) for pid,v in facts.items() if pid not in ids),'EXTRA')
    require(previous,'NO_OLD_SHEET')
    return dict(status='VERIFIED_INDEPENDENTLY' if providers-{'Sky'} else 'SAME_PROVIDER_RECHECK',
                differences=differences,bridges=bridges,source=rec['url'],digest=rec['sha256'],
                catalog=catalog,previous=sorted(previous),rows=len(facts),squad=len(new))


def due_review(prior,signature,catalog,day):
    """A failed source snapshot is not a certificate for all future snapshots."""
    from datetime import date
    if not prior or prior[0]!=signature or prior[1]!='HELD':return True
    detail=json.loads(prior[2])
    checked=detail.get('checked')
    if detail.get('catalog')!=catalog or not checked:return True
    from squad_pipeline.pending_matches import policy
    elapsed=(date.fromisoformat(day)-date.fromisoformat(checked)).days*24
    return elapsed>=policy()['alternative_after_hours']


def collect(db,client,calendar,entries):
    if not all(cf.exists(db,t) for t in ('club_source_checks','cloud_evidence_blobs','raw_artifacts')):
        return {}
    results=Counter()
    cache={}
    sides=cal.compare(db,calendar)['by_club']
    for cid,scope in sorted(sides.items(),key=lambda x:-x[1]['counts'].get('UNVERIFIED_SHEET',0)):
        for native,mid in scope['matched_by_scope'].items():
            if scope['unresolved'].get('Sky:'+native)!='UNVERIFIED_SHEET':
                continue
            club=int(cid)
            if (club,native) not in entries:
                continue
            item,catalog=entries[club,native]
            unit=cf.digest([cid,mid,native])
            sig=fingerprint(db,club,mid)
            if not sig:
                continue
            prior=db.execute('select signature,state,detail from club_source_checks where scope=? and unit=?',(RULE,unit)).fetchone()
            if not due_review(prior,sig,catalog,calendar['as_of']):
                results['UNCHANGED']+=1
                continue
            url=item['url']
            if not re.fullmatch(r'https://www[.]skysports[.]com/football/[\w-]+/teams/'+native,url):
                continue
            if url not in cache:
                if len(cache)>=8 or client.calls>=client.budget:
                    results['DEFERRED']+=1
                    continue
                try:
                    cache[url]=client.fetch(url,'season_directory',conditional=False)
                except (OSError,ValueError,RuntimeError):
                    cache[url]=({},b'')
            rec,raw=cache[url]
            if rec.get('status')!='SUCCESS' or rec.get('url')!=url:
                results['UNAVAILABLE']+=1
                continue
            digest=hashlib.sha256(raw).hexdigest()
            if digest!=rec.get('sha256') or len(raw)>6000000:
                results['INTEGRITY']+=1
                continue
            try:
                detail=check(db,club,mid,item,catalog,rec,raw)
                state='VERIFIED'
            except (ValueError,KeyError,TypeError,AttributeError,AssertionError,IndexError,StopIteration) as exc:
                state='HELD'
                detail=dict(reason=str(exc)[:100] or type(exc).__name__,digest=digest,source=url,
                            checked=calendar['as_of'],catalog=catalog)
            results[state]+=1
            detail.update(club=club,mid=mid,native=native)
            db.execute('SAVEPOINT independent_side')
            try:
                if prior:
                    prior_detail=json.loads(prior[2])
                    db.execute('insert or ignore into club_source_checks values(?,?,?,?,?,?)',
                        (RULE+'-history',cf.digest([unit,prior_detail]),prior[1],prior[0],prior[2],os.environ['GITHUB_RUN_ID']))
                db.execute('insert or ignore into cloud_evidence_blobs values(?,?)',(digest,gzip.compress(raw,mtime=0)))
                db.execute('insert or replace into club_source_checks values(?,?,?,?,?,?)',
                    (RULE,unit,state,sig,cf.encoded(detail),os.environ['GITHUB_RUN_ID']))
                db.execute('RELEASE independent_side')
            except Exception:
                db.execute('ROLLBACK TO independent_side')
                db.execute('RELEASE independent_side')
                raise
    return dict(results)


def certified(db,cid,native,mid):
    if not cf.exists(db,'club_source_checks') or not cf.exists(db,'cloud_evidence_blobs'):
        return False
    hit=db.execute("""select signature,detail from club_source_checks where scope=? and
                   unit=? and state='VERIFIED'""",(RULE,cf.digest([cid,mid,native]))).fetchone()
    if not hit:
        return False
    try:
        proof=json.loads(hit[1])
        if (proof['mid']!=mid or str(proof['club'])!=cid or proof['native']!=native or
                not hit[0] or hit[0]!=fingerprint(db,int(cid),mid)):
            return False
        row=db.execute('select payload_gzip from cloud_evidence_blobs where payload_sha256=?',
                       (proof['digest'],)).fetchone()
        return bool(row and hashlib.sha256(gzip.decompress(row[0])).hexdigest()==proof['digest'])
    except (ValueError,KeyError,TypeError,EOFError,gzip.BadGzipFile,zlib.error):
        return False
