"""Bind a verified official senior sheet to outstanding roster obligations."""
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from ops.cloud.historical_uefa_sheet import normalized,require
from squad_pipeline.international_store import evidence,put_appearance,digest
from squad_pipeline.quality_pipeline import verify_participation
from squad_pipeline.minute_policy import select


def verify_match(db,team,mid,day,selection):
    row=db.execute("""SELECT m.*,h.display_name home,a.display_name away
        FROM international_matches m JOIN football_teams h ON m.home_team_key=h.team_key
        JOIN football_teams a ON m.away_team_key=a.team_key WHERE m.match_id=?
        AND h.level='SENIOR' AND a.level='SENIOR'""",(mid,)).fetchone()
    require(row and row['competition_key']=='OFFICIAL_COMPETITION:UEFA_NATIONS_LEAGUE'
            and row['match_state'] in ('COMPLETED','FINISHED') and row['madrid_date']==day,
            'UNPROVED_MATCH_SCOPE')
    names=[normalized(row[k]) for k in ('home','away')]
    require(names==list(map(normalized,selection['teams'])),'ORDERED_TEAMS')
    kick=datetime.fromisoformat(row['kickoff_utc'])
    require(kick.tzinfo and kick.astimezone(ZoneInfo('Europe/Paris')).strftime('%H:%M')==selection['time'],'KICKOFF')
    require(row['duration_minutes']==selection['duration'],'DURATION')
    score=re.fullmatch(r'\s*(\d+)\s*[-:]\s*(\d+)\s*',row['score'] or '')
    require(score and list(map(int,score.groups()))==selection['score'],'RESULT')
    side,=[k for k in ('home','away') if row[k+'_team_key']==team]
    return side


def separate_names(name,other,number,side_name,day,reports):
    """Both full names must co-occur on a separate dated list for the same side."""
    for record in reports:
        days=abs((datetime.fromisoformat(record['date'])-datetime.fromisoformat(day)).days)
        if not 0<days<=100:continue
        panel=record['selection']
        for team,side in zip(panel['teams'],('home','away')):
            if normalized(team)!=normalized(side_name):continue
            peers={str(n):normalized(p['name']) for n,p in panel['sides'][side].items()}
            if (peers.get(str(number))==normalized(other) and normalized(name)!=normalized(other)
                and list(peers.values()).count(normalized(name))==1
                and list(peers.values()).count(normalized(other))==1):
                return dict(date=record['date'],source=record['source'],team=team,
                            names=[name,other],other_shirt=str(number))
    return None


def bind(db,team,mid,pid,roster,side_name,day,reports):
    labels={normalized(p['name']):p for p in roster.values()}
    require(len(labels)==len(roster),'DUPLICATE_PLAYER_NAME')
    links=list(db.execute("""SELECT DISTINCT i.provider_player_id,p.display_name
           FROM players p JOIN verified_identity_links i USING(player_id)
           WHERE i.player_id=? AND i.provider='FotMob' AND i.provider_player_id IS NOT NULL""",(pid,)))
    require(len(links)==1 and links[0][1],'UNPROVED_PLAYER_ID')
    native,name=links[0]
    words=name.split()
    require(len(words)>=2,'AMBIGUOUS_PLAYER_NAME')
    # Require a separately accepted appearance for the represented side and
    # positive agreement with the matchday list for other known teammates.
    require(db.execute("""SELECT 1 FROM international_appearances WHERE player_id=? AND match_id<>?
            AND represented_team_key=? AND participation_status IN ('STARTER','SUBSTITUTE_USED')
            AND minutes>0""",(pid,mid,team)).fetchone(),'PLAYER_TEAM_SCOPE')
    corroborated=set()
    for other,label,status,minutes in db.execute("""SELECT a.player_id,p.display_name,a.participation_status,a.minutes
            FROM international_appearances a JOIN players p USING(player_id)
            WHERE a.match_id=? AND a.represented_team_key=? AND a.player_id<>?""",(mid,team,pid)):
        player=labels.get(normalized(label or ''))
        if not player:continue
        require(player['status']==status and minutes is not None and abs(player['minutes']-minutes)<=5,
                'TEAMMATE_CONTRADICTION')
        corroborated.add(normalized(label))
    require(len(corroborated)>=2,'UNCONFIRMED_TEAMMATES')
    distinctions=[]
    for number,player in roster.items():
        parts=player['name'].split()
        if normalized(words[-1]) in normalized(player['name']):
            require(len(parts)>=2 and normalized(parts[-1])==normalized(words[-1])
                    and normalized(parts[0])[0]!=normalized(words[0])[0]
                    and len(parts[0])>2,'POSSIBLE_SHEET_PLAYER')
            if normalized(player['name']) not in corroborated:
                proof=separate_names(name,player['name'],number,side_name,day,reports)
                require(proof,'POSSIBLE_SHEET_PLAYER')
                distinctions.append(proof)
    return native,sorted(corroborated),distinctions


