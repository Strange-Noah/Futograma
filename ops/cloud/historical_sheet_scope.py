"""Reuse closed team panels for investigation only. Never infer minutes or write absences."""
from collections import defaultdict
import re
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_store import digest
from .historical_batch import local_path
from .historical_workload import facts
from .historical_workload.engine import resume
from .historical_workload.identity import team
from .historical_national import exclusion_check, normal_score


def roster_review(panel, names, handles, observations, player):
    """Verify the specific question against a complete side and an independently bound player."""
    if (len(handles)!=1 or not names or len(panel)<12 or len({r[0] for r in panel.values()})!=len(panel)
            or sum(r[1]=='STARTER' for r in panel.values())!=11
            or not any(r[1]=='LISTED' for r in panel.values())):
        return None
    same=[r for r in observations if str(r.get('player'))==str(player)]
    if any(str(player) in map(str,r.get('candidates') or ()) and str(r.get('player'))!=str(player)
           for r in observations):
        return None
    if any(r['role'] not in ('DID_NOT_PLAY','LISTED') or (r.get('outcome') or '').startswith('REVIEW')
           for r in same):
        return None
    native,=handles
    if native in panel:
        if panel[native][1]=='LISTED' and any(r.get('native')==native and r.get('unambiguous')
                and r.get('source')=='11v11' and r.get('closed_side') for r in same):
            return 'VERIFIED_LISTING_AND_SUBSTITUTIONS'
        return None
    if (any(r['role']=='LISTED' for r in same) or
        any(exclusion_check(n,[dict(name=x[0]) for x in panel.values()])!='NO_NAME_HIT' for n in names)):
        return None
    return 'VERIFIED_SHEET_NOT_LISTED'


class PanelReplay:
    def __init__(self, db, folder):
        self.folder=local_path(folder)
        self.db=db
        self.store=resume(db,'sheet-records')
        self.removed=set(resume(db,'withdrawn-proofs'))
        self.entries=defaultdict(list)
        self.links=defaultdict(set)
        self.owners=defaultdict(set)
        self.cache={}
        for token,packet in self.store.items():
            if token in self.removed:
                continue
            for r in packet['output']['observations']:
                if r.get('sha256') in self.removed or not r.get('team') or not r.get('match'):
                    continue
                self.entries[r['match'],r['team']].append(r)
                if r.get('source')=='11v11' and r.get('native') and r.get('player'):
                    self.owners[r['native']].add(str(r['player']))
                if (r.get('source')=='11v11' and r.get('native') and r.get('player') and r.get('sha256')==token
                        and r.get('unambiguous') and r.get('closed_side') and
                        r.get('outcome') in ('OBSERVED','EXISTING','ADDED')):
                    pid=str(r['player'])
                    self.links[pid,r['team']].add((r['native'],r['match'],token))

    def parse(self, token, own, mid, day):
        if token not in self.store or token in self.removed or not re.fullmatch('[0-9a-f]{64}',token):
            return None
        file=local_path(self.folder/token)
        if not file.is_file() or sha(file)!=token:
            return None
        candidates=[r for r in self.store[token]['output']['fixtures'] if r.get('status')=='BOUND'
                and r.get('match')==mid and r.get('sha256')==token and r.get('day')==day]
        if len(candidates)!=1:
            return None
        f=candidates[0]
        match=self.db.execute('''SELECT home_team_key,away_team_key,score,duration_minutes
            FROM international_matches WHERE match_id=? AND madrid_date=? AND match_state IN ('FINISHED','COMPLETED')''',
            (mid,day)).fetchone()
        if (not match or list(match[:2])!=f['teams'] or own not in f['teams'] or
            normal_score(match[2])!=normal_score(f['item']['score']) or match[3]!=f.get('duration')
            or f['url']!=f['item']['url'] or not f['url'].startswith('https://www.11v11.com/matches/')):
            return None
        data=facts.eleven(file.read_bytes())
        headers=list(data['teams'])
        if len(headers)!=2 or list(map(team,headers))!=list(map(team,f['item']['teams'])):
            return None
        label=headers[f['teams'].index(own)]
        replay=dict(timelines=data['tables'],duration=match[3])
        indices,roles=facts.sheet_side(replay,label,data['teams'][label])
        if not replay['ledger_verified'][label]:
            return None
        return {n:(rows[0][0],roles[n][0]) for n,rows in indices.items()}

    def get(self,token,own,mid,day):
        key=token,own,mid,day
        if key not in self.cache:
            self.cache[key]=self.parse(*key)
        return self.cache[key]

    def review(self, key):
        pid,own,mid,day=key
        name=self.db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()
        if not name or not name[0]:
            return None
        rows=self.entries[mid,own]
        links=[x for x in self.links[str(pid),own] if x[1]!=mid and self.owners[x[0]]=={str(pid)}]
        handles={x[0] for x in links}
        if len(handles)!=1:
            return None
        witness=None
        for native,other,t in sorted(links):
            date=self.db.execute('SELECT madrid_date FROM international_matches WHERE match_id=?',(other,)).fetchone()
            if not date or day==date[0]:
                continue
            panel=self.get(t,own,other,date[0])
            if panel and native in panel and any(r.get('native')==native and r.get('sha256')==t and
                    str(r.get('player'))==str(pid) and panel[native][0]==r.get('name') for r in self.entries[other,own]):
                witness=[t,other,native,panel[native][0]]
                break
        if not witness:
            return None
        tokens={r['sha256'] for r in rows if r.get('closed_side') and r.get('source')=='11v11'}
        reviews=[]
        for token in sorted(tokens):
            panel=self.get(token,own,mid,day)
            if not panel:
                continue
            grade=roster_review(panel,{name[0],witness[-1]},handles,rows,pid)
            if not grade:
                return None
            reviews.append([key,grade,token,witness,digest(panel)])
        if len({r[1] for r in reviews})==1:
            return reviews[0]
        return None
