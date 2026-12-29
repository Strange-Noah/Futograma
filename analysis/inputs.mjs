// Read only the delivered SQLite product. No private production tables or collectors.
import {readFileSync} from 'node:fs';
import {join} from 'node:path';
import {createHash} from 'node:crypto';
import {fromBrowser} from '../web/rotation.mjs';

export function browserDirectory(dir) {
  const m = JSON.parse(readFileSync(join(dir, 'manifest.json'), 'utf8'));
  const bytes = readFileSync(join(dir, 'browser.json'));
  if (m.endpoint !== 'browser.json' || createHash('sha256').update(bytes).digest('hex') !== m.browser_sha256)
    throw Error('Browser digest mismatch');
  const obj = JSON.parse(new TextDecoder('utf8', {fatal:true}).decode(bytes));
  if (obj.as_of !== m.as_of || obj.schema_version !== m.schema_version ||
      obj.generated_at !== m.exported_at || obj.acceptance_dataset !== m.acceptance_dataset ||
      ['data_commit','code_commit','data_version','sqlite_sha256'].some(k =>
        !m.version?.[k] || obj.version?.[k] !== m.version[k])) throw Error('Browser version mismatch');
  return {...fromBrowser(obj), version: {asOf: m.as_of, browser: m.browser_sha256}};
}

export async function historyFile(path) {
  const {DatabaseSync} = await import('node:sqlite');
  const db = new DatabaseSync(path, {readOnly:true});
  try {
    db.exec('PRAGMA query_only=ON; PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY');
    if (db.prepare('PRAGMA user_version').get().user_version !== 1 ||
        db.prepare('PRAGMA quick_check').get().quick_check !== 'ok' ||
        db.prepare('PRAGMA foreign_key_check').get()) throw Error('Invalid history delivery');
    const spans = db.prepare(`
      SELECT CAST(u.club_id AS TEXT) club, CAST(p.player_id AS TEXT) player,
             start_day start, end_exclusive end
        FROM periods p JOIN units u USING(unit)
       WHERE p.cohort='FIRST_TEAM'`).all();
    const rows = db.prepare(`
      SELECT CAST(u.club_id AS TEXT) club, CAST(a.player_id AS TEXT) player, a.domain,
             a.match_id AS match, f.match_day AS date, f.competition, a.minutes,
             a.role, a.allocation, f.kickoff, f.home, f.away, f.home_level, f.away_level
        FROM appearances a JOIN units u USING(unit) JOIN fixtures f USING(domain,match_id)
       ORDER BY a.allocation='included' DESC, a.unit, a.player_id, a.match_id`).all();
    const facts = [], national = new Map();
    let supplementaryCopies = 0;
    for (const r of rows) {
      const managed = r.allocation === 'included';
      if (r.domain === 'N') {
        r.club = null;
        // A transfer can leave a supplementary copy under an earlier club
        // with a second ID. Prefer the allocated fact only on exact agreement.
        if (r.kickoff && r.home && r.away) {
          const k = JSON.stringify([r.player, r.date, r.kickoff, r.home, r.away,
            r.home_level, r.away_level, r.competition]);
          const prior = national.get(k);
          if (prior && prior.match !== r.match) {
            if (!prior.managed || r.allocation !== 'supplementary' || prior.minutes !== r.minutes)
              throw Error('Unresolved national fixture overlap');
            supplementaryCopies++;
            continue;
          }
          national.set(k, {managed, minutes:r.minutes, match:r.match});
        }
      }
      const {club, player, match, date, competition, minutes, role} = r;
      facts.push({club, player, match, date, competition, minutes, role, managed});
    }
    return {spans, facts, version:{units: db.prepare('SELECT count(*) n FROM units').get().n,
      supplementaryCopies, sha256:createHash('sha256').update(readFileSync(path)).digest('hex')}};
  } finally {
    db.close();
  }
}
