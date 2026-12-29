"""Replay senior DFB match sheets with independent kickoff, result and frozen membership."""
import base64
import datetime
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from squad_pipeline.identity_sources import key
from squad_pipeline.international_store import evidence, put_match, put_appearance, team, encoded
from squad_pipeline.live_parse import Tree, uk_datetime
from squad_pipeline.minute_policy import select
from squad_pipeline.roster_policy import roster_decision
from .historical_frozen_scope import verified_registrations, verify_scope


def check(condition, reason):
    if not condition:
        raise ValueError('DFB_' + reason)


def profile(node):
    url = urlsplit(node.attrs['href'])
    check(url.netloc == 'datencenter.dfb.de' and url.scheme == 'https'
          and re.fullmatch('/profil/[0-9]+',url.path), 'PROFILE_CONFLICT')
    return url.path, key(node.txt().strip().removesuffix(' (T)'))


def transitions(section, side='home'):
    events = []
    for row in section.all('m-MatchDetails-history-item'):
        part = row.one('m-MatchDetails-history-event--'+side)
        if 'für' not in part.txt():
            continue
        clock = row.one('m-MatchDetails-history-minute').txt().strip()
        check(re.fullmatch("[0-9]{1,2}'",clock) and 0<int(clock[:-1])<=90, 'UNSUPPORTED_CLOCK')
        links = [profile(x) for x in part.all(tag='a')]
        check(len(links)==2*part.txt().count('für'), 'UNPAIRED_CHANGE')
        events.extend((int(clock[:-1]),on,off) for on,off in zip(links[::2],links[1::2]))
    return events


def sheet(tree):
    starters, bench = [[profile(a) for cell in table.all('m-MatchDetails-lineup-person--home')
                        for a in cell.all(tag='a')] for table in tree.all('m-MatchDetails-lineup-table')]
    check(len(starters)==11 and bench and
          len({x[0] for x in starters+bench})==len({x[1] for x in starters+bench})==11+len(bench),
          'INCOMPLETE_SQUAD')
    parts = {s.one('m-MatchDetails-history-title').txt().strip():s for s in tree.all('m-MatchDetails-history')}
    check(not parts['Karten'].all('m-MatchDetails-history-item'), 'CARDS_REQUIRE_SEPARATE_REVIEW')
    changes = transitions(parts['Wechsel'])
    check(changes and changes==transitions(parts['Spielverlauf']), 'EVENT_SET_CONFLICT')
    lengths = {k:90 for k in starters}
    for at,on,off in changes:
        check(on in bench and on not in lengths and off in starters and lengths[off]==90, 'PLAYER_CHANGE_CONFLICT')
        lengths[off]=at
        lengths[on]=90-at
    check(sum(lengths.values())==990 and len({x[2] for x in changes})==len(changes),'CLOCK_ACCOUNTING')
    return {name:(native,'STARTER' if (native,name) in starters else
                  'SUBSTITUTE_USED' if (native,name) in lengths else 'UNUSED_SUBSTITUTE',
                  lengths.get((native,name),0)) for native,name in starters+bench}


