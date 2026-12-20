"""Use the current slot's time, response bytes and real backlog, with no extra worker."""
import time
from urllib.parse import urlsplit
from squad_pipeline.source_interface import SourceService,SourceAcquisitionResult


def family(url):
    host=urlsplit(url).hostname
    if host=='www.skysports.com':return 'sky'
    if host=='www.11v11.com':return 'calendar'
    if host=='www.fotmob.com':return 'club'
    return 'reports'


class HistoricalService(SourceService):
    def configure(self,prior,policy,deadline):
        self.policy=policy
        self.deadline=deadline
        self.holds={}
        old=prior.get('provider_hold',{})
        if old.get('policy')==policy:
            for host in ('www.fotmob.com','www.skysports.com'):
                self.holds[host]=old['reason']
        for host,row in prior.get('origin_holds',{}).items():
            if row['policy']==policy and row.get('until',float('inf'))>time.time():
                self.holds[host]=row['reason']

    def acquire(self,request,prior=None):
        if prior is not None:return super().acquire(request,prior)
        host=urlsplit(request.target_url).hostname
        if host in self.holds or time.monotonic()>=self.deadline:
            return SourceAcquisitionResult('BUDGET_EXHAUSTED',reason=self.holds.get(host,'REVIEW_DEADLINE'))
        result=super().acquire(request)
        if result.outcome in ('ACCESS_RESTRICTED','ROBOTS_DISALLOWED','RATE_LIMITED'):
            self.holds[host]=result.outcome
        return result

    def checkpoint(self,prior,now):
        records={}
        for host,reason in self.holds.items():
            item=dict(reason=reason,policy=self.policy)
            if reason=='RATE_LIMITED':
                old=prior.get('origin_holds',{}).get(host,{})
                item['until']=old.get('until',0) if old.get('until',0)>now else now+3600
            records[host]=item
        return records


def allocation(deadline,profiles,urls,sky_jobs,preview,windows,now):
    # Each live URL competes once. Redirects and robots share the client budget.
    routine=sum(t['task_type'].endswith('_SOURCE') and t['status'] in ('READY','RETRY','DEFERRED')
                and t['retry_after']<=now and t['attempts']<3 for t in preview)
    sky=sum(1 for j in sky_jobs.values() if not j['refs'] or any(not r.get('token') for r in j['refs'].values()))
    demand=[2*len(profiles),len(urls)+2*sky,2*routine]
    # Allow for the redirect handshake and a newly discovered host in each active queue.
    demand=[v+2 if v else 0 for v in demand]
    cap=max(0,int((deadline-time.monotonic())//2))
    # Ordinary work runs last and automatically inherits any unused slots.
    total=cap if routine else min(cap,sum(demand))
    ratio=min(1,cap/max(1,sum(demand)))
    people=int(ratio*demand[0])
    review=int(ratio*sum(demand[:2]))
    return dict(profile=people,review=review,routine=total-review,total=total,
                waiting=routine,windows=windows,sky=sky,transport_capacity=cap)


def yield_state(prior,software,delta,attempts,closed):
    former=prior.get('route_yield',{}) if prior.get('code')==software else {}
    net={}
    if delta:
        for field in ('missing','conflicts'):
            block=delta[field]
            for kind,n in block['removed'].items():
                net[kind]=n-block['added'].get(kind,0)
    result={}
    for route,keys in {'profiles':['PLAYER_HISTORY_REQUIRED','MANAGEMENT_INTERVAL'],
                       'calendar':['INDEPENDENT_TEAM_CALENDAR'],
                       'sky':[], 'reports':['VERIFY_TEAM_INTERVAL','POSITIVE_PARTICIPATION_MINUTES'],
                       'club':[]}.items():
        gain=closed.get(route,0)+sum(max(0,net.get(k,0)) for k in keys)
        count=attempts.get(route,0)
        empty=0 if gain else former.get(route,{}).get('empty',0)+int(count>0)
        result[route]=dict(attempts=count,gain=bool(gain),empty=empty)
    return result
