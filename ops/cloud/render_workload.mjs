
import fs from 'node:fs';
const obj=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
class Element {
 constructor(){this.dataset={};this.children=[];this.value='';this.textContent='';this.classList=new Set()}
 append(...x){this.children.push(...x)}
 replaceChildren(...x){this.children=x}
 add(x){this.value=this.value||x.value}
 addEventListener(){}
 setAttribute(){}
}
const option=class {constructor(name,value){this.value=value}};
const elements=new Map();
const doc={getElementById(id){if(!elements.has(id))elements.set(id,new Element());return elements.get(id)},createElement(){return new Element()}};
const entry=fs.readFileSync("web/app.js","utf8");
const evaluate=Object.getPrototypeOf(async function(){}).constructor;
const probe=entry+'\nif(!data||!data.clubs.length||el("reference").textContent==="数据暂不可用") throw Error(el("message").textContent);let people=0,lines=0;for(const c of data.clubs){selectedClub=c;for(const p of c.players){selectedPlayer=p;renderMain();people++;lines+=el("records").children.length;}}return [data.clubs.length,people,lines];';
const result=await new evaluate("document","location","history","fetch","Option",probe)(doc,{hash:""},{replaceState(){}},async()=>({ok:true,json:async()=>obj}),option);
if(result[0]!==6||!result[1]||!result[2])throw Error('empty');
console.log(JSON.stringify(result));