def admit(db,data,unit,retained,freeze,cohort,registration):
    verify_scope(db,freeze,unit)
    profiles=verified_registrations(db,freeze,cohort,registration)
    trees={}; sources={}
    for role in ('official','directory','provider'):
        artifact=data[role]
        body,path=retained(artifact)
        url=artifact['request']['url']
        target=urlsplit(url)
        check(target.scheme=='https' and target.netloc==('www.skysports.com' if role=='provider' else 'datencenter.dfb.de')
              and artifact['metadata']['http_status']==200,'SOURCE_AUTHORITY')
        trees[role]=Tree(body.decode()).root
        sources[role]=dict(url=url,provider='Sky' if role=='provider' else 'DFB',sha256=artifact['content_sha256'],
                           path=str(path),response_timestamp=artifact['metadata']['response_timestamp'])
        if role!='directory':
            check([x.attrs.get('href') for x in trees[role].all(tag='link') if x.attrs.get('rel')=='canonical']==[url],
                  'NONCANONICAL_SHEET')
    link=sources['official']['url']
    check(link in {x.attrs.get('href') for x in trees['directory'].all(tag='a')},'UNBOUND_DIRECTORY')
    native=link.rsplit('-',1)[1]
    check(native.isdigit(),'FIXTURE_KEY')
    head=trees['provider'].one('sdc-site-match-header')
    check(head.attrs.get('data-status')=='4','NOT_FINAL')
    home,away=[x.txt().strip() for x in head.all('sdc-site-match-header__team-name-block-target')]
    home_goals,away_goals=[int(x.txt()) for x in head.all('sdc-site-match-header__team-score-block')]
    title,=[x.txt().strip() for x in trees['official'].all(tag='title')]
    check(home=='Germany' and data['opponent_translation'] and title.startswith(
        f"Deutschland - {data['opponent_translation']}, {home_goals}:{away_goals}, ")
        and data['opponent']==away,'ORDERED_RESULT_MISMATCH')
    sky=' '.join(head.one('sdc-site-match-header__detail-fixture').txt().split())
    stage=None
    if '/laenderspiel/' in link and 'Länderspiel' in title and sky.endswith('International Match.'):
        comp='OFFICIAL_COMPETITION:SENIOR_FRIENDLY'
    else:
        group=re.search(r'Gruppe ([A-Z]) - DFB',title)
        check('/weltmeisterschaft/' in link and group and sky.endswith('FIFA World Cup Group '+group[1]+'.'),
              'UNSUPPORTED_COMPETITION')
        comp='OFFICIAL_COMPETITION:FIFA_WORLD_CUP'
        stage='GROUP '+group[1]
    kickoff=uk_datetime(head.one('sdc-site-match-header__detail-time').txt())
    utc=datetime.datetime.fromisoformat(kickoff)
    local=utc.astimezone(ZoneInfo('Europe/Berlin'))
    day=utc.astimezone(ZoneInfo('Europe/Madrid')).date().isoformat()
    month='Januar Februar März April Mai Juni Juli August September Oktober November Dezember'.split()[local.month-1]
    check(unit['start']<=day<unit['end_exclusive'] and
          local.strftime(f' %-d. {month} %Y, %H:%M Uhr,') in ' '.join(trees['official'].one('m-MatchDetails-subline').txt().split()),
          'KICKOFF_CONFLICT')
    persons=sheet(trees['official'])
    proof=[evidence(db,x,'EXACT_NATIONAL_FIXTURE_CORROBORATION','RAW_RESPONSE_VERIFIED') for x in sources.values()]
    def resolve(name):
        existing=[k for k,n in db.execute("SELECT team_key,display_name FROM football_teams WHERE level='SENIOR' AND team_type='NATIONAL'") if key(n)==key(name)]
        check(len(existing)==1 or (not existing and name!=home),'AMBIGUOUS_NATION')
        return existing[0] if existing else team(db,name,'SENIOR',proof[0])
    host,guest=resolve(home),resolve(away)
    mid='nt_dfb:'+native
    prior=[x[0] for x in db.execute('SELECT match_id FROM international_matches WHERE madrid_date=? AND '
            '(home_team_key in (?,?) OR away_team_key in (?,?))',(day,host,guest,host,guest))]
    check(host!=guest and prior in ([],[mid]),'DUPLICATE_OR_CONFLICT')
    fixture=dict(match_id=mid,home_team_key=host,away_team_key=guest,kickoff_utc=kickoff,madrid_date=day,
                 competition_key=comp,stage=stage,match_state='COMPLETED',score=f'{home_goals}-{away_goals}',
                 duration_minutes=90,extra_time_status='VERIFIED_90',identity_status='VERIFIED',
                 metadata_json=encoded(dict(sources=sources,title=title)))
    check(put_match(db,fixture,'DFB',native,proof[0])==mid,'CANONICAL_ID_CHANGED')
    registration_tree=Tree(base64.b64decode(registration['body'],validate=True).decode()).root
    registry={}
    for link in registration_tree.all(tag='a'):
        target=urlsplit(link.attrs.get('href',''))
        if target.scheme=='https' and target.netloc=='datencenter.dfb.de' and re.fullmatch('/en/profile/[0-9]+',target.path):
            registry.setdefault(target.path.rsplit('/',1)[1],set()).add(key(link.txt().strip()))
    players={}
    for pid,name in db.execute('SELECT player_id,display_name FROM players'):
        if key(name) in persons:
            players.setdefault(key(name),[]).append(pid)
    added=0; total=0; selected=[]
    for name,(profile_id,status,length) in persons.items():
        ids=players.get(name,[])
        if not set(ids).intersection(freeze['player_ids']):
            continue
        check(len(ids)==1,'PLAYER_COLLISION')
        pid=ids[0]
        check(registry.get(profile_id.rsplit('/',1)[1])=={name},'FEDERATION_PLAYER_ID_UNBOUND')
        check(roster_decision(db,unit['club_id'],pid,day)['included'] or
              (pid in profiles and profiles[pid]['effective_from']<=day<profiles[pid]['end_exclusive']),'DATED_SCOPE_REQUIRED')
        result=select([dict(status=status,minutes=length,provider='DERIVED_CLOCK')])
        check(result['accepted'] and result['minutes']==length,'MINUTE_POLICY')
        fact=dict(match_id=mid,player_id=pid,represented_team_key=host,participation_status=status,
                  minutes=length,derived_minutes=length,minutes_precision='NOMINAL_WHOLE_MINUTES;NOT_ELAPSED_SECONDS',
                  revision=1,verification_status='VERIFIED_IDENTITY_AND_PARTICIPATION',evidence_scope='FEDERATION_COMPLETE_SHEET',
                  metadata_json=encoded(dict(profile=profile_id,source_provider='DFB',source=sources['official'],
                                             registration=profiles.get(pid),registration_sha256=registration['sha256'],proof=proof)))
        added+=int(put_appearance(db,fact))
        for eid in proof:
            db.execute('INSERT OR IGNORE INTO international_fact_evidence VALUES(?,?,?,?,?,?,?)',
                       (mid,pid,eid,'lineup_and_minutes',encoded(fact),1,'EXACT_VERIFIED_RECOVERY'))
        selected.append(pid);total+=length
    check(selected,'EMPTY_OBSERVED_SCOPE')
    return dict(match=mid,new_matches=int(not prior),new_player_facts=added,known_minutes=len(selected),
                minutes=total,players=selected)


