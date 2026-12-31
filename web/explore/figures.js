'use strict';
// One period per figure. All charts use the existing date-ordered field projection.
function createAtlas(M, stamp){
  const W=1620,margin=46,step=516,cell=494;
  const ink='#122e3a', muted='#546b77',faint='#dbe3e5',soft='#f2f6f5';
  const teal='#087567',orange='#ce622e',purple='#6356ae',sky='#327bb1',gray='#93a3a8';
  const codes={L:'联赛',C:'国内杯',U:'欧冠',I:'其他国际'};
  const palette={L:teal,C:orange,U:purple,I:sky};
  const {clubNames,total}=M;
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const pct=v=>v==null?'—':v.toFixed(1)+'%';
  const num=v=>v==null?'—':v.toFixed(1);
  const label=(x,y,v,n=17,c=ink,a='start',b=false)=>`<text x="${x}" y="${y}" font-size="${n}" text-anchor="${a}" fill="${c}" font-weight="${b?700:400}">${esc(v)}</text>`;
  const dot=(x,y,r,c)=>`<circle cx="${x}" cy="${y}" r="${r}" fill="${c}"/>`;
  const bar=(x,y,w,h,c,attr='')=>`<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${c}" ${attr}/>`;
  const dash=(x,y,w,c=faint)=>bar(x,y,w,1,c);
  const hint=s=>'data-tip="'+esc(s)+'"';
  const key=(x,y,c,s)=>bar(x,y-13,14,14,c)+label(x+22,y,s,18,ink);
  const period=t=>t.season+'/'+String(t.season+1).slice(-2)+['',' 上半程',' 下半程'][t.h];
  const match=g=>g.date+'  '+g.name+'  '+g.home+' '+g.score+' '+g.away;
  const formatDate=g=>g.date.slice(5).replace('-','/');
  const dateRange=t=>t.gs.length?formatDate(t.gs[0])+' – '+formatDate(t.gs.at(-1)):'暂无记录';
  const compLegend=(x,y)=>['L','C','U','I'].map((k,i)=>key(x+[0,95,205,300][i],y,palette[k],codes[k])).join('');
  function sheet(title,periodText,sub,legend,body,foot,H){
    return `<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="${esc(title+' · '+periodText)}" viewBox="0 0 ${W} ${H}" font-family="Arial, Hiragino Sans GB, PingFang SC, sans-serif">`+
      bar(0,0,W,H,'#fff')+bar(margin,34,8,39,teal)+label(71,67,title,36,ink,'start',true)+
      label(W-margin,43,'Futograma',25,teal,'end',true)+label(W-margin,76,periodText+'   ·   不含门将',20,muted,'end')+
      label(margin,119,sub,19,muted)+legend+body+
      dash(margin,H-63,W-2*margin)+label(margin,H-27,foot,17,muted)+label(W-margin,H-27,stamp,16,muted,'end')+'</svg>';
  }
  function shares(t){
    const kept=t.gs.filter(g=>g.out), sums=new Map();
    let sum=0;
    for(const g of kept)for(const [p,r] of g.out.rows){
      if(!r.y)continue;
      if(!sums.has(p))sums.set(p,{p,name:M.names[p],n:0,L:0,C:0,U:0,I:0});
      const d=sums.get(p);d.n+=r.y;d[g.k]+=r.y;sum+=r.y;
    }
    const list=[...sums.values()].sort((a,b)=>b.n-a.n||a.name.localeCompare(b.name));
    return {sum,list,head:sum?100*total(list.slice(0,10).map(v=>v.n))/sum:null};
  }
  function rotationBars(t,x,y,w,h,large=false){
    const f=t.field,edges=new Map(f.edges.map(e=>[e.b.i,e]));
    const dx=w/Math.max(1,t.gs.length);
    let s='';
    for(const v of [0,50,100]){
      const yy=y+h*(1-v/100);
      s+=dash(x,yy,w,v?faint:gray)+label(x-9,yy+5,v+(v===100?'%':''),large?16:14,muted,'end');
    }
    t.gs.forEach((g,i)=>{
      const e=edges.get(g.i),left=x+dx*i,center=left+dx/2;
      if(!e)s+=label(center,y+h-4,'–',15,gray,'middle');
      else {
        const b=h*e.r/100;
        s+=bar(left+.12*dx,y+h-b,.76*dx,b,e.cup?orange:teal);
        if(large)s+=label(center,y+h-b-7,Math.round(e.r),15,ink,'middle');
      }
      if(!large&&g.k==='U')s+=dot(center,y+h+9,4.6,purple);
      if(large)s+=label(center,y+h+23,formatDate(g),14,muted,'middle')+
        label(center,y+h+46,{L:'联',C:'杯',U:'欧',I:'际'}[g.k],15,palette[g.k],'middle',true);
      s+=bar(left,y-6,dx,h+12,'transparent',hint(match(g)+(e?'\n上一场 '+e.a.date+'　轮换 '+pct(e.r):'\n无可比较的上场记录')));
    });
    return s;
  }
  function meta(t,x,y){
    return bar(x,y,cell,2,ink)+label(x,y+38,clubNames[t.club],24,ink,'start',true)+
      label(x+cell,y+37,t.gs.length+' 场',18,muted,'end');
  }
  function rotation(t,x,y){
    const f=t.field;
    const val=(v,n)=>n?pct(v)+'  /  '+n+' 对':'无样本';
    return meta(t,x,y)+rotationBars(t,x+49,y+67,cell-52,126)+
      label(x,y+235,'均非国内杯',15,muted)+label(x+84,y+235,val(f.noR,f.noCup.length),18,teal,'start',true)+
      label(x+252,y+235,'涉及国内杯',15,muted)+label(x+340,y+235,val(f.cupR,f.cupEdges.length),18,orange,'start',true);
  }
  function depth(t,x,y){
    const {list,sum,head}=shares(t);
    const X=x+46,Y=y+205,dx=(cell-53)/Math.max(34,list.length),scale=13.2;
    let s=meta(t,x,y);
    for(const v of [0,5,10])s+=dash(X,Y-v*scale,cell-53)+label(X-8,Y-v*scale+5,v+'%',15,muted,'end');
    if(list.length>10)s+=bar(X+10*dx-.65,Y-147,1.3,147,ink);
    list.forEach((u,i)=>{
      let yy=Y;
      for(const k of ['L','C','U','I']){
        const h=scale*100*u[k]/sum;
        if(h>0)s+=bar(X+(i+.1)*dx,yy-h,.8*dx,h,palette[k]);
        yy-=h;
      }
      s+=bar(X+i*dx,Y-144,dx,144,'transparent',hint((i+1)+'. '+u.name+'　'+u.n+' 分钟　'+pct(100*u.n/sum)+'\n'+Object.keys(codes).map(k=>codes[k]+' '+u[k]).join('　')));
    });
    s+=label(x,y+236,'前 10 人',17,muted)+label(x+80,y+236,pct(head),20,ink,'start',true)+
       label(x+205,y+236,'六场有效人数',17,muted)+label(x+324,y+236,num(t.field.depth),20,ink,'start',true)+label(x+cell,y+236,list.length+' 人出场',16,muted,'end');
    return s;
  }

  function players(t,x,y,ceiling){
    let s=meta(t,x,y);
    const dx=(cell-58)/Math.max(1,t.gs.length);
    for(const [i,k] of ['core','regular'].entries()){
      const u=t.field.players.find(p=>p.group===k);
      const cy=y+71+i*128,tag=i?'轮换首发':'常规主力';
      s+=label(x,cy,tag,16,muted)+label(x+89,cy,u?.name||'无符合条件的球员',u?.name.length>22?16:18,ink,'start',true);
      if(!u)continue;
      s+=label(x+cell,cy,'联赛首发 '+Math.round(100*u.rate)+'%',16,muted,'end');
      const base=cy+51,L=x+54;
      s+=dash(L,base,cell-57,gray)+label(L-9,base-13,'赛前',15,muted,'end')+label(L-9,base+26,'本场',15,muted,'end');
      for(const [j,g] of t.gs.entries()){
        const r=g.rows.get(u.p),xx=L+(j+.1)*dx;
        if(!r?.managed||r.y===null)continue;
        const z=r.pre[14],a=38*z.club/ceiling,b=38*z.national/ceiling;
        s+=bar(xx,base-a,.8*dx,a,teal)+bar(xx,base-a-b,.8*dx,b,purple);
        if(r.y>0)s+=bar(xx,base+3,.8*dx,r.y*34/90,orange);
        else if(r.forced||r.inferred)s+=label(xx+.4*dx,base+17,'×',15,ink,'middle',true);
        else s+=bar(xx+.4*dx-2,base+7,4,4,gray);
        s+=bar(xx,base-40,.85*dx,91,'transparent',hint(match(g)+'\n'+u.name+'　赛前 '+z.total+'（国家队 '+z.national+'）\n本场 '+r.y+' 分　'+r.status));
      }
    }
    return s;
  }
  function grid(ts,kind){
    if(!ts.length||ts.some(t=>t.season!==ts[0].season||t.h!==ts[0].h||!t.h))throw Error('Choose a single half-season');
    const ceiling=Math.max(450,90*Math.ceil(Math.max(0,...ts.flatMap(t=>t.field.players.flatMap(u=>u.rows.map(r=>r.pre[14].total))))/90));
    const params={
      rotation:['逐场轮换幅度','每柱是一场比赛相对上一场转移的分钟份额。按比赛顺序从左到右排列。',
        key(956,119,teal,'均非国内杯赛')+key(1141,119,orange,'至少一场为国内杯赛')+dot(1393,113,6,purple)+label(1410,119,'本场为欧冠',18),
        '每队下方列出平均轮换幅度和相邻比赛对数。赛季首战留空，下半程首战接续上半程末战。紫点标记欧冠比赛日。',rotation,270],
      depth:['出场时间集中在谁身上？','每柱代表一人，占本队外场总分钟的比例从高到低排列。竖线标出前 10 人。',
        compLegend(1128,119),
        '六场有效人数取连续六场内个人分钟份额平方和的倒数，再按窗口平均。越高表示更多人分担了出场时间。',depth,270],
      players:['主力与轮换球员的逐场负荷','按比赛顺序排列。向上为赛前 14 天累计分钟，向下为本场出场分钟。',
        key(1042,119,teal,'赛前俱乐部')+key(1238,119,purple,'赛前国家队')+key(1436,119,orange,'本场'),
        '各组选本期总分钟最多者。联赛首发率 ≥ 2/3 为主力，1/4 至不足 2/3 为轮换。× 明确缺席或推定伤病，点为其他零分钟，空白为未纳入。',players,326]
    }[kind];
    const [title,sub,legend,foot,draw,rowHeight]=params;
    const y0=154,rows=Math.ceil(ts.length/3);
    const body=ts.map((t,i)=>draw(t,margin+(i%3)*step,y0+Math.floor(i/3)*rowHeight,ceiling)).join('');
    const extra=kind==='players'?label(margin,y0+rows*rowHeight+2,'上方满高为 '+ceiling+' 分钟，下方按 90 分钟定标。加时按实计入。首发率剔除明确客观缺席，至少 6 场才分组。',17,muted):'';
    return sheet(title,period(ts[0]),sub,legend,body+extra,foot,y0+rowHeight*rows+(extra?92:68));
  }
  function dossier(t,u){
    if(!t.h||!u||!t.field.players.includes(u))throw Error('Select one player in this half-season');
    const f=t.field, {list,sum,head}=shares(t), X=margin;
    const n=Math.max(30,t.gs.length,list.length),Y=641,dy=31,H=Y+n*dy+122;
    let s=dash(X,151,W-X*2,ink);
    const ms=[['正式比赛',t.gs.length+' 场'],['前 10 人分钟占比',pct(head)],['六场有效人数',num(f.depth)],
      ['两场均非国内杯赛',pct(f.noR),f.noCup.length],['至少一场国内杯赛',pct(f.cupR),f.cupEdges.length]];
    ms.forEach(([tag,v,k],i)=>{
      const x=[X,276,603,926,1276][i];
      s+=label(x,188,tag,20,muted)+label(x,231,v,34,i===3?teal:i===4?orange:ink,'start',true);
      if(k)s+=label(x+139,230,k+' 对',18,muted);
    });
    s+=dash(X,260,W-X*2)+label(X,304,'相邻两场的轮换幅度',25,ink,'start',true)+
      key(811,304,teal,'两场均非国内杯赛')+key(1061,304,orange,'至少一场为国内杯赛')+
      label(1574,304,'每柱对应后一场',17,muted,'end');
    s+=rotationBars(t,103,346,1467,125,true);
    s+=dash(X,549,W-X*2,ink)+label(X,592,'个人累计分钟',26,ink,'start',true)+compLegend(284,591)+
       label(770,592,u.name+'  ·  逐场负荷',u.name.length>18?17:u.name.length>12?20:25,ink,'start',true)+key(1155,592,teal,'赛前俱乐部')+key(1320,592,purple,'赛前国家队')+key(1487,592,orange,'本场');
    s+=label(X,630,'球员',17,muted)+label(375,630,'按赛事拆分',17,muted)+label(686,630,'总分钟',17,muted,'end')+
       label(770,630,'日期',17,muted)+label(886,630,'对手',17,muted)+label(1101,630,'赛前 14 天',17,muted)+label(1334,630,'本场',17,muted)+label(1574,630,'状态',17,muted,'end');
    const scale=247/Math.max(3240,...list.map(v=>v.n));
    const cap=Math.max(450,...u.rows.map(r=>r.pre[14].total));
    const states={STARTER:'首发',SUBSTITUTE_USED:'替补',UNUSED_SUBSTITUTE:'未用',NOT_IN_MATCHDAY_SQUAD:'待核',SUSPENSION:'停赛',INJURY:'伤病',
      FITNESS:'身体状态',ILLNESS:'疾病',INJURY_INFERRED:'推定伤病',REST:'轮休记录',TACTICAL:'战术',INELIGIBLE:'无资格',NOT_REGISTERED:'未注册',PERSONAL:'个人原因',MEDICAL:'医疗',TRAINING_CAMP:'集训',INTERNATIONAL_DUTY:'国家队',SEPARATE_TRAINING:'单独训练',TOURNAMENT_OMISSION:'赛事未入选',DEVELOPMENT_SQUAD:'梯队'};
    const side=ln=>ln.length>24?15:17;
    for(const [i,d] of list.entries()){
      const y=Y+dy*i+21;
      if(i===10)s+=dash(X,y-21,650,gray);
      if(d.p===u.p)s+=bar(X-3,y-20,651,28,'#e5f5f1');
      s+=label(X+26,y,i+1,15,muted,'end')+label(X+44,y,d.name,side(d.name),ink,'start',d.p===u.p)+
        label(686,y,d.n.toLocaleString('en-US'),18,ink,'end',true);
      let a=372;
      for(const k of ['L','C','U','I']){
        const sz=d[k]*scale;
        s+=bar(a,y-14,sz,16,palette[k]);a+=sz;
      }
      s+=bar(X,y-21,647,27,'transparent',hint(d.name+'　'+pct(100*d.n/sum)+'\n'+Object.keys(codes).map(k=>codes[k]+' '+d[k]).join('　')));
    }
    const tags={L:'联',C:'杯',U:'欧',I:'际'};
    t.gs.forEach((g,i)=>{
      const r=g.rows.get(u.p),y=Y+i*dy+21,opp=g.home===clubNames[g.club]?g.away:g.home;
      if(i%2===0)s+=bar(764,y-21,816,29,soft);
      s+=label(770,y,formatDate(g),16,muted)+label(842,y,tags[g.k],16,palette[g.k],'start',true)+label(886,y,opp,opp.length>21?13:16,ink);
      if(!r?.managed){s+=label(1574,y,'未纳入',16,muted,'end');return;}
      const z=r.pre[14],w=154/cap;
      s+=bar(1101,y-13,z.club*w,14,teal)+bar(1101+z.club*w,y-13,z.national*w,14,purple)+
        label(1300,y,z.total+(z.missing?'*':z.n?'':'†'),16,ink,'end')+bar(1334,y-13,95*(r.y||0)/120,14,orange)+
        label(1465,y,r.y??'—',17,ink,'end',true)+label(1574,y,states[r.status]||'其他',16,muted,'end')+
        bar(767,y-21,808,29,'transparent',hint(match(g)+'\n赛前俱乐部 '+z.club+'　国家队 '+z.national+'　上次出场距今 '+(r.gap??'—')+' 天'));
    });
    s+=bar(729,580,1,H-685,faint);
    return sheet(clubNames[t.club]+'   /   轮换与出场负荷',period(t),dateRange(t)+'　·　轮换幅度按相邻比赛的个人分钟份额变化计算。右侧两项轮换幅度按是否涉及国内杯赛分别取均值。','',
      s,'左侧为所有出场球员，横线分隔前 10 人。右侧赛前与本场独立计量。† 为无已知记录，* 为分钟有缺失，待核为未入名单且原因不明。',H);
  }
  return {grid,dossier,shares};
}
