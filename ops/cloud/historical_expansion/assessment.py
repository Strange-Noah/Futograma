"""Reassess actual signals against dated facts. Preserve missed opportunities as such."""
from collections import defaultdict
import json
from datetime import date
import re
from ops.cloud.historical_national import classify
from ops.cloud.historical_workload import facts
from squad_pipeline.international_store import digest
from .intake import read,require,data,previous
from .rosters import canonical
from .corroboration import source
from .periods import clean
from .tenure import text


def pair(sides):
    names={'republicofireland':'republicofireland','irelandu21':'republicofirelandu21',
           'republicofirelandu21':'republicofirelandu21'}
    return tuple(sorted(names.get(canonical(s),canonical(s)) for s in sides))


def nearby(a,b):
    return abs((date.fromisoformat(a)-date.fromisoformat(b)).days)<=1


def national_rows(db):
    index=defaultdict(list)
    for key,day,h,a,pid,n,level,score in db.execute("""select m.match_id,m.madrid_date,h.display_name,g.display_name,
       a.player_id,a.minutes,h.level,m.score from international_appearances a join international_matches m using(match_id)
       join football_teams h on h.team_key=m.home_team_key join football_teams g on g.team_key=m.away_team_key
       order by m.madrid_date,m.match_id,a.player_id"""):
        index[pid].append([key,day,pair([h,a]),n,level,score])
    return index


