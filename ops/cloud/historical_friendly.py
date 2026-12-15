"""Retained senior friendlies where the national catalogue lacks a complete lineup."""
import datetime
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from squad_pipeline.international_store import evidence, put_match, put_appearance, encoded
from squad_pipeline.live_parse import Tree, uk_datetime
from squad_pipeline.minute_policy import select
from squad_pipeline.roster_policy import roster_decision
from .historical_frozen_scope import verified_registrations,verify_scope


def require(test,error):
    if not test:
        raise ValueError('FRIENDLY_'+error)


def clean(node):
    return ' '.join(node.txt().split())


def named_minutes(tree,person):
    sections={}
    for node in tree.all('home'):
        label=clean(node).partition(':')[0]
        sections.setdefault(label,[]).append(node)
    def section(label):
        nodes=sections[label]
        require(len(nodes)==2 and clean(nodes[0])==clean(nodes[1]),'RESPONSIVE_SHEET_DISAGREEMENT')
        return nodes[0]
    def players(label):
        nodes=section(label).all('player')
        names={}
        for node in nodes:
            link,=node.all(tag='a')
            uri=link.attrs['href']
            require(re.fullmatch('/players/[^/?#]+-[0-9]+/',uri) and clean(link) not in names,'UNBOUND_PLAYER')
            names[clean(link)]=uri
        return names
    xi,bench=players('Starting lineup'),players('On the bench')
    require(len(xi)==11 and bench and len(set(xi)|set(bench))==len(set(xi.values())|set(bench.values()))==11+len(bench),
            'INVALID_SQUAD')
    require(person in xi or person in bench,'PLAYER_NOT_LISTED')
    require(all(clean(row).endswith(' Y') for row in section('Cards').all(tag='tr')),'UNSUPPORTED_CARD')
    exits={};entrances={}
    for row in section('Substitutions').all(tag='tr'):
        pair,clock=map(clean,row.all(tag='td'))
        on,off=pair.split(' for ')
        require(clock.isdecimal() and 0<int(clock)<=90 and on in bench and off in xi
                and off not in exits and on not in entrances,'UNPAIRED_SUBSTITUTION')
        exits[off]=entrances[on]=int(clock)
    require(len(exits)>=1 and sum(exits.get(n,90) for n in xi)+sum(90-v for v in entrances.values())==990,
            'INCOMPLETE_CLOCK')
    if person in xi:
        require(person in exits,'EXPLICIT_EXIT_REQUIRED')
        return xi[person],'STARTER',exits[person]
    if person in entrances:
        return bench[person],'SUBSTITUTE_USED',90-entrances[person]
    return bench[person],'UNUSED_SUBSTITUTE',0


