'use strict';
// Local, descriptive sensitivity check. Only parse the JSON projection, never execute a preview.
const fs=require('node:fs');
const {createStudy}=require('../web/explore/model.js');

function playerContrasts(t,{minDifference=90,excludeRecentAbsences=false}={}){
  if(!t.h||!(minDifference>0))throw Error('Choose one half and a positive minute gap');
  // Team rest is measured from the most recent club fixture, including all competitions.
  // Compute context from the full season so a January game can refer back to December.
  const schedule=t.gs.filter(g=>g.k==='L').map(g=>({
    g,prior:t.full.filter(a=>a.day<g.day&&g.day-a.day<=14)
  }));
  const rows=[];
  for(const u of t.field.players){
    const strata=new Map();
    for(const {g,prior} of schedule){
      const r=g.rows.get(u.p);
      if(!r?.managed||r.y==null||r.forced||r.inferred||!prior.length)continue;
      const exposure=r.pre[14];
      if(!exposure.n||exposure.missing)continue;
      if(!prior.every(a=>{
        const prev=a.rows.get(u.p);
        return prev?.managed&&prev.y!=null&&
          (!excludeRecentAbsences||(!prev.forced&&!prev.inferred));
      }))continue;
      const key=prior.length+'/'+(g.day-prior.at(-1).day);
      if(!strata.has(key))strata.set(key,[]);
      strata.get(key).push(r);
    }
    const pairs=[];
    for(const group of strata.values()){
      for(const high of group)for(const low of group){
        const gap=high.pre[14].total-low.pre[14].total;
        if(gap>=minDifference)pairs.push({high,low,gap});
      }
    }
    if(pairs.length)rows.push({player:u.p,club:t.club,pairs});
  }
  return rows;
}

function summarize(teams,options={}){
  if(!teams.length||teams.some(t=>t.season!==teams[0].season||t.h!==teams[0].h))throw Error('Mixed periods');
  const rows=teams.flatMap(t=>playerContrasts(t,options));
  const avg=(list,fn)=>list.length?list.reduce((sum,r)=>sum+fn(r),0)/list.length:null;
  const estimate=fn=>avg(rows,r=>avg(r.pairs,fn));
  return {
    season:teams[0].season,half:teams[0].h,clubs:teams.length,players:rows.length,
    pairs:rows.reduce((sum,r)=>sum+r.pairs.length,0),
    loadGap:estimate(r=>r.gap),
    startLow:estimate(r=>+r.low.start),startHigh:estimate(r=>+r.high.start),
    minutesLow:estimate(r=>r.low.y),minutesHigh:estimate(r=>r.high.y),
    startDifferencePP:estimate(r=>100*(r.high.start-r.low.start)),
    minuteDifference:estimate(r=>r.high.y-r.low.y)
  };
}

if(require.main===module){
  const [file,year]=process.argv.slice(2);
  if(!file||!year)throw Error('Specify a private offline HTML file and season start year');
  const html=fs.readFileSync(file,'utf8');
  const source=html.match(/<script id="source" type="application\/json">([\s\S]*?)<\/script>/);
  if(!source)throw Error('Invalid study file');
  const m=createStudy(JSON.parse(source[1]));
  if(!m.seasons.includes(+year))throw Error('Missing season');
  for(const h of [1,2]){
    const ts=m.clubs.map(c=>m.team(c,+year,h)).filter(t=>t.gs.length);
    if(!ts.length)continue;
    for(const minDifference of [60,90,120])for(const excludeRecentAbsences of [false,true]){
      const options={minDifference,excludeRecentAbsences};
      console.log(JSON.stringify({...options,...summarize(ts,options)}));
    }
  }
}
module.exports={playerContrasts,summarize};