class Assessment:
    def __init__(self,db,job):
        self.db=db
        work=job.work
        self.ledger=read(work/'scope-ledger.json')
        self.index=national_rows(db)
        self.alias={}
        self.external=defaultdict(list)
        self.listed={}
        self.directory=defaultdict(list)
        db.executescript("""create table intake_resolution(pid integer,day text,url text,disposition text,details text);
         create table intake_investigation(unit text,pid integer,fingerprint text,body text,primary key(unit,pid));""")
        for obj in self.ledger['directories']:
            if 'retained_sha256' in obj:
                require(digest(obj['match_links'])==obj['retained_sha256'],'RETAINED_CALENDAR')
            else:
                source(work,dict(obj,bucket='calendar-eleven'))
            for x in obj['match_links']:
                for side in pair(x['teams']):
                    self.directory[side].append(x)
        reviews=read(work/'second-pass.json')
        for item in reviews['discrepancies']:
            first,second=[text(clean(source(work,item[k]).decode()))for k in ('source','calendar')]
            require(item['event'] in first and item['stamp']+' '+item['event'] in second,'GOALS_AND_CLOCK')
            actual,=[x for x in self.index[item['pid']] if x[1]==item['actual'] and
                     x[2]==pair(item['teams']) and x[5]==item['score']]
            self.alias[item['pid'],item['day'],item['source']['url']]=[actual,item]
            db.execute("""update intake_scope set state='CORROBORATED_FIXTURE',mid=?
                          where pid=? and day=? and report=? and state='REPORT_REVIEW'""",
                       (actual[0],item['pid'],item['day'],item['source']['url']))
            self.mark(item['pid'],item['day'],item['source']['url'],'DATE_CORRECTED_INDEPENDENTLY',[actual,item])
        for item in reviews['other_clubs']:
            source(work,item['source'])
            timeline=json.loads(db.execute('select body from intake_intervals where pid=?',(item['pid'],)).fetchone()[0])
            require(any(v.get('day') and v['sha256']==item['source']['sha256'] and
                        ((v['section']=='In' and v['day']==item['end']) or
                         (v['section'] in ('Loans out','Out') and v['day']<item['start']))
                        for v in timeline['seasons']),'REGISTRATION_EDGE')
            self.external[item['pid']].append(item)
        panels={}
        arc,urls=job.archive()
        for k,v in arc.items():
            if isinstance(v,dict) and v.get('players') and v.get('native'):
                panels[k]=v
        for raw, in db.execute("select data from intake_national where state!='PARSED'"):
            item=json.loads(raw)
            if item.get('parse') in panels:
                panel=panels[item['parse']]
                require(urls.get(item['url'])==item['sha256'] and item['sha256'] in item['parse'],'PANEL_BINDING')
            else:
                folder=work/'international'
                r=previous(folder)[item['url']]
                require(r['sha256']==item['sha256'],'PANEL_DIGEST')
                panel=facts.club_detail(data(r,folder),item['url'].split('/')[-1])
            for player in panel['players']:
                if player['group']=='subs' and player['role']=='LISTED' and player['minutes'] is None:
                    self.listed[int(player['native']),item['url']]=dict(sha256=item['sha256'],player=player)
        for x in self.ledger['players'].values():
            for ref in x['documents']:
                source(work,ref)

    def mark(self,pid,day,url,status,record):
        self.db.execute('insert into intake_resolution values(?,?,?,?,?)',
                        (pid,day,url,status,json.dumps(record,sort_keys=True,ensure_ascii=False)))
        return True

    def resolve(self,pid,day,teams,url):
        hits=[x for x in self.index[pid] if nearby(x[1],day) and pair(teams)==x[2]]
        if not hits:
            hits=[x for x in self.index[pid] if nearby(x[1],day) and x[4]=='U21' and
                  pair(teams)==pair([a if a.endswith('u21') else a+'u21' for a in x[2]])]
        if len(hits)==1:
            return self.mark(pid,day,url,'ALREADY_VERIFIED',hits[0])
        if (pid,day,url) in self.alias:
            return True
        if (pid,url) in self.listed:
            return self.mark(pid,day,url,'LISTED_ONLY_NO_MINUTES_INFERRED',self.listed[pid,url])
        for check in self.external[pid]:
            if check['start']<=day<check['end'] and not self.db.execute("""select 1 from club_management_events
               where player_id=? and effective_from<=? and end_exclusive>?""",(pid,day,day)).fetchone():
                return self.mark(pid,day,url,'OUTSIDE_MANAGEMENT',check)
        return False

    def scope(self,u,p,v,windows,issues):
        pid=int(p)
        spans=[(a,b)for a,b,cohort,*_ in v['periods'] if cohort=='FIRST_TEAM']
        if not spans:
            return
        x=self.ledger['players'].get(p,{})
        def managed(d):
            return any(lo<=d<hi for lo,hi in spans)
        registered=[]
        countries=set()
        for ref, in self.db.execute("select proof from intake_register where pid=? order by season,profile",(pid,)):
            r=json.loads(ref)
            countries.add(canonical(r['row'][3]))
            registered.append(r['sha256'])
        held=[r for r in self.index[pid] if managed(r[1])]
        for label, in self.db.execute("""select distinct t.display_name from football_teams t
                join international_appearances a on a.represented_team_key=t.team_key
                where a.player_id=? and t.level='SENIOR'""",(pid,)):
            countries.add(canonical(label))
        reports=[]
        missing=[]
        for item in x.get('reports',[]):
            if not managed(item['day']):
                continue
            lookup=[y for y in self.index[pid] if nearby(item['day'],y[1]) and pair(item['teams'])==y[2]]
            if len(lookup)!=1:
                missing.append(item['url'])
            reports.append([item['url'],[y[0] for y in lookup]])
        caps=list(map(list,self.db.execute("""select day,report,state,mid from intake_scope where pid=?
                      order by day,report""",(pid,))))
        caps=[row for row in caps if managed(row[0])]
        missing.extend(r[1] for r in caps if r[2]!='CORROBORATED_FIXTURE')
        calendars={}
        for team in sorted(countries):
            for r in self.directory[team]:
                if managed(r['day']):
                    calendars[r['url']]=[r['day'],r['teams'],r['score'],[x[0]for x in held
                          if pair(r['teams'])==x[2] and nearby(r['day'],x[1])]]
        checked=[w for w in windows if any(w[0]<b and w[1]>=a for a,b in spans)]
        ran=bool(x.get('documents') and x.get('name')==v['name'])
        require(not any(n is None for _,_,_,n,_,_ in held),'MISSING_MINUTES')
        status=classify('SENIOR',ran,False,[row for row in held if row[4]=='SENIOR'],missing,False)
        youth=[row for row in held if row[4]!='SENIOR']
        review=dict(status=status,periods=spans,windows=checked,countries=sorted(countries),registered=registered,
                    documents=x.get('documents',[]),history=x.get('history',[]),reports=reports,caps=caps,missing=missing,
                    opportunities=calendars,facts=held,youth=youth,
                    coverage='Partial. Calendar alone does not establish selection, appearance or nonappearance.')
        if status in ('UNINVESTIGATED','UNRESOLVED_CONFLICT','MATERIAL_FACT_MISSING'):
            issues.add('NATIONAL_SCOPE',p,u,p,status)
        self.db.execute('insert into intake_investigation values(?,?,?,?)',
                         (u,pid,digest(review),json.dumps(review,sort_keys=True,ensure_ascii=False)))
