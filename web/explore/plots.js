'use strict';
// One set of responsive inline charts, driven by the same projection as the tables.
function createPlots({M,A,esc,attr,pc,num,delta,colors,empty,period}){
  const {clubNames,names}=M;
  const green='#007b64',blue='#5250be',ink='#1b3336',gray='#617476',rule='#dce5e2';
  const svg=(w,h,label,z)=>`<svg xmlns="http://www.w3.org/2000/svg" class="plot" viewBox="0 0 ${w} ${h}" aria-label="${esc(label)}" role="group" font-family="Arial, PingFang SC, sans-serif">${z}</svg>`;
  const text=(x,y,v,c=gray,a='middle',size=12,bold=false)=>`<text x="${x}" y="${y}" style="paint-order:stroke;stroke:white;stroke-width:3px;stroke-linejoin:round" font-size="${size}" fill="${c}" text-anchor="${a}" font-weight="${bold?650:400}">${esc(v)}</text>`;
  const line=(x,y,x1,y1,c=rule,width=1,dash='')=>`<line x1="${x}" y1="${y}" x2="${x1}" y2="${y1}" stroke="${c}" stroke-width="${width}" stroke-dasharray="${dash}"/>`;
  const dot=(x,y,r,c,stroke='white',width=1.5)=>`<circle cx="${x}" cy="${y}" r="${r}" fill="${c}" stroke="${stroke}" stroke-width="${width}"/>`;
  const mark=(attrs,tip,body)=>`<g role="button" tabindex="0" aria-label="${esc(tip)}" data-tip="${esc(tip)}" ${attrs}>${body}</g>`;
  const profile=(t,p)=>attr({act:'person',club:t.club,p,h:t.h});
  const target=t=>attr({act:'club',club:t.club,h:t.h});
  const match=g=>g.date+'  '+g.home+' '+(g.score||'–')+' '+g.away;
  // Keep labels within the frame. Reserve space around dots before placing text.
  function labels(points,left,right,top,bottom,limit=9){
    const boxes=points.map(({x,y})=>[x-7,y-7,x+7,y+7]);
    let out='',count=0;
    for(const p of points){
      if(!p.label||count>=limit)continue;
      const w=Array.from(p.label).reduce((a,c)=>a+(/[MWm\u3000-\u9fff]/.test(c)?11:6.9),3);
      for(const [sx,dy] of [[1,0],[-1,0],[1,-16],[-1,-16],[1,16],[-1,16],[1,32],[-1,32],[1,-32],[-1,-32],[1,48],[-1,-48]]){
        const x=p.x+sx*11,y=p.y+dy,l=sx>0?x:x-w,r=l+w;
        if(l<left||r>right||y-8<top||y+8>bottom||boxes.some(([a,b,c,d])=>l<c&&a<r&&b<y+9&&y-9<d))continue;
        boxes.push([l,y-9,r,y+9]);count++;
        out+=`<g class="plot-label" ${p.attrs}>`+(dy?line(p.x,p.y,x,y,'#9cb0af'):'' )+text(x,y+4,p.label,p.color||ink,sx>0?'start':'end',12,true)+'</g>';
        break;
      }
    }
    return out;
  }
  const tint=id=>colors[M.clubs.indexOf(id)%colors.length];
  function rosterScale(ts){
    const a=ts.flatMap(A.allocation);
    return [Math.max(10,Math.ceil(Math.max(0,...a.map(v=>v.level))/2)*2),Math.max(4,Math.ceil(Math.max(0,...a.map(v=>Math.abs(v.delta)))/2)*2)];
  }
  function roster(t,ids=[],scale=rosterScale([t]),small=false){
    const a=A.allocation(t);
    if(!a.length)return empty('本期没有可同时比较的联赛和欧冠分钟');
    const [max,lim]=scale,w=small?386:476,h=small?284:340,l=37,r=w-22,top=33,bottom=h-48;
    const X=v=>l+v/max*(r-l),Y=v=>top+(lim-v)/(2*lim)*(bottom-top);
    let s=text(l,15,'欧冠占比更高 ↑',blue,'start',12,true)+text(r,15,'欧冠 − 联赛（百分点）',gray,'end',11);
    for(let j=0;j<=4;j++){
      const x=X(max*j/4),d=lim*(1-j/2),y=Y(d);
      s+=line(x,top,x,bottom)+text(x,bottom+18,+(max*j/4).toFixed(1)+'%')+line(l,y,r,y,d?rule:ink,d?1:1.4)+text(l-8,y+4,(d>0?'+':'')+d,gray,'end');
    }
    s+=text(l,h-6,'联赛占比更高 ↓',green,'start',12,true)+text(r,h-6,'两项分钟占比的平均值 →',gray,'end');
    const ps=a.map(v=>({...v,x:X(v.level),y:Y(v.delta),picked:ids.includes(v.p),attrs:profile(t,v.p),
      label:v.name.length>17?v.name.split(' ').slice(-1)[0]:v.name}));
    ps.sort((a,b)=>Number(b.picked)-Number(a.picked)||Math.abs(b.delta)-Math.abs(a.delta));
    const pair=ps.filter(p=>p.picked);
    if(pair.length===2){
      const [a,b]=pair,segment=(c,w)=>line(a.x,a.y,b.x,b.y,c,w);
      s+=mark(attr({act:'duo',club:t.club,a:ids[0],b:ids[1]}),'对比 '+a.name+' 与 '+b.name,segment('transparent',12)+segment(ink,1.6));
    }
    s+=labels(ps,l+1,r,top-6,bottom+3,small?4:8);
    for(const p of ps.reverse()){
      const c=p.delta>0?blue:green;
      s+=mark(p.attrs,p.name+'\n联赛 '+pc(p.l,2)+'  ·  欧冠 '+pc(p.u,2)+'\n差值 '+delta(p.delta)+' 个百分点',
        dot(p.x,p.y,9,'transparent','none')+dot(p.x,p.y,p.picked?6.8:4.6,pair.length&&!p.picked?(p.delta>0?'#aaa9dc':'#76b6a7'):c,p.picked?ink:'white',p.picked?1.8:1.1));
    }
    return svg(w,h,clubNames[t.club]+' 联赛与欧冠分钟占比',s);
  }
  function distribution(t,adjacent=false,small=false,maxStack){
    const rows=adjacent?t.field.edges.map(e=>({...e,n:A.changed(e)})):A.aba(t).filter(r=>!r.cup);
    if(!rows.length)return empty('本期没有符合条件的比赛组合');
    const w=small?374:630,h=small?235:259,base=h-45,dx=(w-52)/11;
    const bins=Array.from({length:11},(_,i)=>rows.filter(d=>d.n===i));
    const step=Math.min(dx*.74,(base-20)/(maxStack||Math.max(...bins.map(b=>b.length))));
    let s=line(19,base,w-19,base,'#a8b8b5')+text(w/2,h-4,adjacent?'两场首发差异人数':'中间一场未首发人数');
    bins.forEach((b,i)=>{
      const x=26+(i+.5)*dx;
      s+=text(x,base+18,i,ink);
      b.forEach((u,j)=>{
        const tip=adjacent?[u.a,u.b].map(g=>match(M.games.find(a=>a.i===g.i))).join('\n'):[u.a,u.b,u.c].map(match).join('\n');
        const z=dot(x,base-step*(j+.6),step*.44,u.cup?'#c78a36':green,'none');
        s+=mark(attr({act:adjacent?'edge':'run',club:t.club,key:u.b.i}),tip+'\n'+(adjacent?'首发相差 ':'中间未首发 ')+i+' 人',z);
      });
    });
    return svg(w,h,clubNames[t.club]+(adjacent?' 相邻两场':' 连续三场'),s);
  }
  function ranks(ts,ref,small=false){
    const w=small?374:610,h=small?235:277,l=39,r=w-24,top=20,bottom=h-42;
    const X=i=>l+(r-l)*i/21,Y=d=>top+(bottom-top)*(1-d/ref.ylim)/2;
    let s='';
    for(const v of [-ref.ylim,-ref.ylim/2,0,ref.ylim/2,ref.ylim]){
      s+=line(l,Y(v),r,Y(v),v?rule:ink)+text(l-8,Y(v)+4,(v>0?'+':'')+v,gray,'end');
    }
    for(const i of [0,4,9,14,19,21])s+=text(X(i),bottom+16,i+1,i===9?green:ink);
    s+=line(X(9),top,X(9),bottom,gray,1,'4 4')+text(w/2,h-3,'累计至第 N 名 · 与基准相差的百分点');
    let marks='';
    for(const t of ts){
      const a=A.rankSeries(t),c=ts.length>1?tint(t.club):green;
      if(!a.length)continue;
      const points=a.map((v,i)=>[X(i),Y(v-ref.mid[i])]);
      s+=`<polyline points="${points.join(' ')}" stroke="${c}" stroke-width="2.4" fill="none"/>`;
      const list=A.shares({gs:t.gs.filter(g=>g.k!=='C')}).list;
      a.forEach((v,i)=>{
        const tip=clubNames[t.club]+' · 前 '+(i+1)+' 名\n累计 '+pc(v)+'  ·  基准 '+pc(ref.mid[i])+'\n'+(list[i]?.name||'已包含全部登场球员');
        marks+=mark(attr({act:'rank',club:t.club,n:i+1}),tip,dot(...points[i],7,'transparent','none')+dot(...points[i],i===9?5:2.7,c,'white',.7));
      });
    }
    return marks?svg(w,h,'累计分钟占比与同期全部球队中位数之差',s+marks):empty('暂无有效分钟');
  }
  function scatter(ts,split=false){
    const rows=ts.flatMap(t=>(split?[1,2].map(h=>M.team(t.club,t.season,h)):[t]).map(A.summary)).filter(d=>d.x!=null&&d.y!=null);
    if(!rows.length)return empty('没有足够的相邻比赛');
    const range=(vs,k)=>{
      const a=Math.min(...vs),b=Math.max(...vs),step=Math.max(k,Math.ceil((b-a)/5/k)*k);
      const lo=Math.max(0,Math.floor(a/step)*step-step*.5),hi=Math.ceil(b/step)*step+step*.5;
      return [lo,hi,step];
    };
    const [minX,maxX,sx]=range(rows.map(d=>d.x),2),[minY,maxY,sy]=range(rows.map(d=>d.y),.5);
    const w=775,h=408,l=48,r=w-26,top=34,bottom=h-47;
    const X=v=>l+(v-minX)*(r-l)/(maxX-minX),Y=v=>bottom-(v-minY)*(bottom-top)/(maxY-minY);
    let s=text(l,15,'场均首发差异（人）',ink,'start',13,true)+text(r,h-6,'前十名以外的分钟占比 →',ink,'end',13,true);
    for(let i=Math.ceil(minX/sx)*sx;i<=maxX;i+=sx)s+=line(X(i),top,X(i),bottom)+text(X(i),bottom+18,i+'%');
    for(let i=Math.ceil(minY/sy)*sy;i<=maxY;i+=sy)s+=line(l,Y(i),r,Y(i))+text(l-7,Y(i)+4,i,gray,'end');
    const ps=rows.map(d=>({d,x:X(d.x),y:Y(d.y),attrs:target(d.t),color:tint(d.t.club),
      label:!split||d.t.h===2||!rows.some(q=>q.t.club===d.t.club&&q.t.h===2)?d.name:''}));
    if(split)for(const a of ps.filter(p=>p.d.t.h===1)){
      const b=ps.find(q=>q.d.t.club===a.d.t.club&&q.d.t.h===2);
      if(b)s+=line(a.x,a.y,b.x,b.y,a.color,1.6);
    }
    s+=labels(ps,l,r,top-5,bottom+4,ts.length);
    for(const {d,x,y,attrs,color} of ps){
      s+=mark(attrs,d.name+' · '+period(d.t)+'\n前十名以外 '+pc(d.x,2)+'  ·  首发相差 '+num(d.y,2)+' 人\n'+d.games+' 场  /  '+d.n+' 对',dot(x,y,7,split&&d.t.h===1?'white':color,color,2));
    }
    return svg(w,h,'首发差异人数与前十名以外的分钟占比',s);
  }
  return {roster,rosterScale,ranks,distribution,scatter,tint,match};
}
