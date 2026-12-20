"""Shared bounded minute selection. Status evidence precedes numerical tolerance."""
import json,hashlib
PLAYED={'STARTER','SUBSTITUTE_USED'}
NOT_PLAYED={'UNUSED_SUBSTITUTE','NOT_IN_MATCHDAY_SQUAD'}
PRIORITY={'OFFICIAL_REPORTED':0,'RETAINED_ACCEPTED':5,'FotMob':10,'Torlytics':20,'Sky':30,'DERIVED_CLOCK':90}
VERSION='FIVE_MINUTE_SOURCE_PRIORITY_V1'
def select(observations):
    original=[dict(o) for o in observations];known=[o for o in original if o.get('status') in PLAYED|NOT_PLAYED]
    kinds={o['status'] in PLAYED for o in known}
    if len(kinds)>1:return dict(minutes=None,accepted=False,reason='APPEARANCE_STATUS_CONTRADICTION',observations=original)
    values=[o for o in known if type(o.get('minutes')) in (int,float) and 0<=o['minutes']<=150]
    if any(o['status'] in NOT_PLAYED and o['minutes']!=0 for o in values):return dict(minutes=None,accepted=False,reason='NONAPPEARANCE_POSITIVE_MINUTES',observations=original)
    if not values:return dict(minutes=None,accepted=False,reason='NO_VALID_NUMERICAL_MINUTES',observations=original)
    if max(o['minutes'] for o in values)-min(o['minutes'] for o in values)>5:return dict(minutes=None,accepted=False,reason='MATERIAL_MINUTE_SOURCE_CONFLICT',observations=original)
    # Stable provider/source/value ordering, never arrival order or averaging.
    chosen=min(values,key=lambda o:(PRIORITY.get(o.get('provider'),50),o.get('provider',''),o.get('source_url',''),o['minutes']))
    return dict(minutes=chosen['minutes'],accepted=True,reason=VERSION,selected_source=dict(chosen),observations=original)
def audit(db,domain,match_id,player_id,result):
    db.execute('CREATE TABLE IF NOT EXISTS minute_policy_decisions(decision_id TEXT PRIMARY KEY,domain TEXT,match_id TEXT,player_id INTEGER,policy TEXT,payload_json TEXT)')
    payload=json.dumps(result,ensure_ascii=False,sort_keys=True);key=hashlib.sha256(json.dumps([domain,str(match_id),player_id,payload],ensure_ascii=False).encode()).hexdigest()
    db.execute('INSERT OR IGNORE INTO minute_policy_decisions VALUES(?,?,?,?,?,?)',(key,domain,str(match_id),player_id,VERSION,payload));return key

def exists(db,table):
    return bool(db.execute('SELECT 1 FROM sqlite_master WHERE name=?',(table,)).fetchone())


def supersede(db,club,mid,pid,old,replacement):
    """Only called inside an authorized fact revision transaction."""
    if not exists(db,'minute_policy_decisions'):return
    db.execute("""CREATE TABLE IF NOT EXISTS minute_supersessions(
        decision_id TEXT,club_id INTEGER,old_revision INTEGER,replacement TEXT,
        PRIMARY KEY(decision_id,club_id,old_revision))""")
    for key,raw in db.execute("""SELECT decision_id,payload_json FROM minute_policy_decisions
            WHERE domain='CLUB' AND match_id=? AND player_id=?""",(mid,pid)):
        d=json.loads(raw)
        if key!=replacement and d.get('accepted') and d['minutes']==old['minutes']:
            db.execute('INSERT OR IGNORE INTO minute_supersessions VALUES(?,?,?,?)',
                       (key,club,old['revision'],replacement))


def active(db,domain,mid,pid,minutes,club=None):
    if not exists(db,'minute_policy_decisions'):return []
    linked=set()
    if domain=='CLUB' and club is not None and exists(db,'minute_supersessions'):
        linked={r[0] for r in db.execute("""SELECT s.decision_id FROM minute_supersessions s
            JOIN player_match_minutes p ON p.club_id=s.club_id AND p.revision>s.old_revision
            WHERE p.match_id=? AND p.player_id=? AND p.club_id=?""",(mid,pid,club))}
    result=[]
    for key,raw in db.execute("""SELECT decision_id,payload_json FROM minute_policy_decisions
            WHERE domain=? AND match_id=? AND player_id=? ORDER BY decision_id""",(domain,mid,pid)):
        item=json.loads(raw)
        if key in linked and item.get('minutes')!=minutes:continue
        if item.get('accepted') and item['minutes']!=minutes:
            if domain=='CLUB' and legacy_revision(db,club,mid,pid,item,minutes):continue
            raise ValueError('ACTIVE_MINUTE_DECISION_CONFLICT')
        result.append(item)
    return result


def legacy_revision(db,club,mid,pid,item,minutes):
    if club is None or not exists(db,'validation_fact_revisions'):return False
    current=db.execute('SELECT evidence_json FROM player_match_minutes WHERE club_id=? AND match_id=? AND player_id=?',
                       (club,mid,pid)).fetchone()
    if not current or json.loads(current[0]).get('minutes')!=minutes:return False
    chain=current[0]
    seen=set()
    while chain not in seen:
        seen.add(chain)
        hits=list(db.execute("""SELECT before_json FROM validation_fact_revisions
            WHERE club_id=? AND match_id=? AND player_id=? AND after_json=?
            AND reason='LIVE_VALIDATED_CORROBORATED_CORRECTION'""",(club,mid,pid,chain)))
        if len(hits)!=1:return False
        chain=hits[0][0]
        prior=json.loads(chain)
        src=item['selected_source']
        if (prior.get('minutes')==item['minutes'] and prior.get('status')==src.get('status')
                and src.get('source_url') and any(s.get('url')==src['source_url'] for s in prior.get('sources',[]))):
            return True
    return False