def club_panel(body,side):
    """Only numbered lineup rows are players. Some names lack a profile link."""
    from .historical_uefa_sheet import timeline,normalized
    root=Tree(body.decode()).root
    roster={}
    tables=root.all('m-MatchDetails-lineup-table')
    check(1<=len(tables)<=2,'LINEUP_TABLES')
    for table,role in zip(tables,('starters','bench')):
        for row in table.all(tag='tr'):
            number=row.all('m-MatchDetails-lineup-number--'+side)
            if len(number)!=1 or not number[0].txt().strip().isdigit():
                continue
            name=row.one('m-MatchDetails-lineup-person--'+side).txt().strip().removesuffix(' (T)')
            pid=normalized(name)
            check(pid and pid not in roster,'DUPLICATE_PLAYER')
            roster[pid]=dict(name=name,shirt=number[0].txt().strip(),role=role)
    parts={s.one('m-MatchDetails-history-title').txt().strip():s for s in root.all('m-MatchDetails-history')}
    swaps,cards=[],[]
    for section in ('Wechsel','Karten'):
        for row in parts[section].all('m-MatchDetails-history-item'):
            part=row.one('m-MatchDetails-history-event--'+side)
            names=[x.txt().strip().removesuffix('für').strip()
                   for x in part.all('m-MatchDetails-history-event-text-segment')]
            if not names:continue
            minute=row.one('m-MatchDetails-history-minute').txt().strip()
            check(re.fullmatch(r"[0-9]{1,2}(?:\+\d+)?'",minute),'TIME')
            at=int(minute.rstrip("'").split('+')[0])
            if section=='Karten':
                if any('red' in icon.attrs.get('class','') for icon in part.all(tag='div')):
                    check(len(names)==1,'CARD_REVIEW')
                    cards.append(dict(player=normalized(names[0]),minute=at))
                continue
            check(len(names)==2*part.txt().count('für'),'UNPAIRED_CHANGE')
            for a,b in zip(names[::2],names[1::2]):
                if len(tables)==1:roster.setdefault(normalized(a),dict(name=a,role='bench'))
                swaps.append({'in':normalized(a),'out':normalized(b),'minute':at})
    check(swaps,'NO_CHANGES')
    return [dict(x,derived_minutes=x['minutes'],partial_bench=len(tables)<2)
            for x in timeline(roster,swaps,90,cards).values()]


