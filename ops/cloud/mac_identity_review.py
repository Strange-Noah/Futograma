"""Quarantine overlapping new identity claims, never merge by name or drop a parent fact."""
import json,re,unicodedata
from collections import defaultdict
from squad_pipeline.workload import key,dump
from squad_pipeline.workload.update import snapshot,difference
from squad_pipeline.workload import audit,gaps

def tokens(n):
    return re.findall('[a-z]+',unicodedata.normalize('NFD',n.lower()).encode('ascii','ignore').decode())

def collisions(db,prior):
    table=defaultdict(list)
    held=[]
    for domain,relation,team in [('CLUB','player_match_minutes','club_id'),('NATIONAL','international_appearances','represented_team_key')]:
        for row in db.execute('SELECT a.*,display_name FROM '+relation+' a JOIN players USING(player_id)'):
            mid,c,p=row['match_id'],row[team],row['player_id']
            item=dump([domain,mid,str(c),str(p)])
            parts=tokens(row['display_name'])
            if len(parts)<2:continue
            table[domain,mid,c,parts[0],parts[-1]].append((item,dict(row)))
    for (domain,m,c,*_),pairs in table.items():
        if len(pairs)<2:continue
        for item,row in pairs:
            held.append(dict(domain=domain,match=m,team=c,player=row['player_id'],candidate=item not in prior,
                             row=row,peers=[id_ for id_,_ in pairs if id_!=item]))
    return held

def screen(db,prior,scope,phase):
    before=dict(db.execute('select id,state from wl_gap'))
    rows=collisions(db,prior)
    held=[]
    for x in rows:
        if not x['candidate']:continue
        m,c,p=x['match'],x['team'],x['player']
        if x['domain']!='CLUB':raise ValueError('national overlap requires review')
        check=db.execute("select * from player_match_minutes where match_id=? and player_id=? and club_id=?",(m,p,c)).fetchall()
        if len(check)!=1 or dump(['CLUB',m,str(c),str(p)]) in prior:raise ValueError('not an isolated addition')
        uid=key('identity_review',[m,c,p])
        db.execute("INSERT OR REPLACE INTO wl_gap VALUES(?,?,?,?,?,?,?,'OPEN',1,?)",
            (uid,'identity_review',dump([m,c,p]),'overlapping_team_identity',key(x),scope.stamp,scope.stamp,'verify cross-source identity'))
        db.execute("DELETE FROM player_match_minutes WHERE match_id=? AND player_id=? AND club_id=?",(m,p,c))
        held.append(uid)
    if held:
        audit.reconcile(db)
        gaps.reconcile(db,scope,before)
        phase['coverage']=audit.coverage(db,scope)
        phase['changes']['identity_quarantined']=len(held)
        gaps.claim_due(db,scope,index_only=True)
        state=dict(db.execute("select id,state from wl_gap"))
        prior_new=set(phase['gaps']['new'])
        opened={k for k,v in state.items() if v=='OPEN' and before.get(k)!='OPEN'}
        phase['gaps']['new']=sorted(prior_new|(state.keys()-before.keys()))
        phase['gaps']['closed']=sorted((set(phase['gaps']['closed'])|{k for k in before
             if before[k]=='OPEN' and state.get(k)=='CLOSED'})-opened)
        phase['gaps']['reopened']=sorted({k for k in set(phase['gaps']['reopened'])|opened
             if k in before and k not in prior_new and state[k]=='OPEN'})
        phase['after_review_needs']=db.execute('select count(*) from wl_need').fetchone()[0]
        phase['gaps']['remaining']=sorted(x[0] for x in db.execute("select id from wl_gap where state='OPEN'"))
        phase['delta']=difference(prior,snapshot(db))
        if phase['delta']['disappeared']:raise ValueError('fact loss')
        db.execute("UPDATE wl_phase SET result=? WHERE parent=? AND run=? AND phase=?",
                   (dump(phase),scope.parent,scope.run,scope.mode))
    return dict(overlaps=rows,quarantined=held)
