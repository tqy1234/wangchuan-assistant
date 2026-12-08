'use strict';
const REVIEW=require('node:path').resolve(__dirname,'../../tools/review');

const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const {analyze,markdown}=require('../../tools/review/analyze_grading_results.cjs');
const context=vm.createContext({});new vm.Script(fs.readFileSync(path.join(REVIEW,'grading_state.js'),'utf8')).runInContext(context);
const catalog=[{id:'a',name:'甲'},{id:'b',name:'乙'},{id:'c',name:'丙'}];
const candidate=id=>({character_id:id,character_name:catalog.find(c=>c.id===id).name});
function fixture(duplicate=false){
  const definitions=[
    ['i1','geometry_supported_candidate',['a','b'],'bp_art','new_unlabeled'],
    ['i2','geometry_supported_candidate',['b','a'],'history_avatar','new_unlabeled'],
    ['i3','unknown',['b','a'],'history_avatar','previous_unlabeled'],
    ['i4','unknown',['c','a'],'award_avatar','new_unlabeled'],
    ['i5','geometry_supported_candidate',['c','b'],'versus_art','duplicate_variant'],
    ['i6','geometry_supported_candidate',['a','c'],'bp_art','regression_known'],
    ['i7','unknown',[],'history_avatar','new_unlabeled']];
  if(duplicate)definitions.push(['i8','geometry_supported_candidate',['a'],'bp_art','new_unlabeled']);
  const items=definitions.map(([id,decision,ids,kind,cohort],i)=>({item_id:id,image_id:'source-'+id,decision,candidates:ids.map(candidate),
    region_kind:kind,page_type:kind==='bp_art'?'bp_complete':'history_list',cohort,
    quality_flags:i===1?['low_resolution']:[],crop_path:'crops/'+id+'.png',crop_sha256:((i===7?'1':String(i+1)).repeat(64)),bbox_px:[0,0,20,30]}));
  const packet={batch_id:'synthetic',prediction_fingerprint:'synthetic-fp',catalog,items,
    sources:items.map(item=>({image_id:item.image_id,sha256:'sha-'+item.image_id,filename:item.image_id+'.png'}))};
  const engine=context.GradingCore.createEngine(packet);
  function grade(id,verdict,name='',note=''){engine.updateDraft(id,{usable:['correct','wrong'].includes(verdict),answer_name:name,note});engine.judge(id,verdict);}
  grade('i1','correct');grade('i2','wrong','丙','照影');grade('i3','wrong','甲','不是照影');
  grade('i4','unknown','','不认识人物');grade('i5','bad_crop','','混入相邻角色');grade('i6','wrong');
  if(duplicate)grade('i8','correct');
  return {packet,review:engine.exportReview()};
}
const data=fixture();data.review.statistics.overall.top1_rate=1; // Must not be trusted.
const claims=[{character_id:'a',sha256:'1'.repeat(64),image_role:'bp_frame'},
              {character_id:'b',sha256:'2'.repeat(64),image_role:'avatar'}];
const {analysis,intake_plan:plan}=analyze(data.packet,data.review,claims);
assert.equal(analysis.statistics.overall.total,7);
assert.equal(analysis.statistics.overall.reviewed,6);
assert.equal(analysis.statistics.overall.scoreable,4);
assert.equal(analysis.statistics.overall.top1_rate,.25);
assert.equal(analysis.statistics.overall.top3_labeled,3);
assert.equal(analysis.statistics.overall.top3_hits,2);
assert.equal(analysis.statistics.fresh_uploads.top1_rate,.5);
assert.equal(analysis.diagnostic_counts.supported_but_wrong,2);
assert.equal(analysis.diagnostic_counts.rerank_errors,1);
assert.equal(analysis.diagnostic_counts.retrieval_misses,1);
assert.equal(analysis.diagnostic_counts.wrong_without_truth,1);
assert.equal(plan.proposed_material_count,3);
assert.equal(plan.confirmed_region_count,3);
assert.equal(plan.excluded.unknown,1);assert.equal(plan.excluded.bad_crop,1);assert.equal(plan.excluded.ungraded,1);
const avatarC=plan.materials.find(m=>m.character_id==='c');
assert.equal(avatarC.image_role,'avatar');assert.equal(avatarC.proposed_appearance_kind,'zhaoying');
assert.equal(avatarC.label_state,'conflict');assert.equal(avatarC.identity_conflicts.length,1);
assert.equal(plan.materials.find(m=>m.character_id==='a'&&m.image_role==='bp_frame').reused_prior_claim,true);
assert.equal(plan.materials.find(m=>m.character_id==='a'&&m.image_role==='avatar').proposed_appearance_kind,'unknown');
assert(plan.materials.every(m=>m.reference_state==='disabled'&&!m.eligible_for_reference&&m.requires_role_confirmation));
assert.equal(plan.database_changes_applied,false);
assert.equal(plan.unique_character_count,2);
assert.equal(plan.by_role.bp_frame,1);assert.equal(plan.by_role.avatar,2);
assert.equal(plan.reused_material_count,1);
assert.equal(plan.identity_conflict_material_count,1);
assert.equal(plan.proposed_new_material_count,1);
const duplicated=fixture(true),second=analyze(duplicated.packet,duplicated.review);
assert.equal(second.intake_plan.proposed_material_count,3);
assert.equal(second.intake_plan.confirmed_region_count,4);
assert.equal(second.intake_plan.materials.find(m=>m.character_id==='a'&&m.image_role==='bp_frame').origins.length,2);
assert.equal(second.intake_plan.prior_claims_checked,false);
assert.equal(second.intake_plan.proposed_new_material_count,null);
assert(markdown(second).includes('尚未提供现有素材声明快照'));
assert(markdown({analysis,intake_plan:plan}).includes('已与传入的来源声明快照比较'));
assert.throws(()=>analyze(data.packet,{...data.review,prediction_fingerprint:'wrong'}),/批次/);
console.log('PASS: actual verdicts override editable summaries, denominators and cohorts, rejection/reranking diagnostics, wrong-label routing, role/appearance separation, exact-note handling, deduplication, conflict proposal, disabled references, and foreign-batch rejection. Synthetic tests only; no user grading metrics asserted.');
