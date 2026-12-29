import test from 'node:test';
import assert from 'node:assert/strict';
import {competition, fromBrowser, timeline} from '../../web/rotation.mjs';
import {report} from '../../web/rotation-report.mjs';

const span = (player='p', club='a', start='2025-12-01', end='2026-02-01') =>
  ({club, player, start, end});
const fact = (date, minutes, match, extra={}) => ({date, minutes, match,
  player:'p', club:'a', competition:'Premier League', managed:true, ...extra});
const one = (series, key) => series.clubs.get('a').find(g => g.match===key).rows[0];
const source = (facts,spans=[span()]) => ({facts,spans});
const full = (series, filter={}) => report(series, {details:true,...filter}).clubs[0];
const jan = '2026-01-01';

test('continuous history uses [day-w, day), even across different documents and filters', () => {
  const earlier = source([
    fact('2025-12-03', 99, 'outside28'),
    fact('2025-12-04', 34, 'exact28'),
    fact('2025-12-18', 22, 'exact14',{competition:'UEFA Champions League'}),
    fact('2025-12-25', 90, 'exact7'),
    fact('2025-12-26', 19, 'nat',{club:null}),
    fact('2025-12-28', 0, 'unused'),
    fact('2025-12-28', 90, 'unused',{player:'q'})
  ], [span('p','a','2025-12-01',jan)]);
  const later = source([
    fact(jan, 120, 'now',{competition:'UEFA Super Cup'}),
    fact(jan, 88, 'sameDay',{club:null}), fact('2026-01-05', 9, 'later')
  ], [span('p','a',jan)]);
  const t = timeline([later,earlier]);
  const r = one(t,'now');
  assert.deepEqual([7,14,28].map(w => r.prior[w].total),[109,131,165]);
  assert.deepEqual(['D','I','N'].map(k => r.prior[28][k]),[124,22,19]);
  assert.equal(r.prior[28].startsBeforeSpell,false);
  assert.equal(r.daysSinceLastPlayed,6);
  assert.equal(r.minutes,120);
  assert.equal(one(t,'later').prior[7].total,208);
  const filtered = full(t,{from:jan,through:jan});
  assert.deepEqual(filtered.rows,[r]);
  assert.equal(filtered.changes.length,1);
  assert.equal(filtered.depthSeries.length,1);
  assert.equal(filtered.sixGameDepth,full(t).depthSeries[0].depth);
  assert.equal(filtered.matches,1);
  assert.deepEqual(one(timeline([earlier,later]),'now'),r);
});

test('year change in summer and same-day national duplicate do not reset or inflate exposure', () => {
  const n = fact('2025-06-30',63,'n',{club:null});
  const t = timeline([
    source([n],[span('p','a','2025-06-01','2025-07-01')]),
    source([n,fact('2025-07-01',0,'new')],[span('p','a','2025-07-01','2025-08-01')])]);
  assert.equal(t.repeated,1);
  assert.equal(one(t,'new').prior[7].total,63);
  assert.throws(() => timeline([source([n,{...n,minutes:62}])]), /Conflicting/);
});

test('winter transfer keeps old minutes, limits new-team opportunities and never demands unobserved history', () => {
  const old = source([fact('2025-12-26',78,'old',{club:'b'})],
    [span('p','b','2025-12-01',jan)]);
  const joined = source([fact('2025-12-27',90,'other',{player:'q'}),fact(jan,30,'first')],
    [span('p','a',jan),span('q')]);
  const t = timeline([joined,old]);
  assert.equal(t.clubs.get('a')[0].rows.length,1);
  const r = one(t,'first');
  assert.equal(r.prior[7].otherClub,78);
  assert.equal(r.prior[7].total,78);
  const onlyNew = timeline([joined]);
  const x = one(onlyNew,'first').prior[7];
  assert.equal(x.known,0);
  assert.equal(x.equivalents90,null);
  assert.equal(x.startsBeforeSpell,true);
  assert.equal(full(onlyNew,{from:jan}).associations.D[7].all.n,1);
  assert.equal(full(onlyNew).players.find(p=>p.player==='p').all.mean,30);
});

