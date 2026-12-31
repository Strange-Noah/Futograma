'use strict';
// Only this module reads the compact projection. No runtime network access.
function createStudy(input) {
  const league=new Set(['ENG_PL','ESP_LIGA','GER_BL','ITA_A','FRA_L1']);
  const cups=new Set(['ENG_SHIELD','ENG_FA_CUP','ENG_EFL_CUP','ESP_CUP','ESP_SUPER_CUP',
    'GER_CUP','GER_SUPER_CUP','FRA_CUP','FRA_SUPER_CUP','ITA_CUP','ITA_SUPER_CUP']);
  const international=new Set(['UEFA_SC','FIFA_CWC','FIFA_IC','UEFA_UEL','UEFA_UECL']);
  const forced=new Set(['SUSPENSION','INJURY','ILLNESS','MEDICAL','FITNESS','INELIGIBLE',
    'INTERNATIONAL_DUTY','NOT_REGISTERED','PERSONAL','TRAINING_CAMP','TOURNAMENT_OMISSION','DISCIPLINARY','TRANSFER_TALKS','PRE_ARRIVAL']);
  const group=code=>league.has(code)?'L':cups.has(code)?'C':code==='UEFA_UCL'?'U':international.has(code)?'I':'?';
  const mean=a=>a.length?a.reduce((u,v)=>u+v,0)/a.length:null;
  const total=a=>a.reduce((s,v)=>s+v,0);
  const known=r=>r.y!==null;
  const pick=(r,mode)=>known(r)&&(mode==='all'||(!r.forced&&(mode!=='strict'||!r.inferred)));
  const names=input.names;
  const games=input.games.map(([date,club,code,name,home,away,score],i)=>{
    const month=Number(date.slice(5,7));
    const season=Number(date.slice(0,4))-(month<=6?1:0);
    return {i,date,club,code,name,home,away,score,season,h:month>6?1:2,
      day:Date.parse(date+'T00:00:00Z')/86400000,k:club===null?'N':group(code),
      rows:new Map(),sum:0,complete:true};
  });
  const hist=new Map();
  for(const [i,p,y,role,status,reason,load,managed] of input.rows) {
    const g=games[i];
    if(g.k==='?')throw Error('Unclassified club competition: '+g.code);
    if(g.rows.has(p))throw Error('Duplicate player-game');
    const r={g,p,y,role,status,reason,managed:!!managed,callup:managed===2,load,start:role==='STARTER',
      forced:reason==='DIRECT'&&forced.has(status),inferred:status==='INJURY_INFERRED'};
    g.rows.set(p,r);
    if(y===null)g.complete=false;
    else g.sum+=y;
    if(!hist.has(p))hist.set(p,[]);
    hist.get(p).push(r);
  }
  // Calculate exposures before slicing any club, reporting period or absence screen.
  for(const list of hist.values()) {
    list.sort((a,b)=>a.g.day-b.g.day||a.g.i-b.g.i);
    for(let i=0;i<list.length;i++) {
      const r=list[i];if(!r.g.club||!r.managed)continue;
      r.pre={};r.gap=null;
      for(let j=i-1;j>=0;j--){
        const a=list[j];
        if(a.load&&a.y>0&&a.g.day<r.g.day){r.gap=r.g.day-a.g.day;break;}
      }
      for(const w of [7,14,28]) {
        const z={club:0,national:0,played:0,n:0,missing:0};
        for(let j=i-1;j>=0;j--) {
          const a=list[j],gap=r.g.day-a.g.day;
          if(gap>w)break;
          if(gap===0||!a.load)continue;
          if(!known(a)){z.missing++;continue;}
          z[a.g.k==='N'?'national':'club']+=a.y;z.n++;if(a.y>0)z.played++;
        }
        z.total=z.club+z.national;r.pre[w]=z;
      }
    }
  }
  const calendar=games.filter(g=>g.club!==null).sort((a,b)=>a.day-b.day||a.i-b.i);
  const seasons=[...new Set(calendar.map(g=>g.season))].sort((a,b)=>b-a);
  const clubs=Object.keys(input.clubs).sort((a,b)=>input.clubs[a].localeCompare(input.clubs[b]));
  // Keep original minutes for personal histories and audit. Only the team share
  // denominator is rebuilt. Preserve missing positions as gaps in the schedule.
  const position=new Map();
  for(const c of clubs){
    const z=input.positions?.[c]||{};
    const goal=new Set(z.goal),field=new Set(z.field),ok=new Set(z.usable);
    position.set(c,p=>goal.has(p)?'goal':field.has(p)?'field':'unknown');
    for(const g of calendar.filter(m=>m.club===c)){
      g.keeper=z.starters?.[g.i]??null;
      if(!ok.has(g.i)||!g.keeper||!goal.has(g.keeper)||!g.rows.get(g.keeper)?.start)continue;
      const rows=new Map([...g.rows].filter(([p])=>field.has(p)));
      const sum=total([...rows.values()].map(r=>r.y));
      if(g.complete&&sum>0)g.out={rows,sum,complete:true,k:g.k,date:g.date,i:g.i};
    }
  }
  const frac=(g,p)=>(g.rows.get(p)?.y??0)/g.sum;
  const has=g=>g&&g.complete&&g.sum>0;
  function change(a,b) {
    if(!has(a)||!has(b))return null;
    const losses=[];
    for(const [p,r] of a.rows) {
      const size=100*(frac(a,p)-frac(b,p));
      if(size<1e-9)continue;
      const next=b.rows.get(p);
      const type=next?.forced?'forced':next?.inferred?'inferred':next?.y>0?'played':next?.y===0?'zero':'outside';
      losses.push({p,type,size});
    }
    return {a,b,cup:a.k==='C'||b.k==='C',losses,r:total(losses.map(l=>l.size))};
  }
  const bin=(n,v)=>n<6?'sample':v>=2/3?'core':v>=1/4?'regular':'reserve';
  const cache=new Map();
  function team(club,season,h=0,mode='all') {
    const key=[club,season,h,mode].join('/');
    if(cache.has(key))return cache.get(key);
    const full=calendar.filter(g=>g.club===club&&g.season===season);
    const gs=full.filter(g=>!h||g.h===h);
    const by=new Map();
    for(const g of full)for(const [p,r] of g.rows)if(r.managed) {
      if(!by.has(p))by.set(p,{p,name:names[p],club,year:[],rows:[],pairs:[]});
      const u=by.get(p);
      u.year.push(r);
      if(!h||h===g.h)u.rows.push(r);
    }
    const players=[];
    for(const u of by.values()){
      if(!u.rows.length)continue;
      u.position=position.get(club)(u.p);
      // Descriptive role uses only the chosen period.
      const leagueRows=u.rows.filter(r=>r.g.k==='L'&&known(r)&&!r.forced);
      u.base=leagueRows.length;u.rate=mean(leagueRows.map(r=>+r.start));u.group=bin(u.base,u.rate);
      u.used=u.rows.filter(r=>pick(r,mode));
      u.sum=total(u.rows.filter(known).map(r=>r.y));
      u.start=u.rows.filter(r=>r.start).length;
      u.omitted=u.rows.filter(r=>r.y===0).length;
      u.forced=u.rows.filter(r=>r.forced).length;
      u.inferred=u.rows.filter(r=>r.inferred).length;
      u.open=u.rows.filter(r=>r.role==='NOT_IN_MATCHDAY_SQUAD'&&['UNSPECIFIED','OPEN','PENDING'].includes(r.reason)).length;
      u.section=kind=>u.used.filter(r=>kind.includes(r.g.k));
      u.avg=kind=>mean(u.section(kind).map(r=>r.y));
      players.push(u);
    }
    players.sort((a,b)=>b.sum-a.sum||a.name.localeCompare(b.name));
    const edges=full.slice(1).map((b,i)=>!h||b.h===h?change(full[i],b):null).filter(Boolean);
    const noCup=edges.filter(e=>!e.cup),cupEdges=edges.filter(e=>e.cup);
    const rate=arr=>mean(arr.map(v=>v.r));
    const depth=[];
    for(let i=0;i<full.length;i++) {
      const b=full[i],a=full[i-1],c=full[i+1];
      if(h&&h!==b.h)continue;
      if(i>=5){
        const six=full.slice(i-5,i+1);
        if(six.every(has)){
          const sums=new Map();
          for(const g of six)for(const [p,r] of g.rows)sums.set(p,(sums.get(p)||0)+r.y);
          depth.push(total(six.map(g=>g.sum))**2/total([...sums.values()].map(n=>n*n)));
        }
      }
      if(a?.k!=='L'||c?.k!=='L'||!['C','U'].includes(b.k))continue;
      if(b.day-a.day<1||b.day-a.day>6||c.day-b.day<1||c.day-b.day>6)continue;
      for(const u of players) {
        const vals=[a,b,c].map(g=>g.rows.get(u.p));
        if(vals.every(r=>r?.managed&&pick(r,mode))) {
          const [before,middle,after]=vals.map(r=>r.y);
          const past=u.year.filter(r=>r.g.day<a.day&&r.g.k==='L'&&known(r)&&!r.forced).slice(-10);
          const role=bin(past.length,mean(past.map(r=>+r.start)));
          u.pairs.push({k:b.k,date:b.date,before,middle,after,role,
            opportunity:vals.every(r=>!r.forced&&!r.inferred),
            change:middle-(before+after)/2});
        }
      }
    }
    const fieldEdges=[],keeperPairs=[],fieldDepth=[];
    let possible=0;
    for(let i=0;i<full.length;i++){
      const b=full[i],a=full[i-1];
      if(!a||(h&&h!==b.h))continue;
      possible++;
      const transition=change(a.out,b.out);
      if(transition)fieldEdges.push(transition);
      if(a.keeper&&b.keeper)keeperPairs.push({a,b,changed:a.keeper!==b.keeper,
        cup:a.k==='C'||b.k==='C'});
      if(i>=5){
        const six=full.slice(i-5,i+1).map(g=>g.out);
        if(six.every(has)){
          const mins=new Map();
          for(const g of six)for(const [p,r] of g.rows)mins.set(p,(mins.get(p)||0)+r.y);
          fieldDepth.push(total(six.map(g=>g.sum))**2/total([...mins.values()].map(n=>n*n)));
        }
      }
    }
    const fieldNo=fieldEdges.filter(e=>!e.cup),fieldCup=fieldEdges.filter(e=>e.cup);
    const field={club,season,h,gs,edges:fieldEdges,noCup:fieldNo,cupEdges:fieldCup,
      noR:rate(fieldNo),cupR:rate(fieldCup),allR:rate(fieldEdges),depth:mean(fieldDepth),
      depthValues:fieldDepth,possible,players:players.filter(p=>p.position==='field')};
    const result={field,keeperPairs,club,season,h,full,gs,players,edges,noCup,cupEdges,allR:rate(edges),noR:rate(noCup),
      cupR:rate(cupEdges),depth:mean(depth),depthValues:depth,cupCount:gs.filter(g=>g.k==='C').length,
      uclCount:gs.filter(g=>g.k==='U').length};
    cache.set(key,result);return result;
  }
  function tests(groups){
    const first=groups.find(g=>g.h===1),second=groups.find(g=>g.h===2);
    if(new Set(groups.map(g=>g.s)).size>1)throw Error('One season per comparison');
    if(!first||!second)return [];
    const results=[];
    for(const k of ['C','U'])for(const role of ['core','regular','reserve']){
      const diffs=[];
      const avg=t=>mean((t.field?.players??t.players).flatMap(u=>u.pairs.filter(v=>v.role===role&&v.k===k).map(v=>v.change)));
      for(const t of first.ts){
        const other=second.ts.find(r=>r.club===t.club);
        if(!other)continue;
        const a=avg(t),b=avg(other);
        if(a!==null&&b!==null)diffs.push(b-a);
      }
      const n=diffs.length,delta=mean(diffs);
      let p=null;
      if(n>0&&n<=16){
        let count=0;
        for(let m=0;m<2**n;m++){
          const z=total(diffs.map((d,j)=>m&(1<<j)?d:-d));
          if(Math.abs(z)>=Math.abs(total(diffs))-1e-7)count++;
        }
        p=count/2**n;
      }
      results.push({k,role,p,n,delta});
    }
    let prior=0;
    results.slice().sort((a,b)=>(a.p??1)-(b.p??1)).forEach((r,i)=>{
      if(r.p!=null)r.holm=prior=Math.min(1,Math.max(prior,r.p*(results.length-i)));
    });
    return results;
  }
  return {team,tests,clubs,names,hist,seasons,clubNames:input.clubs,games:calendar,mean,total,change,pick};
}

if(typeof module!=='undefined'&&module.exports)module.exports={createStudy};
