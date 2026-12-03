/* State regression for v2 migration, provenance, keyboard and candidate isolation. */
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'capture_review.js'),'utf8').replace('  init();\n})();',
  '  globalThis.test={getState:()=>state,validate,migrate,matchReview,frameReview,classificationReport,selectCandidate,updateFrame,updateMatch,grade,binding,candidateText,text,keyboard,renderMatch};\n  init();\n})();');
function harness(packet,storage=new Map()){
 const dom=new Map(),listeners=new Map(),alerts=[];
 function element(id){if(!dom.has(id))dom.set(id,{id,textContent:id==='capture-review-data'?JSON.stringify(packet):'',
   value:['page-filter','session-filter','frame-status','diagnostic-filter'].includes(id)?'all':id==='frame-view'?'single':'',
   hidden:['modal','matches-view'].includes(id),innerHTML:'',classList:{add(){},remove(){}},
   addEventListener(){},insertAdjacentHTML(){},querySelectorAll(){return[];}});return dom.get(id);}
 const ctx={document:{getElementById:element,querySelectorAll(){return[];},addEventListener:(k,fn)=>listeners.set(k,fn)},
   localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
   alert:x=>alerts.push(x),console,TextEncoder};
 vm.runInNewContext(source,ctx);return {api:ctx.test,element,alerts,storage};
}
const frame=(id,sequence,page)=>({frame_id:id,session_id:'s',sequence,sha256:'sha-'+id,image_url:id+'.png',
 page_proposal:page,mode_proposal:'target',should_capture:'yes',full_model:{page_type:page,max_softmax:.9},
 session_excluded_model:{page_type:page,max_softmax:.8},prediction_scope:'unseen_session',full_model_training_overlap:false});
const frames=[frame('bp',1,'bp'),frame('versus',2,'versus'),frame('replacement',3,'bp')];
const match={match_id:'m',session_id:'s',first_sequence:1,last_sequence:3,evidence:{bp:{frame_id:'bp',sequence:1,sha256:'sha-bp'},versus:{frame_id:'versus',sequence:2,sha256:'sha-versus'}}};
const item={item_id:'m:bp:0',match_id:'m',role:'bp',frame_id:'bp',source_sha256:'sha-bp',screen_side:'left',slot_index:1,
 bbox_px:[0,0,100,100],crop_sha256:'crop',candidates:[{character_id:'c',character_name:'测试名士',geometry_score:10,geometry_supported:true}],joint_proposed_character_id:'c'};
const batch={batch_id:'b',manifest_fingerprint:'manifest',assembly_fingerprint:'assembly',candidate_fingerprint:'candidates',review_rules:['first-valid-battle-v1','bp-adjustment-evidence-v1']};
const legacy={kind:'capture-review',schema_version:1,batch_id:'b',manifest_fingerprint:'manifest',assembly_fingerprint:'assembly',revision:968,
 frames:Object.fromEntries(frames.map(f=>[f.frame_id,{status:'confirmed',page_type:f.page_proposal,mode:'target',should_capture:'yes',note:'原审阅'}])),matches:{},history:[]};
