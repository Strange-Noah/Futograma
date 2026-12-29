// Run the actual reader with a small, offline DOM. Never contact data providers.
import assert from 'node:assert/strict';
import {createHash,webcrypto} from 'node:crypto';
import fs from 'node:fs';
class Element {
  dataset = {};
  classList = new Set();
  children = [];
  value = '';
  textContent = '';
  replaceChildren(...items) { this.children=items; this.value=''; }
  append(...items) { this.children.push(...items); }
  add(item) { this.value ||= item.value; }
  events = {};
  addEventListener(type,fn) { this.events[type] = fn; }
  setAttribute() {}
}
const nodes=new Map();
const document={
  hidden:false,
  addEventListener(){},
  createElement(){return new Element();},
  getElementById(id){
    if (!nodes.has(id)) nodes.set(id,new Element());
    return nodes.get(id);
  }
};
const data={
  version:{data_version:'v1',code_commit:'a'.repeat(40),data_commit:'b'.repeat(40),sqlite_sha256:'c'.repeat(64)},
  schema_version:3,acceptance_dataset:false,generated_at:'2026-12-29T02:00:00Z',as_of:'2026-12-29',
  players:{'1':{name:'One'}},records:{'1':[]},
  clubs:[{club_id:'7',name:'Sample',players:[{player_id:'1',management:{included:true,state:'INCLUDED'}}]}],
  workload:[{club_id:'7',period:'H1',players:{}}]
};
for (const [id,name,state,status] of [
  ['2','Youth','YOUTH','CLUB_MANAGED_DEVELOPMENT'],
  ['3','Former','EXCLUDED','FIRST_TEAM_INJURED'],
  ['4','Pending','UNKNOWN','CLUB_MANAGED_DEVELOPMENT'],
  ['5','Loan','EXCLUDED','LOAN_IN']
]) {
  data.players[id] = {name};
  data.clubs[0].players.push({player_id:id,management:{included:false,state}});
  data.workload[0].players[id] = {intervals:[{status}]};
}
let body,manifest,reads=0,poll,broken=false;
function project() {
  body=Buffer.from(JSON.stringify(data));
  manifest={...data,endpoint:'browser.json',exported_at:data.generated_at,
    browser_sha256:createHash('sha256').update(body).digest('hex')};
}
project();
const requests=[];
async function fetch(path){
  requests.push(path);
  if (path==='data/manifest.json') return {ok:true,json:async()=>manifest};
  if (path==='data/browser.json') {
    reads++;
    return {ok:true,arrayBuffer:async()=>broken ? Buffer.from('stale bytes') : body};
  }
  throw Error('external request');
}
const entry=fs.readFileSync('web/app.js','utf8');
const evaluate=Object.getPrototypeOf(async function(){}).constructor;
const read=await new evaluate('document','location','history','fetch','Option','setInterval','crypto',
  entry+'\nreturn ()=>[data?.as_of,selectedPlayer?.player_id,el("club-count").textContent,el("sync").textContent,el("period").value];')(
    document,{hash:'#club=7&player=1'},{},fetch,class {constructor(_,val){this.value=val;}},
    (fn,ms)=>{assert.equal(ms,900000);poll=fn;},webcrypto);
assert.deepEqual(read(),['2026-12-29','1','1 CLUBS','','H1']);
const names=()=>document.getElementById('teams').children[0].children[1].children
  .flatMap(li=>li.children.map(b=>b.textContent));
function setFilter(id,checked){
  const control=document.getElementById(id);
  control.checked=checked;
  control.events.change();
}
assert.deepEqual(names(),['One']);
setFilter('youth',true);
assert.deepEqual(names(),['One','Youth']);
setFilter('youth',false);
setFilter('history',true);
assert.deepEqual(names(),['Former','Loan','One','Pending']);
setFilter('history',false);
assert.deepEqual(names(),['One']);
await poll();
assert.equal(reads,1);
data.as_of='2026-12-30';
data.generated_at='2026-12-30T02:00:00Z';
project();
broken=true;
await poll();
assert.equal(read()[0],'2026-12-29');
assert.ok(read()[3]);
broken=false;
await poll();
assert.deepEqual(read(),['2026-12-30','1','1 CLUBS','','H1']);
document.hidden=true;
const count=requests.length;
await poll();
assert.equal(requests.length,count);
document.hidden=false;
data.as_of='2027-01-01';
data.generated_at='2027-01-01T01:00:00Z';
data.version={...data.version,data_version:'v2'};
data.workload.unshift({club_id:'7',period:'H2',players:{}});
project();
manifest.version={...data.version,data_version:'wrong'};
await poll();
assert.equal(read()[0],'2026-12-30');
project();
await poll();
assert.deepEqual(read(),['2027-01-01','1','1 CLUBS','','H2']);
assert.ok(requests.every(x=>['data/manifest.json','data/browser.json'].includes(x)));

// The same membership must be evaluated in the selected earlier period.
const selector=document.getElementById('period');
selector.value='H1';
selector.events.change();
assert.deepEqual(names(),['Former','Loan']);
selector.value='H2';
selector.events.change();
assert.deepEqual(names(),['One']);
