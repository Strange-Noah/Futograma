import hashlib
import json
from squad_pipeline.cloud.pages_contract import CLUB_IDS, SCOPE


def sample(sha='a'*40, head='b'*40):
    version=dict(code_commit=sha,data_commit=head,sqlite_sha256='d'*64,data_version='v')
    tables={k:{'rows':n} for k,n in [('clubs',6),('players',6),('player_match_minutes',6)]}
    pointer=dict(current=dict(code_commit=sha,version='v',database=dict(sha256='d'*64,tables=tables)))
    stamp='2026-10-01T16:00:00+00:00'
    data=dict(version=version,schema_version=3,as_of=stamp[:10],generated_at=stamp,
              scope=SCOPE,acceptance_dataset=False,clubs=[],players={},records={},source_issues=[])
    for i,cid in enumerate(sorted(CLUB_IDS),1):
        pid=str(i)
        data['clubs'].append(dict(club_id=cid,name=cid,players=[dict(player_id=pid,
            management=dict(included=True,state='INCLUDED'))],managed_count=1,unknown_count=0,youth_count=0))
        data['players'][pid]=dict(player_id=pid,name=pid)
        meta=dict(match_id=pid,competition='Cup',home_team_id='club:'+cid,away_team_id='away',
                  fields={k:dict(value=v,state='VERIFIED') for k,v in [('kickoff',stamp),('match_status','FINISHED'),('home_score',1),('away_score',0)]})
        data['records'][pid]=[dict(match_id=pid,date=stamp[:10],kickoff_utc=stamp,match_type='CLUB',
            management_relation='CLUB_MATCH_RECORD',canonical_metadata=meta,club_id=cid,club=cid,
            represented_team=cid,competition='Cup',opponent='Away',team_level='SENIOR',
            verification_status='RECORDED',record_kind='APPEARANCE_FACT',pending=False,
            match_status='FINISHED',score_state='VERIFIED',home_score=1,away_score=0,
            participation_status='STARTER',minutes=90,minute_state='RECORDED_MINUTES')]
    body=json.dumps(data).encode()
    manifest=dict(version=version,schema_version=3,as_of=stamp[:10],exported_at=stamp,endpoint='browser.json',
                  scope=SCOPE,acceptance_dataset=False,dataset_ref='main',club_only=False,
                  browser_sha256=hashlib.sha256(body).hexdigest())
    return manifest,pointer,body
