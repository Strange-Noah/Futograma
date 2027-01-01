'use strict';
(()=>{
const $=id=>document.getElementById(id);
const data=JSON.parse($('source').textContent),M=createStudy(data),A=createAtlas(M,'',data.pairs);
const {clubs,seasons,team,clubNames,names,mean,total}=M;
const comp={L:'联赛',C:'国内杯',U:'欧冠',I:'其他国际'},keys=Object.keys(comp);
const colors=['#167769','#6052bc','#c26237','#2967b2','#a4456f','#477619','#9d6919','#646f89','#357f94'];
const statuses={STARTER:'首发',SUBSTITUTE_USED:'替补出场',UNUSED_SUBSTITUTE:'替补未上',NOT_IN_MATCHDAY_SQUAD:'未入名单 · 原因待核',
  INJURY:'伤病',ILLNESS:'疾病',MEDICAL:'医疗',FITNESS:'身体状态',INJURY_INFERRED:'推定伤病',SUSPENSION:'停赛',
  INELIGIBLE:'无资格',NOT_REGISTERED:'未注册',INTERNATIONAL_DUTY:'国家队',REST:'休息',PERSONAL:'个人原因',
  DEVELOPMENT_SQUAD:'梯队',TACTICAL:'战术',TOURNAMENT_OMISSION:'赛事未入选',TRAINING_CAMP:'集训',SEPARATE_TRAINING:'单独训练',DISCIPLINARY:'纪律原因',PRE_ARRIVAL:'未到队',TRANSFER_TALKS:'转会谈判'};

const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const attr=o=>Object.entries(o).map(([k,v])=>`data-${k}="${esc(v)}"`).join(' ');
const num=(v,n=1)=>Number.isFinite(v)?v.toFixed(n):'—';
const pc=(v,n=1)=>Number.isFinite(v)?num(v,n)+'%':'—';
const delta=v=>(v>0?'+':'')+num(v);
const int=n=>Number.isFinite(n)?n.toLocaleString('en-US'):'—';
const empty=s=>`<p class="empty">${esc(s)}</p>`;
const year=y=>y+'/'+String(+y+1).slice(-2);
const halves=['全赛季','上半程','下半程'];
const period=t=>year(t.season)+' '+halves[t.h];
const action=(label,act,o={},cls='',more='')=>`<button type="button" class="${cls}" ${attr({act,...o})} ${more}>${label}</button>`;
const who=(t,p)=>action(esc(names[p]),'person',{club:t.club,p,h:t.h},'name');
const P=createPlots({M,A,esc,attr,pc,num,delta,colors,empty,period});
const panel=(title,sub,body,opts='',cls='')=>`<section class="box ${cls}"><div class="head"><div><h2>${title}</h2>${sub?'<p>'+sub+'</p>':''}</div>${opts}</div>${body}</section>`;
const table=(cols,rows,cls='')=>`<div class="scroll"><table class="${cls}"><thead><tr>${cols.map(x=>'<th>'+x+'</th>').join('')}</tr></thead><tbody>${rows.map(row=>'<tr>'+row.map(x=>'<td>'+x+'</td>').join('')+'</tr>').join('')}</tbody></table></div>`;
const select=(id,desc,list,v)=>`<select id="${id}" aria-label="${desc}">${list.map(([k,l])=>`<option value="${esc(k)}" ${String(k)===String(v)?'selected':''}>${esc(l)}</option>`).join('')}</select>`;
const chips=(key,items,val)=>`<div class="chips">${Object.entries(items).map(([k,name])=>action(name,'option',{key,v:k},'',`aria-pressed="${String(val)===k}"`)).join('')}</div>`;
const metric=(l,v,hint,act='',o={})=>{
  const html=`<span>${l}</span><strong>${v}</strong><small>${hint}</small>`;
  return act?action(html,act,o,'metric'):'<div class="metric">'+html+'</div>';
};
const tools=(...x)=>'<div class="tools">'+x.join('')+'</div>';
const bar=(v,max=100,c='var(--green)')=>`<i class="bar"><i style="width:${max?Math.min(100,100*(v||0)/max):0}%;background:${c}"></i></i>`;
const swatch=c=>`<i class="key" style="background:${c}"></i>`;
const safe=(list,v,fallback)=>list.includes(v)?v:fallback;
const formats={min:'累计分钟',share:'分钟占比',starts:'首发次数',rate:'首发率'};
const charts={scatter:'首发与分钟',aba:'连续三场',rank:'前 N 名占比',roster:'联赛与欧冠'};
const stateDefaults={tab:'home',club:clubs[0],season:seasons[0],h:1,p:'',a:'',b:'',sort:'min',asc:0,fmt:'min',
  kind:'scatter',many:clubs.join(','),split:0,duomode:'min',fair:0,comp:'all',grid:0,rec:'all',pin:'',focus:'',picked:''};
let s,t,ps,one,toastTimer,displayed;
const seasonHalves=y=>[1,2].filter(h=>M.games.some(g=>g.season===y&&g.h===h));
const members=()=>s.many.split(',').filter(Boolean);
const find=id=>ps.find(u=>u.p===id);
const {subset,profileStats,usable,jointStarts}=A;
const sub=u=>u.rows.filter(r=>r.role==='SUBSTITUTE_USED').length;
const status=r=>!r?'无记录':esc(statuses[r.status]||r.status||'待核');
const record=r=>r?status(r)+' · '+int(r.y):'—';
const show=(v,f)=>['share','rate'].includes(f)?pc(v):int(v);
const fullCohort=()=>clubs.map(c=>team(c,s.season,s.h)).filter(x=>x.gs.length);
const blank='—';
function normal(){
  s.club=safe(clubs,s.club,clubs[0]);s.season=safe(seasons,+s.season,seasons[0]);
  const h=seasonHalves(s.season);s.h=safe(h.length===2?[0,1,2]:h,+s.h,h[0]);
  s.tab=safe(['home','player','duo','rotation','multi'],s.tab,'home');
  s.fmt=safe(Object.keys(formats),s.fmt,'min');s.duomode=safe(['min','share','rate'],s.duomode,'min');
  s.kind=safe(Object.keys(charts),s.kind,'scatter');s.sort=safe(['name','min','start','subs','off',...keys],s.sort,'min');
  for(const k of ['split','asc','grid','fair'])s[k]=Number(+s[k]===1);
  if(h.length!==2||s.kind!=='scatter')s.split=0;
  for(const k of ['comp','rec'])s[k]=safe(keys,s[k],'all');
  s.many=clubs.filter(c=>members().includes(c)).join(',')||s.club;
  t=team(s.club,s.season,s.h);ps=t.field.players;
  one=find(s.p);if(!one){s.p='';if(s.tab==='player')s.tab='home';}
  if(!find(s.a))s.a='';
  if(!find(s.b)||s.a===s.b)s.b='';
  if(!s.a&&s.b){s.a=s.b;s.b='';}
  const q=A.pairing(t);
  if(!s.a&&q&&s.picked!=='yes')[s.a,s.b]=q.players.map(u=>u.p);
  if(s.tab==='duo'){
    s.a||=ps[0]?.p||'';s.b||=ps.find(u=>u.p!==s.a)?.p||'';
    if(!s.b)s.tab='home';
  }
  if(!find(s.focus))s.focus='';
  if(!one?.rows.some(r=>r.g.date===s.pin))s.pin='';
}
function read(){
  let hash=location.hash.slice(1);
  if(!hash)try{hash=localStorage.getItem('futograma-v1')||'';}catch{}
  const query=new URLSearchParams(hash);
  if(query.has('player')&&!query.has('p')){
    query.set('p',query.get('player'));
    query.set('tab','player');
  }
  s={...stateDefaults};
  for(const k of Object.keys(s))if(query.has(k))s[k]=query.get(k);
  normal();
}
function url(){
  const q=new URLSearchParams();
  for(const k of Object.keys(stateDefaults)){
    if(['tab','club','season','h'].includes(k)||s[k]!==stateDefaults[k])q.set(k,s[k]);
  }
  return '#'+q;
}
const disclosure=()=>Array.from(document.querySelectorAll('main details[open]')).map(e=>e.id);
function remember(){
  const scroll=$('list');
  const snap={y:window.scrollY,top:scroll?.scrollTop||0,left:scroll?.scrollLeft||0,expanded:disclosure(),filter:$('filter')?.value||''};
  try{history.replaceState(snap,'');}catch{}
  return snap;
}
function navigate(change={},stay=false,anchor=''){
  const snap=remember();$('drawer').close?.();
  const old={...s};Object.assign(s,change);
  if((old.club!==s.club||old.season!==s.season)&&!Object.hasOwn(change,'a'))Object.assign(s,{a:'',b:'',picked:'',focus:''});
  if(old.club!==s.club&&!Object.hasOwn(change,'p'))s.p='';
  if(old.club!==s.club||old.season!==s.season||old.h!==s.h){if(!change.pin)s.pin='';s.focus='';}
  normal();
  if(s.tab!=='player'){s.p='';s.pin='';}
  const link=url();
  try{history[stay?'replaceState':'pushState'](stay?snap:null,'',link);}catch{
    // Some file viewers reject a URL argument to pushState even for a fragment.
    if(stay)location.replace(link);else location.hash=link;
    try{history.replaceState(stay?snap:null,'');}catch{}
  }
  render(stay?snap:null);
  if(anchor)document.getElementById(anchor)?.scrollIntoView({block:'start'});
}
function notice(v){
  clearTimeout(toastTimer);$('toast').hidden=false;$('toast').textContent=v;
  toastTimer=setTimeout(()=>$('toast').hidden=true,2500);
}
const nav=(label,tab,active)=>action(label,'nav',{tab},active?'active':'');
function header(){
  const multi=s.tab==='multi',club=clubNames[s.club],hs=seasonHalves(s.season);
  const mark='<svg width="32" height="32" viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="9" fill="#00765c"/><path d="M7 25V7h19M12 25V12h11M17 25v-8h5" fill="none" stroke="white" stroke-width="2.3"/><circle cx="24" cy="23" r="3" fill="#b6ef77"/></svg>';
  $('top').innerHTML=action(mark+'Futograma','nav',{tab:'home'},'brand')+
    '<nav>'+nav('球队','home',!multi)+nav('多队对比','multi',multi)+'</nav>'+
    '<div class="utils"><small>'+esc(data.checkedThrough||data.asOf)+' 已核对</small>'+action('统计口径','methods')+action('复制链接','copy')+'</div>';
  const title=multi?'<h1>多队对比</h1>':select('club','球队',clubs.map(c=>[c,clubNames[c]]),s.club);
  const times=tools(select('season','赛季',seasons.map(y=>[y,year(y)]),s.season),chips('h',hs.length>1?{1:halves[1],2:halves[2],3:halves[0]}:{[hs[0]]:halves[hs[0]]},multi&&s.split?-1:s.h||3));
  const navs=multi?'':`<div class="tabs">${nav('球员总览','home',s.tab==='home'||s.tab==='player')}${nav('球队轮换','rotation',s.tab==='rotation')}${nav('双人对比','duo',s.tab==='duo')}${action('与其他球队比较 ↗','add',{v:'scatter'},'link')}</div>`;
  const miss=t.gs.filter(g=>!g.out).length;
  const notice=miss&&!multi?`<aside>共 ${t.gs.length} 场，其中 ${miss} 场外场数据不完整。份额和阵容统计跳过该场，个人分钟仅累加已知记录，缺项标 *。</aside>`:'';
  document.title=(multi?'多队对比':(one&&s.tab==='player'?one.name+' · ':'')+club)+' · '+period(t)+' | Futograma';
  return `<div class="hero"><div>${title}<small>${multi?'同一赛季 · ':''}不含门将</small></div>${times}</div>${navs}${notice}`;
}

const clean=v=>v.normalize('NFD').replace(/\p{M}/gu,'').toLowerCase();
function rosterTable(){
  const d=profileStats(t);
  const headers={name:'球员',min:'总分钟',start:'首发',subs:'替补上',...comp,off:'零分钟'};
  const rows=ps.map(u=>({u,name:u.name,min:d.all.get(u.p).min,start:u.start,subs:sub(u),off:u.omitted,
    ...Object.fromEntries(keys.map(k=>[k,d[k].get(u.p)[s.fmt]]))}));
  rows.sort((a,b)=>{
    const x=a[s.sort],y=b[s.sort];
    if(x==null||y==null)return (x==null)-(y==null);
    return (s.asc?1:-1)*(typeof x==='string'?x.localeCompare(y):x-y);
  });
  const head=Object.entries(headers).map(([k,v])=>`<th aria-sort="${s.sort===k?s.asc?'ascending':'descending':'none'}">${action(v+(s.sort===k?s.asc?' ↑':' ↓':''),'sort',{v:k})}</th>`).join('');
  const body=rows.map(r=>{
    const p=r.u.p,i=[s.a,s.b].indexOf(p);
    const btn=action(i<0?'+':i?'B':'A','pick',{p},'pick',`aria-label="对比 ${esc(r.name)}" aria-pressed="${i>=0}"`);
    const val=k=>show(r[k],s.fmt)+(d[k].get(p).missing?'*':'');
    return `<tr data-roster="${esc(p)}" class="${s.focus===p?'focus':''}"><td>${btn}${who(t,p)}</td><td><b>${int(r.min)}${d.all.get(p).missing?'*':''}</b></td><td>${r.start}</td><td>${r.subs}</td>${keys.map(k=>'<td>'+val(k)+'</td>').join('')}<td>${r.off}</td></tr>`;
  }).join('');
  return `<div class="scroll" id="list"><table class="roster"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div><p hidden id="nothing">没有匹配的球员</p>`;
}
const pairButtons=()=>tools(action(s.a?esc(names[s.a]):'选择 A','slot',{v:'a'},'slot'),'<span>与</span>',action(s.b?esc(names[s.b]):'选择 B','slot',{v:'b'},'slot'),
  action('对比 →','nav',{tab:'duo'},'fill',s.a&&s.b?'':'disabled'));
function home(){
  const d=A.summary(t),runs=A.aba(t).filter(r=>!r.cup),q=A.pairing(t);
  const metrics=metric('正式比赛',t.gs.length,'联赛 '+t.gs.filter(g=>g.k==='L').length+' · 欧冠 '+t.uclCount)+
    metric('出场球员',new Set(t.gs.flatMap(g=>[...g.rows.values()].filter(r=>r.y>0&&t.field.players.some(u=>u.p===r.p)).map(r=>r.p))).size,'外场 · 已知分钟 > 0')+
    metric('前十名分钟占比',pc(d.x==null?null:100-d.x),d.games+' 场 · 不含国内杯','section',{v:'rank'})+
    metric('场均首发差异',num(d.y),d.n+' 对 · 不含国内杯','section',{v:'adjacent'})+
    metric('中间未首发 · ABA',num(mean(runs.map(r=>r.n))),runs.length+' 组 · 不含国内杯','section',{v:'aba'});
  const search='<input id="filter" type="search" placeholder="查找球员" aria-label="查找球员">';
  const note=s.fmt==='share'?'占全队该项赛事外场分钟的比例。':s.fmt==='rate'?'首发率剔除明确客观缺席及推定伤病。':'替补上仅计替补登场。';
  const roster=panel('球员用量 <em>'+ps.length+'</em>','点击列名排序，点姓名查看个人数据。',rosterTable()+'<div class="cap">'+note+'　— 表示没有可用记录。</div>',tools(search,select('fmt','赛事列显示内容',Object.entries(formats),s.fmt)),'players');
  const pair=q?action(esc(q.role)+' · 同位置示例','preset',{},'link'):'';
  const plot=panel('联赛与欧冠','横轴看使用量，纵轴看赛事分工。',P.roster(t,[s.a,s.b])+
    '<div class="duobar"><div class="between"><b>球员对比</b>'+pair+action('清空','clear',{},'link')+'</div>'+pairButtons()+
    '<p>点表中 + 选人，也可以点名字替换。点连线直接对比。</p></div>','','side');
  return '<div class="metrics">'+metrics+'</div><div class="overview">'+roster+plot+'</div>';
}
function historyTable(u){
  const prior=(r,w)=>{const z=r.pre[w];return z.n?z.total+(z.national?' ('+z.national+')':'')+(z.missing?'*':''):blank;};
  const list=subset(u,s.rec).slice().reverse();
  return `<details id="records" class="methods"><summary>逐场记录 · ${u.rows.length} 场</summary>${chips('rec',{all:'全部',...comp},s.rec)}
    <p>赛前累计分钟括号内为国家队分钟。* 表示窗口含未核数据。点击日期看比赛明细。</p>
    ${table(['日期','赛事','对阵与比分','状态','分钟','前 7 天','前 14 天','前 28 天'],list.map(r=>[
      action(r.g.date,'match',{key:r.g.i},'link',`id="date-${r.g.date}"`),esc(r.g.name),esc(r.g.home+' '+(r.g.score||'–')+' '+r.g.away),status(r),int(r.y),...[7,14,28].map(w=>prior(r,w))]))}</details>`;
}
function player(){
  const u=one,d=profileStats(t),a=d.all.get(u.p);
  const rank=(v,k)=>v?action('#'+v,'toRank',{v:k},'link'):blank;
  const info=`<div class="between intro"><div>${action('← 球员总览','nav',{tab:'home'},'link')}<h1>${esc(u.name)}</h1></div>${action('与队友比较 +','partner',{p:u.p},'fill')}</div>`;
  const metrics=metric('累计分钟',int(a.min)+(a.missing?'*':''),'全赛事 · 已知分钟')+metric('队内排名',a.rank?'#'+a.rank:blank,'按可核外场分钟','toRank',{v:'min'})+
    metric('分钟占比',pc(a.share),'全部赛事')+metric('首发 / 替补上',u.start+' / '+sub(u),'联赛首发率 '+pc(d.L.get(u.p).rate))+metric('零分钟',u.omitted,'共 '+u.rows.length+' 场记录','records');
  const dist=table(['赛事','累计分钟','队内排名','首发','替补上','零分钟'],keys.map((k,i)=>{
    const v=d[k].get(u.p);
    return [comp[k],int(v.min)+(v.missing?'*':'')+bar(v.min,Math.max(...keys.map(j=>d[j].get(u.p).min||0)),colors[i]),rank(v.rank,k),int(v.starts),v.min==null?'—':v.subs,v.min==null?'—':v.off];
  }));
  const peaks=table(['赛前','累计分钟','国家队','比赛日期','本场分钟'],A.peaks(u).map(({days,best,value:z})=>[days+' 天',int(z?.total),int(z?.national),best?action(best.g.date,'date',{v:best.g.date},'link'):blank,int(best?.y)]));
  const zero=u.rows.filter(r=>r.y===0),counts={};
  for(const r of zero){
    const k=r.inferred?'推定伤病':r.status==='SUSPENSION'?'停赛':r.forced&&['INJURY','ILLNESS','FITNESS','MEDICAL'].includes(r.status)?'明确伤病及身体原因':r.forced?'其他明确客观缺席':r.role==='UNUSED_SUBSTITUTE'?'替补未上':r.status==='NOT_IN_MATCHDAY_SQUAD'||r.status==='UNKNOWN'?'原因待核':'其他零分钟';
    counts[k]=(counts[k]||0)+1;
  }
  const groups=['不足 90','90–179','180–269','270 及以上'].map((label,i)=>{
    const records=u.rows.filter(r=>usable(r)&&!r.forced&&!r.inferred&&r.pre[14].n&&!r.pre[14].missing&&Math.min(3,Math.floor(r.pre[14].total/90))===i);
    return [label,records.length,records.filter(r=>r.start).length,pc(records.length?100*mean(records.map(r=>+r.start)):null)];
  });
  return info+'<div class="metrics">'+metrics+'</div><div class="two">'+panel('赛事用量','按全部赛事分别统计，点击排名返回球队。',dist)+
    panel('赛前负荷峰值','仅看本期实际出场。窗口包含国家队，不含本场。',peaks)+'</div>'+
    panel('零分钟记录','明确记录与推定状态分列。',!zero.length?empty('该时段没有零分钟记录'):tools(...Object.entries(counts).map(([k,n])=>`<span class="tag">${k} <b>${n}</b></span>`)))+
    '<details class="methods" id="startRates"><summary>赛前 14 天分钟与本场首发率</summary><p>剔除明确客观缺席、推定伤病和无可用窗口的记录。仅供描述。</p>'+table(['赛前分钟','可用场次','首发','首发率'],groups)+'</details>'+historyTable(u);
}

function duo(){
  const a=find(s.a),b=find(s.b),d=profileStats(t);
  const picker=(id,u)=>tools('<b>'+id.toUpperCase()+'</b>',select(id,'球员 '+id.toUpperCase(),ps.map(v=>[v.p,v.name]),u.p),action('详情 ↗','person',{p:u.p},'link'));
  const base=`<div class="between pair">${picker('a',a)}${action('⇄','swap',{},'swap','aria-label="交换球员"')}${picker('b',b)}</div>`;
  const row=(l,f)=>[f(a),l,f(b)];
  const mirror=table([who(t,a.p),'指标',who(t,b.p)],[row('累计分钟',u=>int(d.all.get(u.p).min)),row('首发',u=>u.start),row('替补上',sub),row('联赛首发率',u=>pc(d.L.get(u.p).rate)),row('欧冠首发率',u=>pc(d.U.get(u.p).rate)),row('队内排名',u=>d.all.get(u.p).rank||blank)],'mirror');
  const fmt=s.duomode,blocks=keys.map(k=>[a,b].map(u=>d[k].get(u.p)[fmt])),max=fmt==='rate'?100:Math.max(...blocks.flat(),1);
  const bars=blocks.map((vs,i)=>`<div class="mirrorbar"><div>${show(vs[0],fmt)}${bar(vs[0],max)}</div><b>${comp[keys[i]]}</b><div>${bar(vs[1],max,colors[1])}${show(vs[1],fmt)}</div></div>`).join('');
  const list=t.gs.filter(g=>s.comp==='all'||g.k===s.comp).map(g=>[g,g.rows.get(a.p),g.rows.get(b.p)]);
  const common=jointStarts(list,!!s.fair);
  const combos=['同时首发','仅 A 首发','仅 B 首发','均未首发'].map((v,i)=>{
    const n=common.counts[i];
    return metric(v,n+' 场',pc(common.n?100*n/common.n:null));
  }).join('');
  return base+'<div class="two">'+panel('基础对照','两人分别按各自有记录的场次统计。',mirror)+
    panel('赛事分工',swatch(colors[0])+esc(a.name)+'　'+swatch(colors[1])+esc(b.name),bars+P.roster(t,[a.p,b.p],undefined,true),select('duomode','赛事分工指标',['min','share','rate'].map(k=>[k,formats[k]]),fmt))+'</div>'+
    panel('两人的首发组合','两人均在管理范围且分钟已知，共纳入 '+common.n+' / '+list.length+' 场。','<div class="metrics four">'+combos+'</div>',
      tools(select('comp','赛事范围',Object.entries({all:'全部赛事',...comp}),s.comp),chips('fair',{0:'共同记录',1:'再剔除明确和推定缺席'},s.fair)))+
    `<details class="methods" id="pairlog"><summary>查看两人逐场用量 · ${list.length} 场</summary><p>依上方赛事筛选，保留缺席与无记录的比赛以供核对。</p>${table(['比赛日期','对阵',esc(a.name),'赛前 14 天',esc(b.name),'赛前 14 天'],list.map(([g,x,y])=>[action(g.date,'match',{key:g.i},'link'),esc(g.home+' – '+g.away),...[x,y].flatMap(r=>[record(r),r?.pre?.[14].n?int(r.pre[14].total)+(r.pre[14].missing?'*':''):blank])]))}</details>`;
}
function gridButton(v){return action('多队对比 ↗','add',{v},'link');}
function rotation(){
  const runs=A.aba(t).filter(r=>!r.cup),ns=runs.map(r=>r.n).sort((a,b)=>a-b),n=ns.length;
  const summary=n?tools(...['平均 '+num(mean(ns))+' 人','中位数 '+mean([ns[Math.floor((n-1)/2)],ns[Math.floor(n/2)]])+' 人','最多 '+ns.at(-1)+' 人',n+' 组'].map(x=>`<span class="tag">${x}</span>`)):'';
  const aba=panel('连续三场 · ABA','前后两场均首发，中间一场未首发。间隔各 1–6 天，排除国内杯。',summary+P.distribution(t)+
    '<details class="methods" id="adjacent"><summary>相邻两场首发差异 · AB</summary><p>不限间隔。橙色点表示涉及国内杯赛。</p>'+P.distribution(t,true)+'</details>',gridButton('aba'),'aba');
  const ref=A.reference(fullCohort());
  const rank=panel('前 N 名球员累计分钟占比','基准为同期全部球队的中位数，不含国内杯。点折线查看名单。',P.ranks([t],ref),gridButton('rank'),'rank');
  const {list,sum}=A.shares(t);
  const breakdown=list.map(v=>[find(v.p)?who(t,v.p):esc(v.name),`<div class="stack">${keys.map((k,i)=>`<i style="width:${100*v[k]/list[0].n}%;background:${colors[i]}"></i>`).join('')}</div>`,int(v.n),pc(100*v.n/sum),...keys.map(k=>int(v[k]))]);
  const alloc=A.allocation(t),gap=alloc.length?pc(total(alloc.map(x=>Math.abs(x.delta)))/2):blank;
  const lead=k=>list.filter(v=>v[k]>0).sort((a,b)=>b[k]-a[k]).slice(0,3).map(v=>find(v.p)?who(t,v.p):esc(v.name)).join(' / ')||blank;
  const top=sign=>alloc.filter(v=>v.delta*sign>0&&find(v.p)).sort((a,b)=>sign*(b.delta-a.delta)).slice(0,3).map(v=>who(t,v.p)+' '+delta(v.delta*sign)).join(' · ')||blank;
  return '<div class="two">'+aba+rank+'</div>'+
    panel('全队分钟分布','按全部有效比赛统计，包含国内杯。',table(['球员','分钟分布','分钟','占比',...keys.map((k,i)=>swatch(colors[i])+comp[k])],breakdown,'depth'))+
    panel('赛事之间如何分配阵容','联赛与欧冠的分钟分配差异为 '+gap+'，球员差值单位为百分点。',
      '<div class="two">'+P.roster(t,[s.a,s.b])+'<div class="lists"><b>欧冠占比更高</b><p>'+top(1)+'</p><b>联赛占比更高</b><p>'+top(-1)+'</p><b>国内杯分钟前三</b><p>'+lead('C')+'</p></div></div>',gridButton('roster'),'allocation');
}
const teamLink=x=>action(esc(clubNames[x.club]),'club',{club:x.club,h:x.h},'name');
function multi(){
  const chosen=members(),ts=chosen.map(c=>team(c,s.season,s.h));
  const menu=tools(...clubs.map(c=>action(swatch(P.tint(c))+esc(clubNames[c]),'toggle',{club:c},'clubtag',`aria-pressed="${chosen.includes(c)}"`)),action('全选','all',{},'link'),action('只看当前球队','only',{},'link'));
  const tabs=chips('kind',charts,s.kind);
  const card=(x,body,detail)=>`<section class="mini"><div class="between">${teamLink(x)}<small>${detail}</small></div>${body}</section>`;
  const grid=f=>`<div class="minis" style="--cols:${Math.min(3,ts.length)}">${ts.map(f).join('')}</div>`;
  let content='';
  if(s.kind==='scatter'){
    const split=!!s.split;
    const rows=ts.flatMap(x=>(split?[1,2].map(h=>team(x.club,x.season,h)):[x]).map(A.summary));
    const values=rows.map(d=>[swatch(P.tint(d.t.club))+teamLink(d.t)+(split?' · '+halves[d.t.h]:''),pc(d.x),num(d.y,2),d.n]);
    content=panel('首发差异与分钟分配','两轴均排除国内杯。'+(split?' 空心为上半程，实心为下半程。':' 点球队进入其球员总览。'),
      '<div class="scatter">'+P.scatter(ts,split)+table(['球队','前十外','差异人数','场对'],values)+'</div>',seasonHalves(s.season).length===2?chips('split',{0:'当前时段',1:'上下半程连线'},s.split):'');
  }else if(s.kind==='aba'){
    const runs=ts.map(x=>A.aba(x).filter(r=>!r.cup));
    const stack=Math.max(1,...runs.flatMap(list=>list.map(r=>list.filter(a=>a.n===r.n).length)));
    content=panel('连续三场 · ABA','每点一组，点击看名单。排除国内杯，间隔各 1–6 天。',grid((x,i)=>card(x,P.distribution(x,false,true,stack),runs[i].length+' 组 · 均值 '+num(mean(runs[i].map(r=>r.n))))));
  }else if(s.kind==='rank'){
    const ref=A.reference(fullCohort());
    content=panel('前 N 名累计分钟占比','各队与同期全部球队中位数之差，不含国内杯。切换球队时基准保持不变。',
      s.grid?grid(x=>card(x,P.ranks([x],ref,true),'前十 '+pc(A.rankSeries(x)[9]))):'<div class="wide">'+P.ranks(ts,ref)+'</div>',chips('grid',{0:'叠加',1:'分图'},s.grid));
  }else{
    const scale=P.rosterScale(ts);
    content=panel('联赛与欧冠','同一坐标范围。点球员看个人数据，点连线对比同位置球员。',grid(x=>{
      const pair=A.pairing(x);
      return card(x,P.roster(x,pair?.players.map(u=>u.p)||[],scale,true),esc(pair?.role||''));
    }));
  }
  const gaps=(s.split?chosen.map(c=>team(c,s.season,0)):ts).filter(x=>x.gs.some(g=>!g.out)).map(x=>esc(clubNames[x.club])+' '+x.gs.filter(g=>g.out).length+'/'+x.gs.length);
  return `<section class="box chooser">${menu}</section><div class="chartmenu">${tabs}</div>${gaps.length?'<aside>外场数据完整场次　'+gaps.join('　')+'</aside>':''}${content}`;
}

function dialog(title,body){
  const d=$('drawer');
  d.innerHTML='<div class="between"><h2 id="drawer-title">'+esc(title)+'</h2>'+action('×','close',{},'close','aria-label="关闭"')+'</div>'+body;
  if(!d.open)d.showModal();d.scrollTop=0;
}
function about(){
  dialog('统计口径',`<article><h3>统计对象</h3><p>球队只看外场。球员表按实际归属期列出一线队和有记录的单场征召球员。已核实的未登场计零，待核分钟以 — 或 * 标记。比赛按 7 月至次年 6 月划分赛季。半程以 1 月 1 日为界。</p>
  <h3>分钟与首发率</h3><p>个人累计分钟保留已知记录。队内排名和分钟占比分母按外场数据完整的比赛计算，包含临时登场球员。首发率只计已知分钟且无明确客观缺席或推定伤病的管理期比赛。替补登场依据出场状态。</p>
  <h3>赛事分工</h3><p>国内杯包含国内超级杯和社区盾。欧冠单列，其他国际包含欧洲超级杯、洲际杯和世俱杯等。联赛与欧冠各用本队该赛事外场总分钟作分母。分配差异为所有球员两项占比之差的绝对值之和的一半。</p>
  <h3>首发与分钟分配</h3><p>首发差异取相邻两场中后一场新增的首发人数。前十名占比和前 N 名曲线均先排除国内杯再排名。连续三场按中间场归期，前后两场均首发且中间未首发的球员每人计一次。保留零人组合。相邻关系可以跨半程，不跨赛季，也不跳过缺场重新连接。长期伤停会改变队内分工，无法据此判定主动轮休。</p>
  <h3>赛前负荷</h3><p>只累计比赛日前 7、14、28 个完整自然日的已知分钟，包含国家队及可观察的前俱乐部。峰值取本期实际登场前的最大值，排除空窗口和已知有分钟缺失的窗口，并列取最早。转入前未覆盖的历史可能低估负荷。</p>
  <p>数据版本 G${esc(data.generation)} · ${esc(data.asOf)} · ${clubs.length} 队</p></article>`);
}
function showFixture(d){
  const x=team(d.club||s.club,s.season,0),g=x.full.find(g=>g.i===+d.key);
  if(!g)return;
  const i=x.full.indexOf(g),trio=d.act==='run',edge=d.act==='edge';
  const games=trio?x.full.slice(i-1,i+2):edge?x.full.slice(i-1,i+1):[g];
  const run=trio?A.aba(x).find(r=>r.b===g):null;
  const starters=games.flatMap(y=>[...y.out?.rows||[]].filter(([,r])=>r.start).map(([p])=>p));
  const ids=[...new Set([...(run?.middle.map(v=>v.p)||[]),...(run?.common||[]),...starters,
    ...games.flatMap(y=>[...y.rows].filter(([p,r])=>x.field.players.some(u=>u.p===p)&&r.managed).map(([p])=>p))])];
  const fixtures=games.map(y=>`<p><b>${esc(y.name)}</b><br>${esc(P.match(y))}</p>`).join('');
  const rows=ids.map(p=>{
    const z=x.field.players.find(u=>u.p===p);
    const player=z?who({...x,h:z.rows.some(r=>r.g.h===s.h)?s.h:g.h},p):esc(names[p]);
    return [player+(run?.middle.some(v=>v.p===p)?' <small>ABA</small>':''),...games.map(y=>{
      const r=y.rows.get(p);
      return r?.managed?action(record(r),'log',{club:x.club,p,h:y.h,v:y.date},'link'):record(r);
    })];
  });
  dialog(clubNames[x.club]+' · '+(run?'中间未首发 '+run.n+' 人':edge?'相邻两场':'比赛明细'),fixtures+
    (run?'<p>前后两场共同首发 '+run.common.length+' 人。表中先列中间未首发者，再列其余共同首发和其他球员。</p>':'')+
    table(['球员',...games.map(y=>y.date)],rows));
}
function openRank(d){
  const x=team(d.club,s.season,s.h),list=A.shares({gs:x.gs.filter(g=>g.k!=='C')});
  dialog(clubNames[d.club]+' · 前 '+d.n+' 名','<p>'+period(x)+'　不含国内杯</p>'+table(['球员','分钟','占比'],list.list.slice(0,+d.n).map(v=>[x.field.players.some(u=>u.p===v.p)?who(x,v.p):esc(v.name),int(v.n),pc(100*v.n/list.sum)])));
}
function slots(which,p=''){
  const current=which==='a'?s.b:s.a;
  dialog(p?'选择一名队友':'选择球员 '+which.toUpperCase(),'<div class="choices">'+ps.filter(u=>u.p!==(p||current)).map(u=>action(esc(u.name)+'<small>'+int(u.sum)+' 分钟</small>',p?'duo':'choose',p?{a:p,b:u.p}:{v:which,p:u.p})).join('')+'</div>');
}
function filterList(){
  const q=clean($('filter').value.trim());let n=0;
  for(const row of document.querySelectorAll('[data-roster]')){
    row.hidden=!clean(names[row.dataset.roster]).includes(q);
    if(!row.hidden)n++;
  }
  $('nothing').hidden=n>0;
}
function reveal(){
  if(!$('records'))return;
  $('records').open=true;
  const node=$('date-'+s.pin)||$('records');node.scrollIntoView({block:'center'});
  node.closest('tr')?.classList.add('flash');
}
function render(snap=null){
  displayed=location.href;
  $('tip').hidden=true;
  const body=header()+(!ps.length&&s.tab!=='multi'?empty('该时段暂无球队数据'):({home,player,duo,rotation,multi})[s.tab]());
  $('page').innerHTML=body;
  $('foot').innerHTML='Futograma　·　'+(s.tab==='multi'&&s.split?year(s.season)+' 上下半程':period(t))+'　·　不含门将　·　G'+esc(data.generation)+'　'+esc(data.asOf);
  try{localStorage.setItem('futograma-v1',new URLSearchParams({club:s.club,season:s.season,h:s.h}).toString());}catch{}
  if(snap){
    for(const k of snap.expanded||[])if($(k))$(k).open=true;
    if($('list')){
      $('filter').value=snap.filter||'';filterList();
      $('list').scrollTop=snap.top||0;$('list').scrollLeft=snap.left||0;
    }
  }
  window.scrollTo(0,snap?.y||0);
  if(s.tab==='player'&&s.pin&&(!snap||snap.expanded?.includes('records')))reveal();
  if(s.focus&&s.tab==='home'&&!snap){
    const row=document.querySelector('tr.focus');
    if(row)$('list').scrollTop=Math.max(0,row.offsetTop-100);
  }
}
function pair(a,b,club){
  navigate({tab:'duo',club:club||s.club,a,b,picked:'yes'});
}
async function copyLink(){
  const link=location.href.split('#')[0]+url();
  try{await navigator.clipboard.writeText(link);notice(location.protocol==='file:'?'已复制本机链接，需使用同一路径的网页文件':'已复制当前视图链接');}
  catch{dialog('复制当前视图',(location.protocol==='file:'?'<p>离线链接仅适用于同一文件路径。</p>':'')+'<input readonly id="address" value="'+esc(link)+'">');$('address').select();}
}
document.addEventListener('click',e=>{
  const el=e.target.closest('[data-act]');
  if(!el)return;
  const d=el.dataset,{act,v,p,club}=d;
  if(act==='close')return $('drawer').close();
  if(act==='methods')return about();
  if(act==='copy')return copyLink();
  if(act==='nav')return navigate({tab:d.tab,focus:''});
  if(act==='option'){
    if(d.key==='h')return navigate({h:+v===3?0:+v,split:0,rec:'all'});
    if(d.key==='kind')return navigate({kind:v,split:0,grid:+(members().length>3)},true);
    if(d.key==='rec')return navigate({rec:v,pin:''},true);
    return navigate({[d.key]:v},true);
  }
  if(act==='club')return navigate({tab:'home',club,h:+d.h,split:0,focus:''});
  if(act==='person'||act==='log')return navigate({tab:'player',club:club||s.club,p,h:d.h==null?s.h:+d.h,rec:'all',pin:act==='log'?v:'',focus:''});
  if(act==='toRank')return navigate({tab:'home',fmt:'min',sort:v,asc:0,focus:s.p});
  if(act==='sort'){
    navigate({sort:v,asc:s.sort===v?1-s.asc:+(v==='name'),focus:''},true);
    $('list').scrollTop=0;return;
  }
  if(act==='section'){
    navigate({tab:'rotation'});
    if(v==='adjacent')$('adjacent').open=true;
    (v==='adjacent'?$('adjacent'):document.querySelector('.'+v))?.scrollIntoView({block:'start'});return;
  }
  if(act==='partner'||act==='slot')return slots(v||'b',p);
  if(act==='pick'){
    if(s.a===p)return navigate({a:s.b,b:'',picked:'yes'},true);
    if(s.b===p)return navigate({b:'',picked:'yes'},true);
    return navigate(s.a&&s.b?{a:p,b:'',picked:'yes'}:s.a?{b:p,picked:'yes'}:{a:p,picked:'yes'},true);
  }
  if(act==='choose')return navigate({[v]:p,picked:'yes'},true);
  if(act==='clear')return navigate({a:'',b:'',picked:'yes'},true);
  if(act==='preset'){const [a,b]=A.pairing(t).players.map(u=>u.p);return navigate({a,b,picked:'yes'},true);}
  if(act==='duo')return pair(d.a,d.b,club);
  if(act==='swap')return navigate({a:s.b,b:s.a},true);
  if(act==='records'||act==='date'){navigate({rec:'all',pin:v||''},true);return reveal();}
  if(['run','edge','match'].includes(act))return showFixture(d);
  if(act==='rank')return openRank(d);
  if(act==='add'){
    const many=clubs.filter(c=>members().includes(c)||c===s.club);
    return navigate({tab:'multi',kind:v,split:0,many:many.join(','),grid:+(many.length>3)});
  }
  if(act==='all'||act==='only'||act==='toggle'){
    const curr=members(),many=act==='only'?[s.club]:act==='all'?clubs:curr.includes(club)?curr.filter(c=>c!==club):[...curr,club];
    if(!many.length)return notice('请至少保留一支球队');
    return navigate({many:many.join(','),grid:+(many.length>3)},true);
  }
});
document.addEventListener('change',e=>{
  const {id,value:v}=e.target;if(!e.target.matches('select'))return;
  if(id==='club')return navigate({club:v,tab:s.tab==='player'?'home':s.tab});
  if(id==='season')return navigate({season:+v,split:0,rec:'all'});
  if(id==='a'||id==='b'){
    const other=id==='a'?'b':'a';
    return navigate({[id]:v,[other]:s[other]===v?s[id]:s[other],picked:'yes'},true);
  }
  navigate({[id]:v},true);
});
document.addEventListener('input',e=>{if(e.target.id==='filter')filterList();});
let lit='';
function hover(e){
  const el=e.target.closest?.('[data-tip]'),row=e.target.closest?.('[data-roster], [data-p]'),id=row?.dataset.roster||row?.dataset.p||'';
  if(lit!==id){
    lit=id;
    for(const z of document.querySelectorAll('.overview [data-roster],.overview .plot g[data-p]'))z.classList.toggle('lit',!!id&&(z.dataset.roster||z.dataset.p)===id);
  }
  const tip=$('tip');tip.hidden=!el;
  if(!el)return;
  tip.textContent=el.dataset.tip;
  const box=el.getBoundingClientRect(),x=e.clientX??box.left,y=e.clientY??box.top;
  tip.style.left=Math.max(5,Math.min(innerWidth-tip.offsetWidth-7,x+14))+'px';
  tip.style.top=(y+tip.offsetHeight+22<innerHeight?y+16:Math.max(5,y-tip.offsetHeight-10))+'px';
}
for(const k of ['pointermove','focusin'])document.addEventListener(k,hover);
for(const k of ['scroll','focusout','pointerleave'])document.addEventListener(k,()=>{$('tip').hidden=true;},true);
document.addEventListener('keydown',e=>{
  if(['Enter',' '].includes(e.key)&&e.target.matches('g[data-act]')){e.preventDefault();e.target.dispatchEvent(new MouseEvent('click',{bubbles:true}));}
  if(e.key==='Escape')$('tip').hidden=true;
});
function restore(){
  if(displayed===location.href)return;
  $('drawer').close?.();read();render(history.state);
}
for(const event of ['popstate','hashchange'])window.addEventListener(event,restore);
if('scrollRestoration' in history)history.scrollRestoration='manual';
read();render();
})();
