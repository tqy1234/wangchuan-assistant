/* Template contract plus optional generated-data smoke check; no fixed corpus size. */
'use strict';
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
const template=fs.readFileSync(path.join(__dirname,'grading_page.template.html'),'utf8');
const currentUI=fs.readFileSync(path.join(__dirname,'grading_ui.js'),'utf8');
const currentCore=fs.readFileSync(path.join(__dirname,'grading_state.js'),'utf8');
const ids=text=>new Set([...text.matchAll(/id="([a-z0-9-]+)"/g)].map(m=>m[1]));
const references=text=>[...text.matchAll(/\$\('([a-z0-9-]+)'\)/g)].map(m=>m[1]);
for(const id of references(currentUI))assert(ids(template).has(id),'template lacks '+id);
new vm.Script(currentCore);new vm.Script(currentUI);
const htmlPath=process.argv[2]||path.join(root,'runtime-data/reports/human-grading/grading.html');
if(!fs.existsSync(htmlPath)){
  console.log('PASS template IDs and JS syntax; SKIP optional data smoke (no generated page).');process.exit(0);
}
const html=fs.readFileSync(htmlPath,'utf8');
const dataText=html.match(/<script id="grading-data" type="application\/json">([\s\S]*?)<\/script>/)[1];
const scripts=[...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m=>m[1]);
assert.equal(scripts.length,2);
const actualIds=ids(html);
for(const id of references(scripts[1]))assert(actualIds.has(id));
const bundle=JSON.parse(dataText),packet=bundle.packet;
function stub(){return {children:[],style:{},dataset:{},value:'',checked:false,hidden:false,disabled:false,src:'',textContent:'',files:[],
  classList:{add(){},remove(){},toggle(){}},options:[],
  appendChild(child){this.children.push(child);return child;},append(...v){this.children.push(...v);},replaceChildren(...v){this.children=v;},
  addEventListener(){},removeEventListener(){},setAttribute(){},removeAttribute(){},remove(){},showModal(){},close(){},click(){},focus(){},
  querySelector(){return stub();},querySelectorAll(){return [];},scrollIntoView(){}};}
const elements=new Map();
const document={getElementById(id){if(!elements.has(id))elements.set(id,stub());return elements.get(id);},
  createElement(){return stub();},createTextNode(){return stub();},querySelectorAll(){return [];},addEventListener(){},body:stub()};
const context=vm.createContext({document,window:{confirm:()=>true},console,Blob:class{},setTimeout,URL});
new vm.Script(scripts[0]).runInContext(context);
document.getElementById('grading-data').textContent=dataText;
new vm.Script(scripts[1]).runInContext(context);
const debug=context.__gradingDebug;assert(debug);
const {engine}=debug;
assert.equal(engine.statistics().total,packet.items.length);
assert.equal(Object.keys(engine.state.judgments).length,0);
for(const item of packet.items){
  assert(bundle.media.crops[item.item_id]);
  for(const candidate of item.candidates)assert(bundle.media.assets[candidate.asset_id]);
  if(item.candidates.length)assert(bundle.media.focus[item.item_id]?.[item.candidates[0].asset_id]);
  debug.select(item.item_id);
}
for(const source of packet.sources)assert(bundle.media.sources[source.image_id]);
const used=new Set();
const first=packet.items.find(i=>i.candidates.length);
if(first){
  debug.select(first.item_id);assert.throws(()=>engine.judge(first.item_id,'correct'),/确认裁剪/);
  engine.updateDraft(first.item_id,{usable:true});debug.judge('correct');used.add(first.item_id);
  assert.equal(engine.state.judgments[first.item_id].ground_truth_character_id,first.candidates[0].character_id);
}
const wrong=packet.items.find(i=>!used.has(i.item_id)&&i.candidates.length);
if(wrong){
  debug.select(wrong.item_id);
  const corrected=packet.catalog.find(c=>c.id!==wrong.candidates[0].character_id);
  engine.updateDraft(wrong.item_id,{usable:true,answer_name:corrected?.name||''});debug.judge('wrong');used.add(wrong.item_id);
  assert.equal(engine.state.judgments[wrong.item_id].verdict,'wrong');
}
const bad=packet.items.find(i=>!used.has(i.item_id));
if(bad){debug.select(bad.item_id);engine.updateDraft(bad.item_id,{note:'测试裁剪问题'});debug.judge('bad_crop');used.add(bad.item_id);}
const exported=engine.exportReview();
assert.equal(exported.statistics.overall.reviewed,used.size);
for(const [page,stats] of Object.entries(exported.statistics.by_page))assert.equal(stats.total,packet.items.filter(i=>i.page_type===page).length);
for(const [cohort,stats] of Object.entries(exported.statistics.by_cohort))assert.equal(stats.total,packet.items.filter(i=>i.cohort===cohort).length);
assert.equal(exported.original_predictions_modified,false);
assert(engine.packet.items.every(i=>i.assigned_character_id==null));
assert.equal(JSON.stringify(engine.packet.items),JSON.stringify(packet.items));
console.log(`PASS template contract and optional DOM smoke: ${packet.items.length} regions, ${used.size} synthetic verdicts; data/predictions unchanged. Not a real browser click test.`);
