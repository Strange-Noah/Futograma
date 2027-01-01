"""Private offline explorer contract. Only synthetic data enters these tests."""
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

from analysis.club_explorer import build, reviewed_pairs, reviewed_tags, split_roles

ROOT = Path(__file__).resolve().parents[2]


class ClubExplorer(unittest.TestCase):
    def test_tagged_goalkeepers(self):
        data = {'schema': 'futograma-gk-v1', 'players': {
            'p': {'position': 'GK', 'name': 'One', 'source': 'https://example.org/one'},
            's': {'position': 'GK', 'name': 'Two', 'source': 'https://example.org/two'}}}
        tags = reviewed_tags(data, {'p': 'One', 's': 'Two', 'x': 'One'})
        self.assertEqual(set(tags), {'p', 's'})
        with self.assertRaises(ValueError):
            reviewed_tags(data, {'p': 'Changed'})
        games = [['', 'a'], ['', 'a'], ['', 'a']]
        rows = [[i,str(j),90,'STARTER'] for i in range(3) for j in range(10)]
        rows.extend([[0,'p',17,'STARTER'],[0,'s',71,'SUBSTITUTE_USED'],
                     [1,'x',90,'STARTER'],[2,'s',90,'STARTER']])
        z = split_roles(games, rows, tags)['a']
        self.assertEqual(z['goal'], ['p','s'])
        self.assertEqual(z['starters'], {0:'p', 2:'s'})
        self.assertEqual(z['usable'], [0,2])
        self.assertIn('x', z['field'])
        data['players']['p']['source'] = 'javascript:untrusted'
        with self.assertRaises(ValueError):
            reviewed_tags(data, {'p':'One'})

    def test_position_pairs(self):
        data = {'clubs': {'z': 'Z'}, 'names': {'a':'A', 'b':'B', 'g':'G'},
                'positions': {'z': {'field': ['a','b']}}}
        row = dict(club='z', season=2025, role='LW', source='https://example.org/two',
                   players=[dict(id='a', name='A'), dict(id='b', name='B')])
        parsed = reviewed_pairs([row], data)
        self.assertEqual(parsed, {'z/2025': {'role':'LW', 'ids':['a','b']}})
        for items in ([row,row], [dict(row,source='file:///example')],
                      [dict(row,players=[row['players'][0],dict(id='g',name='G')])],
                      [dict(row,players=[row['players'][0],dict(id='b',name='B2')])]):
            with self.assertRaises(ValueError):
                reviewed_pairs(items, data)

    def test_private_export(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as d:
            src, dst = Path(d)/'in.gz', Path(d)/'out.html'
            positions = Path(d)/'profiles.json'
            positions.write_text(json.dumps(dict(schema='futograma-gk-v1',reviewed='2027-01-01',players={})))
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
            db.executescript("""
                CREATE VIEW en_complete_player_calendar AS
                  SELECT c.*, p.player_name FROM en_player_calendar c JOIN en_players p USING(player_key)
                  UNION ALL SELECT 'C','m','2026-10-29','ENG_PL','L','X','Y',5,'c',0,
                    'UNUSED_SUBSTITUTE','UNUSED_SUBSTITUTE','NOT_APPLICABLE',0,'managed','FIRST_TEAM','','C';
                DROP VIEW en_first_team_calendar;
                CREATE VIEW en_first_team_calendar AS SELECT *, 'FIRST_TEAM' first_team_scope
                  FROM en_complete_player_calendar WHERE scope='managed';
            """)
            newer = Path(d)/'new.gz'
            newer.write_bytes(gzip.compress(db.serialize()))
            db.close()
            with self.assertRaises(ValueError):
                build(src, dst, 'wrong-digest', keepers=positions)
            self.assertFalse(dst.exists())
            meta = build(src, dst, hashlib.sha256(src.read_bytes()).hexdigest(), keepers=positions)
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
                build(src, dst, keepers=positions)

            complete = Path(d)/'complete.html'
            build(newer, complete, keepers=positions)
            page = complete.read_text(encoding='utf8')
            self.assertNotIn('/*FIGURES*/', page)
            self.assertNotIn('/*PLOTS*/', page)
            self.assertNotIn('<img ', page)
            self.assertNotIn('<image ', page)
            self.assertIn('function createPlots(', page)
            self.assertIn('id="drawer"', page)
            self.assertIn('<details class="methods" id="adjacent">', page)
            self.assertNotIn("['outcomes'", page)
            self.assertNotIn("['rotation','相邻两场", page)
            self.assertIn('<details class="methods" id="startRates">', page)
            data = json.loads(page.split('type="application/json">')[1].split('</script>')[0])
            self.assertEqual(data['names']['c'], 'C')
            self.assertEqual([r[-1] for r in data['rows']], [1, 0, 1])
            self.assertNotIn('profiles', data)

    def test_league_contrasts(self):
        subprocess.run(['node','-'], cwd=ROOT, input=r"""
const assert=require('node:assert/strict');
const {playerContrasts,summarize}=require('./analysis/load_contrasts.js');
const {createStudy}=require('./web/explore/model.js');
const data={clubs:{c:'Club'},names:{g:'G',p:'P'},games:[],rows:[],
  positions:{c:{goal:['g'],field:['p'],starters:{},usable:[]}}};
function game(date,mins,code='ENG_PL',flag=false){
  const i=data.games.push([date,'c',code,code,'Home','Away',''])-1;
  data.rows.push([i,'p',mins,mins?'STARTER':'UNUSED_SUBSTITUTE',flag?'INJURY':'',flag?'DIRECT':'',1,1]);
}
game('2025-12-30',90,'ENG_FA_CUP');
game('2026-01-03',0);
game('2026-01-30',0,'ENG_FA_CUP',true);
game('2026-02-03',70);
game('2026-02-28',0,'ENG_FA_CUP');
game('2026-03-05',80);
const t=createStudy(data).team('c',2025,2);
const stats=summarize([t]);
assert.deepEqual([stats.players,stats.pairs,stats.loadGap,stats.minuteDifference,stats.startDifferencePP],
                 [1,1,90,-70,-100]);
assert.equal(playerContrasts(t,{excludeRecentAbsences:true}).length,0);
assert.equal(summarize([t],{minDifference:91}).minuteDifference,null);
assert.throws(()=>summarize([t,{...t,h:1}]),/Mixed/);
assert.throws(()=>playerContrasts({...t,h:0}),/one half/);
""",text=True,check=True)

    def test_model(self):
        script = (ROOT/'web/explore/model.js').read_text(encoding='utf8')
        script += '\n' + (ROOT/'web/explore/figures.js').read_text(encoding='utf8')
        for file in ['model.js', 'figures.js', 'plots.js', 'view.js']:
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
assert.equal(u.rows[0].gap,3);
assert.equal(u.rows[0].pre[7].played,3);
assert.equal(t.field.edges.length,0);
const fake={names:{g:'G',h:'H',a:'A',b:'B'},clubs:{x:'X'},games:[],rows:[],
  positions:{x:{goal:['g','h'],field:['a','b'],starters:{0:'g',1:'h',2:'h',3:'h'},usable:[0,1,3]}}};
for(let i=0;i<4;i++){
  fake.games.push(['2026-08-0'+(i+1),'x','ENG_PL','L','X','Y','']);
  for(const [id,y] of [[i?'h':'g',90],['a',i?45:90],['b',i?45:0]])
    fake.rows.push([i,id,y,y?'STARTER':'UNUSED_SUBSTITUTE','','',1,1]);
}
const z=createStudy(fake).team('x',2026);
assert.equal(z.field.edges.length,1); // Never reconnect across the missing game.
assert.equal(z.field.noR,50);
assert.equal(z.keeperPairs.length,3);
assert.equal(z.keeperPairs.filter(p=>p.changed).length,1);
assert.equal(z.field.players.length,2);
const model=createStudy(fake), atlas=createAtlas(model,'demo'), half=model.team('x',2026,1);
assert.throws(()=>atlas.grid([z],'depth'),/single half/);
assert.throws(()=>atlas.grid([half,model.team('x',2026,2)],'rotation'),/single half/);
assert.throws(()=>atlas.grid([half,model.team('x',2025,1)],'rotation'),/single half/);
assert.throws(()=>atlas.dossier(half,half.players.find(u=>u.p==='g')),/Select one/);
assert.deepEqual(atlas.shares(half).list.map(u=>[u.p,u.n]),[['a',180],['b',90]]);
const review=createAtlas(model,'demo',{'x/2026':{role:'LW',ids:['a','b']}});
assert.equal(atlas.pairing(half),null);
const stats=atlas.profileStats(half);
assert.equal(stats.L.get('a').min,225);
assert.equal(stats.L.get('a').rank,1);
assert.equal(stats.L.get('b').off,1);
assert.equal(stats.U.get('a').share,null);
assert.equal(stats.U.get('a').min,null);
assert.equal(stats.L.get('a').rate,100);
assert.equal(stats.L.get('b').rate,75);
assert.equal(stats.L.get('a').share,100*180/270);
const starter={managed:true,start:true,y:80};
const off={managed:true,start:false,y:0};
const joint=[
  [0,starter,starter],[1,starter,off],[2,off,starter],[3,off,off],
  [4,{...off,forced:true},starter],[5,starter,{...off,inferred:true}],
  [6,starter,{...off,managed:false}],[7,starter,{...off,y:null}],[8,off,undefined]
];
assert.deepEqual(atlas.jointStarts(joint,false),{n:6,counts:[1,2,2,1]});
assert.deepEqual(atlas.jointStarts(joint,true),{n:4,counts:[1,1,1,1]});
assert.deepEqual(atlas.jointStarts([],true),{n:0,counts:[0,0,0,0]});
assert.deepEqual(review.pairing(half).players.map(u=>u.p),['a','b']);
assert.match(review.grid([half],'roster'),/暂无联赛或欧冠|暂无可比分钟/);
const peak=atlas.peaks(half.field.players.find(p=>p.p==='a'));
assert.deepEqual(peak.map(z=>z.value.total),[180,180,180]);
assert.equal(peak[0].best.g.i,3);
const windows=(v,missing=0)=>Object.fromEntries([7,14,28].map(w=>[w,{n:1,total:v,missing}]));
const u1={rows:[{y:0,pre:windows(340)},{y:90,pre:windows(290,1)},
                {y:15,pre:windows(210)},{y:90,pre:windows(210)}]};
assert.equal(atlas.peaks(u1)[1].best.y,15);
assert.equal(atlas.peaks({rows:[]})[0].best,null);
assert.equal(atlas.summary(half).y,1);
assert.equal(atlas.summary(half).x,0);
assert.equal(atlas.summary(half).n,1);
assert.throws(()=>atlas.scatter([half,z]),/single reporting/);
const leagueCup=JSON.parse(JSON.stringify(fake));
leagueCup.games[1][2]='ENG_FA_CUP';
leagueCup.games[2][2]='UEFA_UCL';
leagueCup.positions.x.usable=[0,1,2,3];
const sandwich=createStudy(leagueCup).team('x',2026,1);
assert.equal(atlas.summary(sandwich).n,1);
assert.equal(atlas.summary(sandwich).games,3);
assert.equal(atlas.allocation(sandwich).length,2);
assert.equal(atlas.allocation(sandwich)[0].u,50);
assert.equal(atlas.allocation(sandwich)[0].l,75);
assert.equal(atlas.allocation(sandwich)[0].level,62.5);
assert.equal(atlas.allocation(sandwich)[0].delta,-25);
assert.match(review.grid([sandwich],'roster'),/LW/);
assert.match(review.pairReport(sandwich,sandwich.field.players),/共同首发/);
assert.ok(atlas.aba(sandwich).every(r=>r.cup));
assert.deepEqual(atlas.aba(half),[]);
assert.equal(atlas.rankSeries(sandwich)[9],100);
const three=JSON.parse(JSON.stringify(leagueCup));
three.games.forEach((g,i)=>{
  g[0]=['2025-12-29','2026-01-02','2026-01-06','2026-01-15'][i];
  g[2]=i%2?'ENG_PL':'UEFA_UCL';
});
const mid=three.rows.find(r=>r[0]===1&&r[1]==='a');
for(const [kind,minutes,role,status,reason] of [
  ['unused',0,'UNUSED_SUBSTITUTE','UNUSED_SUBSTITUTE',''],
  ['sub',0,'SUBSTITUTE_USED','SUBSTITUTE_USED',''],
  ['sub',22,'SUBSTITUTE_USED','SUBSTITUTE_USED',''],
  ['forced',0,'NOT_IN_MATCHDAY_SQUAD','SUSPENSION','DIRECT'],
  ['forced',0,'NOT_IN_MATCHDAY_SQUAD','INJURY_INFERRED','INFERRED'],
  ['unknown',0,'NOT_IN_MATCHDAY_SQUAD','NOT_IN_MATCHDAY_SQUAD','OPEN']]){
  mid.splice(2,4,minutes,role,status,reason);
  const test=createStudy(three),period=test.team('x',2025,2);
  const runs=atlas.aba(period);
  assert.equal(runs.length,1);
  assert.equal(runs[0].pattern,'ULU');
  assert.equal(runs[0].n,1);
  assert.equal(runs[0][kind],1);
  assert.equal(atlas.aba(test.team('x',2025,1)).length,0);
  const pairs=atlas.pairStats(period,period.field.players,'L');
  assert.equal(pairs[0].n,2);
  assert.equal(pairs[1].n,kind==='forced'?1:2);
}
for(const svg of [...['depth','rotation','roster','scatter','minutes','aba','ranks'].map(k=>atlas.grid([half],k)),
                  atlas.dossier(half,half.field.players[0])]){
  assert.match(svg,/不含门将/);
  assert.doesNotMatch(svg,/NaN|undefined|Infinity/);
}
assert.deepEqual(z.field.noCup[0].losses.map(l=>l.p),['a']);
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
