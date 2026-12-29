"""Bind the retained full-squad acceptance to dated historical review, never to production."""
from collections import Counter, defaultdict
import datetime
from squad_pipeline.international_store import digest
from squad_pipeline.reconstruction.retained_adapter import RetainedAdapter
from squad_pipeline.reconstruction.engine import SquadStatus,Membership
from squad_pipeline.roster_policy import latest, roster_decision


def verify_scope(db, freeze, window):
    fingerprint = freeze['freeze_sha256']
    if (not fingerprint or fingerprint != digest({k:v for k,v in freeze.items() if k != 'freeze_sha256'})
            or freeze['observed_population_accepted'] is not True
            or any(freeze['unit'][k] != v for k,v in window.items())
            or freeze['missing_squads'] or freeze['unresolved_source_entities']
            or set(map(str,freeze['player_ids'])) != set(freeze['players'])):
        raise ValueError('FROZEN_SCOPE_UNVERIFIED')
    expected = defaultdict(set)
    for player, facts in freeze['players'].items():
        for day in facts['observed_dates']:
            expected[day].add(player)
    fixtures = {}
    dated = {}
    for match, day, player, role, status, minutes in db.execute("""
        SELECT s.match_id,m.local_date,s.player_id,s.role,p.participation_status,p.minutes
        FROM squad_observations s JOIN matches m USING(match_id)
        LEFT JOIN player_match_minutes p USING(club_id,match_id,player_id)
        WHERE s.club_id=? AND m.local_date>=? AND m.local_date<? ORDER BY m.local_date,s.player_id
    """, (window['club_id'],window['start'],window['end_exclusive'])):
        if (dated.setdefault(day,match) != match or minutes is None or role not in ('starters','bench')
                or (role == 'starters') != (status == 'STARTER')
                or status not in ('STARTER','SUBSTITUTE_USED','UNUSED_SUBSTITUTE')):
            raise ValueError('FROZEN_SQUAD_FACT_CONFLICT')
        sheet = fixtures.setdefault(match, {})
        if str(player) in sheet:
            raise ValueError('FROZEN_SQUAD_DUPLICATE_PLAYER')
        sheet[str(player)] = role
    if (not fixtures or set(expected) != set(dated)
            or not len(fixtures) == freeze['verified_full_squads'] == freeze['catalogue_fixtures'] == freeze['required_squads']
            or any(expected[day] != set(fixtures[mid]) or list(fixtures[mid].values()).count('starters') != 11
                   for day,mid in dated.items())):
        raise ValueError('FROZEN_OBSERVATION_SCOPE_CONFLICT')
    return fixtures


def international_scope(db, freeze, window, registrations=None):
    """Count observed rows only. A missing call-up or membership is not a negative fact."""
    dossiers = latest(db)
    counts = Counter()
    unresolved = []
    ids = freeze['player_ids']
    for mid, day, pid, team, level, minutes in db.execute("""
         SELECT m.match_id,m.madrid_date,a.player_id,a.represented_team_key,t.level,a.minutes
         FROM international_matches m JOIN international_appearances a USING(match_id)
         JOIN football_teams t ON a.represented_team_key=t.team_key
         WHERE m.madrid_date>=? AND m.madrid_date<? AND a.player_id IN (""" +
         ','.join('?' for _ in ids) + ') ORDER BY m.madrid_date,m.match_id,a.player_id',
         (window['start'],window['end_exclusive'],*ids)):
        from ops.cloud import historical_national as nt
        decision = nt.management(db,window['club_id'],pid,day,dossiers,registrations)
        cohort = decision['cohort']
        counts[cohort] += 1
        if decision.get('status')=='LOAN_CONFLICT' or nt.load_class(level,cohort,minutes) in ('UNINVESTIGATED','MATERIAL_FACT_MISSING'):
            unresolved.append(dict(match=mid,date=day,player=pid,team=team,level=level,
                                   membership=cohort,minutes_unknown=minutes is None))
    return dict(scope='OBSERVED_ROWS_ONLY', cohorts=dict(counts), pending=unresolved)


