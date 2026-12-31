"""Private offline explorer contract. Only synthetic data enters these tests."""
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

from analysis.club_explorer import build

ROOT = Path(__file__).resolve().parents[2]


class ClubExplorer(unittest.TestCase):
    def test_private_export(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as d:
            src, dst = Path(d)/'in.gz', Path(d)/'out.html'
            db = sqlite3.connect(':memory:')
            db.executescript("""
                CREATE TABLE inputs(generation,as_of);
                INSERT INTO inputs VALUES(5,'2026-10-31');
                CREATE TABLE en_clubs(club_id,club_name);
                INSERT INTO en_clubs VALUES(5,'Example');
                CREATE TABLE en_players(player_key,player_name);
                INSERT INTO en_players VALUES('a','A</script>'),('b','B');
                CREATE TABLE en_fixtures(domain,match_id,score);
                INSERT INTO en_fixtures VALUES('C','m','1-1');
                CREATE TABLE en_player_calendar(domain,match_id,match_day,competition_code,
                  competition_name,home_team,away_team,club_id,player_key,minutes,role_code,
                  status_code,reason_status,in_workload,scope,management_code,kickoff);
                CREATE VIEW en_first_team_calendar AS SELECT *, 'FIRST_TEAM' first_team_scope
                  FROM en_player_calendar WHERE scope='managed';
                INSERT INTO en_player_calendar VALUES
                  ('C','m','2026-10-29','ENG_PL','L','X','Y',5,'a',0,'NOT_IN_MATCHDAY_SQUAD',
                   'INJURY','DIRECT',0,'managed','FIRST_TEAM_INJURED',''),
                  ('C','m','2026-10-29','ENG_PL','L','X','Y',5,'b',5,'SUBSTITUTE_USED',
                   'SUBSTITUTE_USED','NOT_APPLICABLE',0,'outside','YOUTH','');
            """)
            src.write_bytes(gzip.compress(db.serialize()))
            db.close()
            with self.assertRaises(ValueError):
                build(src, dst, 'wrong-digest')
            self.assertFalse(dst.exists())
            meta = build(src, dst, hashlib.sha256(src.read_bytes()).hexdigest())
            self.assertEqual(meta['generation'], 5)
            page = dst.read_text(encoding='utf8')
            self.assertNotIn('A</script>', page)
            self.assertIn("connect-src 'none'", page)
            self.assertNotIn('<script src=', page)
            data = json.loads(page.split('type="application/json">')[1].split('</script>')[0])
            self.assertEqual(data['names']['a'], 'A</script>')
            self.assertEqual([r[-1] for r in data['rows']], [1, 0])
            self.assertEqual(len(data['games']), 1)
            self.assertEqual(data['rows'][0][2], 0)
            with self.assertRaises(FileExistsError):
                build(src, dst)

    def test_model(self):
        script = (ROOT/'web/explore/model.js').read_text(encoding='utf8')
        for file in ['model.js', 'view.js']:
            subprocess.run(['node', '--check', 'web/explore/'+file], cwd=ROOT, check=True)
        subprocess.run(['node', '-'], cwd=ROOT, input=script+r"""
const assert=require('node:assert/strict');
let data={names:{a:'One',b:'Two'},clubs:{x:'Club',y:'Previous'},games:[],rows:[]};
function game(date,club,code,y,status='STARTER',reason='NOT_APPLICABLE'){
  const i=data.games.push([date,club,code,code,'X','Z','0-0'])-1;
  data.rows.push([i,'a',y,y?'STARTER':'NOT_IN_MATCHDAY_SQUAD',status,reason,1,!!club]);
  if(club==='x')data.rows.push([i,'b',90,'STARTER','STARTER','NOT_APPLICABLE',1,1]);
}
game('2025-12-25','y','ENG_PL',15);
game('2025-12-26',null,'FRIENDLY',30);
game('2025-12-29','x','ENG_PL',90);
game('2026-01-01','x','ENG_SHIELD',0,'SUSPENSION','DIRECT');
game('2026-01-04','x','ENG_PL',90);
game('2026-01-08','x','UEFA_UCL',0,'INJURY_INFERRED','INFERRED');
game('2026-01-12','x','ENG_PL',0,'NOT_IN_MATCHDAY_SQUAD','OPEN');
game('2026-01-15','x','UEFA_SC',90);
game('2026-01-20','x','FIFA_IC',null);
game('2026-08-20','x','GER_BL',90);
const m=createStudy(data),t=m.team('x',2025,2);
const player=t=>t.players.find(u=>u.p==='a'),u=player(t);
assert.equal(u.rows.length,6);
assert.equal(u.rows[0].pre[7].total,135);
assert.equal(u.rows[0].pre[7].national,30);
assert.equal(u.rows[0].pre[7].club,105);
assert.equal(u.rows[1].pre[7].total,90);
assert.equal(u.avg('C'),0);
assert.equal(u.avg('I'),90);
assert.equal(u.avg('L'),45);
assert.equal(u.section('I').length,1);
assert.equal(u.open,1);
const obs=(x,y)=>({pre:{14:{total:x}},y});
const example=m.associations([{used:[obs(0,20),obs(10,10)]},
                              {used:[obs(30,50),obs(40,40)]}],14);
assert.equal(example.between.r,1);
assert.equal(example.within.r,-1);
assert.equal(example.within.slope,-90);
assert.equal(m.associations([],14).within.r,null);
assert.equal(u.pairs.length,2);
assert.equal(u.pairs[0].change,-90);
assert.equal(u.pairs[1].change,-45);
assert.equal(u.pairs[0].role,'sample');
assert.equal(t.edges.length,5);
assert.equal(t.edges[0].r,50);
assert.equal(t.edges[0].losses[0].type,'forced');
assert.equal(t.cupEdges.length,2);
assert.equal(t.depthValues.length,1);
assert.equal(t.noCup.length,3);
assert.equal(m.team('x',2026).edges.length,0);
assert.equal(m.team('x',2025,1).players[0].base,1);
assert.equal(u.base,2);
assert.equal(player(m.team('x',2025,2,'direct')).pairs.length,1);
assert.equal(player(m.team('x',2025,2,'strict')).pairs.length,0);
assert.equal(player(m.team('x',2025,2,'strict')).avg('L'),45);
assert.equal(m.team('x',2025,2,'strict').allR,t.allR);
assert.equal(m.team('x',2026).players[0].rows[0].pre[28].total,0);
const groups=[1,2].map(h=>({s:2025,h,ts:[1,2,3,4,5,6,7].map(club=>({
  club,players:[{pairs:[{k:'C',role:'core',change:h*5}]}]}))}));
assert.deepEqual(m.tests(groups.slice(0,1)),[]);
assert.throws(()=>m.tests([...groups,{...groups[0],s:2024}]),/One season/);
const result=m.tests(groups)[0];
assert.deepEqual([result.delta,result.n,result.p,result.holm],[5,7,1/64,6/64]);
assert.throws(()=>createStudy({...data,rows:[...data.rows,data.rows[0]]}),/Duplicate/);
game('2026-08-25','x','AMBIGUOUS',90);
assert.throws(()=>createStudy(data),/Unclassified/);
""", text=True, check=True)
