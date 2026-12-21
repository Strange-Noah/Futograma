"""Derive fixture routes from the existing match and both clubs' bound source records."""
from pathlib import Path
import hashlib,json,re
from ops.cloud.historical_match_report import Hold,require,only,normalized,reconcile
from ops.cloud.historical_complete_bench import complete_provider_played
from squad_pipeline.international_fotmob import parse_public_club_match
from squad_pipeline.live_parse import Tree,canon,_sky_lineups,uk_datetime
from squad_pipeline.canonical_fixture import score_fields,instant


def index_bodies(root,wanted):
    return {p.stem:p for p in root.rglob('*.response') if p.stem in wanted and p.resolve().is_relative_to(root.resolve())}


def alternatives(db,mid,club):
    seen=set()
    for cid,body in db.execute('SELECT club_id,evidence_json FROM player_match_minutes WHERE match_id=? ORDER BY club_id=?,player_id',(mid,club)):
        row=json.loads(body)
        for src in row.get('sources',[])+[row.get('source') or {}]:
            if not isinstance(src,dict) or src.get('provider') not in ('FotMob','Sky'):continue
            k=src.get('sha256')
            if k and k not in seen:
                seen.add(k)
                yield dict(src,via='OPPONENT' if cid!=club else 'MATCH')


def match_number(url):
    found=re.fullmatch(r'https://www\.fotmob\.com/(?:match/|matches/[a-zA-Z0-9/-]+#)([0-9]+)',url)
    require(found,'NATIVE_ID')
    return found[1]


def bound_panel(players,roster):
    """A missing stored shirt can only be resolved by the entire same-side, exact panel."""
    remaining=set()
    require(len(players)==len(roster) and len({p['shirt'] for p in players})==len(players),'SHEET_SCOPE')
    result=[]
    for p in players:
        row=only((r for r in roster if r[1]==p['role'] and r[2] and normalized(r[2])==normalized(p['name'])
                  and (r[3] in (None,'') or str(r[3])==str(p['shirt']))),'SQUAD_NUMBER')
        require(row[0] is not None and row[0] not in remaining,'PLAYER_CONFLICT')
        remaining.add(row[0])
        result.append(dict(p,player_id=row[0]))
    return result


def aliases_for_panel(db,club,mid,players,roster):
    """Replay only exact aliases corroborated by the same shirt in this fixture."""
    from ops.cloud.historical_uefa_sheet import normalized as name_key
    require(len(players)==len(roster) and len({str(p['shirt']) for p in players})==len(players),
            'ALTERNATIVE_SCOPE')
    known={}
    query='SELECT player_id,display_name FROM players WHERE display_name IS NOT NULL'
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='verified_name_aliases'").fetchone():
        query+=' UNION ALL SELECT player_id,source_name FROM verified_name_aliases WHERE source_name IS NOT NULL'
    for pid,label in db.execute(query):
        known.setdefault(name_key(label),set()).add(pid)
    for pid,label in db.execute("""SELECT o.player_id,o.source_name FROM squad_observations o
            JOIN player_match_minutes p USING(player_id,match_id,club_id)
            WHERE o.club_id=? AND o.match_id<>? AND o.source_name IS NOT NULL AND p.minutes>0
            AND p.participation_status IN ('STARTER','SUBSTITUTE_USED')""",(club,mid)):
        known.setdefault(name_key(label),set()).add(pid)
    mapped=[]
    proof=[]
    for pid,role,label,shirt in roster:
        exact=[p for p in players if p['role']==role and label and normalized(p['name'])==normalized(label)
               and (shirt in (None,'') or str(p['shirt'])==str(shirt))]
        if len(exact)==1:
            mapped.append((pid,role,label,shirt))
            continue
        require(label and str(shirt).isdigit() and int(shirt)>0,'PANEL_MISSING_NUMBER')
        entry=only((p for p in players if p['role']==role and str(p['shirt'])==str(shirt)),'PANEL_NUMBER_ROLE')
        key=name_key(entry['name'])
        require(key and known.get(key)=={pid} and not (known.get(name_key(label),set())-{pid}),
                'PANEL_ALIAS_UNPROVEN')
        proof.append(dict(player=str(pid),shirt=shirt,observed=label,listed=entry['name']))
        mapped.append((pid,role,entry['name'],shirt))
    return bound_panel(players,mapped),proof


