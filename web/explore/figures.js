'use strict';
// One period per figure. All charts use the existing date-ordered field projection.
function createAtlas(M, stamp, pairs={}){
  const W=1620,margin=46,step=516,cell=494;
  const ink='#122e3a', muted='#546b77',faint='#dbe3e5',soft='#f2f6f5';
  const teal='#087567',orange='#ce622e',purple='#6356ae',sky='#327bb1',gray='#93a3a8';
  const codes={L:'联赛',C:'国内杯',U:'欧冠',I:'其他国际'};
  const palette={L:teal,C:orange,U:purple,I:sky};
  const {clubNames,total,mean}=M;
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const pct=v=>v==null?'—':v.toFixed(1)+'%';
  const num=v=>v==null?'—':v.toFixed(1);
  const label=(x,y,v,n=17,c=ink,a='start',b=false)=>`<text x="${x}" y="${y}" font-size="${n}" text-anchor="${a}" fill="${c}" font-weight="${b?700:400}">${esc(v)}</text>`;
  const dot=(x,y,r,c)=>`<circle cx="${x}" cy="${y}" r="${r}" fill="${c}"/>`;
  const bar=(x,y,w,h,c,attr='')=>`<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${c}" ${attr}/>`;
  const dash=(x,y,w,c=faint)=>bar(x,y,w,1,c);
  const hint=s=>'data-tip="'+esc(s)+'"';
  const key=(x,y,c,s)=>bar(x,y-13,14,14,c)+label(x+22,y,s,18,ink);
  const period=t=>t.season+'/'+String(t.season+1).slice(-2)+[' 全季',' 上半程',' 下半程'][t.h];
  const match=g=>g.date+'  '+g.name+'  '+g.home+' '+g.score+' '+g.away;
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
  function meta(t,x,y){
    return bar(x,y,cell,2,ink)+label(x,y+38,clubNames[t.club],24,ink,'start',true)+
      label(x+cell,y+37,t.gs.length+' 场',18,muted,'end');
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

  const line=(x,y,a,b,color=faint,size=1,pattern='')=>
    '<line x1="'+x+'" y1="'+y+'" x2="'+a+'" y2="'+b+'" stroke="'+color+'" stroke-width="'+size+'" stroke-dasharray="'+pattern+'"/>';
  const changed=e=>[...e.b.rows].filter(([id,r])=>r.start&&!e.a.rows.get(id)?.start).length;
  const roleLabel={core:'常规主力',regular:'轮换首发',reserve:'低首发',sample:'样本不足'};
  function pairing(t){
    const q=pairs[t.club+'/'+t.season];
    if(!q)return null;
    const players=q.ids.map(id=>t.field.players.find(u=>u.p===id));
    return players.every(Boolean)?{players,role:q.role}:null;
  }
  function summary(t){
    // Keep the population consistent on both axes. Removing cups never joins a gap.
    const gs=t.gs.filter(g=>g.out&&g.k!=='C');
    const {head}=shares({gs});
    const edges=t.field.noCup;
    return {t,name:clubNames[t.club],games:gs.length,n:edges.length,x:head==null?null:100-head,
      y:mean(edges.map(changed)),minutes:mean(edges.map(e=>e.r))};
  }
  const round=(v,step,fn)=>fn(v/step)*step;
  function bounds(vals,lo,hi,step){
    const a=Math.min(lo,...vals),b=Math.max(hi,...vals);
    return [round(a,step,Math.floor),round(b,step,Math.ceil)];
  }
  // Try horizontal labels first, then offset them with a short leader. Never jitter data.
  function marks(points,box,font,limit=Infinity){
    const [x0,y0,x1,y1]=box,pad=font*.44;
    const hit=(a,b)=>a[0]<b[2]&&a[2]>b[0]&&a[1]<b[3]&&a[3]>b[1];
    const used=points.map(p=>[p.x-p.r-2,p.y-p.r-2,p.x+p.r+2,p.y+p.r+2]);
    let top='',body='',placed=0;
    for(const p of points){
      const {x,y,r,c,name,tip}=p;
      body='<g '+hint(tip)+' '+(p.attr||'')+'>'+dot(x,y,r+1.5,'#fff')+dot(x,y,r,c)+'</g>'+body;
      if(!name||placed>=limit)continue;
      const width=[...name].reduce((w,ch)=>w+font*(/[MWmw]/.test(ch)?.9:/[ilI. ']/.test(ch)?.31:/[A-Z]/.test(ch)?.74:.57),0);
      const offset=r+pad+4;
      let choice=null;
      for(let a=0;a<8&&!choice;a++){
        const dy=a*(font+3);
        for(const up of a?[-1,1]:[0]){
          for(const dir of [1,-1]){
            const xx=x+offset*dir,yy=y+dy*up;
            const rect=[xx-(dir<0?width:0)-3,yy-font*.64,xx+(dir>0?width:0)+3,yy+font*.62];
            if(rect[0]<x0||rect[2]>x1||rect[1]<y0||rect[3]>y1||used.some(b=>hit(rect,b)))continue;
            choice={xx,yy,dir};used.push(rect);break;
          }
          if(choice)break;
        }
      }
      if(!choice)continue;
      const {xx,yy,dir}=choice;
      if(yy!==y)top+=line(x,y,xx-3*dir,yy,gray,1.2);
      top+=label(xx,yy+font*.33,name,font,ink,dir>0?'start':'end',true);placed++;
    }
    return body+'<g pointer-events="none">'+top+'</g>';
  }
  function scatter(ts,metric='starts'){
    if(!ts.length||ts.some(t=>t.season!==ts[0].season||t.h!==ts[0].h))throw Error('Choose a single reporting period');
    const all=ts.map(summary).filter(d=>d.x!=null&&d.y!=null);
    const byMinute=metric==='minutes';
    const Y=d=>byMinute?d.minutes:d.y;
    const show=d=>byMinute?pct(d.minutes):d.y.toFixed(2);
    all.sort((a,b)=>Y(b)-Y(a));
    const [xl,xh]=bounds(all.map(d=>d.x),18,42,3);
    const stepY=byMinute?5:.5;
    const [yl,yh]=bounds(all.map(Y),byMinute?15:1.5,byMinute?55:5.5,stepY);
    const x0=112,x1=1054,y0=216,y1=770;
    const X=v=>x0+(x1-x0)*(v-xl)/(xh-xl),P=v=>y1-(y1-y0)*(v-yl)/(yh-yl);
    const yTitle=byMinute?'相邻两场转移的分钟份额':'相邻两场平均更换的外场首发人数';
    let s=label(x0,179,yTitle,21,ink,'start',true);
    for(let k=xl;k<=xh;k+=3)s+=line(X(k),y0,X(k),y1)+label(X(k),y1+33,k+'%',19,muted,'middle');
    for(let k=yl;k<=yh;k+=stepY)s+=line(x0,P(k),x1,P(k))+label(x0-18,P(k)+7,byMinute?k+'%':k.toFixed(1),19,muted,'end');
    s+=label((x0+x1)/2,860,'累计分钟排名第 11 位及以后的球员，合计分到多少时间？',21,ink,'middle',true);
    const points=all.map(d=>({x:X(d.x),y:P(Y(d)),c:teal,r:10,name:d.name,
      attr:'data-team="'+esc(d.t.club)+'" style="cursor:pointer"',
      tip:d.name+'  ·  '+d.games+' 场  /  '+d.n+' 对\n前十以外 '+pct(d.x)+'　首发更换 '+d.y.toFixed(2)+' 人　分钟转移 '+pct(d.minutes)}));
    s+=marks(points,[x0-4,y0-14,x1+11,y1+4],19);
    const x=1110;
    s+=bar(x,157,464,650,soft)+label(x+23,199,'俱乐部',19,muted)+label(x+299,199,'前十外',18,muted,'end')+
      label(x+383,199,byMinute?'转移':'换首发',17,muted,'end')+label(x+444,199,'对数',18,muted,'end');
    all.forEach((d,i)=>{
      const yy=253+i*58;
      s+=dash(x+21,yy-35,423)+label(x+23,yy,d.name,d.name.length>16?18:20,ink,'start',true)+
        label(x+301,yy,pct(d.x),19,muted,'end')+label(x+383,yy,show(d),20,teal,'end',true)+label(x+444,yy,d.n,18,muted,'end');
    });
    s+=label(x+23,767,'每对由赛程中相邻的两场比赛组成。',18,muted);
    if(!all.length)s+=label(570,493,'暂无可比较的相邻比赛',24,muted,'middle');
    const scope='两轴均排除国内杯赛，遇到杯赛断开相邻关系。';
    return sheet(byMinute?'分钟分给了谁，场与场之间变了多少？':'哪些球队常换首发，也让更多人踢上球？',period(ts[0]),
      '每个点代表一支球队。越往右，前十名以外的球员分到的时间越多。越往上，'+(byMinute?'相邻场次的分钟分配变化越大。':'相邻场次的首发变化越多。'),'',
      s,scope+(byMinute?'分钟转移量为两场每名球员分钟占比差的绝对值之和的一半。':'每场有 10 名外场首发。更换人数包含伤停、停赛等原因。'),964);
  }
  function switches(t,x,y,cap){
    const groups=Array.from({length:11},()=>[]);
    const edges=[...t.field.noCup,...t.field.cupEdges];
    for(const e of edges)groups[changed(e)].push(e);
    const left=x+24,dx=(cell-48)/10,bottom=y+203;
    const dy=Math.min(17,131/cap),radius=Math.min(7,dy*.41);
    let s=meta(t,x,y)+dash(x+5,bottom,cell-10);
    groups.forEach((events,i)=>{
      const xx=left+i*dx;
      s+=label(xx,bottom+25,i,17,muted,'middle');
      events.forEach((e,j)=>{
        const yy=bottom-11-j*dy;
        const game=t.gs.find(g=>g.i===e.b.i);
        const prev=t.full.find(g=>g.i===e.a.i);
        s+='<g '+hint((prev?match(prev):e.a.date)+'\n'+match(game)+'\n换了 '+i+' 名外场首发')+'>'+dot(xx,yy,radius,e.cup?orange:teal)+'</g>';
      });
    });
    const summary=a=>a.length?num(mean(a.map(changed)))+' 人  /  '+a.length+' 对':'无样本';
    return s+label(x,y+269,'无国内杯',16,muted)+label(x+84,y+269,summary(t.field.noCup),19,teal,'start',true)+
      label(x+256,y+269,'涉国内杯',16,muted)+label(x+340,y+269,summary(t.field.cupEdges),19,orange,'start',true);
  }
  function peers(t,x,y){
    const q=pairing(t);
    let s=meta(t,x,y);
    if(!q)return s+label(x,y+116,'本期没有经核对的同位置组合',18,muted);
    s+=label(x,y+78,q.role,18,muted);
    const right=[x+289,x+382,x+475];
    const kinds=['L','C','U'];
    const count=k=>t.gs.filter(g=>g.k===k).length;
    kinds.forEach((k,i)=>s+=label(right[i]-26,y+78,codes[k],17,muted,'middle'));
    q.players.forEach((u,j)=>{
      const yy=y+119+87*j,c=[teal,purple][j];
      s+=label(x,yy,u.name,u.name.length>18?18:20,ink,'start',true)+
        label(x,yy+29,roleLabel[u.group]+'   ·   '+u.sum.toLocaleString('en-US')+' 分',16,c,'start',true);
      kinds.forEach((k,i)=>{
        const a=u.rows.filter(r=>r.g.k===k),b=a.filter(r=>r.start).length,n=count(k),xx=right[i]-26;
        s+=label(xx,yy,n?b+' / '+n:'—',19,ink,'middle',true);
        if(n)s+=bar(xx-35,yy+16,70,9,faint)+bar(xx-35,yy+16,70*b/n,9,c)+
          bar(xx-38,yy-19,76,52,'transparent',hint(u.name+' · '+codes[k]+'　'+total(a.map(r=>r.y||0))+' 分钟\n首发 '+b+' 次，球队比赛 '+n+' 场'));
      });
    });
    return s;
  }
  function allocation(t){
    const {list}=shares(t);
    const a=total(list.map(v=>v.L)),b=total(list.map(v=>v.U));
    if(!a||!b)return [];
    return list.filter(d=>d.L||d.U).map(d=>({...d,l:100*d.L/a,u:100*d.U/b}));
  }
  function pitch(t,x,y,size,focus,small){
    const items=allocation(t);
    if(!items.length)return label(x+size/2,y+size/2,'暂无联赛或欧冠分钟',18,muted,'middle');
    const span=Math.max(12,...items.map(d=>Math.ceil(Math.max(d.l,d.u))));
    const X=v=>x+size*v/span,Y=v=>y+size-size*v/span;
    let s='';
    for(const v of [0,span/2,span]){
      s+=line(X(v),y,X(v),y+size)+line(x,Y(v),x+size,Y(v));
      if(!small)s+=label(X(v),y+size+28,v+'%',17,muted,'middle')+label(x-15,Y(v)+6,v+'%',17,muted,'end');
    }
    s+=line(x,Y(0),X(span),y,gray,1.7,'6 5');
    const sorted=items.sort((a,b)=>(+(b.p===focus)- +(a.p===focus))||Math.abs(b.u-b.l)-Math.abs(a.u-a.l));
    const points=sorted.map(d=>({
      x:X(d.l),y:Y(d.u),name:d.name,r:d.p===focus?10:small?4.8:6.8,c:d.p===focus?ink:d.u>d.l?purple:teal,
      tip:d.name+'\n联赛 '+d.L+' 分钟  ·  '+pct(d.l)+'\n欧冠 '+d.U+' 分钟  ·  '+pct(d.u),
      attr:'data-focusid="'+esc(d.p)+'" data-team="'+esc(t.club)+'" style="cursor:pointer"'
    }));
    s+=marks(points,[x-5,y-6,x+size+10,y+size+2],small?14:17,small?0:10);
    if(small){
      const order=items.slice().sort((a,b)=>(b.u-b.l)-(a.u-a.l));
      for(const d of new Set([order[0],order.at(-1)])){
        if(Math.abs(d.u-d.l)<1e-8)continue;
        s+='<circle pointer-events="none" cx="'+X(d.l)+'" cy="'+Y(d.u)+'" r="9" fill="none" stroke="'+(d.u>d.l?purple:teal)+'" stroke-width="2"/>';
      }
      s+=label(x-11,y+4,'12%',13,muted,'end')+label(x+size,y+21,'12%',13,muted,'middle')+label(x,y+21,'0',13,muted,'middle');
    }
    return s;
  }
  function squad(t,x,y){
    let s=meta(t,x,y);
    const arr=allocation(t);
    if(!arr.length)return s+label(x,y+124,'暂无可比分钟',18,muted);
    const a=[...arr].sort((a,b)=>(b.u-b.l)-(a.u-a.l));
    s+=pitch(t,x+41,y+77,212,null,true);
    const v=[['欧冠占比更高',a[0],purple],['联赛占比更高',a.at(-1),teal]];
    v.forEach(([title,d,c],j)=>{
      if(Math.abs(d.u-d.l)<1e-8)return;
      const h=y+104+j*123;
      s+=label(x+278,h,title,17,c)+label(x+278,h+30,d.name,d.name.length>21?14:d.name.length>18?16:18,ink,'start',true)+
        label(x+278,h+59,pct(d.l)+'    /    '+pct(d.u),18,muted);
    });
    return s;
  }
  function grid(ts,kind){
    if(!ts.length||ts.some(t=>t.season!==ts[0].season||!t.h||t.h!==ts[0].h))throw Error('Choose a single half-season');
    if(kind==='scatter'||kind==='minutes')return scatter(ts,kind);
    const cap=Math.max(1,...ts.flatMap(t=>{
      const counts=Array(11).fill(0);
      for(const e of t.field.edges)counts[changed(e)]++;
      return counts;
    }));
    const params={
      rotation:['一场通常换几名首发？','横轴是更换的外场首发人数。一个点代表一对相邻比赛，点越多越常见。',
        key(980,119,teal,'两场都没有国内杯赛')+key(1281,119,orange,'至少一场为国内杯赛'),
        '下方列出每类比赛平均更换的人数和比赛对数。一次大轮换后恢复原阵容，会出现两个点。下半程接续上半程末战。',switches,305],
      players:['同位置的两个人，谁在哪项赛事首发？','每栏为个人首发次数 / 球队比赛数。横条长度表示该球员首发的比例。','',
        '姓名下为联赛角色和全赛事总分钟。角色按扣除明确客观缺席后的联赛首发率划分。位置取常用位置，两人可同时出场。',peers,276],
      roster:['联赛和欧冠，谁分到的时间更多？','每点一人。横轴为联赛分钟占比，纵轴为欧冠分钟占比。虚线表示两项占比相等。',
        key(1020,119,purple,'欧冠占比高')+key(1280,119,teal,'联赛占比高'),
        '两轴均为 0–12%。空心圈标出两个方向上差距最大的球员，右侧依次为联赛 / 欧冠占比。分母为本队该赛事的外场分钟。',squad,346],
      depth:['出场时间集中在谁身上？','每柱代表一人，占本队外场总分钟的比例从高到低排列。竖线标出前 10 人。',
        compLegend(1128,119),
        '六场有效人数取连续六场内个人分钟份额平方和的倒数，再按窗口平均。越高表示更多人分担了出场时间。',depth,270]
    }[kind];
    const [title,sub,legend,foot,draw,rowHeight]=params;
    const y0=157,rows=Math.ceil(ts.length/3);
    const body=ts.map((t,i)=>draw(t,margin+(i%3)*step,y0+Math.floor(i/3)*rowHeight,cap)).join('');
    return sheet(title,period(ts[0]),sub,legend,body,foot,y0+rowHeight*rows+69);
  }
  function dossier(t,u){
    if(!u||!t.field.players.includes(u))throw Error('Select one player in this half-season');
    const f=t.field,{head}=shares(t),left=46,right=815;
    const player=u.rows.filter(r=>r.y!=null);
    const nums=[['正式比赛',t.gs.length+' 场'],['全赛事前十人占比',pct(head)],['六场有效人数',num(f.depth)],
      ['不涉国内杯的相邻场次',f.noCup.length+' 对'],['上述场次平均换首发',f.noCup.length?num(mean(f.noCup.map(changed)))+' 人':'—']];
    let s=dash(left,151,W-left*2,ink);
    nums.forEach(([tag,v],i)=>{
      const x=[left,292,618,939,1280][i];
      s+=label(x,190,tag,20,muted)+label(x,237,v,34,ink,'start',true);
    });
    s+=dash(left,269,W-left*2)+label(left,328,'队内用人分布',26,ink,'start',true)+key(354,324,purple,'欧冠占比高')+key(551,324,teal,'联赛占比高')+
      label(114,387,'欧冠分钟占比',19,muted)+pitch(t,114,416,610,u.p,false)+
      label(419,1096,'联赛分钟占比',19,muted,'middle')+bar(768,302,1,829,faint);
    s+=label(right,328,u.name,u.name.length>21?23:30,ink,'start',true)+label(1574,326,roleLabel[u.group]+'   /   联赛首发率 '+pct(u.rate==null?null:100*u.rate),19,muted,'end');
    s+=label(right,392,u.sum.toLocaleString('en-US')+' 分钟',28,teal,'start',true)+
       label(1066,391,'首发 '+u.start+' 场     替补出场 '+player.filter(r=>r.role==='SUBSTITUTE_USED').length+' 场     零分钟 '+u.omitted+' 场',21,ink);
    s+=dash(right,421,759)+label(right,459,'赛事',19,muted)+label(1220,459,'分钟',18,muted,'end')+
       label(1322,459,'首发',18,muted,'end')+label(1432,459,'替补上',18,muted,'end')+label(1566,459,'零分钟',18,muted,'end');
    const kinds=['L','C','U','I'],counts=k=>player.filter(r=>r.g.k===k);
    const ms=k=>total(counts(k).map(r=>r.y)),max=Math.max(...kinds.map(ms),1);
    kinds.forEach((k,i)=>{
      let y=506+i*51;
      const a=counts(k),n=ms(k);
      s+=label(right,y,codes[k],19)+bar(920,y-17,219,18,soft)+bar(920,y-17,n/max*219,18,palette[k]);
      [n,a.filter(r=>r.start).length,a.filter(r=>r.role==='SUBSTITUTE_USED').length,a.filter(r=>r.y===0).length].forEach((v,j)=>{
        s+=label([1220,1322,1432,1566][j],y,a.length?v:'—',20,ink,'end',j===0);
      });
    });
    const inferred=player.filter(r=>r.y===0&&r.inferred).length,forced=player.filter(r=>r.y===0&&r.forced).length;
    s+=label(right,713,'零分钟中，明确客观缺席 '+forced+' 场，推定伤病 '+inferred+' 场，其他 '+(u.omitted-inferred-forced)+' 场。',18,muted)+dash(right,745,759);
    s+=label(right,794,'赛前 14 天踢了多久，这场还会首发吗？',24,ink,'start',true);
    const eligible=player.filter(r=>!r.forced&&!r.inferred),prior=eligible.filter(r=>r.pre[14].n&&!r.pre[14].missing);
    s+=label(right,835,'赛前累计分钟',17,muted)+label(1455,835,'首发 / 场次',17,muted,'end')+label(1566,835,'首发率',17,muted,'end');
    ['不足 90','90 – 179','180 – 269','270 及以上'].forEach((v,i)=>{
      const z=prior.filter(r=>Math.min(3,Math.floor(r.pre[14].total/90))===i),n=z.filter(r=>r.start).length,y=882+i*50;
      s+=label(right,y,v,19,ink)+bar(966,y-17,341,17,soft)+bar(966,y-17,z.length?341*n/z.length:0,17,teal)+
        label(1455,y,z.length?n+' / '+z.length:'—',20,ink,'end')+label(1566,y,z.length?pct(100*n/z.length):'—',19,ink,'end');
    });
    s+=label(right,1084,'剔除明确客观缺席和推定伤病。另有 '+(eligible.length-prior.length)+' 场窗口无记录或分钟缺失。',17,muted)+
       label(right,1120,'赛前计入已知国家队分钟。每档样本量见右侧，少量场次宜逐场核对。',17,muted);
    return sheet(clubNames[t.club]+'   /   队内分工与个人负荷',period(t),
      '左图每点一名球员，虚线表示在两项赛事中分到的时间比例相同。深色点标出所选球员，未在两项赛事出场者不画点。','',s,
      '分钟占比以全队对应赛事的外场分钟为分母。右上联赛首发率剔除明确客观缺席。缺席原因待核的零分钟保留在统计内。',1230);
  }
  return {grid,dossier,shares,changed,summary,pairing,scatter,allocation};
}
