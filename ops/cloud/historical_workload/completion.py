"""Separate workload facts, evidence requests and release gates."""
from collections import Counter, defaultdict
from urllib.parse import urlsplit
import json

from squad_pipeline.international_store import digest
from . import online


# Capabilities are search paths, never proof that a provider has a particular fact.
CAPABILITIES = {
    'club': ('MATCHDAY_ID', 'LINEUP', 'CLOCK'),
    'report': ('LINEUP', 'CLOCK', 'CALENDAR'),
    'eleven': ('LINEUP', 'CLOCK'),
    'sky': ('LINEUP', 'CLOCK'),
    'profile': ('CAREER', 'PLAYER_HISTORY'),
    'caps': ('PLAYER_HISTORY', 'CALENDAR'),
    'cursor': ('PLAYER_HISTORY',),
    'directory': ('CALENDAR',),
    'official': ('CALENDAR',),
    'team': ('CALENDAR',),
    'competition': ('CALENDAR',),
}


def matches_score(score, expected, data, provider, native):
    """Some official calendars count converted kicks in the displayed total."""
    canonical=(score or '').replace(' ','')
    if canonical==expected:
        return True
    event=data.get('shootout') or {}
    source=event.get('source') or {}
    goals=event.get('score') or []
    kicks=event.get('penalties') or []
    return (source.get('provider')==provider and source.get('provider_match_id')==str(native)
            and bool(source.get('sha256')) and len(goals)==len(kicks)==2
            and all(type(n) is int and n>=0 for n in goals+kicks)
            and (goals[0]==goals[1] or event.get('aggregate') is not None)
            and kicks[0]!=kicks[1] and event.get('minutes')==0
            and '-'.join(map(str,goals))==canonical
            and '-'.join(str(g+k) for g,k in zip(goals,kicks))==expected)


def reconcile_official(db, gaps, views):
    """An absent second locator does not reopen a fixture with an exact native binding."""
    present = {u: {m for x in g.values() for _, t, m, *_ in x['included'] if t == 'C'}
               for u, g in views.items()}
    covered, unverified = [], []
    for gap in gaps:
        unit = gap['unit']
        source = gap.get('source') or {}
        from ..historical_official import provider_for
        try:
            provider = provider_for(source)
        except (KeyError, ValueError):
            provider = None
        matches = []
        if provider and source.get('id'):
            for mid, day, score, meta, status, home, away in db.execute("""
                    SELECT m.match_id,m.local_date,m.result,m.metadata_json,m.match_state,m.home_id,m.away_id
                    FROM canonical_fixture_sources s JOIN matches m USING(match_id)
                    WHERE s.domain='CLUB' AND s.provider=? AND s.provider_match_id=?""",
                    (provider, str(source['id']))):
                data = json.loads(meta or '{}')
                if (day == gap['day'] and status == 'COMPLETED' and mid in present[unit]
                        and unit.split(':')[0] in (str(home), str(away))
                        and matches_score(score,gap['score'],data,provider,source['id'])
                        and [data.get('home_team'), data.get('away_team')] == gap['names']):
                    matches.append(mid)
        if len(matches) == 1:
            covered.append(dict(gap, match=matches[0], reason='NATIVE_MATCH_IN_WORKLOAD'))
        else:
            unverified.append(gap)
    return covered, unverified


def assignment_evidence(db, spans):
    ids = defaultdict(set)
    for player, provider, native in db.execute(
            'SELECT player_id,provider,provider_player_id FROM verified_identity_links'):
        if native:
            ids[str(player), provider].add(str(native))
    providers = defaultdict(list)
    for (player, provider), values in ids.items():
        if len(values) == 1:
            providers[player].append(provider)
    for group in spans:
        for row in group:
            if not row.get('reason'):
                continue
            p = row['player']
            row['verified_providers'] = sorted(providers[p])
            row['mapping'] = ('UNIQUE' if len(ids[p, 'FotMob']) == 1 else
                              'AMBIGUOUS' if ids[p, 'FotMob'] else 'UNLINKED')
            row['evidence_needed'] = ['DATED_REGISTRATION_OR_LOAN']
            if row['reason'] == 'IDENTITY_REQUIRED':
                if providers[p]:
                    row['reason'] = 'CROSS_PROVIDER_LINK_REQUIRED'
                else:
                    row['evidence_needed'].insert(0, 'IDENTITY')
            # A cross-provider ID enables another search. It cannot establish tenure.
            row['can_search_profile'] = row['mapping'] == 'UNIQUE'


def inventory(ledger, items):
    """Count observed channels separately. Mirrors are not independent witnesses."""
    channels = {}
    def channel(row):
        host = urlsplit(row['url']).hostname
        route = row['route']
        return channels.setdefault(str(host)+'/'+route, dict(
            capabilities=list(CAPABILITIES.get(route, ())), attempts=0, captured=0,
            open=0, targeted=0))
    for entries in ledger.get('history', {}).values():
        for row in entries:
            stats = channel(row)
            stats['attempts'] += 1
            stats['captured'] += row['status'] == 'CAPTURED'
    for row in items:
        if row['state'] in online.DISPATCHABLE:
            stats = channel(row)
            stats['open'] += 1
            stats['targeted'] += bool(row.get('focus'))
    return channels


