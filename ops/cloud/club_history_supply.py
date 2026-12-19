"""Bounded reuse of retained club histories. No retry rows are created."""
from collections import Counter
import json
import re

from . import paired_recovery as paired
from .club_gap_review import review
from .retained_scope import discover
from squad_pipeline.cloud.quality import sha


def history_link(rec):
    return bool(re.fullmatch(r'https://www[.]fotmob[.]com/players/[1-9][0-9]*',
                             rec.get('requested_url') or rec.get('url','')))


def combine(current, archived):
    """Use an archive for missing player/fixture observations only. Keep contradictory evidence."""
    seen=set()
    result={}
    for source in (current,archived):
        for key,claims in source.items():
            for item in claims:
                mark=json.dumps([item.get(k) for k in ('provider_match_id','player_provider_id',
                    'represented_team_provider_id','home','away','competition_key','kickoff','url')],
                    sort_keys=True)
                if mark not in seen:
                    result.setdefault(key,[]).append(item)
                    seen.add(mark)
    return result


def retained(db,client,work,due,recovery):
    """At most one daily archive including the existing paired and due readers."""
    if due:
        tag=due[0]['archive_tag']
        if not re.fullmatch(r'daily-evidence-[0-9]+',tag):return None,'BAD_TAG'
        path=work/(tag+'.tar.gz')
        if path.is_file() and sha(path)==due[0]['archive_digest']:
            return path,'DUE_ARCHIVE'
        return None,'DUE_ARCHIVE_UNAVAILABLE'
    local=list(work.glob('retained-*.tar.gz'))
    if len(local)==1 and local[0].name=='retained-'+sha(local[0])+'.tar.gz':
        return local[0],'PAIRED_ARCHIVE'
    if local or recovery.get('paired',{}).get('requests'):return None,'PRIOR_ARCHIVE_ATTEMPT'
    if client.budget-client.calls<3:return None,'ARCHIVE_BUDGET'
    for raw, in db.execute("""SELECT candidate_json FROM match_retry_queue
            WHERE provider='FotMob' ORDER BY first_observed_at DESC,match_key"""):
        candidate=json.loads(raw)
        tag=candidate.get('archive_tag','')
        digest=candidate.get('archive_digest','')
        if (candidate.get('task_kind')!='CLUB_CROSSCHECK' or
                not re.fullmatch('daily-evidence-[0-9]+',tag or '') or
                not re.fullmatch('[a-f0-9]{64}',digest or '')):
            continue
        store=paired.cross.release.store('main')
        client.calls+=1
        asset=paired.metadata(store,tag)
        if asset['digest']!='sha256:'+digest:return None,'ARCHIVE_CHANGED'
        client.calls+=2
        return paired.retrieve(store,asset,work),'RETAINED_ARCHIVE'
    return None,'NO_DIGEST_BOUND_ARCHIVE'


def original_reader(client,work,available):
    """One original daily release per invocation, fetched by actual run time, never by team or name."""
    state={'available':available}
    def read(row):
        if not state['available'] or client.budget-client.calls<4:return None
        state['available']=False
        stamp=paired.retry.dt(row['first_observed_at'])
        day=stamp.date().isoformat()
        store=paired.cross.release.store('main')
        client.calls+=1
        try:
            runs=store.api('GET',store.base+'/actions/workflows/data-platform.yml/runs?branch=main&created='+day+'&per_page=50')
            options=[r for r in runs['workflow_runs'] if r['head_branch']=='main' and
                     r['status']=='completed' and r['conclusion']=='success' and
                     paired.retry.dt(r['run_started_at'])<=stamp<=paired.retry.dt(r['updated_at'])]
            if len(options)!=1:return None
            tag='daily-evidence-'+str(options[0]['id'])
            client.calls+=1
            meta=store.api('GET',store.base+'/releases/tags/'+tag)
            assets=[x for x in meta['assets'] if x['name'] in ('daily-evidence.tar.gz','daily-with-audits.tar.gz')]
            if (len(assets)!=1 or meta['draft'] or meta['tag_name']!=tag or
                    not re.fullmatch('sha256:[0-9a-f]{64}',assets[0].get('digest') or '')
                    or not 0<assets[0]['size']<1900000000):return None
            client.calls+=2
            return paired.retrieve(store,assets[0],work)
        except (OSError,RuntimeError,ValueError,TypeError,KeyError):
            return None
    return read


def run(db,client,captures,first,last,work,due,recovery,at):
    from .club_side_review import examiner
    before=client.calls
    profiles=[r for r in captures if history_link(r) and r.get('status')=='SUCCESS']
    scope,_=discover(profiles,db,first,last)
    current=len(scope)
    reason='CURRENT'
    cached=None
    if not scope or due or recovery.get('paired',{}).get('attempts'):
        try:
            cached,reason=retained(db,client,work,due,recovery)
            if cached:
                earlier,_=discover(cached,db,first,last)
                scope=combine(scope,earlier)
        except (OSError,RuntimeError,ValueError,KeyError,paired.cross.ArchiveUnavailable) as exc:
            cached=None
            reason='ARCHIVE_UNAVAILABLE_'+type(exc).__name__
    feed=dict(current_profiles=len(profiles),current_fixtures=current,source=reason,
              retained_sha256=sha(cached) if cached else None,
              status='SUPPLIED' if scope else 'NO_CLUB_CLAIMS' if profiles else 'NO_PROFILE_INPUT')
    available=not (cached or due or recovery.get('paired',{}).get('requests') or reason!='CURRENT')
    evaluate=examiner(db,client,captures,cached,at,original_reader(client,work,available))
    out=review(db,client,captures,first,last,evaluate=evaluate,supplied=(scope,{}))
    out['feed']=feed
    out['requests']=client.calls-before
    out['review_counts']=dict(Counter(x.get('review','NOT_ADMITTED') for x in out['items']))
    return out