def admit(db,data,unit,retained,freeze,cohort,registration):
    verify_scope(db,freeze,unit)
    profiles=verified_registrations(db,freeze,cohort,registration)
    sources={};trees={}
    for role,host in [('club',data['club_host']),('provider','www.skysports.com'),('detail','www.11v11.com')]:
        artifact=data[role]
        body,path=retained(artifact)
        url=artifact['request']['url']
        target=urlsplit(url)
        require(target.scheme=='https' and target.netloc==host and artifact['metadata']['http_status']==200,'SOURCE_AUTHORITY')
        sources[role]=dict(url=url,provider=artifact['request']['provider'],sha256=artifact['content_sha256'],
                           path=str(path),response_timestamp=artifact['metadata']['response_timestamp'])
        trees[role]=Tree(body.decode()).root
    header=trees['provider'].one('sdc-site-match-header')
    uri=sources['provider']['url']
    native=uri.rsplit('/',1)[1]
    require(header.attrs.get('data-status')=='4' and clean(header.one('sdc-site-match-header__detail-fixture')).endswith('International Match.')
            and native.isdigit() and native==data['provider']['request']['expected_ids']['match']
            and [n.attrs.get('href') for n in trees['provider'].all(tag='link') if n.attrs.get('rel')=='canonical']==[uri],
            'UNVERIFIED_FINAL_SCORE')
    home,away=map(clean,header.all('sdc-site-match-header__team-name-block-target'))
    first,second=[int(clean(n)) for n in header.all('sdc-site-match-header__team-score-block')]
    kickoff=uk_datetime(header.one('sdc-site-match-header__detail-time').txt())
    instant=datetime.datetime.fromisoformat(kickoff)
    local=instant.astimezone(ZoneInfo('Europe/Berlin'))
    day=instant.astimezone(ZoneInfo('Europe/Madrid')).date().isoformat()
    require(unit['start']<=day<unit['end_exclusive'] and home==data['represented_team'],'OUTSIDE_SCOPE')
    score=f'{first}-{second}'
    sheet=trees['detail']
    title,=sheet.all(tag='title')
    summary=clean(sheet.all(tag='table')[0])
    require(clean(title)==f"{home} v {away}, {local.strftime('%-d %B %Y')} - 11v11 match report"
            and summary.startswith('Score '+score+' ') and 'Competition International Friendly' in summary
            and re.fullmatch('/matches/[a-z0-9-]+-[0-9]+/',urlsplit(sources['detail']['url']).path),
            'MATCH_REPORT_CONFLICT')
    pid=data['player_id']
    require(pid in freeze['player_ids'] and (roster_decision(db,unit['club_id'],pid,day)['included'] or
            pid in profiles and profiles[pid]['effective_from']<=day<profiles[pid]['end_exclusive']),'NOT_REGISTERED')
    name=db.execute('SELECT display_name FROM players WHERE player_id=?',(pid,)).fetchone()[0]
    require(db.execute('SELECT COUNT(*) FROM players WHERE display_name=?',(name,)).fetchone()[0]==1,'AMBIGUOUS_NAME')
    club=data['selection']
    month='Januar Februar März April Mai Juni Juli August September Oktober November Dezember'.split()[local.month-1]
    require(club in clean(trees['club']) and all(value in club for value in (home,away,name,
            local.strftime(f' %-d. {month}'),local.strftime(' %-H Uhr'))) and not local.minute
            and '/'+str(local.year)+'/' in sources['club']['url'],'OFFICIAL_SELECTION_NOT_BOUND')
    keys=[]
    for side in (home,away):
        key,=db.execute("SELECT team_key FROM football_teams WHERE display_name=? AND level='SENIOR' AND team_type='NATIONAL'",(side,)).fetchall()
        keys.append(key[0])
    require(db.execute('SELECT 1 FROM international_appearances a JOIN international_matches m USING(match_id) '
                       'WHERE player_id=? AND represented_team_key=? AND madrid_date>=? AND madrid_date<? AND minutes IS NOT NULL',
                       (pid,keys[0],unit['start'],day)).fetchone(),'SELECTION_NOT_BOUND')
    profile,status,length=named_minutes(sheet,name)
    require(profile==data['profile'],'PROFILE_CONFLICT')
    decision=select([dict(status=status,minutes=length,provider='DERIVED_CLOCK')])
    require(decision['accepted'] and decision['minutes']==length,'MINUTE_POLICY')
    mid='nt_sky_header:'+native
    prior=[row[0]for row in db.execute('SELECT match_id FROM international_matches WHERE madrid_date=? AND '
            '(home_team_key in (?,?) OR away_team_key in (?,?))',(day,*keys,*keys))]
    require(prior in ([],[mid]),'FIXTURE_COLLISION')
    proof=[evidence(db,x,'EXACT_NATIONAL_FIXTURE_CORROBORATION','RAW_RESPONSE_VERIFIED') for x in sources.values()]
    fixture=dict(match_id=mid,home_team_key=keys[0],away_team_key=keys[1],kickoff_utc=kickoff,madrid_date=day,
                 competition_key='OFFICIAL_COMPETITION:SENIOR_FRIENDLY',stage=None,match_state='COMPLETED',score=score,
                 duration_minutes=90,extra_time_status='VERIFIED_90',identity_status='VERIFIED',
                 metadata_json=encoded(dict(sources=sources)))
    require(put_match(db,fixture,'Sky',native,proof[1])==mid,'CANONICAL_ID_CHANGED')
    fact=dict(match_id=mid,player_id=pid,represented_team_key=keys[0],participation_status=status,minutes=length,
              derived_minutes=length,minutes_precision='NOMINAL_WHOLE_MINUTES;NOT_ELAPSED_SECONDS',
              revision=1,verification_status='VERIFIED_IDENTITY_AND_PARTICIPATION',evidence_scope='COMPLETE_SHEET_AND_NAMED_SELECTION',
              metadata_json=encoded(dict(profile=profile,source_provider='11v11',source=sources['detail'],proof=proof,
                                         registration=profiles.get(pid))))
    added=put_appearance(db,fact)
    for eid in proof:
        db.execute('INSERT OR IGNORE INTO international_fact_evidence VALUES(?,?,?,?,?,?,?)',
                   (mid,pid,eid,'lineup_and_minutes',encoded(fact),1,'EXACT_VERIFIED_RECOVERY'))
    return dict(match=mid,new_matches=int(not prior),new_player_facts=int(added),known_minutes=1,
                minutes=length,players=[pid],participation_status=status)
