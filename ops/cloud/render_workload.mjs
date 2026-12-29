
import fs from 'node:fs';
import {createHash} from 'node:crypto';
const bytes = fs.readFileSync(process.argv[2]);
const obj = JSON.parse(bytes);
const manifest = {...obj, endpoint:'browser.json', exported_at:obj.generated_at,
 browser_sha256:createHash('sha256').update(bytes).digest('hex')};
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
const doc={addEventListener(){},getElementById(id){if(!elements.has(id))elements.set(id,new Element());return elements.get(id)},createElement(){return new Element()}};
const entry=fs.readFileSync("web/app.js","utf8");
const evaluate=Object.getPrototypeOf(async function(){}).constructor;
const probe=entry+'\nif(!data||!data.clubs.length||el("reference").textContent==="数据暂不可用") throw Error(el("message").textContent);let people=0,lines=0;for(const c of data.clubs){selectedClub=c;for(const p of c.players){selectedPlayer=p;renderMain();people++;lines+=el("records").children.length;}}return [data.clubs.length,people,lines];';
const fetchSnapshot = async path => {
 if (path === 'data/manifest.json') return {ok:true,json:async()=>manifest};
 if (path === 'data/browser.json') return {ok:true,arrayBuffer:async()=>bytes};
 throw Error('Unexpected network access');
};
const result=await new evaluate("document","location","history","fetch","Option","setInterval",probe)(
 doc,{hash:""},{replaceState(){}},fetchSnapshot,option,()=>{});
if(result[0]!==obj.clubs.length||!result[1]||!result[2])throw Error('empty');
console.log(JSON.stringify(result));
