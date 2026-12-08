'use strict';
const REVIEW=require('node:path').resolve(__dirname,'../../tools/review');

const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),crypto=require('node:crypto');
require('../../tools/review/grading_state.js');require('../../tools/review/match_grading_state.js');
const {evaluate,canonical}=require('../../tools/review/eval_match_grading.cjs');
function fixture(){
  const catalog=['甲','乙','丙','丁','戊','己'].map((name,position)=>({id:String(position),name}));
  const packet={kind:'match-grading-predictions',schema_version:1,batch_id:'fixture',session_id:'session',history_row_max:7,
    prediction_fingerprint:'pending',catalog,sources:[],matches:[],items:[]};
  for(let position=1;position<=2;position++){
    const match={id:'match-'+position,position,partition:position===1?'calibration':'held_out',observed_span_seconds:90,evidence:[]};
    for(const role of ['lineup','versus','battle','history']){const frame_id=match.id+role;packet.sources.push({image_id:frame_id,sha256:frame_id,captured_at:'2026-11-29T10:00:00Z'});match.evidence.push({role,frame_id});}
    packet.matches.push(match);
    for(const page_type of ['bp_complete','versus'])for(let slot=0;slot<10;slot++){
      const character=catalog[slot%5];packet.items.push({item_id:`${match.id}:${page_type}:${slot}`,match_id:match.id,page_type,
        screen_side:slot<5?'left':'right',slot_index:slot%5+1,image_id:match.evidence[0].frame_id,bbox_px:[0,0,20,30],
        cohort:match.partition,region_kind:'art',decision:'geometry_supported_candidate',joint_proposed_character_id:character.id,
        candidates:[{character_id:character.id,character_name:character.name,inliers:20,inlier_ratio:.75},
          {character_id:'5',character_name:'己',inliers:8,inlier_ratio:.35}],assigned_character_id:null});
    }
  }
  packet.prediction_fingerprint=crypto.createHash('sha256').update(JSON.stringify(canonical(Object.fromEntries(Object.entries(packet).filter(([key])=>key!=='prediction_fingerprint'))))).digest('hex');
  return packet;
}
const packet=fixture(),review=MatchGrading.create(packet),before=JSON.stringify(packet);
assert.equal(review.report().by_page.bp_complete.all.top1_accuracy,null);
assert.equal(review.report().by_page.bp_complete.all.scored_teams,0);
for(const item of packet.items.filter(item=>item.match_id==='match-1'&&item.page_type==='bp_complete'&&item.screen_side==='left')){
  review.updateDraft(item.item_id,{usable:true});review.judge(item.item_id,'correct');
}
assert.equal(review.report().by_page.bp_complete.calibration.top1_accuracy,1);
assert.equal(review.report().by_page.bp_complete.calibration.team_accuracy,1);
assert.equal(review.report().by_page.bp_complete.held_out.top1_accuracy,null);
const corrected=packet.items.find(item=>item.match_id==='match-2'&&item.page_type==='bp_complete');
review.updateDraft(corrected.item_id,{answer_name:'己',usable:true});review.judge(corrected.item_id,'wrong');
assert.equal(review.report().by_page.bp_complete.held_out.top1_accuracy,0);
assert.equal(review.report().by_page.bp_complete.held_out.top3_accuracy,1);
const second=packet.items.find(item=>item.match_id==='match-2'&&item.page_type==='bp_complete'&&item.slot_index===2);
review.updateDraft(second.item_id,{answer_name:'己',usable:true});assert.throws(()=>review.judge(second.item_id,'wrong'),/重复/);
review.updateDraft(second.item_id,{note:'原图信息不足'});review.judge(second.item_id,'unknown');
assert.equal(review.report().by_page.bp_complete.held_out.unknown,1);
review.setMissingReason(second.item_id,'bp_not_locked');
assert.equal(review.summary('match-2').lineups.screen_left[1].missing_reason,'bp_not_locked');
assert.equal(review.report().by_page.bp_complete.held_out.missing_reason_counts.bp_not_locked,1);
assert.throws(()=>review.setMissingReason(corrected.item_id,'bp_not_locked'),/判卷不符/);
assert.throws(()=>review.setMissingReason(second.item_id,'guessed'),/判卷不符/);
const metadata=review.metadata('match-1');metadata.result='win';metadata.result_verified=true;metadata.result_frame_id='match-1history';
assert.throws(()=>review.saveMatch('match-1',metadata),/同局/);
metadata.group_verified=true;assert.throws(()=>review.saveMatch('match-1',metadata),/战绩行/);
metadata.history_row=7;review.saveMatch('match-1',metadata);
assert.equal(review.summary('match-1').result.read_by,'human');assert.equal(review.summary('match-1').actual_match_duration_seconds,null);
assert(review.summary('match-1').missing.includes('lineup_names'));assert.equal(review.summary('match-1').lineups.screen_left[0].name,'甲');
const exported=review.exportReview(),restored=MatchGrading.create(fixture());restored.importReview(exported);
assert.deepEqual(restored.report(),review.report());assert.equal(JSON.stringify(packet),before);
const stable=JSON.stringify(restored.exportReview().matches);
for(const mutate of [value=>{value.batch_id='foreign';},value=>{value.matches['match-1'].result_frame_id='match-1battle';},
  value=>{value.missing_reasons[corrected.item_id]='bp_not_locked';},value=>{value.missing_reasons[second.item_id]='guessed';},
  value=>{Object.values(value.character_review.judgments)[0].ground_truth_character_id='not-in-catalog';},
  value=>{value.character_review.source_fingerprints[0].sha256='wrong';},value=>{value.revision=0;}]){
  const forged=JSON.parse(JSON.stringify(exported));mutate(forged);assert.throws(()=>restored.importReview(forged));
  assert.equal(JSON.stringify(restored.exportReview().matches),stable);
  assert.equal(restored.state.missing_reasons[second.item_id],'bp_not_locked');
}
const legacy=JSON.parse(JSON.stringify(exported));delete legacy.missing_reasons;
const oldReview=MatchGrading.create(fixture());oldReview.importReview(legacy);
assert.equal(oldReview.summary('match-2').lineups.screen_left[1].missing_reason,null);
restored.updateDraft(second.item_id,{usable:true});restored.judge(second.item_id,'correct');
assert.equal(restored.summary('match-2').lineups.screen_left[1].missing_reason,null);
const reopened=MatchGrading.create(fixture());reopened.importReview(exported);
reopened.updateDraft(second.item_id,{note:'重新核对'});
assert.equal(reopened.state.missing_reasons[second.item_id],undefined);
MatchGrading.create(fixture()).importReview(reopened.exportReview());
const noLineup=fixture();noLineup.items=noLineup.items.filter(item=>item.page_type!=='bp_complete');
noLineup.matches[0].evidence=noLineup.matches[0].evidence.filter(slot=>slot.role!=='lineup');
assert(MatchGrading.create(noLineup).summary('match-1').lineups.screen_left.every(slot=>slot.missing_reason==='not_captured'&&slot.frame_id===null));
assert.equal(evaluate(fixture()).by_page.bp_complete.all.top1_accuracy,null);
const forgedPacket=fixture();forgedPacket.items[0].candidates[0].character_name='伪造';assert.throws(()=>evaluate(forgedPacket),/指纹/);
const template=fs.readFileSync(path.join(REVIEW,'match_grading_page.template.html'),'utf8');
const ui=fs.readFileSync(path.join(REVIEW,'match_grading_ui.js'),'utf8');new vm.Script(ui);
const ids=new Set([...template.matchAll(/id="([a-z-]+)"/g)].map(match=>match[1]));
for(const match of ui.matchAll(/lookup\('([a-z-]+)'\)/g))assert(ids.has(match[1]),match[1]);
console.log('PASS frozen predictions, human labels, team metrics, held-out partitions, atomic recovery, evidence guards and UI contract.');

