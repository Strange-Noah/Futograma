"""Reconcile match totals without using them as individual participation evidence."""
from collections import defaultdict,Counter
import json
from .scope import PLAYED

def sheet(side,duration):
    if sum(p['role']=='starters' for p in side)!=11:return None
    sent=[]
    balance=Counter()
    for row in side:
        active=row['role']=='starters'
        for action,t in row.get('events',[]):
            if action=='red' and not active and not any(a=='in' for a,_ in row['events']):continue
            if not isinstance(t,int) or not 0<=t<=duration:return None
            if action=='in':
                if active:return None
                active=True
                balance[t]+=1
            if action in ('out','red'):
                if not active:return None
                active=False
                if action=='out':balance[t]-=1
                else:sent.append(t)
    if any(balance.values()):return None
    return tuple(sorted(sent))

class Audit:
    def __init__(self,db,scope=None):
        self.sides=defaultdict(dict)
        self.lengths=defaultdict(set)
        self.review=defaultdict(set)
        tables={t for t, in db.execute("select name from sqlite_master where type='table'")}
        self.cohorts={}
        if 'cohort' in {t[1] for t in db.execute('pragma table_info(roster_cohort_current)')}:
            self.cohorts={(c,p):k for c,p,k in db.execute("select club_id,player_id,cohort from roster_cohort_current")}
        for mid,home,away in db.execute("select match_id,home_id,away_id from matches"):
            for i,c in enumerate((home,away)):
                if c:self.sides[mid][c]=i
        for mid,d in db.execute("""select match_id,value_json from canonical_field_values
                where field='duration_minutes' and state='VERIFIED' and value_json is not null"""):
            if json.loads(d):self.lengths[mid].add(json.loads(d))
        for raw, in db.execute("select subject from wl_gap where kind='identity_review' and state='OPEN'"):
            mid,c,p=json.loads(raw)
            self.review[mid,c].add(p)
        self.sheets=defaultdict(list)
        for mid,raw in db.execute("""select b.mid,c.payload from wl_binding b join wl_claim c on c.id=b.claim
                where b.domain='CLUB' and json_extract(c.payload,'$.personal') is not 1"""):
            f=json.loads(raw)
            if not f.get('final'):continue
            if f.get('duration'):self.lengths[mid].add(f['duration'])
            for c,i in self.sides[mid].items():
                if len(f.get('sides',[]))>i:self.sheets[mid,c].append(f['sides'][i])

        from .settled_sheet import accepted
        self.settled={}
        for mid,c,h,duration,side in accepted(db,scope):
            self.lengths[mid].add(duration)
            self.sheets[mid,c].append(side)
            self.settled[mid,c]=h

    def compare(self,c,games,rows,exceptions,regulars):
        from .gaps import proved
        kinds={(mid,int(p)):k for mid,p,k,n in exceptions}
        due=defaultdict(list)
        for p,r in regulars.items():
            for mid in r['pending']:due[mid].append(p)
        grouped=defaultdict(dict)
        for (mid,p),value in rows.items():grouped[mid][p]=value
        result={}
        for mid,day in games.items():
            totals=dict(managed=0,outside=0,pending=0,youth_pending=0)
            players=grouped[mid]
            minutes_unknown=[];unproved=[]
            for p,(state,n) in players.items():
                if not proved(state,n):
                    (minutes_unknown if state in PLAYED else unproved).append(str(p))
                if n is None:continue
                k=kinds.get((mid,p),'managed')
                totals[k]+=n
                if k=='pending' and self.cohorts.get((c,p))=='YOUTH':totals['youth_pending']+=n
            totals['other_pending']=totals['pending']-totals['youth_pending']
            raw=sum(totals[k] for k in ('managed','outside','pending'))
            options=self.lengths[mid]
            length=next(iter(options)) if len(options)==1 else None
            observed=set()
            if length in (90,120):
                observed={sheet(s,length) for s in self.sheets[mid,c]}-{None}
            # A sheet without card events may only cover substitutions.
            cards=observed-{()}
            reds=next(iter(cards)) if len(cards)==1 else () if not cards and observed else None
            expected=None if reds is None else length*11-sum(length-t for t in reds)
            missing=sorted(p for p in due[mid] if int(p) not in players)
            diff=raw-expected if expected is not None and not minutes_unknown else None
            starts=sum(state=='STARTER' for state,n in players.values())
            review=sorted(map(str,self.review[mid,c]))
            actions=[]
            if expected is None:actions.append('duration_or_event_sheet')
            if review or starts>11:actions.append('identity_review')
            if diff:actions.append('recheck_timeline')
            if minutes_unknown:actions.append('minutes')
            if unproved or missing:actions.append('participation')
            if totals['pending']:actions.append('dated_membership')
            # Keep side and player identity even when both clubs share a match.
            subjects={
                'identity_review':review or [str(p) for p,(st,_) in players.items() if st=='STARTER'],
                'participation':missing+unproved,'minutes':minutes_unknown,
                'dated_membership':[p for m,p,k,n in exceptions if m==mid and k=='pending']}
            targets=[dict(field=field,club=str(c),match=mid,player=p,reason=field)
                     for field in actions for p in subjects.get(field,[None])]
            result[mid]=dict(targets=targets,day=day,duration=length,reds=list(reds) if reds is not None else None,expected=expected,raw=raw,difference=diff,
                starters=starts,missing_regular=missing,unproved=sorted(unproved),unknown_minutes=sorted(minutes_unknown),
                identity_review=review,actions=actions,**totals)
        return result