def unused_bench(body,url,side,ordered,score,kickoff,native,name):
    """Validate an existing senior friendly. Cards alone do not imply playing time."""
    tree=Tree(body.decode()).root
    check(re.fullmatch(r'https://datencenter[.]dfb[.]de/datencenter/laenderspiel/\d{4}-\d{4}/saison/[a-z0-9-]+-\d+',url)
          and [a.attrs.get('href') for a in tree.all(tag='link') if a.attrs.get('rel')=='canonical']==[url],
          'UNBOUND_RESOURCE')
    from .historical_workload.identity import team as nation
    title,=[a.txt().strip() for a in tree.all(tag='title')]
    match=re.fullmatch(r'(.+?) - (.+?), (\d+):(\d+), Länderspiel \d{4}/\d{2} Saison - DFB Datencenter',title)
    check(match and side in ('home','away') and match[1 if side=='home' else 2]=='Deutschland'
          and [nation('Germany' if v=='Deutschland' else v)for v in match.group(1,2)]==list(map(nation,ordered))
          and '-'.join(match.group(3,4))==score,'ORDERED_TEAMS')
    local=kickoff.astimezone(ZoneInfo('Europe/Berlin'))
    month='Januar Februar März April Mai Juni Juli August September Oktober November Dezember'.split()[local.month-1]
    stamp=local.strftime(f' %d. {month} %Y, %H:%M Uhr,')
    check(stamp in ' '.join(tree.one('m-MatchDetails-subline').txt().split()),'FRIENDLY_CLOCK')
    starters,bench=[[profile(a) for cell in tb.all('m-MatchDetails-lineup-person--'+side)
                     for a in cell.all(tag='a')]for tb in tree.all('m-MatchDetails-lineup-table')]
    person=('/profil/'+native,key(name))
    check(len(starters)==11 and len(bench)>=5 and person in bench and
          len({i for i,n in starters+bench})==len({n for i,n in starters+bench})==len(starters+bench),
          'AMBIGUOUS_BENCH')
    blocks=tree.all('m-MatchDetails-history')
    sections={tb.one('m-MatchDetails-history-title').txt().strip():tb for tb in blocks}
    check(len(blocks)==len(sections) and {'Wechsel','Spielverlauf'}<=sections.keys(),'DUPLICATE_LEDGERS')
    changes=transitions(sections['Wechsel'],side)
    check(changes and changes==transitions(sections['Spielverlauf'],side),'LEDGER_DISAGREEMENT')
    subs=set()
    active=set(starters)
    for _,on,off in changes:
        check(on in bench and off in active and on not in subs and person not in (on,off),'SUBSTITUTION_CONFLICT')
        subs.add(on)
        active.remove(off)
        active.add(on)
    return len(starters)+len(bench),len(changes)
