"""Single-day management from a verified first-team appearance in the native match sheet."""
import json
import re
from collections import defaultdict
from datetime import datetime
from ops.cloud.historical_batch import unit_window
from .view import active, plus


def official_sheet(raw,url,match,team,club):
    from squad_pipeline.live_parse import psg_match_squad
    sheet=psg_match_squad(raw.decode(),url,match,team,club)
    fixture=sheet['fixture']
    if fixture['match_state']!='Played' or not sheet['lineup_available']:
        raise ValueError('INCOMPLETE_MATCH')
    return dict(kickoff=fixture['kickoff'],players=[{k:p[k] for k in (
        'provider_player_id','provider_id_namespace','source_path','participation_status','reported_minutes')}
        for s in sheet['sheets'] if s['complete_squad'] for p in s['players']])


def confirmed(sheet,source_path,stamp,status,minutes,links,pid):
    if (status not in ('STARTER','SUBSTITUTE_USED') or not minutes or minutes<=0 or
            abs((datetime.fromisoformat(sheet['kickoff'])-datetime.fromisoformat(stamp)).total_seconds())>1800):
        return False
    rows=[p for p in sheet['players'] if p['source_path']==source_path]
    if len(rows)!=1:
        return False
    p=rows[0]
    return (p['participation_status']==status and p['reported_minutes']==minutes and
            links.get((p['provider_id_namespace'],str(p['provider_player_id'])))=={pid})


def official_days(db,inputs,fields,folder,removed):
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {'canonical_fixture_sources','verified_identity_links','matches','player_match_minutes'}<=tables:
        return []
    windows=defaultdict(list)
    for row in inputs.get('matrix',{}).get('units',[]):
        if not row.get('data_accepted'):
            w=unit_window(row)
            windows[row['club_id']].append((w['start'],w['end_exclusive']))
    links=defaultdict(set)
    for provider,native,pid in db.execute('SELECT provider,provider_player_id,player_id FROM verified_identity_links'):
        links[provider,str(native)].add(pid)
    events=defaultdict(list)
    for c,p,a,b,t,*role in inputs.get('spells',[]):
        events[int(p)].append([c,a,b,role[0] if role else 'FIRST_TEAM',t])
    added=[]
    for cid,pid,mid,day,stamp,home,role,mins,ev,native,link in db.execute("""
        SELECT p.club_id,p.player_id,p.match_id,m.local_date,m.kickoff,m.home_id,
               p.participation_status,p.minutes,p.evidence_json,f.provider_match_id,f.evidence_json
        FROM canonical_fixture_sources f JOIN matches m USING(match_id)
        JOIN player_match_minutes p USING(match_id)
        WHERE f.domain='CLUB' AND f.provider='PSG' AND p.club_id IN (m.home_id,m.away_id)
          AND m.match_state='COMPLETED' AND p.played=1 AND p.minutes>0
          AND p.minutes_status='RESOLVED' ORDER BY m.local_date,p.club_id,p.player_id,p.match_id"""):
        if not day or not stamp or not any(a<=day<b for a,b in windows[cid]):
            continue
        evidence=events[pid]+inputs.get('external',{}).get(str(pid),[])
        if active(evidence,day).get(cid,'UNKNOWN')!='UNKNOWN' or any(
                x in ('FIRST_TEAM','LOAN_IN','CONFLICT') for x in active(evidence,day).values()):
            continue
        try:
            r=json.loads(ev)
            s=r['source']
            meta=json.loads(link)
            if (s['provider']!='PSG' or s['source_identity_verified'] is not True or
                    s['complete_squad'] is not True or r['verification']['decision']!='ACCEPT'
                    or r['verification']['conflicts'] or r['verification']['missing']
                    or not native or any(x!=native for x in (s['provider_match_id'],
                        meta['directory_match_id'],meta['actual_provider_match_id']))):
                continue
            team=meta['directory_team_labels']['home' if home==cid else 'away']['provider_team_id']
            t=s['sha256']
            if t in removed or meta.get('sha256') in removed or not re.fullmatch('[0-9a-f]{64}',t):
                continue
            path=folder/(t+'.response')
            if path.is_file() and not path.is_symlink():
                fields.paths.setdefault(t,path)
            sheet=fields.read('native-club-sheet',t,official_sheet,s['url'],native,team,cid)
            if not confirmed(sheet,r['source_path'],stamp,role,mins,links,pid):
                continue
        except (ValueError,KeyError,TypeError,AttributeError):
            continue
        row=[cid,pid,day,plus(day,1),t,'FIRST_TEAM']
        inputs['spells'].append(row)
        events[pid].append([cid,day,row[3],row[5],t])
        added.append([row,[mid]])
    return added
