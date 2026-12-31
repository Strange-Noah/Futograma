'use strict';
(()=>{
const $=id=>document.getElementById(id);
const input=JSON.parse($('source').textContent),M=createStudy(input);
const {team,clubs,clubNames,seasons,mean,total}=M;
const state={club:clubs[0],season:seasons[0],h:0,mode:'all',w:14,order:'sum',a:'',b:'',
  scope:'noCup',show:'all',role:'split',axis:'gap',dom:'LC',filter:'all',many:new Set(clubs)};
const tabs={home:'球队',compare:'双人对比',club:'队内轮换',multi:'多队同图'};
const roles={core:'常规主力',regular:'轮换首发',reserve:'低首发',sample:'样本不足'};
const ink='#172f39',gray='#536972',teal='#077468',blue='#5255b2',red='#c15b36',line='#dae3e1';
const colors={core:teal,regular:blue,reserve:red,sample:'#879497'};
const fmt=(x,n=1)=>x==null||!Number.isFinite(x)?'—':x.toFixed(n);
const diff=(x,y)=>x==null||y==null?null:x-y;
const signed=x=>x==null?'—':(x>0?'+':'')+fmt(x);
const pct=x=>x==null?'—':fmt(x)+'%';
const yr=s=>s+'/'+String(+s+1).slice(-2);
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const entries=Object.entries;
const sel=(key,label,list)=>`<label>${label}<select id="${key}">${list.map(([k,v])=>`<option value="${esc(k)}" ${String(k)===String(state[key])?'selected':''}>${esc(v)}</option>`).join('')}</select></label>`;
const button=(key,v,s,on=false)=>`<button data-${key}="${esc(v)}" class="${on?'on':''}" aria-pressed="${on}">${esc(s)}</button>`;
const windowSel=()=>sel('w','赛前窗口',[7,14,28].map(n=>[n,n+' 天']));
const person=(u,s=state.season,h=state.h)=>`<button class="link" data-person="${esc(u.p)}" data-clubref="${esc(u.club)}" data-year="${s}" data-half="${h}">${esc(u.name)}</button>`;
const note=text=>'<p class="note">'+text+'</p>';
const panel=(heading,detail,html)=>'<section><h2>'+heading+'</h2>'+note(detail)+html+'</section>';
const table=(head,rows)=>'<div class="scroll"><table><thead><tr>'+head.map(s=>'<th>'+s+'</th>').join('')+'</tr></thead><tbody>'+rows.map(row=>'<tr>'+row.map(v=>'<td>'+v+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';
const metrics=rows=>'<div class="metrics">'+rows.map(([s,x])=>`<div><small>${s}</small><strong>${x}</strong></div>`).join('')+'</div>';
const tdDelta=x=>`<span class="${x>0?'positive':x<0?'negative':''}">${signed(x)}</span>`;
const pre=(u,kind)=>mean(u.section(kind).map(r=>r.pre[state.w].total));
const when=()=>yr(state.season)+['',' 上半程',' 下半程'][state.h];
const seasonTitle=t=>esc(clubNames[t.club])+' · '+yr(t.season)+['',' 上半程',' 下半程'][t.h];
const title=(a,b='')=>'<div class="line"><h1>'+a+'</h1>'+b+'</div>';
const txt=(x,y,s,size=14,fill=ink,anchor='start',bold=false)=>`<text x="${x}" y="${y}" fill="${fill}" text-anchor="${anchor}" font-size="${size}" font-weight="${bold?700:400}">${esc(s)}</text>`;
const rect=(x,y,w,h,c,attrs='')=>`<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${c}" ${attrs}/>`;
const ln=(x,y,a,b,c=line,w=1)=>`<line x1="${x}" y1="${y}" x2="${a}" y2="${b}" stroke="${c}" stroke-width="${w}"/>`;
const dot=(x,y,c,r=5,attrs='')=>`<circle cx="${x}" cy="${y}" r="${r}" fill="${c}" ${attrs}/>`;
const hint=s=>'data-tip="'+esc(s)+'"';
const key=(x,y,c,s)=>dot(x+5,y-5,c,5)+txt(x+17,y,s,14,ink);
const svg=(id,h,s,label)=>`<div class="graph"><svg id="${id}" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1080 ${h}" role="img" aria-label="${esc(label)}">${s}</svg></div>`;
const by=(a,f)=>a.slice().sort((x,y)=>(f(y)??-Infinity)-(f(x)??-Infinity));
const summarize=a=>a.length?tdDelta(mean(a.map(x=>x.change)))+' <small>×'+a.length+'</small>':'—';
function prepare(t){
  const p=t.players;
  if(!p.length)return;
  if(!p.some(x=>x.p===state.a)||!p.some(x=>x.p===state.b)||state.a===state.b){
    const sample=p.filter(u=>u.section('U').length>=4&&u.section('L').length>=6);
    const order=sample.length>1?by(sample,u=>u.avg('L')-u.avg('U')):p.slice(0,2);
    state.a=order[0].p;state.b=order.at(-1).p;
  }
}
function home(t){
  const p=t.players,choose=k=>p.find(u=>u.p===state[k])?.name;
  const sort={sum:u=>u.sum,rate:u=>u.rate,league:u=>u.avg('L'),cup:u=>u.avg('C'),ucl:u=>u.avg('U'),
    gap:u=>diff(u.avg('U'),u.avg('L')),load:u=>pre(u,'LCUI')};
  const ordered=by(p,sort[state.order]);
  const select=sel('order','排序依据',entries({sum:'累计分钟',rate:'联赛首发率',league:'联赛场均',cup:'国内杯场均',ucl:'欧冠场均',gap:'欧冠 − 联赛',load:'赛前负荷'}));
  const jump=`<a class="primary" style="padding:8px 15px;border-radius:5px" href="#compare">比较两人 →</a>`;
  return title(seasonTitle(t),select)+
    metrics([['正式比赛',t.gs.length],['一线队球员',p.length],['国内杯赛',t.cupCount],['欧冠',t.uclCount],['六场有效人数',fmt(t.depth)]])+
    panel('球员用量','点姓名查看逐场记录和单场征召。用 A 和 B 选择对比对象。各赛事列为场均分钟，含已核实的零分钟。赛前列为历场开赛前的平均负荷。',
      `<div class="line"><b>A　${esc(choose('a'))}　　B　${esc(choose('b'))}</b>${jump}</div>`+
      table(['球员','比较','联赛角色','联赛首发率','总分钟','联赛','国内杯','欧冠','其他国际','欧冠 − 联赛','赛前 '+state.w+' 天','零分钟','明确 / 推定缺席'],
        ordered.map(u=>[person(u),['a','b'].map(k=>button('pick'+k,u.p,k.toUpperCase(),state[k]===u.p)).join(' '),roles[u.group],pct(u.rate==null?null:100*u.rate),'<b>'+u.sum+'</b>',...['L','C','U','I'].map(k=>fmt(u.avg(k))),tdDelta(diff(u.avg('U'),u.avg('L'))),fmt(pre(u,'LCUI')),u.omitted,u.forced+' / '+u.inferred])))+
    note('角色只用所选时段的联赛记录。首发率剔除明确客观缺席。破折号代表无可用场次。');
}

function contrast(t,a,b){
  const kOrder='LCUI';
  const codes=[...new Set(t.gs.slice().sort((g,r)=>kOrder.indexOf(g.k)-kOrder.indexOf(r.k)).map(g=>g.code))];
  const rows=codes.map(c=>{
    const g=t.gs.find(g=>g.code===c);
    return {name:g.name,tag:{L:'联赛',C:'国内杯赛',U:'欧冠',I:'其他国际'}[g.k],
      vals:[a,b].map(u=>u.used.filter(r=>r.g.code===c))};
  });
  const max=Math.max(90,...rows.flatMap(row=>row.vals.map(v=>mean(v.map(r=>r.y)))));
  let s=key(15,22,teal,a.name)+key(330,22,blue,b.name)+txt(1065,22,'场均分钟   /   首发数 · 场数',14,gray,'end');
  rows.forEach((row,i)=>{
    const y=52+i*76;
    s+=ln(12,y-10,1066,y-10)+txt(16,y+15,row.name,16,ink,'start',true)+txt(16,y+39,row.tag,13,gray);
    row.vals.forEach((v,j)=>{
      const m=mean(v.map(r=>r.y)),cy=y+3+j*24,c=j?blue:teal;
      s+=rect(286,cy,570,14,'#f1f4f3');
      if(m!=null)s+=rect(286,cy,570*m/max,14,c);
      s+=txt(937,cy+13,fmt(m),17,c,'end',true)+txt(1058,cy+13,v.length?v.filter(r=>r.start).length+' / '+v.length:'—',15,gray,'end');
    });
  });
  return svg('contrast',52+rows.length*76,s,'分赛事场均分钟与首发场次');
}
function timeline(t,a,b){
  const n=t.gs.length,step=982/n,x=i=>66+(i+.5)*step;
  const rows=[a,b].map(u=>new Map(u.used.map(r=>[r.g.i,r])));
  const top=Math.max(90,...[...a.used,...b.used].map(r=>r.y));
  const high=Math.max(90,...[...a.used,...b.used].map(r=>r.pre[state.w].total));
  const scale=90*Math.ceil(high/90);
  let s=key(12,20,teal,a.name)+key(305,20,blue,b.name)+key(687,20,'#e4e4fb','欧冠')+key(791,20,'#f8e3cc','国内杯赛')+key(929,20,'#cae7df','其他国际');
  s+=txt(12,57,'赛前 '+state.w+' 天累计分钟',15,ink,'start',true)+txt(12,247,'本场分钟',15,ink,'start',true);
  let month='';
  t.gs.forEach((g,i)=>{
    const c={U:'#ededff',C:'#fbecd9',I:'#dff1eb'}[g.k];
    if(c)s+=rect(x(i)-step*.47,77,step*.94,121,c)+rect(x(i)-step*.47,267,step*.94,115,c);
    if(month!==g.date.slice(0,7)){
      month=g.date.slice(0,7);s+=txt(x(i),405,month.slice(5)+' 月',13,gray,'middle');
    }
  });
  for(const [base,max,h] of [[198,scale,121],[382,top,115]])for(const f of [0,.5,1]){
    s+=ln(66,base-h*f,1048,base-h*f)+txt(53,base-h*f+5,fmt(f*max,0),13,gray,'end');
  }
  rows.forEach((rs,j)=>{
    const c=j?blue:teal;let prev;
    t.gs.forEach((g,i)=>{
      const r=rs.get(g.i);
      if(!r){prev=null;return;}
      const y=198-121*r.pre[state.w].total/scale,w=Math.min(12,.37*step);
      if(prev)s+=ln(prev[0],prev[1],x(i),y,c,2);
      s+=dot(x(i),y,c,3.5)+rect(x(i)+(j?.06:-1.06)*w,382-115*r.y/top,w,115*r.y/top,c);
      if(r.y===0)s+=dot(x(i)+(j?.56:-.56)*w,382,c,2.6);
      prev=[x(i),y];
    });
  });
  t.gs.forEach((g,i)=>{
    const tip=g.date+'   '+g.name+'\n'+g.home+'  '+g.score+'  '+g.away+'\n'+rows.map((rs,j)=>{
      const r=rs.get(g.i),z=r?.pre[state.w];return [a,b][j].name+'  '+(r?'赛前 '+z.total+'（国家队 '+z.national+'） · 本场 '+r.y:'—');
    }).join('\n');
    s+=rect(x(i)-step/2,76,step,310,'transparent',hint(tip));
  });
  return svg('seasonline',416,s,'逐场赛前历史与本场分钟');
}
function triples(t,a,b){
  const cases=t.gs.filter(g=>[a,b].some(u=>u.pairs.some(v=>v.date===g.date&&v.k===g.k)));
  if(!cases.length)return note('当前时段与筛选条件下没有可用的三场组合。');
  const m=Math.max(90,...cases.flatMap(g=>{
    const i=t.full.indexOf(g);
    return [a,b].flatMap(u=>t.full.slice(i-1,i+2).map(x=>x.rows.get(u.p)?.y??0));
  }));
  let s=txt(14,24,'中间一场',14,gray)+txt(265,24,'球员',14,gray);
  [577,716,855,1032].forEach((x,i)=>s+=txt(x,24,['前一轮联赛','中间场','后一轮联赛','较两侧均值'][i],14,gray,'middle'));
  cases.forEach((g,i)=>{
    const y=63+92*i,mid=t.full.indexOf(g);
    s+=ln(12,y-23,1062,y-23)+txt(14,y+8,g.name,15,ink,'start',true)+txt(14,y+33,g.date,14,gray);
    [a,b].forEach((u,j)=>{
      const v=u.pairs.find(v=>v.date===g.date&&v.k===g.k),c=j?blue:teal,cy=y+41*j;
      s+=txt(265,cy+6,u.name,15,c,'start',true);
      if(!v){s+=txt(716,cy+6,'无可用配对',14,gray,'middle');return;}
      [v.before,v.middle,v.after].forEach((n,k)=>{
        const r=t.full[mid-1+k].rows.get(u.p),x=577+139*k;
        s+=rect(x-42,cy+4,84,5,'#e9eeed')+rect(x-42,cy+4,84*n/m,5,c)
          +txt(x,cy-1,n===0?'0 · '+(r.status==='NOT_IN_MATCHDAY_SQUAD'?'原因待核':statuses[r.status]||'缺席'):n,14,n===0?gray:ink,'middle');
      });
      s+=txt(1032,cy+3,signed(v.change),16,c,'middle',true);
    });
  });
  return svg('triples',44+92*cases.length,s,'双人三场组合的分钟对照');
}
function compare(t){
  const people=t.players.map(u=>[u.p,u.name]);
  const [a,b]=[state.a,state.b].map(p=>t.players.find(u=>u.p===p));
  if(t.players.length<2)return note('当前时段不足两人。');
  const summary=u=>[person(u),roles[u.group],fmt(u.avg('L')),fmt(u.avg('C')),fmt(u.avg('U')),tdDelta(diff(u.avg('U'),u.avg('L'))),fmt(pre(u,'LC')),fmt(pre(u,'UI'))];
  return title('双人对比',seasonTitle(t))+
    '<div class="choices">'+sel('a','球员 A',people)+sel('b','球员 B',people)+windowSel()+'</div>'+
    panel('两人在什么赛事出场？','横条共用同一刻度。右列显示首发次数及纳入统计的比赛数。',contrast(t,a,b)+
      table(['球员','联赛角色','联赛场均','国内杯场均','欧冠场均','欧冠 − 联赛','国内赛前 '+state.w+' 天','国际赛前 '+state.w+' 天'],[summary(a),summary(b)]))+
    panel('赛前踢了多久，这场又踢了多久？','每列代表一场俱乐部比赛。折线只累计赛前分钟，柱状图显示本场用量。零分钟标点，空白为未纳入。悬停或点按查看数值。',timeline(t,a,b))+
    panel('夹在两场联赛中间，两个人怎么用？',triplet+' 每格标注本场分钟。',triples(t,a,b));
}
const statuses={STARTER:'首发',SUBSTITUTE_USED:'替补出场',UNUSED_SUBSTITUTE:'替补未上',NOT_IN_MATCHDAY_SQUAD:'未入名单 · 原因待核',
  INJURY:'伤病',ILLNESS:'疾病',MEDICAL:'医疗',FITNESS:'身体状态',INJURY_INFERRED:'推定伤病',SUSPENSION:'停赛',
  INELIGIBLE:'无资格',NOT_REGISTERED:'未注册',INTERNATIONAL_DUTY:'国家队',REST:'休息',PERSONAL:'个人原因',
  DEVELOPMENT_SQUAD:'梯队',TACTICAL:'战术',TOURNAMENT_OMISSION:'赛事未入选',TRAINING_CAMP:'集训'};
function raw(t,u){
  return title(esc(u.name),'<button data-back="1">← 返回上页</button>')+
    note(seasonTitle(t)+' · 一线队统计范围内比赛，保留零分钟、伤停与未明原因。')+
    metrics([['总分钟',u.sum],['首发',u.start],['明确缺席',u.forced],['推定伤病',u.inferred],['原因待核',u.open]])+
    panel('逐场记录','右侧为赛前各窗口总分钟，括号内为其中国家队分钟。',table(['日期','赛事','对阵','一线队归属','出场状态','分钟','赛前 7 天','赛前 14 天','赛前 28 天'],u.rows.map(r=>{
      const g=r.g;return [g.date,esc(g.name),esc([g.home,g.score,g.away].join('  ')),r.callup?'单场征召':'一线队',esc(statuses[r.status]||r.status),r.y??'—',
        ...[7,14,28].map(w=>r.pre[w].total+' ('+r.pre[w].national+')'+(r.pre[w].missing?' *':!r.pre[w].n?' †':''))];
    })))+note('* 表示窗口内有分钟未核实的记录。† 表示窗口内没有已知记录。');
}

const lossTypes=[['played','仍上场，份额减少',teal],['zero','其他零分钟',blue],['forced','明确缺席',red],['inferred','推定伤病','#dc9f45'],['outside','无对应记录','#a5b0b4']];
function losses(t){
  const edges=t[state.scope],n=edges.length;if(!n)return note('这一组没有可用的相邻比赛。');
  const data=new Map();
  for(const e of edges)for(const {p,size,type} of e.losses){
    if(!data.has(p))data.set(p,{p,sum:0});
    const a=data.get(p);a[type]=(a[type]||0)+size/n;a.sum+=size/n;
  }
  const sorted=by([...data.values()],d=>d.sum),rows=state.show==='all'?sorted:sorted.slice(0,12);
  const scale=650/Math.max(.1,...rows.map(d=>d.sum));
  let s=lossTypes.map(([k,label,c],i)=>key([14,288,516,700,881][i],24,c,label+'  '+fmt(total(sorted.map(d=>d[k]||0)),2))).join('');
  s+=ln(12,44,1066,44)+txt(15,71,'球员',14,gray)+txt(320,71,'相邻比赛减少的分钟份额',14,gray)+txt(1060,71,'百分点',14,gray,'end');
  rows.forEach((d,i)=>{
    const y=100+29*i;
    s+=txt(15,y,M.names[d.p],M.names[d.p].length>27?13:15)+txt(1060,y,fmt(d.sum,2),15,ink,'end',true);
    let x=320;
    for(const [k,label,c] of lossTypes){
      if(!d[k])continue;
      s+=rect(x,y-14,d[k]*scale,17,c,hint(M.names[d.p]+' · '+label+'  '+fmt(d[k],2)+' 个百分点'));
      x+=d[k]*scale;
    }
  });
  return svg('losses',92+rows.length*29,s,'按球员拆分轮换幅度');
}
function playerSwings(t){
  const cells=t.players.map(u=>{
    const c=u.pairs.filter(v=>v.k==='C'),e=u.pairs.filter(v=>v.k==='U');
    return {u,c,e,mid:mean(c.map(x=>x.change))};
  });
  return table(['球员','联赛角色','国内杯 − 两侧联赛','欧冠 − 两侧联赛','联赛场均','国内杯场均','欧冠场均'],by(cells,d=>d.mid).map(({u,c,e})=>[person(u),roles[u.group],summarize(c),summarize(e),...['L','C','U'].map(k=>fmt(u.avg(k)))]));
}
const triplet='取连续三场「联赛、目标赛事、联赛」，两侧各相隔至多 6 天。每名球员用中间一场分钟减去两侧均值，按中间场归期。';
function distribution(t){
  const sums=new Map();
  for(const g of t.gs)for(const [p,r] of g.rows)if(r.y>0)sums.set(p,(sums.get(p)||0)+r.y);
  const sorted=by([...sums],v=>v[1]),head=sorted.slice(0,11);
  if(!sorted.length)return '';
  const minutes=total(sorted.map(v=>v[1])),share=100*total(head.map(v=>v[1]))/minutes;
  const max=Math.ceil(Math.max(90*t.gs.length,sorted[0][1])/250)*250;
  const x=v=>326+v*604/max;
  const n=Math.min(sorted.length,18);
  let s=txt(15,25,'累计分钟前 11 人占全队 '+pct(share),18,ink,'start',true)+
    txt(1060,25,t.gs.length+' 场比赛　·　'+sorted.length+' 人上场',15,gray,'end');
  for(let i=0;i<=5;i++){
    const pos=x(i*max/5);
    s+=txt(pos,57,i*max/5,13,gray,'middle')+ln(pos,68,pos,69+n*29);
  }
  s+=txt(1060,57,'分钟',14,gray,'end');
  sorted.slice(0,n).forEach(([p,v],i)=>{
    const y=89+29*i,c=i<11?teal:blue;
    s+=txt(35,y,i+1,13,gray,'end')+txt(52,y,M.names[p],15,ink)+rect(326,y-13,x(v)-326,16,c,hint(M.names[p]+'  '+pct(100*v/minutes)))+
      txt(1060,y,v,15,c,'end',true);
  });
  return svg('distribution',86+n*29,s,'球员累计分钟分布');
}
function club(t){
  const slots={noCup:'两场均非国内杯赛',cupEdges:'至少一场国内杯赛',edges:'全部相邻比赛'};
  const e=t[state.scope];
  return title(seasonTitle(t))+
    metrics([['全部相邻场次',pct(t.allR)],['均非国内杯赛',pct(t.noR)],['涉及国内杯赛',pct(t.cupR)],['六场有效人数',fmt(t.depth)]])+
    panel('出场时间集中在谁身上？','按所选时段累计分钟排序，列出前 18 人。前 11 人用绿色标出，按实际分钟排名，含临时上场球员。',distribution(t))+
    '<div class="controls">'+sel('scope','比赛范围',entries(slots))+sel('show','列出球员',[['all','全部有贡献者'],['top','前 12 人']])+'</div>'+
    panel('谁的出场份额降了？　'+pct(mean(e.map(x=>x.r))),e.length+' 对相邻比赛。把每次减少的份额按球员和下一场状态分解，再除以总对数。图例是全队各项贡献，单位为百分点。',losses(t)+note('其他零分钟包含未用替补、原因未明等。份额变化同时包含门将轮替和被迫缺席，无法单独证明主动轮休。'))+
    panel('同一球员在联赛之间多踢了多少？',triplet+' 单位为分钟，× 后为三场组合数。',playerSwings(t));
}
function clubPlot(ts){
  const sorted=by(ts,t=>t.noR);
  const max=100; // Keep the axis stable as the selected period or teams change.
  const x=r=>250+440*r/max;
  let s=key(13,20,teal,'均非国内杯赛')+key(245,20,red,'涉及国内杯赛')+txt(1061,20,'轮换幅度（%）与六场有效人数',14,gray,'end');
  s+=txt(14,57,'球队',14,gray)+txt(765,57,'非杯',14,teal,'end')+txt(824,57,'涉杯',14,red,'end')+txt(887,57,'全部',14,gray,'end')+txt(943,57,'人数',14,gray,'end')+txt(1064,57,'对数 · 非 / 涉',14,gray,'end');
  for(let i=0;i<=max;i+=10)s+=txt(x(i),57,i,13,gray,'middle')+ln(x(i),69,x(i),69+sorted.length*43);
  sorted.forEach((t,i)=>{
    const y=94+i*43;
    s+=txt(14,y+5,clubNames[t.club],16,ink,'start',true);
    if(t.noR==null&&t.cupR==null)s+=txt(470,y+5,'无相邻比赛',13,gray,'middle');
    if(t.noR!=null&&t.cupR!=null)s+=ln(x(t.noR),y,x(t.cupR),y,'#acbcbf',2.7);
    for(const [r,c,n,col] of [[t.noR,teal,t.noCup.length,765],[t.cupR,red,t.cupEdges.length,824]]){
      if(r!=null)s+=dot(x(r),y,c,6,hint(clubNames[t.club]+'  '+fmt(r)+'% · '+n+' 对'));
      s+=txt(col,y+5,fmt(r),16,c,'end',true);
    }
    s+=txt(887,y+5,fmt(t.allR),15,gray,'end')+txt(943,y+5,fmt(t.depth),16,ink,'end',true)+txt(1064,y+5,t.noCup.length+' / '+t.cupEdges.length,14,gray,'end');
  });
  return svg('clubs',85+sorted.length*43,s,'各队相邻比赛轮换幅度与有效人数');
}
function selected(h){
  const s=state.season;
  const ts=clubs.filter(c=>state.many.has(c)).map(c=>team(c,s,h,state.mode));
  return {s,h,ts,gs:ts.flatMap(t=>t.gs),players:ts.flatMap(t=>t.players)};
}
function pressure(groups){
  const val=(players,k,role)=>players.flatMap(u=>u.pairs.filter(v=>v.k===k&&(v.role===role||role==='all')));
  const list=state.role==='split'?['core','regular','reserve']:[state.role];
  const lines=list.flatMap(role=>groups.map(p=>({...p,role,c:val(p.players,'C',role),u:val(p.players,'U',role)})));
  const width=330,range=Math.max(40,...lines.flatMap(({c,u})=>[c,u].map(a=>Math.ceil(Math.abs(mean(a.map(v=>v.change)))/10)*10)));
  let s=txt(14,26,'角色与半程',14,gray)+txt(158,26,'场数',14,gray,'middle');
  [270,702].forEach((x,j)=>{
    s+=txt(x+width/2,26,j?'欧冠 − 联赛均值':'国内杯赛 − 联赛均值',16,j?blue:teal,'middle',true);
    [-1,0,1].forEach(n=>{
      const a=x+width/2*(1+n);
      s+=txt(a,53,n*range,13,gray,'middle')+ln(a,62,a,62+lines.length*61,n?line:'#738a8d');
    });
    s+=txt(x-20,52,'比赛',13,gray,'end');
  });
  lines.forEach(({role,h,gs,c,u},i)=>{
    const y=87+i*61;
    if(i&&role!==lines[i-1].role)s+=ln(14,y-29,1060,y-29);
    s+=txt(14,y+6,(roles[role]||'全员')+(h===1?'　上':'　下'),16,ink,'start',true)+txt(158,y+6,gs.length,15,gray,'middle');
    [c,u].forEach((a,j)=>{
      const x=j?702:270,color=j?blue:teal,v=mean(a.map(x=>x.change)),z=x+width/2,b=z+width*v/(range*2);
      s+=txt(x-20,y+6,gs.filter(g=>g.k===(j?'U':'C')).length,15,color,'end',true);
      if(v==null){s+=txt(z+10,y+5,'—',14,gray);return;}
      s+=rect(Math.min(z,b),y-9,Math.abs(z-b),18,color)+dot(b,y,color,3);
      const end=v>0?z-10:z+10,side=v>0?'end':'start';
      s+=txt(end,y+3,signed(v)+' 分',16,color,side,true)+txt(end,y+21,a.length+' 人次',12,gray,side);
    });
  });
  return svg('pressure',72+lines.length*61,s,'各半程目标赛事与两侧联赛分钟差');
}

function scatter(g){
  const gap=state.axis==='gap',base=state.dom;
  const people=g.players.filter(u=>state.filter==='all'||u.group===state.filter);
  const points=people.map(u=>{
    const x=gap?diff(pre(u,'UI'),pre(u,base)):pre(u,'LCUI');
    const y=gap?diff(u.avg('UI'),u.avg(base)):u.avg('LCUI');
    return {u,x,y};
  }).filter(z=>z.x!==null&&z.y!==null);
  const right=Math.ceil(Math.max(90,...points.map(v=>Math.abs(v.x)))/30)*30;
  const high=Math.ceil(Math.max(90,...points.map(v=>Math.abs(v.y)))/15)*15;
  const left=60,top=78,w=696,H=389;
  const X=x=>left+w*(gap?(x/right+1)/2:x/right),Y=y=>top+H*(gap?(1-y/high)/2:1-y/high);
  let s=txt(13,26,when(),18,ink,'start',true)+txt(304,26,gap?'国际俱乐部赛事 − 国内参照':'所有俱乐部比赛',16,gray);
  s+=txt(14,59,gap?'纵轴　场均分钟差':'纵轴　本场平均分钟',14,gray)+txt(756,59,'横轴　赛前 '+state.w+' 天'+(gap?'分钟差':'平均分钟'),14,gray,'end');
  for(let i=0;i<=6;i++){
    const f=gap?(i-3)/3:i/6,x=X(f*right),y=Y(f*high);
    s+=ln(x,top,x,top+H,f===0?'#839695':line)+txt(x,top+H+23,Number((f*right).toFixed(1)),13,gray,'middle');
    s+=ln(left,y,left+w,y,f===0?'#839695':line)+txt(left-10,y+4,Number((f*high).toFixed(1)),13,gray,'end');
  }
  for(const {x,y,u} of points){
    const tip=clubNames[u.club]+' · '+u.name+'　'+roles[u.group]+'\n赛前 '+state.w+' 天'+(gap?'差 ':' ')+fmt(x)+' 分　场均'+(gap?'差 ':' ')+fmt(y)+' 分\n'+
      (gap?'国际 '+u.section('UI').length+' 场　国内 '+u.section(base).length+' 场':'共 '+u.used.length+' 场')+' · 点击查看明细';
    const attrs='fill-opacity=".66" stroke="white" stroke-width=".8" data-person="'+esc(u.p)+'" data-clubref="'+esc(u.club)+'" data-year="'+g.s+'" data-half="'+g.h+'" '+hint(tip);
    s+=dot(X(x),Y(y),colors[u.group],5.6,attrs);
  }
  s+=txt(800,93,'图中球员',16,ink,'start',true)+txt(1063,93,points.length+' / '+people.length+' 人',16,ink,'end',true);
  s+=txt(800,134,'联赛角色',14,gray)+txt(930,134,'人数',14,gray,'end')+txt(999,134,'横轴均值',13,gray,'end')+txt(1068,134,'纵轴均值',13,gray,'end');
  entries(roles).forEach(([k,label],i)=>{
    const a=points.filter(z=>z.u.group===k),y=178+51*i;
    s+=ln(800,y-27,1066,y-27)+key(800,y,colors[k],label)+txt(930,y,a.length,15,ink,'end');
    s+=txt(999,y,fmt(mean(a.map(z=>z.x))),15,ink,'end')+txt(1068,y,fmt(mean(a.map(z=>z.y))),15,ink,'end');
  });
  if(!gap){
    const f=M.associations(people,state.w);
    s+=ln(800,358,1066,358)+txt(800,388,'球员间相关系数',15,gray)+txt(1065,388,fmt(f.between.r,2),17,teal,'end',true);
    s+=txt(800,422,'球员内相关系数',15,gray)+txt(1065,422,fmt(f.within.r,2),17,teal,'end',true);
  }else{
    s+=txt(800,390,'向右　国际赛前踢得更多',15,gray)+txt(800,422,'向上　国际赛场均时间更长',15,gray);
  }
  return svg('scatter',506,s,'所选时段的球员负荷与出场时间');
}
function pairedResults(groups){
  const rows=M.tests(groups);
  if(!rows.length)return '';
  return '<details><summary>查看上、下半程差异的统计检验</summary>'+
    note('仅用本赛季两个半程都有同类配对的球队。计算同队下半程减上半程的变化，再将各队等权平均。上图按球员人次平均，两种口径有别。')+
    table(['目标赛事','赛前角色','球队数','变化 / 分钟','双侧 p','Holm 校正 p'],rows.map(r=>[
      r.k==='C'?'国内杯赛':'欧冠',roles[r.role],r.n,tdDelta(r.delta),fmt(r.p,4),fmt(r.holm,4)]))+
    note('以球队为单位穷举符号翻转，要求零假设下各队差异独立且符号对称。仅对这里的六项比较做校正。跨队交锋和反复筛选会削弱解释力，按探索结果阅读。')+'</details>';
}
function loadTable(groups){
  return '<h2>球员之间的差异，有多少在同一个人身上也能看见？</h2>'+
    note('球员间取上图各点。球员内先把每场的赛前与本场分钟分别减去本人在该队所选时段的平均值，再合并计算。r 是相关系数，后两列是赛前多踢 90 分钟对应的本场分钟差。')+
    table(['赛季与半程','球员数','人场数','球员间 r','球员内 r','球员间 / 分','球员内 / 分'],groups.map(g=>{
      const {between:b,within:w}=M.associations(g.players.filter(u=>state.filter==='all'||state.filter===u.group),state.w);
      return [when(),b.n,w.n,fmt(b.r,2),fmt(w.r,2),tdDelta(b.slope),tdDelta(w.slope)];
    }))+note('全部俱乐部赛事合并。此处保留赛程密度、身份变化与伤停影响，仅描述线性关联。筛选明确缺席或推定伤病可以检查结果对零分钟的敏感性。');
}
function multi(){
  const group=selected(state.h),ts=group.ts;
  const groups=state.h?[group]:[selected(1),selected(2)].filter(g=>g.gs.length);
  return title('多队同图　'+when(),'<button data-many="all">全选</button><button data-many="single">只看当前球队</button>')+
    '<div class="controls">'+clubs.map(c=>button('toggle',c,clubNames[c],state.many.has(c))).join('')+'</div>'+
    panel('换得多，还是用的人多？',
      '按两场都不涉及国内杯赛的轮换幅度排序。“非杯”指均非国内杯赛，“涉杯”指至少一场为国内杯赛。六场有效人数越多，分钟分配越分散。',clubPlot(ts))+
    panel((groups.length>1?'上、下半程的杯赛用人有何变化？':'哪些人在杯赛多踢了？')+'　'+when(),
      triplet+' 角色取三场开始前本赛季最近至多 10 场联赛，至少 6 场。每人每组三场计一次。总场数和赛事场数按球队计算，供各角色共同参照。',
      sel('role','赛前联赛角色',entries({split:'三个首发层级',...roles,all:'全部球员'}))+pressure(groups)+pairedResults(groups))+
    panel('赛前负荷与出场用量',state.axis==='gap'?
      '只画两类比赛都有记录的球员。切到全部场次可查看仅有单类赛事记录的球员。':
      '每个点取一名球员在该队所选时段的两项均值。零分钟照计，点有重叠。可按角色和球队筛选。',
      '<div class="controls">'+sel('axis','统计量',[['gap','国际 − 国内'],['level','全部场次均值']])+
      (state.axis==='gap'?sel('dom','国内参照',[['LC','联赛 + 国内杯赛'],['L','只看联赛']]):'')+windowSel()+
      sel('filter','本期联赛角色',entries({all:'全部球员',...roles}))+'</div>'+scatter(group)+
      note('负荷仅用赛前窗口内已知的俱乐部与国家队分钟。点击球员点进入所选时段记录，浏览器返回键可回到原图。')+(state.axis==='level'?loadTable([group]):''));
}
function render(){
  const [page,clubId,y,h,id]=location.hash.slice(1).split('/').map(v=>decodeURIComponent(v));
  const tab=page==='raw'?'raw':Object.hasOwn(tabs,page)?page:'home';
  $('nav').innerHTML=entries(tabs).map(([k,v])=>`<a class="${k===tab?'active':''}" href="#${k}">${v}</a>`).join('');
  $('tip').hidden=true;
  if(tab==='raw'){
    const t=team(clubId,+y,+h),u=t.players.find(v=>v.p===id);
    $('filters').innerHTML='';
    $('body').innerHTML=u?raw(t,u):'<a href="#home">回到球队</a>';
    return;
  }
  const s=state;
  const hs=[[1,'上半程'],[2,'下半程']].filter(([h])=>M.games.some(g=>g.season===s.season&&g.h===h));
  if(hs.length===2)hs.unshift([0,s.season===seasons[0]?'赛季至今':'整个赛季']);
  if(!hs.some(([h])=>h===s.h))s.h=hs[0][0];
  $('filters').innerHTML=(tab==='multi'?'':sel('club','俱乐部',clubs.map(c=>[c,clubNames[c]])))+
    sel('season','赛季',seasons.map(y=>[y,yr(y)]))+sel('h','时段',hs)+
    sel('mode','球员场均与配对',[['all','计入全部零分钟'],['direct','剔除明确客观缺席'],['strict','再剔除推定伤病']])+(tab==='home'?windowSel():'');
  const t=team(s.club,s.season,s.h,s.mode);
  prepare(t);
  $('body').innerHTML=tab==='multi'?multi():!t.players.length?note('所选时段暂无数据。'):{home,compare,club}[tab](t);
}
function setChoice(k,v){
  if(k==='a'||k==='b'){
    const other=k==='a'?'b':'a';
    if(v===state[other])state[other]=state[k];
  }
  state[k]=v;
}
function refresh(){
  const top=window.scrollY;
  render();
  if(window.scrollY!==top)window.scrollTo(0,top);
}
$('stamp').textContent='G'+input.generation+'　'+input.asOf;
$('version').textContent='离线快照 · G'+input.generation+' · '+input.asOf+' · SHA-256 '+input.digest;
document.addEventListener('change',e=>{
  if(!e.target.matches('select'))return;
  const k=e.target.id;
  setChoice(k,['h','season','w'].includes(k)?+e.target.value:e.target.value);refresh();
  $(k)?.focus({preventScroll:true});
});
let fromPage=false,previousY=0;
document.addEventListener('click',e=>{
  const node=e.target.closest('[data-person],button');if(!node)return;
  const d=node.dataset;
  if(d.person){
    previousY=window.scrollY;fromPage=true;
    location.hash='raw/'+[d.clubref,d.year,d.half,d.person].map(encodeURIComponent).join('/');return;
  }
  if(d.back){if(fromPage)history.back();else location.hash='home';return;}
  if(d.picka||d.pickb)setChoice(d.picka?'a':'b',d.picka||d.pickb);
  if(d.many)state.many=new Set(d.many==='all'?clubs:[state.club]);
  if(d.toggle){
    const a=state.many;
    if(!a.has(d.toggle))a.add(d.toggle);else if(a.size>1)a.delete(d.toggle);
  }
  refresh();
});
document.addEventListener('pointermove',e=>{
  const node=e.target.closest('[data-tip]'),tip=$('tip');
  tip.hidden=!node;if(!node)return;
  tip.textContent=node.dataset.tip;
  tip.style.left=Math.max(5,Math.min(e.clientX+14,innerWidth-tip.offsetWidth-8))+'px';
  tip.style.top=Math.max(5,Math.min(e.clientY+14,innerHeight-tip.offsetHeight-8))+'px';
});
window.addEventListener('scroll',()=>{$('tip').hidden=true;});
window.addEventListener('hashchange',e=>{
  render();
  const back=e.oldURL.includes('#raw/')&&fromPage;
  window.scrollTo(0,back?previousY:0);
});
render();
})();