class FrozenAdapter(RetainedAdapter):
    def bind(self, freeze, window, registrations=None):
        from squad_pipeline.managed_roster import add_event
        for pid, ev in (registrations or {}).items():
            source = dict(url=ev['source_url'],sha256=ev['source_sha256'],provider=ev['provider'],source_locator=ev['locator'])
            add_event(self.db,window['club_id'],pid,'FIRST_TEAM',ev['effective_from'],ev['observed_on'],
                      [source],'Retained official senior registration within verified period',
                      end_exclusive=ev['end_exclusive'],precision=ev['date_precision'])
        if registrations:
            self.dossiers = latest(self.db)
        self.frozen_players=set(map(int,freeze['player_ids']))
        self.sheets = verify_scope(self.db,freeze,window)
        self.fingerprint = freeze['freeze_sha256']
        self.version = digest([self.version,self.fingerprint,registrations,'dated-complete-squads/1'])
        self.window = window

    def discover(self,start,cutoff,mode):
        if (start != self.window['start'] or cutoff != (datetime.date.fromisoformat(
                self.window['end_exclusive']) - datetime.timedelta(days=1)).isoformat()):
            raise ValueError('FROZEN_REVIEW_WINDOW_CHANGED')
        members,fixtures,statuses,windows = super().discover(start,cutoff,mode)
        self.formal_panel=sorted([s.canonical,str(s.player),s.minutes] for s in statuses
                 if s.authority=='ACCEPTED_BASELINE' and s.canonical in {f.canonical for f in fixtures if f.domain=='NATIONAL'})
        self.coverage['formal_panel_rows']=len(self.formal_panel)
        self.coverage['population']=sorted(self.frozen_players)
        self.coverage['observed']=sorted({int(s.player) for s in statuses if s.team==str(self.club_id)})
        self.coverage['membership_unconfirmed']=sorted(self.frozen_players-{int(m.player) for m in members if m.domain=='CLUB'})
        known = {(s.player,s.canonical,s.team) for s in statuses}
        clubs = {f.canonical:f for f in fixtures if f.domain=='CLUB' and f.identity_basis=='ACCEPTED_CANONICAL'}
        if set(clubs) != set(self.sheets):
            raise ValueError('FROZEN_REVIEW_FIXTURE_SET_CHANGED')
        from ops.cloud.historical_national import management
        count = 0
        direct = []
        for mid,f in clubs.items():
            squad = self.sheets[mid]
            proof = self.baseline_receipt('Accepted full squad and frozen observed dates',
                dict(match_id=mid,freeze_sha256=self.fingerprint,complete_squad=squad))
            for player in sorted(squad):
                if any(m.player==player and m.managed() and m.covers(f) for m in members):continue
                if (player,mid,f.team) not in known:raise ValueError('FROZEN_STATUS_NOT_OBSERVED')
                decision=management(self.db,self.club_id,int(player),f.on,self.dossiers,None)
                if decision['cohort']=='EXCLUDED' or decision.get('status') in ('RETURN_UNVERIFIED','LOAN_CONFLICT'):
                    raise ValueError('MATCHDAY_AND_MANAGEMENT_CONFLICT:'+mid+':'+player)
                # Selection proves representation for this audit date only. Never
                # create a management event or extend the player's tenure.
                through=(datetime.date.fromisoformat(f.on)+datetime.timedelta(days=1)).isoformat()
                members.append(Membership(player,f.team,'CLUB',f.level,f.on,through,
                    'MATCHDAY_REPRESENTATIVE',(proof,),precision='VERIFIED_FROZEN_SQUAD_DAY_ONLY'))
                direct.append([mid,player])
            for m in members:
                key = (m.player,mid,f.team)
                if (m.domain == 'CLUB' and m.team == f.team and m.managed() and m.covers(f)
                        and m.player not in squad and key not in known):
                    statuses.append(SquadStatus(*key,'ABSENT_COMPLETE_SQUAD',None,(proof,),True,'ACCEPTED_BASELINE'))
                    known.add(key)
                    count += 1
        self.coverage.update(verified_frozen_sheets=len(clubs),dated_absences=count,
                             matchday_only_rows=len(direct),matchday_only_sha256=digest(sorted(direct)))
        return members,fixtures,statuses,windows


def verified_registrations(db, freeze, cohort, proof):
    """Replay original dated official registration evidence only for missing management rows."""
    from base64 import b64decode
    import hashlib
    from urllib.parse import urlsplit
    from squad_pipeline.live_parse import Tree
    from squad_pipeline.identity_sources import key
    raw = b64decode(proof['body'],validate=True)
    if (hashlib.sha256(raw).hexdigest() != proof['sha256']
            or urlsplit(proof['url']).netloc != 'datencenter.dfb.de'
            or not proof['url'].startswith('https://')
            or cohort['freeze_sha256'] != freeze['freeze_sha256']
            or set(cohort['classifications']) != set(freeze['players']) or cohort['exceptions']):
        raise ValueError('REGISTRATION_EVIDENCE_CONFLICT')
    text = ' '.join(Tree(raw.decode()).root.txt().split())
    roster = text.split('Shirt Player name Birthday Trainer',1)[1].split('Match plan DFB-Pokal',1)[0]
    unit = freeze['unit']
    approved = {}
    for pid, entry in cohort['classifications'].items():
        ev = entry.get('evidence') or {}
        if (entry['decision']['cohort'] != 'FIRST_TEAM' or ev.get('source_sha256') != proof['sha256']
                or ev.get('provider') != 'DFB' or ev.get('scope') != 'SENIOR_REGISTRATION'):
            continue
        if (ev['authority'] != 'OFFICIAL' or ev['source_status'] != 'SUCCESS'
                or ev['official_clubs'] != [str(unit['club_id'])] or ev['source_url'] != proof['url']
                or ev not in entry['decision']['evidence'] or not ev['retrieved']):
            raise ValueError('REGISTRATION_PROVENANCE_DIFFERS')
        if db.execute('SELECT 1 FROM club_management_events WHERE club_id=? AND player_id=?',
                      (unit['club_id'],int(pid))).fetchone():
            continue
        identity = db.execute('SELECT display_name FROM players WHERE player_id=?',(int(pid),)).fetchone()
        through = (datetime.date.fromisoformat(unit['end_exclusive']) - datetime.timedelta(days=1)).isoformat()
        if (identity and key(identity[0]) == key(entry['name']) == key(ev['locator'])
                and roster.count(ev['locator'] + ' (until ' + through + ')') == 1
                and ev['effective_from'] == unit['start'] and ev['end_exclusive'] == unit['end_exclusive']):
            approved[int(pid)] = ev
    return approved


def bound_population(freeze):
    """Round-tripped numeric IDs can lose precision. Only the original digest is authoritative."""
    material = {k: v for k, v in freeze.items() if k != 'freeze_sha256'}
    expected = freeze['freeze_sha256']
    if digest(material) == expected:
        return freeze
    original = sorted(int(k) for k in freeze['players'])
    if (len(original) != len(freeze['player_ids'])
            or not all(type(got) is int and (got == pid or
                       (abs(pid) > 2**53 and float(pid) == float(got)))
                       for got, pid in zip(freeze['player_ids'], original, strict=True))
            or digest(dict(material, player_ids=original)) != expected):
        raise ValueError('FROZEN_SCOPE_UNVERIFIED')
    return dict(freeze, player_ids=original)