const packet={batch,frames,matches:[match],identities:{items:[item]},initial_review:legacy};
const {api,element,alerts,storage}=harness(packet);
assert.equal(api.getState().revision,969);assert.equal(api.getState().schema_version,2);
assert.equal(api.classificationReport().page_truth,3);assert.equal(api.getState().frames.bp.note,'原审阅');
assert.equal(api.getState().history[0].kind,'migration');assert.equal(api.validate(api.getState()),true);
assert.equal(api.matchReview(match).bp_slots.filter(s=>s.name).length,0,'candidates never autofill human fields');
assert.match(api.candidateText(match),/测试名士/);assert.doesNotMatch(api.text(match,api.matchReview(match)),/测试名士/);
api.selectCandidate(match,0,item.item_id,'c');
let r=api.matchReview(match);assert.equal(r.bp_slots[0].name,'测试名士');assert.equal(r.bp_slots[0].identity_source,'candidate');
assert.equal(r.bp_slots[0].source.frame_id,'bp');assert.equal(r.bp_slots[0].source.crop_sha256,'crop');
assert.equal(r.status,'unreviewed');assert.equal(api.validate(api.getState()),true);
const forged=JSON.parse(JSON.stringify(api.getState()));forged.matches.m.bp_slots[0].source.frame_id='versus';
assert.equal(api.validate(forged),false,'cannot attach wiki candidate to wrong source');
const wrongCrop=JSON.parse(JSON.stringify(api.getState()));wrongCrop.matches.m.bp_slots[0].source.crop_sha256='wrong';assert.equal(api.validate(wrongCrop),false);
const forgedName=JSON.parse(JSON.stringify(api.getState()));forgedName.matches.m.bp_slots[0].name='伪造姓名';
assert.equal(api.validate(forgedName),false);
const score={verdict:'correct',binding:api.binding(match,r,'bp')};api.updateMatch(match,{scores:{bp:score}});
assert.equal(api.grade(match,api.matchReview(match),'bp'),'correct');
api.updateMatch(match,{evidence:{...r.evidence,bp:'replacement'}});
r=api.matchReview(match);assert.equal(r.bp_slots[0].name,null,'source change reopens identity');
assert.equal(api.grade(match,r,'bp'),'stale');
api.selectCandidate(match,0,'m:bp:0','c');assert.match(alerts.pop(),/来源已改变/);
const event=(key,extra={})=>({key,target:{tagName:'BODY'},preventDefault(){this.prevented=true;},...extra});
api.keyboard(event('7'));assert.equal(api.frameReview(frames[0]).page_type,'history');
api.keyboard(event('n',{altKey:true}));assert.equal(api.frameReview(frames[0]).mode,'non_target');
api.keyboard(event('n'));assert.equal(api.frameReview(frames[0]).should_capture,'no');
const before=api.getState().revision;api.keyboard(event('1',{target:{tagName:'INPUT'}}));assert.equal(api.getState().revision,before);
api.keyboard(event('Enter'));assert.equal(api.frameReview(frames[0]).status,'confirmed');
assert.equal(api.validate(api.getState()),true);
assert.equal(api.classificationReport().history_truth,1);assert.equal(api.classificationReport().models.full_model_untrained_hash.denominator,2);
const reloaded=harness(packet,storage);assert.equal(reloaded.api.getState().revision,api.getState().revision,'refresh must not overwrite newer local edits with r968');assert.equal(reloaded.api.frameReview(frames[0]).page_type,'history');
const badFingerprint=JSON.parse(JSON.stringify(api.getState()));badFingerprint.candidate_fingerprint='other';assert.equal(api.validate(badFingerprint),false);
console.log('v2 migration, human/candidate isolation, provenance, stale scores, shortcuts OK');
if(process.argv[2]){
 const html=fs.readFileSync(process.argv[2],'utf8');
 const real=JSON.parse(html.match(/<script id="capture-review-data" type="application\/json">([\s\S]*?)<\/script>/)[1]);
 const h=harness(real);assert.equal(h.api.validate(h.api.getState()),true);assert.equal(h.element('load-warning').textContent,'');
 assert.equal(h.api.classificationReport().page_truth,711);assert.equal(h.api.getState().revision,969);
 assert.equal(real.identities.items.length,390);assert.equal(real.matches.length,20);
 for(const m of real.matches){assert.equal(h.api.matchReview(m).bp_slots.length,10);assert.equal(h.api.matchReview(m).bp_slots.filter(s=>s.name).length,0);}
 const candidate=real.identities.items.find(i=>i.candidates.length),m=real.matches.find(m=>m.match_id===candidate.match_id);
 h.api.selectCandidate(m,0,candidate.item_id,candidate.candidates[0].character_id);
 assert.equal(h.api.validate(h.api.getState()),true);assert.equal(h.api.matchReview(m).bp_slots[0].identity_source,'candidate');
 console.log('Real batch: 770 frames, 711 truths preserved, 20 matches, 390 frozen crops, candidate selection OK');
}