test('membership is per day. Missing data, confirmed zero and forced zero stay distinct', () => {
  const src = source([fact(jan,0,'omitted',{role:'NOT_IN_MATCHDAY_SQUAD'}),
    fact('2026-01-02',0,'bench',{role:'UNUSED_SUBSTITUTE'}),
    fact('2026-01-03',0,'injury'),fact('2026-01-04',0,'cards'),
    fact('2026-01-05',57,'gap',{player:'q'}),fact('2026-01-06',90,'back'),
    fact('2026-01-07',null,'unknown'),fact('2026-01-08',50,'afterLoan')],
    [span('p','a',jan,'2026-01-08')]);
  for (const r of src.facts.filter(r => r.minutes === 0)) src.facts.push({...r, player:'q',minutes:90});
  const t = timeline([src],[{club:'a',player:'p',match:'injury',status:'injured'},
    {club:'a',player:'p',match:'cards',status:'cautions'},
    {club:'a',player:'p',match:'bench',status:'available'}]);
  const c = full(t);
  assert.deepEqual(c.rows.map(r => r.minutes),[0,0,0,0,null,90,null]);
  assert.equal(c.rows[4].missing,'participation');
  assert.equal(c.rows[6].missing,'minutes');
  assert.equal(c.usage.zeros,4);
  assert.equal(c.usage.mean,18);
  assert.equal(c.usage.potentiallyDiscretionary.mean,30);
  assert.equal(c.usage.available.n,1);
  assert.equal(c.usage.unknownAvailability,2);
  assert.equal(one(t,'back').prior[7].known,4);
  assert.equal(one(t,'back').prior[7].unresolvedClub,1);
  assert.equal(c.associations.D[7].omitted,1);
  assert.equal(c.rotation.all.missing,2);
});

test('club totals use actual shares. League–UCL–league contrast includes verified zero', () => {
  const f = [];
  for (const [date,match,y,comp] of [['2025-12-29','a',90,'Premier League'],
    [jan,'b',0,'Champions League'],['2026-01-05','c',90,'Premier League']]) {
    f.push(fact(date,y,match,{competition:comp}),
      fact(date,90-y,match,{competition:comp,player:'q'}));
  }
  const t = timeline([source(f,[span(),span('q')])]);
  const c = full(t);
  assert.ok(Math.abs(c.depth-1.8)<1e-10);
  assert.equal(c.rotation.all.mean,1);
  assert.equal(c.roles.persistent,1);
  assert.equal(c.players[0].pairs.leagueUcl.delta,-90);
  assert.equal(c.players[1].pairs.domesticInternational.delta,90);
  assert.equal(full(t,{from:jan,through:jan}).players[0].pairs.leagueUcl.delta,-90);
  assert.equal(c.associations.I[7].all.adjusted,null);
});

test('explicit competition categories and unknown coverage', () => {
  for (const name of ['Carabao Cup','FA Community Shield','DFL Supercup','Trophée des Champions',
    'Spanish Super Cup','Italian Super Cup']) assert.equal(competition(name).group,'D');
  for (const name of ['UEFA Champions League','UEFA Super Cup','FIFA Intercontinental Cup',
    'FIFA Club World Cup']) assert.equal(competition(name).group,'I');
  const t = timeline([source([fact(jan,90,'other',{competition:'New competition'}),
    fact('2026-01-02',20,'now')])]);
  assert.deepEqual(report(t).unclassified,['New competition']);
  assert.equal(one(t,'now').prior[7].U,90);
  assert.equal(one(t,'now').prior[7].total,90);
  assert.equal(full(t).associations.D[7].all.n,0);
});

test('snapshot scope and minutes govern targets independently of today’s roster', () => {
  const base = {match_id:'m',date:jan,match_type:'CLUB',competition:'FA Cup',
    minute_state:'CONFIRMED_ZERO',minutes:0,club_id:'a',workload_scope:{a:'managed'}};
  const obj = {as_of:jan,workload:[{club_id:'a',start:jan,through:jan,players:{
    p:{intervals:[{...span(),status:'FIRST_TEAM_INJURED'}]},
    q:{intervals:[{...span(),status:'LOAN_IN'}]},
    s:{intervals:[{...span(),status:'CLUB_MANAGED_DEVELOPMENT'}]}}}],
    records:{p:[base,{...base,pending:true,match_id:'unverified'}],
      q:[{...base,workload_scope:{a:'pending'}}],
      s:[{...base,minutes:65,minute_state:'RECORDED_MINUTES'}]}};
  const c = full(timeline([fromBrowser(obj)]));
  assert.deepEqual(c.rows.map(r=>r.minutes),[0,null]);
  assert.equal(c.rows[0].availability,'unknown');
  assert.equal(c.depth,1);
  assert.equal(c.matches,1);
});

test('same players alternating on a seven-day cadence have slope −90 per previous 90', () => {
  const facts = [];
  for (let i=0; i<5; i++) {
    const date = '2026-01-' + String(1+i*7).padStart(2,'0');
    for (const [player, y] of [['p',90*(i%2)],['q',90*(1-i%2)]])
      facts.push(fact(date,y,'m'+i,{player}));
  }
  const t = timeline([source(facts,[span(),span('q')])]);
  const c = full(t,{from:'2026-01-08'});
  assert.equal(c.players[0].groups.D.associations[7].correlation,-1);
  assert.equal(c.groups.D.equivalents90,4);
  assert.equal(c.associations.D[7].all.adjusted,-90);
  assert.equal(c.associations.D[7].all.zeroRateChange,1);
  assert.equal(c.associations.D[7].available.adjusted,null);
  assert.equal(c.associations.D[7].all.n,8);
});
