"""Bind the retained full-squad acceptance to dated historical review, never to production."""
from collections import Counter, defaultdict
import datetime
from squad_pipeline.international_store import digest
from squad_pipeline.reconstruction.retained_adapter import RetainedAdapter
from squad_pipeline.reconstruction.engine import SquadStatus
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


def international_scope(db, freeze, window):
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
        decision = roster_decision(db,window['club_id'],pid,day,dossiers)
        cohort = decision['cohort']
        counts[cohort] += 1
        if cohort == 'UNKNOWN' or minutes is None:
            unresolved.append(dict(match=mid,date=day,player=pid,team=team,level=level,
                                   membership=cohort,minutes_unknown=minutes is None))
    return dict(scope='OBSERVED_ROWS_ONLY', cohorts=dict(counts), pending=unresolved)


class FrozenAdapter(RetainedAdapter):
    def bind(self, freeze, window):
        self.sheets = verify_scope(self.db,freeze,window)
        self.fingerprint = freeze['freeze_sha256']
        self.version = digest([self.version,self.fingerprint,'dated-complete-squads/1'])
        self.window = window

    def discover(self,start,cutoff,mode):
        if (start != self.window['start'] or cutoff != (datetime.date.fromisoformat(
                self.window['end_exclusive']) - datetime.timedelta(days=1)).isoformat()):
            raise ValueError('FROZEN_REVIEW_WINDOW_CHANGED')
        members,fixtures,statuses,windows = super().discover(start,cutoff,mode)
        known = {(s.player,s.canonical,s.team) for s in statuses}
        clubs = {f.canonical:f for f in fixtures if f.domain=='CLUB' and f.identity_basis=='ACCEPTED_CANONICAL'}
        if set(clubs) != set(self.sheets):
            raise ValueError('FROZEN_REVIEW_FIXTURE_SET_CHANGED')
        count = 0
        for mid,f in clubs.items():
            squad = self.sheets[mid]
            proof = self.baseline_receipt('Accepted full squad and frozen observed dates',
                dict(match_id=mid,freeze_sha256=self.fingerprint,complete_squad=squad))
            for m in members:
                key = (m.player,mid,f.team)
                if (m.domain == 'CLUB' and m.team == f.team and m.managed() and m.covers(f)
                        and m.player not in squad and key not in known):
                    statuses.append(SquadStatus(*key,'ABSENT_COMPLETE_SQUAD',None,(proof,),True,'ACCEPTED_BASELINE'))
                    known.add(key)
                    count += 1
        self.coverage.update(verified_frozen_sheets=len(clubs),dated_absences=count)
        return members,fixtures,statuses,windows