def evidence_routes(case, items, ledger, held):
    """Separate usable leads, previously attempted paths and missing source types."""
    key = case['key']
    assignment = 'evidence_needed' in case
    needs = (('CAREER', 'MATCHDAY_ID') if assignment else ('CLOCK',))
    tried = set()
    for history in ledger.get('history', {}).values():
        for row in history:
            if key in row.get('targets', {}):
                tried.add((urlsplit(row['url']).hostname, row['route'], row['status']))
    usable, blocked, bridges = [], [], []
    for row in items:
        if key not in row['targets']:
            continue
        if row['key'] in held or row['state'] not in online.DISPATCHABLE:
            blocked.append(row['key'])
        elif set(needs).intersection(CAPABILITIES.get(row['route'], ())):
            usable.append(row['key'])
        else:
            bridges.append(row['key'])
    next_step = ('CHECK_DATED_REGISTRATION' if assignment else 'INDEPENDENT_SUBSTITUTION_RECORD')
    if case.get('reason') == 'IDENTITY_REQUIRED':
        next_step = 'IDENTITY_ARCHIVE'
    if case.get('scope') == 'PENDING_ASSIGNMENT':
        next_step = 'CHECK_DATED_REGISTRATION'
    if usable or bridges:
        next_step = 'CHECK_SOURCE' if usable else 'FOLLOW_DISCLOSURE'
    return dict(attempts=[list(r) for r in sorted(tried)], usable=sorted(usable), via=sorted(bridges),
                blocked=sorted(blocked), next_step=next_step,
                independence='VERIFY_UNDERLYING_PUBLISHER')


def assessment(views, matrix, queue, coverage, items, ledger):
    units = {}
    accepted = set()
    for row in matrix['units']:
        u = str(row['club_id'])+':'+row['unit']
        if row['data_accepted']:
            accepted.add(u)
        rows = [r for x in views[u].values() for r in x['included']]
        units[u] = dict(inherited_accepted=bool(row['data_accepted']),
                        inherited_source_ready=bool(row['source_ready']),
                        rows=len(rows), minutes=sum(r[3] or 0 for r in rows),
                        unknown=sum(r[3] is None for r in rows),
                        club_days=len({r[0] for r in rows if r[1]=='C'}),
                        national_days=len({r[0] for r in rows if r[1]=='N'}),
                        assignments=[], clocks=[], official_unmatched=[], official_covered=[],
                        peer_gaps=[], open_issues=[])
    for key in ('official_unmatched','official_covered'):
        for gap in coverage.get(key, ()):
            units[gap['unit']][key].append(gap)
    for case in coverage.get('minute_reviews', ()):
        units[case['unit']]['clocks'].append(case)
    for group in coverage.get('spans', ()):
        for case in group:
            if case.get('reason') and case['unit'] not in accepted:
                units[case['unit']]['assignments'].append(case)
    for gap in coverage.get('peer_calendar', ()):
        for u in sorted({t['unit'] for t in gap['targets'] if 'unit' in t}):
            units[u]['peer_gaps'].append(gap)
    for u, obj in units.items():
        if u in accepted:
            obj['review'] = 'PRESERVE_SNAPSHOT'
            continue
        calendar=coverage.get('independent_calendar',{})
        if calendar:
            obj['calendar_checks']=[x for x in calendar['issues'] if x['unit']==u]
            if obj['calendar_checks']:
                obj['open_issues'].append('CALENDAR_RECONCILIATION')
        if not obj['inherited_source_ready']:
            obj['open_issues'].append('RECHECK_CLUB_SCOPE')
        for k in ('assignments','clocks','official_unmatched','peer_gaps'):
            if obj[k]:
                obj['open_issues'].append(k.upper())
        obj['review'] = 'EVIDENCE_REQUIRED' if obj['open_issues'] else 'AUDIT_REQUIRED'
    workload = Counter()
    for _, _, _, req in queue:
        names = {r[0] for r in req}
        label = ('ACTIVE' if names & (units.keys()-accepted) else
                 'ACCEPTED_ONLY' if names and names <= accepted else 'UNMAPPED')
        workload[label] += 1
    policy = online.control(items, ledger)
    # Cases are shared with the committed coverage evidence. Do not mutate it.
    needs = Counter()
    for key, unit in units.items():
        if key in accepted:
            continue
        for field in ('assignments','clocks'):
            cases = []
            for case in unit[field]:
                paths = evidence_routes(case, items, ledger, policy['held'])
                cases.append(dict(case, paths=paths))
                needs[paths['next_step']] += 1
            unit[field] = cases
    result = dict(units=units, needs=dict(needs), questions=dict(workload), channels=inventory(ledger, items),
                  transport=policy, scope='WORKLOAD_REVIEW_ONLY', acceptance_changed=False)
    return dict(result, fingerprint=digest(result))
