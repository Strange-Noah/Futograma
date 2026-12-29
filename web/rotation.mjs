// Pure frontend functions. Dates have already been projected by the database.
const first = new Set(['FIRST_TEAM', 'FIRST_TEAM_INJURED', 'LOAN_IN']);
const kinds = new Map();
for (const [kind, names] of Object.entries({
  league: ['Premier League', 'Bundesliga', 'German Bundesliga', 'LaLiga', 'La Liga',
    'Spanish La Liga', 'Serie A', 'Italian Serie A', 'Ligue 1', 'French Ligue 1'],
  cup: ['FA Cup', 'The FA Cup', 'EFL Cup', 'Carabao Cup', 'Community Shield',
    'FA Community Shield', 'DFB Pokal', 'DFB-Pokal', 'German DFB Cup', 'DFL Supercup',
    'Copa del Rey', 'Spanish Copa del Rey', 'Spanish Super Cup', 'Supercopa de España',
    'Coupe de France', 'Trophée des Champions', 'Coppa Italia', 'Italian Super Cup',
    'Supercoppa Italiana', 'Supercoppa'],
  ucl: ['UEFA Champions League', 'Champions League'],
  uefaSuper: ['UEFA Super Cup'],
  intercontinental: ['FIFA Intercontinental Cup'],
  worldCup: ['FIFA Club World Cup']
})) {
  for (const name of names) kinds.set(name.toLowerCase(), kind);
}
export const windows = [7, 14, 28];
export const unavailable = new Set(['injured', 'cautions', 'suspended', 'ineligible', 'other_forced']);
export function competition(label) {
  const kind = kinds.get(label?.trim().toLowerCase()) ?? 'unknown';
  const group = kind === 'unknown' ? 'U' : ['league', 'cup'].includes(kind) ? 'D' : 'I';
  return {kind, group};
}
function ensure(ok, message) {
  if (!ok) throw new Error(message);
}
function id(value) {
  ensure(typeof value === 'string' && value.trim().length > 0, 'Missing string ID');
  return value;
}
export function day(date) {
  const t = Date.parse(date + 'T00:00:00Z');
  ensure(Number.isFinite(t) && new Date(t).toISOString().slice(0, 10) === date, 'Invalid day ' + date);
  return t / 86400000;
}
export function indexBy(rows, key) {
  const out = new Map();
  for (const row of rows) {
    const k = key(row);
    if (!out.has(k)) out.set(k, []);
    out.get(k).push(row);
  }
  return out;
}

// Keep the snapshot and reporting period separate. A period is a membership
// source, never a boundary for searching the player's earlier fixtures.
export function fromBrowser(snapshot) {
  ensure(Array.isArray(snapshot.workload) && snapshot.workload.length, 'Missing dated membership');
  const spans = [], facts = [], coverage = [];
  for (const period of snapshot.workload) {
    const club = id(period.club_id);
    coverage.push({club, start: period.start, through: period.through,
      covered: period.covered, sides: period.sides, complete: period.complete === true});
    for (const [player, member] of Object.entries(period.players)) {
      for (const s of member.intervals) {
        if (first.has(s.status)) spans.push({club, player, start: s.start, end: s.end});
      }
    }
  }
  for (const [player, rows] of Object.entries(snapshot.records)) {
    for (const r of rows) {
      if (r.pending || !r.date || r.date > snapshot.as_of) continue;
      ensure(['CLUB', 'NATIONAL'].includes(r.match_type), 'Invalid domain');
      const national = r.match_type === 'NATIONAL';
      if (r.match_status && !['COMPLETED','FINISHED','FT','AET','PEN'].includes(r.match_status)) continue;
      const club = national ? null : id(r.club_id);
      const minutes = ['CONFIRMED_ZERO','RECORDED_MINUTES'].includes(r.minute_state)
        ? r.minutes : null;
      if (r.minute_state === 'CONFIRMED_ZERO') ensure(minutes === 0, 'Invalid confirmed zero');
      if (r.minute_state === 'RECORDED_MINUTES') ensure(minutes > 0, 'Invalid recorded minutes');
      facts.push({player, club, match: r.match_id, date: r.date, competition: r.competition,
        minutes, managed: national || r.workload_scope?.[club] === 'managed',
        role: r.participation_status});
    }
  }
  return {spans, facts, coverage};
}

// Same player's physical fact may appear in two deliveries. Fail on a
// conflicting fact so that file order can never decide a player's minutes.
function mergeFacts(sources) {
  const byPlayer = new Map();
  let repeated = 0;
  for (const {facts} of sources) for (const fact of facts) {
    const {player, match, club, date, competition: label, minutes} = fact;
    ensure(minutes === null || (Number.isInteger(minutes) && minutes >= 0 && minutes <= 150),
      'Invalid minutes');
    const national = club === null;
    const key = JSON.stringify([id(player), national ? 'N' : 'C', id(match)]);
    if (!national) id(club);
    const prev = byPlayer.get(key);
    if (prev) {
      ensure(prev.club === club && prev.date === date &&
        (national || competition(prev.competition).kind === competition(label).kind) &&
        (prev.minutes === null || minutes === null || prev.minutes === minutes),
        'Conflicting player-match ' + key);
      repeated++;
      prev.minutes ??= minutes;
      prev.managed ||= fact.managed;
    } else {
      byPlayer.set(key, {...fact, t: day(date),
        ...(national ? {kind: 'national', group: 'N'} : competition(label))});
    }
  }
  return {facts: [...byPlayer.values()], repeated};
}

