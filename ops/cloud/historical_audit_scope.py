"""Dated workload scope for isolated historical reconstruction only."""
from collections import Counter
from datetime import timedelta

from squad_pipeline.managed_roster import POSITIVE
from squad_pipeline.minute_policy import PLAYED, select
from squad_pipeline.reconstruction.engine import Membership, day, digest
from .historical_workload.view import active
from .historical_workload.identity import madrid


class HistoricalScope:
    """Separate managed intervals, observed club facts and international assignments."""

    def __init__(self, club, start, cutoff, group):
        self.binding = club, start, cutoff
        self.players = {int(pid) for pid in group}
        self.national = set()
        self.positive = {}
        self.spans = []
        self.coverage = Counter()
        stop = (day(cutoff) + timedelta(days=1)).isoformat()
        for pid, record in sorted(group.items()):
            if record['player'] != pid:
                raise ValueError('SCOPE_PLAYER')
            events = record['management']
            cursor = start
            spans = []
            for a, b, cohort, status, *_ in record['periods']:
                if a != cursor or not a < b <= stop:
                    raise ValueError('SCOPE_PARTITION')
                cursor = b
                days = (day(b) - day(a)).days
                if cohort != 'FIRST_TEAM':
                    self.coverage['scope_' + cohort.lower() + '_days'] += days
                    continue
                # Check all transitions, including another club's loan inside this span.
                edges = {a} | {x for _, lo, hi, *_ in events for x in (lo, hi) if x and a < x < b}
                if status not in POSITIVE or any(active(events, x).get(club) != status for x in edges):
                    raise ValueError('SCOPE_MANAGEMENT_EVIDENCE')
                self.coverage['managed_days'] += days
                if spans and spans[-1][1:] == (a, status):
                    spans[-1] = (spans[-1][0], b, status)
                else:
                    spans.append((a, b, status))
            if cursor != stop:
                raise ValueError('SCOPE_PARTITION')
            for a, b, status in spans:
                self.spans.append((pid, a, b, status, digest(events)))
            for on, domain, match, minutes, role in record['included']:
                if not any(a <= on < b for a, b, _ in spans):
                    raise ValueError('SCOPE_ASSIGNMENT_OUTSIDE_PERIOD')
                if domain == 'N':
                    self.national.add((pid, on, match))
                elif domain == 'C' and minutes is not None and minutes > 0:
                    self.positive[pid, on, match] = (minutes, role)
        self.coverage.update(scope_players=len(self.players), scope_intervals=len(self.spans),
                             projected_national=len(self.national))
        self.coverage = dict(self.coverage, unmatched_national_keys=sorted(self.national),
                             scope_basis='HISTORICAL_WORKLOAD_PERIODS_V1',
                             scope_digest=digest([self.binding, self.spans, sorted(self.national)]))

    def national_day(self, recorded, kickoff):
        # Use the same local date as the view, including UTC midnight crossings.
        on = madrid(kickoff) if kickoff else recorded
        return on if self.binding[1] <= on <= self.binding[2] else None

    def members(self, receipt):
        club = str(self.binding[0])
        for pid, a, b, status, source in self.spans:
            evidence = receipt('workload.management', [club, pid, a, b, status, source])
            policy = 'AUTHORIZED_EXCEPTION' if status == 'CLUB_MANAGED_DEVELOPMENT' else status
            yield Membership(pid, club, 'CLUB', 'SENIOR', a, b, policy, (evidence,),
                             precision='AUDIT_INTERVAL_ONLY')

    def check_club(self, fixtures, statuses):
        # Never filter retained facts by the membership decision. Missing or changed
        # matches must be visible, including when the source is a frozen snapshot.
        dates = {f.canonical: f.on for f in fixtures}
        actual = {(s.player, dates[s.canonical], s.canonical): (s.minutes, s.status) for s in statuses
                  if s.team == str(self.binding[0]) and s.minutes is not None and s.minutes > 0}
        missing, compatible = [], []
        for key, (minutes, role) in self.positive.items():
            other, status = actual.get(key, (None, None))
            if other is None or role != status or role not in PLAYED:
                missing.append(key)
            elif other != minutes:
                decision = select([dict(status=role, minutes=x) for x in (minutes, other)])
                (compatible if decision['accepted'] else missing).append(key)
        return dict(projected_club_positives=len(self.positive),
                    compatible_club_variations=sorted(compatible),
                    unmatched_club_positives=len(missing), unmatched_club_keys=sorted(missing),
                    other_club_positives=len(actual.keys() - self.positive.keys()))
