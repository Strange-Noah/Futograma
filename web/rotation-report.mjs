import {day, indexBy, unavailable, windows} from './rotation.mjs';

const sum = xs => xs.reduce((a,b) => a + b, 0);
const avg = xs => xs.length ? sum(xs) / xs.length : null;
const known = r => r.minutes !== null;
const possible = r => !unavailable.has(r.availability);
const available = r => r.availability === 'available';
const groups = ['D', 'I'];

function use(rows) {
  const ys = rows.filter(known).map(r => r.minutes);
  const positive = ys.filter(y => y > 0);
  return {n: ys.length, minutes: ys.length ? sum(ys) : null, mean: avg(ys),
    zeros: ys.length - positive.length, zeroRate: ys.length ? 1 - positive.length / ys.length : null,
    positiveMean: avg(positive)};
}

function usage(rows) {
  const observed = rows.filter(known);
  const prior = {};
  for (const w of windows) {
    const xs = observed.map(r => r.prior[w]);
    const stats = {unknown: xs.filter(x => x.unknown > 0).length,
      noObservedHistory: xs.filter(x => !x.known).length,
      beforeSpell: xs.filter(x => x.startsBeforeSpell).length};
    for (const k of ['total','D','I','N','U']) stats[k] = avg(xs.map(x => x[k]));
    stats.peak = xs.length ? xs.reduce((m,x) => Math.max(m,x.total),0) : null;
    prior[w] = stats;
  }
  return {expected: rows.length, missing: rows.length - observed.length, ...use(rows),
    equivalents90:observed.length ? sum(observed.map(r => r.minutes)) / 90 : null,
    prior, forced: observed.filter(r => !possible(r)).length,
    unknownAvailability: observed.filter(r => r.availability === 'unknown').length,
    potentiallyDiscretionary: use(observed.filter(possible)), available: use(observed.filter(available))};
}

function dot(a,b) {
  let s = 0;
  for (let i=0; i<a.length; i++) s += a[i] * b[i];
  return s;
}

function residuals(values, effects) {
  // Alternating group means also handle an unbalanced panel. Never treat a
  // failed projection or collinear exposure as evidence of zero association.
  const z = Float64Array.from(values);
  for (let it=0; it<500; it++) {
    let err = 0;
    for (const effect of effects) for (const members of effect) {
      let total = 0;
      for (const i of members) total += z[i];
      const m = total / members.length;
      err = Math.max(err, Math.abs(m));
      for (const i of members) z[i] -= m;
    }
    if (err < 1e-9) return z;
  }
  return null;
}

function regress(rows, w) {
  const n = rows.length;
  const by = key => [...indexBy(rows.map((_,i) => i), i => key(rows[i])).values()];
  const effects = [by(r => JSON.stringify([r.club,r.player])), by(r => JSON.stringify([r.club,r.match]))];
  const result = {n, players: effects[0].length, sides: effects[1].length,
    raw: null, adjusted: null, zeroRateChange: null, status: 'insufficient'};
  if (!n) return result;
  const club = rows.map(r => (r.prior[w].D + r.prior[w].I) / 90);
  const national = rows.map(r => r.prior[w].N / 90);
  const minutes = rows.map(r => r.minutes);
  const m = avg(club);
  const centered = club.map(x => x - m);
  const rawSS = dot(centered, centered);
  if (rawSS > 1e-10) result.raw = dot(centered, minutes) / rawSS;
  const x = residuals(club, effects), z = residuals(national, effects);
  const y = residuals(minutes, effects), zero = residuals(minutes.map(v => Number(v === 0)), effects);
  if (!x || !z || !y || !zero) return {...result, status:'not_converged'};
  const zz = dot(z,z);
  if (zz > 1e-10) {
    const ratio = dot(x,z) / zz;
    for (let i=0; i<n; i++) x[i] -= ratio * z[i];
  }
  const ss = dot(x,x);
  if (ss < 1e-10 || dot(y,y) < 1e-10) return result;
  return {...result, adjusted:dot(x,y) / ss, zeroRateChange:dot(x,zero) / ss, status:'descriptive'};
}

function associations(rows) {
  const result = {};
  for (const k of groups) {
    const sample = rows.filter(r => r.group === k && known(r));
    result[k] = {};
    for (const w of windows) {
      const eligible = sample.filter(r => !r.prior[w].unresolvedClub && !r.prior[w].unclassified);
      const all = regress(eligible,w);
      const screen = fn => {
        const part = eligible.filter(fn);
        return part.length === eligible.length ? all : regress(part,w);
      };
      result[k][w] = {omitted:sample.length - eligible.length, all,
        potentiallyDiscretionary:screen(possible), available:screen(available)};
    }
  }
  return result;
}

function contrast(values) {
  const avgAt = k => avg(values.map(v => v[k]));
  return {n: values.length, before: avgAt(0), middle: avgAt(1), after: avgAt(2),
    delta: avg(values.map(([a,b,c]) => b - (a+c)/2))};
}
function associationForPlayer(rows, w) {
  const sample = rows.filter(r => known(r) && !r.prior[w].unresolvedClub && !r.prior[w].unclassified);
  const x = sample.map(r => r.prior[w].total);
  const y = sample.map(r => r.minutes);
  const mx = avg(x), my = avg(y);
  const dx = x.map(v => v-mx), dy = y.map(v => v-my);
  const den = Math.sqrt(dot(dx,dx)*dot(dy,dy));
  return {n:sample.length, correlation:den ? dot(dx,dy)/den : null};
}