def recover(db,requests,reports,body):
    from ops.cloud.historical_uefa_sheet import panels,parse
    from squad_pipeline.cloud.quality import sha
    from pypdf import PdfReader
    changes=[]
    holds=[]
    checked=[]
    for record in reports:
        if (record.get('status')!='REPORT_DATE_VERIFIED' or
                '/newsfiles/UNL/' not in record['source']['url'] or
                record.get('selection',{}).get('status')!='VERIFIED_LEDGER'):continue
        raw=body(record['source']['sha256'])
        require(raw and sha(raw)==record['source']['sha256'],'REPORT_DIGEST')
        view=parse(panels(PdfReader(str(raw),strict=True)))
        require(digest(view)==digest({k:v for k,v in record['selection'].items() if k!='panels'}),'SHEET_REPLAY_CONFLICT')
        checked.append(dict(record,selection=view))
    for (team,mid,day),people in requests:
        eligible=[v for v in checked if v['date']==day]
        if len(eligible)!=1:continue
        report=eligible[0]
        ref=report['source']
        replay=report['selection']
        for pid in sorted(people):
            if db.execute('SELECT 1 FROM international_appearances WHERE player_id=? AND match_id=?',(pid,mid)).fetchone():continue
            try:
                side=verify_match(db,team,mid,day,replay)
                native,peers,distinctions=bind(db,team,mid,pid,replay['sides'][side],
                    replay['teams'][int(side=='away')],day,checked)
            except (KeyError,ValueError,TypeError) as exc:
                holds.append([mid,pid,str(exc)[:90]])
                continue
            proof=dict(provider='UEFA',url=ref['url'],sha256=ref['sha256'],location='Full Time Report / '+side,
                       selection=digest(replay),team=team,match_id=mid,teammates=peers,distinctions=distinctions)
            claim=dict(match_id=mid,player_id=pid,represented_team_key=team,minutes=0,
                       participation_status='NOT_IN_MATCHDAY_SQUAD',evidence_scope='COMPLETE_MATCHDAY_SQUAD',
                       minutes_precision='EXPLICIT_NONPARTICIPATION',verification_status='VERIFIED_FULL_REPORT',
                       revision=1,metadata_json=json.dumps(dict(source_provider='UEFA',source=proof),sort_keys=True))
            require(select([dict(status=claim['participation_status'],minutes=0,provider='OFFICIAL_REPORTED')])['accepted'],
                    'MINUTE_POLICY')
            quality=verify_participation(db,mid,dict(claim,provider_player_id=native),proof,day,'BACKFILL')
            require(quality['decision']=='ACCEPT','NATIONAL_QUALITY')
            eid=evidence(db,proof,'COMPLETE_MATCHDAY_SQUAD','RAW_RESPONSE_VERIFIED')
            require(put_appearance(db,claim),'UNEXPECTED_EXISTING_APPEARANCE')
            db.execute('INSERT INTO international_fact_evidence VALUES(?,?,?,?,?,?,?)',
                (mid,pid,eid,'lineup_and_minutes',json.dumps(claim,sort_keys=True),1,'VERIFIED_OFFICIAL_MATCHDAY_EXCLUSION'))
            require(not put_appearance(db,claim),'NON_IDEMPOTENT_EXCLUSION')
            changes.append([mid,pid,eid])
    return changes,holds
