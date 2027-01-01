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
    const yTitle=byMinute?'相邻两场转移的分钟份额':'相邻两场的首发阵容平均相差几人';
    let s=label(x0,179,yTitle,21,ink,'start',true);
    for(let k=xl;k<=xh;k+=3)s+=line(X(k),y0,X(k),y1)+label(X(k),y1+33,k+'%',19,muted,'middle');
    for(let k=yl;k<=yh;k+=stepY)s+=line(x0,P(k),x1,P(k))+label(x0-18,P(k)+7,byMinute?k+'%':k.toFixed(1),19,muted,'end');
    s+=label((x0+x1)/2,860,'累计分钟排名第 11 位及以后的球员，合计分到多少时间？',21,ink,'middle',true);
    const points=all.map(d=>({x:X(d.x),y:P(Y(d)),c:teal,r:10,name:d.name,
      attr:'data-team="'+esc(d.t.club)+'" style="cursor:pointer"',
      tip:d.name+'  ·  '+d.games+' 场  /  '+d.n+' 对\n前十以外 '+pct(d.x)+'　首发相差 '+d.y.toFixed(2)+' 人　分钟转移 '+pct(d.minutes)}));
    s+=marks(points,[x0-4,y0-14,x1+11,y1+4],19);
    const x=1110;
    s+=bar(x,157,464,650,soft)+label(x+23,199,'俱乐部',19,muted)+label(x+299,199,'前十外',18,muted,'end')+
      label(x+383,199,byMinute?'转移':'相差',17,muted,'end')+label(x+444,199,'对数',18,muted,'end');
    all.forEach((d,i)=>{
      const yy=253+i*58;
      s+=dash(x+21,yy-35,423)+label(x+23,yy,d.name,d.name.length>16?18:20,ink,'start',true)+
        label(x+301,yy,pct(d.x),19,muted,'end')+label(x+383,yy,show(d),20,teal,'end',true)+label(x+444,yy,d.n,18,muted,'end');
    });
    s+=label(x+23,767,'每对由赛程中相邻的两场比赛组成。',18,muted);
    if(!all.length)s+=label(570,493,'暂无可比较的相邻比赛',24,muted,'middle');
    const scope='两轴均排除国内杯赛，遇到杯赛断开相邻关系。';
    return sheet(byMinute?'分钟分给了谁，场与场之间变了多少？':'首发阵容变化与全队分钟分配',period(ts[0]),
      '每个点代表一支球队。越往右，前十名以外的球员分到的时间越多。越往上，'+(byMinute?'相邻场次的分钟分配变化越大。':'相邻场次的首发变化越多。'),'',
      s,scope+(byMinute?'分钟转移量为两场每名球员分钟占比差的绝对值之和的一半。':'每场有 10 名外场首发。差异包含伤停、停赛等原因。'),964);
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
        s+='<g '+hint((prev?match(prev):e.a.date)+'\n'+match(game)+'\n首发阵容相差 '+i+' 人')+'>'+dot(xx,yy,radius,e.cup?orange:teal)+'</g>';
      });
    });
    const summary=a=>a.length?num(mean(a.map(changed)))+' 人  /  '+a.length+' 对':'无样本';
    return s+label(x,y+269,'无国内杯',16,muted)+label(x+84,y+269,summary(t.field.noCup),19,teal,'start',true)+
      label(x+256,y+269,'涉国内杯',16,muted)+label(x+340,y+269,summary(t.field.cupEdges),19,orange,'start',true);
  }
  const signed=v=>Math.abs(v)<.05?'0.0':(v>0?'+':'−')+Math.abs(v).toFixed(1);
  function allocation(t){
    const {list}=shares(t);
    const a=total(list.map(v=>v.L)),b=total(list.map(v=>v.U));
    if(!a||!b)return [];
    return list.filter(d=>d.L||d.U).map(d=>{
      const l=100*d.L/a,u=100*d.U/b;
      return {...d,l,u,level:(l+u)/2,delta:u-l};
    });
  }
  function distributionScale(ts){
    const rows=ts.flatMap(allocation);
    return {xl:Math.max(10,...rows.map(d=>Math.ceil(d.level-.05))),yl:Math.max(8,...rows.map(d=>Math.ceil(Math.abs(d.delta))))};
  }
  function pitch(t,x,y,w,h,focus,small,scale,chosen=[]){
    const items=allocation(t);
    if(!items.length)return label(x+w/2,y+h/2,'暂无联赛或欧冠分钟',small?15:18,muted,'middle');
    const {xl,yl}=scale;
    const X=v=>x+w*v/xl,Y=v=>y+h/2-v*h/(2*yl);
    let s=bar(x,y,w,h,'#fafcfc');
    for(const k of [0,xl/2,xl]){
      s+=line(X(k),y,X(k),y+h)+label(X(k),y+h+(small?21:29),k+'%',small?14:17,muted,'middle');
    }
    for(const k of [-yl,-yl/2,0,yl/2,yl]){
      s+=line(x,Y(k),x+w,Y(k),k?faint:ink,k?1:1.7);
      if(!small||k===0||Math.abs(k)===yl)s+=label(x-(small?8:15),Y(k)+5,(k>0?'+':'')+k,small?14:17,muted,'end');
    }
    const slots=chosen.map(d=>d.p);
    const sorted=items.sort((a,b)=>+(b.p===focus)- +(a.p===focus)||
        +slots.includes(b.p)- +slots.includes(a.p)||Math.abs(b.delta)-Math.abs(a.delta));
    const points=sorted.map(d=>{
      const i=slots.indexOf(d.p);
      return {x:X(d.level),y:Y(d.delta),name:d.name,r:d.p===focus?10:small?(i<0?4.7:8.2):6.7,
        c:d.p===focus?ink:small?([purple,teal][i]||'#9aadb4'):d.delta>=0?purple:teal,
        tip:d.name+'\n联赛 '+d.L+' 分钟  ·  '+pct(d.l)+'\n欧冠 '+d.U+' 分钟  ·  '+pct(d.u)+'\n欧冠减联赛 '+signed(d.delta)+' 个百分点',
        attr:'data-focusid="'+esc(d.p)+'" data-team="'+esc(t.club)+'" style="cursor:pointer"'};
    });
    if(small&&chosen.length===2)s+=line(X(chosen[0].level),Y(chosen[0].delta),X(chosen[1].level),Y(chosen[1].delta),ink,1.3,'4 3');
    return s+marks(points,[x-4,y-7,x+w+12,y+h+3],small?14:17,small?0:10);
  }
  function squad(t,x,y,cap,ctx){
    let s=meta(t,x,y);
    const arr=allocation(t);
    if(!arr.length)return s+label(x,y+124,'暂无可比分钟',18,muted);
    const q=pairing(t);
    const chosen=q?q.players.map(u=>arr.find(d=>d.p===u.p)).filter(Boolean):[];
    const share=total(arr.map(d=>Math.abs(d.delta)))/2;
    s+=pitch(t,x+32,y+83,207,192,null,true,ctx.scale,chosen);
    const X=x+267;
    s+=label(X,y+82,q?q.role:'全队',17,muted)+label(x+cell,y+82,'占比差总量 '+pct(share),15,muted,'end');
    if(!q)return s+label(X,y+153,'本期无指定组合',17,muted);
    const count=k=>t.gs.filter(g=>g.k===k).length;
    s+='<g data-duo="'+esc(t.club)+'" style="cursor:pointer">'+bar(X-3,y+91,224,217,'transparent');
    q.players.forEach((u,i)=>{
      const d=arr.find(a=>a.p===u.p),H=y+117+i*106,c=[purple,teal][i];
      const starts=k=>u.rows.filter(r=>r.g.k===k&&r.start).length;
      s+=dot(X+6,H-6,6.6,c)+label(X+20,H,u.name,u.name.length>18?16:18,ink,'start',true);
      if(!d){s+=label(X,H+29,'两项赛事均无分钟',16,muted);return;}
      s+=label(X,H+27,pct(d.l)+'   /   '+pct(d.u),17,ink)+label(x+cell,H+27,signed(d.delta),19,c,'end',true)+
        label(X,H+53,'首发   '+starts('L')+'/'+count('L')+'    ·    '+starts('U')+'/'+count('U'),16,muted);
    });
    return s+'</g>';
  }
  // The two players can share a starting XI. Constrain only rows with observed
  // opportunities for both and remove direct or inferred constraints for either.
  function pairStats(t,players,k){
    const rows=t.gs.filter(g=>g.k===k).map(g=>players.map(u=>g.rows.get(u.p)));
    return [rows,rows.filter(rs=>rs.every(r=>r?.managed&&r.y!=null&&!r.forced&&!r.inferred))].map(rs=>({
      n:rs.length,together:rs.filter(r=>r.every(x=>x?.start)).length,
      p:players.map((u,i)=>({start:rs.filter(r=>r[i]?.start).length,
        min:total(rs.map(r=>r[i]?.y||0)),miss:rs.filter(r=>r[i]?.forced||r[i]?.inferred).length}))
    }));
  }
  function pairReport(t,players){
    const left=margin;
    const cs=[teal,purple];
    let s=dash(left,153,W-2*left,ink);
    const title=players[0].name+'   /   '+players[1].name;
    const cols=[left,544,1094];
    ['对照范围',...players.map(u=>u.name)].forEach((v,i)=>s+=label(cols[i],209,v,v.length>20?24:28,ink,'start',true));
    for(const [i,k] of ['L','U'].entries()){
      const cs0=cs[i],top=261+257*i;
      const [base,fair]=pairStats(t,players,k);
      s+=bar(left,top,1528,44,soft)+label(left+12,top+30,codes[k],21,cs0,'start',true)+
        label(540,top+30,'两人共同首发 '+base.together+' 场',19,muted)+label(1094,top+30,'球队共 '+base.n+' 场',19,muted);
      [base,fair].forEach((d,j)=>{
        const y=top+93+j*81;
        s+=label(left+12,y,j?'同时纳入，扣除明确和推定缺席':'全部比赛',20,ink)+label(left+416,y,d.n+' 场',21,ink,'end',true);
        d.p.forEach((r,i)=>{
          const x=cols[i+1];
          s+=bar(x,y-17,212,19,soft)+bar(x,y-17,d.n?212*r.start/d.n:0,19,cs0)+
            label(x+240,y,d.n?r.start+' / '+d.n+' 首发':'—',20,ink,'start',true)+
            label(x+480,y,d.n?r.min+' 分钟':'—',20,ink,'end');
        });
      });
    }
    s+=dash(left,765,1528)+label(left,815,'两项赛事中的外场分钟占比',24,ink,'start',true);
    const arr=allocation(t);
    players.forEach((u,i)=>{
      const d=arr.find(a=>a.p===u.p);
      const x=cols[i+1];
      if(d)s+=label(x,814,pct(d.l)+'    /    '+pct(d.u),22,ink,'start',true)+label(x+480,814,signed(d.delta)+' 个百分点',20,muted,'end');
    });
    return sheet(title,period(t),clubNames[t.club]+'    ·    横条表示首发场次占比。下排只比较两人均在统计范围内，且都没有明确客观缺席或推定伤病的场次。','',s,
      '底部按照全部比赛计算，依次为联赛与欧冠分钟占比。未核实的缺席仍然保留。相同常用位置的球员可以同时首发。',935);
  }
  function aba(t,days=6){
    const triples=[];
    const full=t.full;
    for(let i=1;i+1<full.length;i++){
      const a=full[i-1],b=full[i],c=full[i+1];
      if((t.h&&t.h!==b.h)||![a,b,c].every(g=>g.out))continue;
      const gaps=[b.day-a.day,c.day-b.day];
      if(gaps.some(d=>d<1||d>days))continue;
      const common=[],middle=[];
      for(const [p,r] of a.out.rows){
        if(!r.start||!c.out.rows.get(p)?.start)continue;
        common.push(p);
        const v=b.out.rows.get(p);
        if(v?.start)continue;
        const group=!v||!v.managed||v.y==null?'unknown':v.forced||v.inferred?'forced':
          v.role==='UNUSED_SUBSTITUTE'&&v.y===0?'unused':v.role==='SUBSTITUTE_USED'?'sub':'unknown';
        middle.push({p,group,y:v?.y??null,status:v?.status});
      }
      const n=key=>middle.filter(r=>r.group===key).length;
      triples.push({a,b,c,common,middle,n:middle.length,unused:n('unused'),sub:n('sub'),forced:n('forced'),unknown:n('unknown'),
        cup:[a,b,c].some(g=>g.k==='C'),pattern:a.k+b.k+c.k});
    }
    return triples;
  }
  function abaPanel(t,x,y,cap,ctx){
    const rows=ctx.runs.get(t);
    const counts=Array.from({length:11},()=>[]);
    const color=p=>p==='ULU'?purple:p==='LUL'?teal:gray;
    for(const r of rows)counts[r.n].push(r);
    const left=x+24,dx=(cell-48)/10,bottom=y+213,dy=Math.min(17,137/ctx.high);
    let s=bar(x,y,cell,2,ink)+label(x,y+38,clubNames[t.club],24,ink,'start',true)+
      label(x+cell,y+37,rows.length+' 组',18,muted,'end')+dash(x+5,bottom,cell-10);
    counts.forEach((v,i)=>{
      const xx=left+i*dx;
      s+=label(xx,bottom+26,i,17,muted,'middle');
      v.sort((a,b)=>a.pattern.localeCompare(b.pattern)).forEach((r,j)=>{
        const note=[r.a,r.b,r.c].map(match).join('\n')+'\n前后均首发 '+r.common.length+' 人，居中未首发 '+r.n+' 人'+
          '\n未用 '+r.unused+'　替补登场 '+r.sub+'　受限 '+r.forced+'　其他 '+r.unknown;
        s+='<g '+hint(note)+' data-run="'+r.b.i+'" style="cursor:pointer">'+dot(xx,bottom-10-j*dy,dy*.41,color(r.pattern))+'</g>';
      });
    });
    const avg=f=>rows.length?num(mean(rows.map(f)))+' 人':'—';
    return s+label(x,y+280,'中间未首发',17,muted)+label(x+105,y+280,avg(r=>r.n),20,ink,'start',true)+
      label(x+245,y+280,'其中替补未上',17,muted)+label(x+cell,y+280,avg(r=>r.unused),20,ink,'end',true);
  }
  function rankSeries(t){
    const a=shares({gs:t.gs.filter(g=>g.k!=='C')});
    if(!a.sum)return [];
    let n=0;
    return Array.from({length:22},(_,i)=>{
      n+=a.list[i]?.n||0;
      return 100*n/a.sum;
    });
  }
  function reference(ts){
    const series=ts.map(rankSeries).filter(a=>a.length);
    if(!series.length)return {mid:[],ylim:10};
    const mid=series[0].map((_,i)=>{
      const vals=series.map(a=>a[i]).sort((a,b)=>a-b);
      return .5*(vals[Math.floor((vals.length-1)/2)]+vals[Math.floor(vals.length/2)]);
    });
    const ylim=Math.max(12,...series.flatMap(a=>a.map((v,i)=>4*Math.ceil(Math.abs(v-mid[i])/4))));
    return {mid,ylim};
  }
  function ranks(t,x,y,cap,ctx){
    let s=meta({...t,gs:t.gs.filter(g=>g.out&&g.k!=='C')},x,y);
    const a=rankSeries(t),{mid,ylim}=ctx.rank;
    if(!a.length)return s+label(x,y+128,'暂无数据',18,muted);
    const zero=y+151,dx=20,X=i=>x+54+i*dx,k=76/ylim;
    for(const v of [-ylim,0,ylim])s+=label(x+34,zero-v*k+5,(v>0?'+':'')+v,14,muted,'end')+
      dash(x+42,zero-v*k,447,v?faint:ink);
    for(const i of [0,4,9,14,19])s+=label(X(i),y+250,i+1,16,i===9?ink:muted,'middle',i===9);
    a.forEach((v,i)=>{
      const d=v-mid[i],xx=X(i),yy=zero-Math.max(0,d*k);
      s+=bar(xx-7,yy,14,Math.abs(d)*k,d>0?orange:teal);
      if(i===9)s+=line(xx,zero-80,xx,zero+80,ink,1,'3 3')+dot(xx,zero-d*k,5,ink);
      s+=bar(xx-9,zero-82,18,164,'transparent',hint('前 '+(i+1)+' 人占比 '+pct(v)+'\n相同人数中位数 '+pct(mid[i])+'\n差值 '+signed(d)+' 个百分点'));
    });
    return s+label(x,y+290,'前十人占比',17,muted)+label(x+112,y+290,pct(a[9]),21,ink,'start',true)+
      label(x+cell,y+290,'相差 '+signed(a[9]-mid[9])+' 个百分点',18,ink,'end');
  }
  function grid(ts,kind){
    if(!ts.length||ts.some(t=>t.season!==ts[0].season||!t.h||t.h!==ts[0].h))throw Error('Choose a single half-season');
    if(kind==='scatter'||kind==='minutes')return scatter(ts,kind);
    const cap=Math.max(1,...ts.flatMap(t=>{
      const counts=Array(11).fill(0);
      for(const e of t.field.edges)counts[changed(e)]++;
      return counts;
    }));
    const ctx={high:1};
    if(kind==='roster')ctx.scale=distributionScale(ts);
    if(kind==='ranks')ctx.rank=reference(ts);
    if(kind==='aba'){
      ctx.runs=new Map(ts.map(t=>[t,aba(t).filter(e=>!e.cup)]));
      for(const rows of ctx.runs.values()){
        const a=Array(11).fill(0);
        for(const r of rows)ctx.high=Math.max(ctx.high,++a[r.n]);
      }
    }
    const params={
      rotation:['相邻两场的首发阵容相差几人？','横轴为上一场首发、本场未首发的人数。一个点代表一对相邻比赛，点越多越常见。',
        key(980,119,teal,'两场都没有国内杯赛')+key(1281,119,orange,'至少一场为国内杯赛'),
        '下方列出两次首发阵容平均相差的人数和比赛对数。一次大轮换后恢复原阵容，会出现两个点。下半程接续上半程末战。',switches,305],
      roster:['联赛和欧冠，哪些球员的分工有差别？','横轴为两项分钟占比的平均值。纵轴为欧冠减联赛，单位是百分点。上方偏欧冠，下方偏联赛。',
        label(1574,119,'右侧依次为联赛 / 欧冠',18,muted,'end'),
        '每点一人，彩色点是同位置示例。分钟占比的分母为全队该赛事外场分钟。占比差总量为全体球员占比差绝对值之和的一半。',squad,338],
      aba:['前后两场都首发，中间一场有几人没首发？','一个点代表连续三场，横轴为符合条件的人数。点越靠右，中间场差异越大。',
        key(976,119,purple,'欧冠 · 联赛 · 欧冠')+key(1222,119,teal,'联赛 · 欧冠 · 联赛')+key(1465,119,gray,'其他'),
        '两段间隔各为 1–6 天，三场均无国内杯赛。下方为每组平均人数，含伤停等客观缺席。按中间一场归期，同一场可在相邻组合中出现。',abaPanel,316],
      ranks:['前几名球员占了多少时间？','横轴为累计到第几名。纵轴为本队前几名分钟占比减去各队同一排名的中位数，单位为百分点。',
        key(1174,119,orange,'高于中位数')+key(1390,119,teal,'低于中位数'),
        '排除国内杯赛，再按累计分钟排序。黑点标出前十人的占比差。当前各队前十人分钟占比的中位数为 '+pct(ctx.rank?.mid[9])+'。',ranks,331],
      depth:['出场时间集中在谁身上？','每柱代表一人，占本队外场总分钟的比例从高到低排列。竖线标出前 10 人。',
        compLegend(1128,119),
        '六场有效人数取连续六场内个人分钟份额平方和的倒数，再按窗口平均。越高表示更多人分担了出场时间。',depth,270]
    }[kind];
    const [title,sub,legend,foot,draw,rowHeight]=params;
    const y0=157,rows=Math.ceil(ts.length/3);
    const body=ts.map((t,i)=>draw(t,margin+(i%3)*step,y0+Math.floor(i/3)*rowHeight,cap,ctx)).join('');
    return sheet(title,period(ts[0]),sub,legend,body,foot,y0+rowHeight*rows+69);
  }
  function peaks(u){
    const played=u.rows.filter(r=>r.y>0);
    return [7,14,28].map(days=>{
      const known=played.filter(r=>r.pre[days].n&&!r.pre[days].missing);
      const best=known.reduce((a,b)=>!a||b.pre[days].total>a.pre[days].total?b:a,null);
      return {days,best,value:best?.pre[days]??null,n:known.length};
    });
  }
  function dossier(t,u){
    if(!u||!t.field.players.includes(u))throw Error('Select one player in this half-season');
    const f=t.field,{head}=shares(t),left=46,right=815;
    const player=u.rows.filter(r=>r.y!=null);
    const nums=[['正式比赛',t.gs.length+' 场'],['全赛事前十人占比',pct(head)],['六场有效人数',num(f.depth)],
      ['不涉国内杯的相邻场次',f.noCup.length+' 对'],['首发阵容平均相差',f.noCup.length?num(mean(f.noCup.map(changed)))+' 人':'—']];
    let s=dash(left,151,W-left*2,ink);
    nums.forEach(([tag,v],i)=>{
      const x=[left,292,618,939,1280][i];
      s+=label(x,190,tag,20,muted)+label(x,237,v,34,ink,'start',true);
    });
    s+=dash(left,269,W-left*2)+label(left,328,'队内用人分布',26,ink,'start',true)+key(354,324,purple,'欧冠占比高')+key(551,324,teal,'联赛占比高')+
      label(114,387,'欧冠占比 − 联赛占比（百分点）',19,muted)+pitch(t,114,416,610,610,u.p,false,distributionScale([t]))+
      label(419,1096,'联赛和欧冠分钟占比的平均值',19,muted,'middle')+bar(768,302,1,829,faint);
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
    s+=label(right,798,'出场前的最高累计分钟',24,ink,'start',true);
    const rows=peaks(u),ceiling=Math.max(90,...rows.map(d=>d.value?.total||0));
    s+=label(right,847,'赛前窗口',17,muted)+label(944,847,'已知总分钟',17,muted)+
       label(1302,847,'其中国家队',17,muted,'end')+label(1468,847,'本场日期',17,muted,'end')+label(1570,847,'本场分钟',17,muted,'end');
    rows.forEach(({days,best,value:z,n},i)=>{
      const y=904+i*61;
      s+=label(right,y,days+' 天',21,ink,'start',true);
      if(!best){s+=label(944,y,'无可用记录',18,muted);return;}
      s+=bar(944,y-18,172,17,soft)+bar(944,y-18,172*z.total/ceiling,17,teal)+
         label(1184,y,z.total,21,teal,'end',true)+label(1302,y,z.national,19,ink,'end')+
         label(1468,y,best.g.date,19,ink,'end')+label(1570,y,best.y,19,ink,'end',true)+
         bar(right,y-32,760,48,'transparent',hint(match(best.g)+'\n赛前 '+days+' 天内，俱乐部 '+z.club+' 分钟，国家队 '+z.national+' 分钟。可比较 '+n+' 场。'));
    });
    s+=label(right,1084,'只看本期实际踢过的比赛。累计赛前完整自然日，排除本场。并列取最早一场。',17,muted)+
       label(right,1120,'窗口可以跨半程。没有已知记录或存在未核分钟时跳过该窗口。',17,muted);
    return sheet(clubNames[t.club]+'   /   队内分工与个人负荷',period(t),
      '左图每点一名球员，零线上方欧冠占比更高，下方联赛占比更高。深色点标出所选球员，未在两项赛事出场者不画点。','',s,
      '分钟占比以全队对应赛事的外场分钟为分母。右上联赛首发率剔除明确客观缺席。缺席原因待核的零分钟保留在统计内。',1230);
  }
  // Aggregates are independent of individual screens and their interactive filters.
  const subset=(u,k)=>u.rows.filter(r=>k==='all'||r.g.k===k);
  const usable=r=>r?.managed&&r.y!=null;
  const both=(r,z)=>usable(r)&&usable(z)&&!r.forced&&!z.forced&&!r.inferred&&!z.inferred;
  const minutes=list=>list.some(r=>r.y!=null)?total(list.filter(r=>r.y!=null).map(r=>r.y)):null;
  const byMinutes=(t,k)=>shares({gs:t.gs.filter(g=>k==='all'||g.k===k)});
  const snapshots=new WeakMap();
  function profileStats(t){
    if(snapshots.has(t))return snapshots.get(t);
    const sets={};
    for(const k of [...Object.keys(codes),'all']){
      const d=byMinutes(t,k);
      sets[k]=new Map(t.field.players.map(u=>{
        const rows=subset(u,k),observed=rows.filter(r=>r.y!=null),eligible=observed.filter(r=>!r.forced&&!r.inferred);
        const starts=observed.filter(r=>r.start).length;
        const has=rows.some(r=>r.g.out);
        const i=d.list.findIndex(v=>v.p===u.p);
        return [u.p,{min:minutes(rows),share:d.sum&&has?100*(d.list[i]?.n||0)/d.sum:null,
          starts:observed.length?starts:null,rate:eligible.length?100*eligible.filter(r=>r.start).length/eligible.length:null,
          off:observed.filter(r=>r.y===0).length,subs:observed.filter(r=>r.role==='SUBSTITUTE_USED').length,
          rank:i<0?null:1+d.list.findIndex(v=>v.n===d.list[i].n),missing:rows.length-observed.length}];
      }));
    }
    snapshots.set(t,sets);return sets;
  }
  function jointStarts(list,strict){
    const counts=[0,0,0,0];
    for(const [,a,b] of list){
      if(!usable(a)||!usable(b)||(strict&&!both(a,b)))continue;
      counts[(a.start?0:2)+(b.start?0:1)]++;
    }
    return {n:total(counts),counts};
  }
  return {profileStats,subset,usable,jointStarts,grid,dossier,shares,changed,summary,pairing,scatter,allocation,aba,rankSeries,reference,pairStats,pairReport,peaks};
}