function groupedUsage(rows, field, correlations=false) {
  return Object.fromEntries([...indexBy(rows, r => r[field])].map(([key, values]) => {
    const stats = usage(values);
    if (correlations) stats.associations = Object.fromEntries(
      windows.map(w => [w, associationForPlayer(values,w)]));
    return [key, stats];
  }));
}

function playerSummary(player, rows, triples) {
  const pairs = {};
  for (const [name, list] of Object.entries(triples)) {
    const values = [];
    for (const games of list) {
      const trio = games.map(g => g.rows.find(r => r.player === player));
      if (trio.every(r => r && known(r))) values.push(trio);
    }
    const calc = data => contrast(data.map(v => v.map(r => r.minutes)));
    pairs[name] = {...calc(values), potentiallyDiscretionary:calc(values.filter(t => t.every(possible))),
      available:calc(values.filter(t => t.every(available)))};
  }
  return {player, all:usage(rows), groups:groupedUsage(rows,'group',true),
    kinds:groupedUsage(rows,'kind'), competitions:groupedUsage(rows,'competition'), pairs};
}

// A share vector records actual recipients. No player-grid zeros are imputed.
function combine(terms) {
  const out = new Map();
  for (const [v, factor] of terms) for (const [p,x] of v)
    out.set(p, (out.get(p) ?? 0) + factor * x);
  return out;
}
const magnitude = v => sum([...v.values()].map(Math.abs)) / 2;
function breadth(games) {
  const valid = games.filter(g => g.shares);
  if (!valid.length) return {games:0, depth:null, outside11:null};
  const total = sum(valid.map(g => g.total));
  const q = [...combine(valid.map(g => [g.shares, g.total / total])).values()];
  return {games:valid.length, depth:1 / dot(q,q),
    outside11:sum(q.sort((a,b) => b-a).slice(11))};
}
function roleDifferences(triples) {
  const vs = triples.filter(t => t.every(g => g.shares)).map(([a,b,c]) =>
    combine([[b.shares,1],[a.shares,-0.5],[c.shares,-0.5]]));
  return {n:vs.length, meanChange:avg(vs.map(magnitude)), persistent:vs.length
    ? magnitude(combine(vs.map(v => [v,1/vs.length]))) : null};
}
function clubReport(club, games, include, details) {
  const selected = games.filter(include), rows = selected.flatMap(g => g.rows);
  const triples = {domesticInternational:[], leagueUcl:[]};
  const changes = [], depth = [];
  for (let i=0; i<games.length; i++) {
    const a=games[i-1], b=games[i], c=games[i+1];
    if (!include(b)) continue;
    if (a) {
      changes.push({before:a.match, match:b.match, date:b.date, pair:a.kind + '-' + b.kind,
        domesticCup:a.kind === 'cup' || b.kind === 'cup',
        change:a.shares && b.shares ? magnitude(combine([[b.shares,1],[a.shares,-1]])) : null});
    }
    if (i >= 5) {
      const six = breadth(games.slice(i-5,i+1));
      if (six.games === 6) depth.push({match:b.match, date:b.date, depth:six.depth});
    }
    if (a?.group !== 'D' || b.group !== 'I' || c?.group !== 'D' ||
        b.t <= a.t || b.t-a.t > 6 || c.t <= b.t || c.t-b.t > 6) continue;
    triples.domesticInternational.push([a,b,c]);
    if (a.kind === 'league' && b.kind === 'ucl' && c.kind === 'league')
      triples.leagueUcl.push([a,b,c]);
  }
  const rate = set => {
    const observed = set.filter(v => v.change !== null);
    return {n:observed.length, missing:set.length-observed.length, mean:avg(observed.map(v => v.change))};
  };
  const report = {club, matches:selected.length, usage:usage(rows), ...breadth(selected),
    groups:groupedUsage(rows,'group'), kinds:groupedUsage(rows,'kind'),
    sixGameDepth:avg(depth.map(g => g.depth)), sixGameWindows:depth.length,
    rotation:{all:rate(changes), domesticCup:rate(changes.filter(x => x.domesticCup)),
      excludingDomesticCup:rate(changes.filter(x => !x.domesticCup)),
      byPair:Object.fromEntries([...indexBy(changes, r => r.pair)].map(([k, set]) => [k,rate(set)]))},
    roles:roleDifferences(triples.leagueUcl), associations:associations(rows),
    players:[...indexBy(rows,r => r.player)].map(([p, values]) => playerSummary(p, values, triples))};
  if (details) Object.assign(report, {rows, changes, depthSeries:depth});
  return report;
}

// Scope only target dates. Pre-match history, the preceding game, rolling depth
// and the neighbors of a comparison fixture are always drawn from the timeline.
export function report(series, {from, through, club, details=false} = {}) {
  const lo = from ? day(from) : -Infinity;
  const hi = through ? day(through) : Infinity;
  if (hi < lo) throw Error('Invalid date range');
  const include = g => g.t >= lo && g.t <= hi;
  const clubs = [], rows = [], unknown = new Set();
  for (const [key, games] of series.clubs) {
    if (club && key !== club) continue;
    const selected = games.filter(include);
    if (!selected.length) continue;
    for (const g of selected) {
      rows.push(...g.rows);
      if (g.group === 'U') unknown.add(g.competition);
    }
    clubs.push(clubReport(key, games, include, details));
  }
  return {from, through, club, repeated:series.repeated, unclassified:[...unknown],
    coverage:series.coverage.filter(p => (!club || club===p.club) && day(p.start)<=hi && day(p.through)>=lo),
    usage:usage(rows), associations:associations(rows), clubs};
}