def match_side(db,mid,club,source,body):
    if hashlib.sha256(body).hexdigest()!=source['sha256']:
        raise ValueError('RETAINED_FIXTURE_DIGEST')
    match=db.execute('SELECT * FROM matches WHERE match_id=?',(mid,)).fetchone()
    side=only((s for s in ('home','away')if match[s+'_id']==club),'SIDE_NOT_UNIQUE')
    players=[]
    text=body.decode()
    if source['provider'] in ('BUNDESLIGA','PSG'):
        from ops.cloud.historical_official_minutes import replay
        return replay(db,mid,club,source,text,match,side)
    if source['provider']=='FotMob':
        native=match_number(source['url'])
        fixture=dict(provider_match_id=native,home=dict(id=match['home_id']),away=dict(id=match['away_id']),
                     kickoff=match['kickoff'],competition_key=match['competition_id'])
        raw=parse_public_club_match(text,source,fixture)
        require(score_fields(raw['score'])==score_fields(match['result']) and raw['duration_minutes'] in (90,120),'SCORE_DURATION')
        players=provider_players(db,mid,club,text,raw,side,known_only=True)
        source=dict(source,duration=raw['duration_minutes'],complete_events=True)
    elif source['provider']=='Sky':
        require(source['url'].startswith('https://www.skysports.com/football/'),'SOURCE_DOMAIN')
        root=Tree(text).root
        header=root.one('sdc-site-match-header')
        require(header.attrs.get('data-status')=='4' and 'After Extra Time' not in header.one('sdc-site-match-header__detail-fixture').txt(),'DURATION_REVIEW')
        scores=[n.txt() for n in header.all('sdc-site-match-header__team-score-block')]
        names=[canon(n.txt())for n in header.all('sdc-site-match-header__team-name-block-target')]
        require(len(names)==2 and score_fields('-'.join(scores))==score_fields(match['result'])
                and instant(uk_datetime(header.one('sdc-site-match-header__detail-time').txt()))==instant(match['kickoff']),'HEADER_CONFLICT')
        bound=any(json.loads(x[0]).get('sha256')==source['sha256'] and json.loads(x[0]).get('source_identity_verified')
                    for x in db.execute("select evidence_json from canonical_fixture_sources where match_id=? and domain='CLUB' and provider='Sky'",(mid,)))
        request=source
        meta=dict(source,path=source.get('path'),response_timestamp=source.get('acquired_at'),http_status=source.get('http_status'))
        if not bound:
            from ops.cloud.historical_squad_material import SKY,ordered
            from squad_pipeline.live_parse import sky_detail
            native=SKY.fullmatch(source['url'])
            require(native and not db.execute("""SELECT 1 FROM canonical_fixture_sources WHERE domain='CLUB'
                    AND provider='Sky' AND match_id<>? AND (provider_match_id=? OR json_extract(evidence_json,'$.url')=?)""",
                    (mid,native[1],source['url'])).fetchone(),'UNVERIFIED_FIXTURE')
            f,sheets=sky_detail(text,meta)
            row=only(db.execute("SELECT home_key,away_key FROM canonical_fixtures WHERE match_id=? AND domain='CLUB'",(mid,)),'CANONICAL_PAIR')
            mapping={s+'_club_id':f[s+'_id'] for s in ('home','away')}
            require(f['competition_id']==match['competition_id'] and f[side+'_id']==club and ordered(db,row,f,mapping),
                    'ORDERED_COMPETITION_CONFLICT')
            source=dict(source,identity_replayed=True,provider_match_id=native[1])
        else:
            f=dict(match,home_team=names[0],away_team=names[1])
            sheets=_sky_lineups(root,f,meta)[1]
        selected=only((s for s in sheets if s['club_id']==club),'SHEET_SCOPE')
        require(selected['complete_events'] and not selected['issues'] and any(e['type']=='sub-on' for e in selected['events']),'INCOMPLETE_EVENTS')
        roster=list(db.execute('SELECT player_id,role,source_name,shirt_number FROM squad_observations WHERE club_id=? AND match_id=?',(club,mid)))
        full=selected['players']
        require(sum(x['derived_minutes']for x in full)==990,'TEAM_TOTAL_REVIEW')
        if len(full)!=len(roster):
            from ops.cloud.historical_match_report import project_panel
            full=project_panel(full,roster,request)
            if request.get('panel_exception'):source['panel_exception']=request['panel_exception']
        try:
            players=bound_panel(full,roster)
        except Hold as exc:
            if str(exc)!='SQUAD_NUMBER':raise
            players,aliases=aliases_for_panel(db,club,mid,full,roster)
            source=dict(source,exact_alias_links=aliases)
        # Both verified canonical captures and newly ordered reports reached
        # this point through the full score, kickoff, XI and event checks.
        replay=dict(match=mid,club=club,side=side,sha256=source['sha256'],
                    binding='CANONICAL_CAPTURE' if bound else 'ORDERED_FIXTURE',
                    members=sorted(str(p['player_id']) for p in players),
                    total=sum(p['derived_minutes'] for p in selected['players']))
        source=dict(source,events=selected['events'],complete_events=True,side_replay=replay)
    else:
        raise Hold('NO_SUPPORTED_RETAINED_ADAPTER')
    return reconcile(db,mid,club,dict(players=players),source)


def provider_players(db,mid,club,text,raw,side,*,known_only=False):
    players=[]
    unused=complete_provider_played(text,raw,side)
    for p in raw['sheets'][int(side=='away')]['players']:
        key=str(p['provider_player_id'])
        matches=list(db.execute("""SELECT s.player_id,s.role FROM verified_identity_links i JOIN squad_observations s USING(player_id)
                      WHERE i.provider='FotMob' AND i.provider_player_id=? AND s.club_id=? AND s.match_id=?""",
                      (key,club,mid)))
        if known_only and not matches and key in unused:
            # Never attach an unresolved bench player. reconcile() still requires
            # a bijection over every existing row and the full playing total.
            continue
        row=only(matches,'EXACT_LINK_REQUIRED')
        require(row[1]==p['role'],'ROLE_CONFLICT')
        status='STARTER' if p['role']=='starters' else 'UNUSED_SUBSTITUTE' if key in unused else 'SUBSTITUTE_USED'
        value=0 if key in unused else p['reported_minutes']
        require(type(value) in (float,int) and 0<=value<=raw['duration_minutes'],'UNKNOWN_VALUE')
        players.append(dict(player_id=row[0],status=status,provider_key=key,derived_minutes=value))
    require(len(players)==len({p['player_id']for p in players}),'AMBIGUOUS_LINK')
    require(sum(x['derived_minutes']for x in players)==11*raw['duration_minutes'],'CLOCK_TOTAL')
    return players