function activeIntervals(spans) {
  const result = [];
  for (const s of spans.map(s => [day(s.start), day(s.end)]).sort((a,b) => a[0]-b[0])) {
    ensure(s[0] < s[1], 'Empty membership interval');
    const prior = result.at(-1);
    if (prior && prior[1] >= s[0]) prior[1] = Math.max(prior[1], s[1]);
    else result.push(s);
  }
  return result;
}

function fixtureRows(facts, members, reasons) {
  const fixtures = [];
  for (const [match, side] of indexBy(facts, r => r.match)) {
    const {club, date, t, kind, group, competition} = side[0];
    ensure(side.every(r => r.t === t && r.kind === kind), 'Conflicting fixture ' + match);
    const actual = new Map(side.map(r => [r.player, r]));
    const rows = [];
    for (const [player, spans] of members) {
      const interval = spans.find(([start, end]) => start <= t && t < end);
      if (!interval) continue;
      const r = actual.get(player);
      const minutes = r?.managed ? r.minutes : null;
      const availability = reasons.get(JSON.stringify([club, player, match])) ?? 'unknown';
      ensure(['available', 'unknown'].includes(availability) || unavailable.has(availability),
        'Invalid availability');
      ensure(!unavailable.has(availability) || !minutes, 'Unavailable player with positive minutes');
      rows.push({club, player, match, date, t, competition, kind, group, minutes,
        role: r?.role ?? null, availability, managedFrom: interval[0],
        missing: !r ? 'participation' : !r.managed ? 'scope' : minutes === null ? 'minutes' : null});
    }
    // Team shares preserve all actual recipients, including development players.
    const total = side.reduce((s,r) => s + (r.minutes ?? 0), 0);
    const usable = total > 0 && side.every(r => r.minutes !== null);
    const shares = usable ? new Map(side.filter(r => r.minutes > 0).map(r => [r.player, r.minutes / total])) : null;
    fixtures.push({club, date, t, match, kind, group, competition, total, shares, rows});
  }
  return fixtures.sort((a,b) => a.t - b.t || a.match.localeCompare(b.match));
}

// Iterate over a single player's chronological record. Read dates strictly
// before the target, never infer a zero for a missing opportunity.
function addHistory(targets, history) {
  history.sort((a,b) => a.t - b.t);
  targets.sort((a,b) => a.t - b.t);
  let right = 0, left = 0, last = null;
  for (const row of targets) {
    while (right < history.length && history[right].t < row.t) {
      const prev = history[right++];
      if (prev.minutes > 0) last = prev.t;
    }
    while (left < right && history[left].t < row.t - 28) left++;
    row.daysSinceLastPlayed = last === null ? null : row.t - last;
    row.prior = {};
    for (const w of windows) {
      const start = row.t - w;
      const x = {D: 0, I: 0, N: 0, U: 0, total: 0, known: 0, unknown: 0,
        unresolvedClub: 0, unclassified: 0, otherClub: 0, startsBeforeSpell: start < row.managedFrom};
      for (let j = left; j < right; j++) {
        const p = history[j];
        if (p.t < start) continue;
        if (p.minutes === null) {
          x.unknown++;
          if (p.club === row.club && p.t >= row.managedFrom) x.unresolvedClub++;
        } else {
          x.known++;
          x[p.group] += p.minutes;
          x.total += p.minutes;
          if (p.group === 'U') x.unclassified++;
          if (p.club !== null && p.club !== row.club) x.otherClub += p.minutes;
        }
      }
      // Empty history has a zero known subtotal and no observed mean.
      x.equivalents90 = x.known ? x.total / 90 : null;
      row.prior[w] = x;
    }
    delete row.managedFrom;
  }
}

export function timeline(sources, availability = []) {
  const {facts, repeated} = mergeFacts(sources);
  const spans = indexBy(sources.flatMap(s => s.spans), s => id(s.club));
  const reasons = new Map();
  for (const {club, player, match, status} of availability) {
    const key = JSON.stringify([id(club), id(player), id(match)]);
    ensure(!reasons.has(key), 'Duplicate availability');
    reasons.set(key, status);
  }
  const clubs = new Map(), targets = [], personal = indexBy(facts, r => r.player);
  for (const [club, side] of indexBy(facts.filter(r => r.club !== null), r => r.club)) {
    const members = indexBy(spans.get(club) ?? [], s => id(s.player));
    for (const [p, list] of members) members.set(p, activeIntervals(list));
    const games = fixtureRows(side, members, reasons);
    clubs.set(club, games);
    for (const game of games) for (const r of game.rows) {
      targets.push(r);
      if (r.missing !== 'participation') continue;
      if (!personal.has(r.player)) personal.set(r.player, []);
      personal.get(r.player).push(r);
    }
  }
  for (const [p, rows] of indexBy(targets, r => r.player)) addHistory(rows, personal.get(p) ?? []);
  return {clubs, repeated, coverage: sources.flatMap(s => s.coverage ?? [])};
}