if(process.argv[2]){
  const html=fs.readFileSync(process.argv[2],'utf8'),dataText=html.match(/<script id="match-data" type="application\/json">([\s\S]*?)<\/script>/)[1];
  const bundle=JSON.parse(dataText),scripts=['grading_state.js','match_grading_state.js','match_grading_ui.js'].map(name=>fs.readFileSync(path.join(REVIEW,name),'utf8'));
  // Imported HTML contributes data only, not executable scripts.
  class Node{
    constructor(tag='div'){this.tagName=tag;this.children=[];this.listeners={};this.dataset={};this.value='';this.checked=false;this.textContent='';this.classList={toggle(){}};}
    get firstChild(){return this.children[0];}
    append(...children){this.children.push(...children);}
    replaceChildren(...children){this.children=children;}
    setAttribute(key,value){this[key]=value;}
    addEventListener(name,handler){this.listeners[name]=handler;}
    click(){this.listeners.click?.();}
  }
  const nodes=new Map([...ids].map(id=>[id,new Node()]));nodes.get('match-data').textContent=dataText;nodes.get('page').value='bp_complete';
  const document={getElementById:id=>nodes.get(id),createElement:tag=>new Node(tag),createTextNode:text=>({textContent:text})};
  const saved=new Map(),context=vm.createContext({document,console,localStorage:{setItem:(key,value)=>saved.set(key,value),getItem:key=>saved.get(key)},
    URL:{createObjectURL:()=> 'blob:test',revokeObjectURL(){}},Blob:class{},setTimeout:()=>0});
  for(const script of scripts)new vm.Script(script).runInContext(context);
  const actual=context.__matchGradingDebug.review;
  assert.equal(nodes.get('matches').children.length,bundle.packet.matches.length);
  assert.equal(nodes.get('images').children.length,4);assert.equal(nodes.get('cards').children.length,10);
  const card=nodes.get('cards').children[0],label=card.children.find(node=>node.tagName==='label');
  label.children[0].checked=true;label.children[0].listeners.change();
  card.children.at(-1).children.find(button=>button.textContent==='首选正确').click();
  assert.equal(Object.keys(actual.engine.state.judgments).length,1);
  const unknownCard=nodes.get('cards').children[1],reason=unknownCard.children.find(node=>node.tagName==='select');
  reason.value='bp_not_locked';reason.listeners.change();
  unknownCard.children.at(-1).children.find(button=>button.textContent==='无法判断').click();
  assert.equal(actual.state.missing_reasons[unknownCard.dataset.item],'bp_not_locked');
  const roundTrip=context.MatchGrading.create(bundle.packet);roundTrip.importReview(actual.exportReview());
  assert.equal(roundTrip.state.missing_reasons[unknownCard.dataset.item],'bp_not_locked');
  assert(saved.size);nodes.get('matches').children.at(-1).click();
  assert(nodes.get('heading').textContent.includes('第 '+bundle.packet.matches.length+' 局'));
  nodes.get('page').value='versus';nodes.get('page').listeners.change();
  assert(nodes.get('cards').children[0].dataset.item.includes('versus'));
  nodes.get('export').click();
  assert.equal(bundle.packet.items.every(item=>item.assigned_character_id===null),true);
  console.log('PASS generated match page DOM smoke and explicit confirmation; synthetic labels stay inside this test VM.');
}
