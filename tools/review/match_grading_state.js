/* Match-level review wraps the existing frozen-prediction grading engine. */
(function(root){
'use strict';
const copy=value=>JSON.parse(JSON.stringify(value));
const missingReasons=['bp_not_locked','bp_unreadable','versus_pending','not_captured'];
function create(packet){
  const engine=root.GradingCore.createEngine(packet);
  const matches=new Map(packet.matches.map(match=>[match.id,match]));
  const state={matches:Object.create(null),missing_reasons:Object.create(null),history:[],revision:0,lastExportedRevision:-1};
  const empty=()=>({group_verified:false,evidence_reviewed:false,our_side:'unknown',result:null,
    result_frame_id:null,history_row:null,result_verified:false,note:''});
  function metadata(id){if(!matches.has(id))throw new Error('对局不属于当前批次');return copy(state.matches[id]||empty());}
  function validate(id,value){
    const match=matches.get(id);if(!match||!value||typeof value!=='object'||Array.isArray(value))throw new Error('对局确认格式无效');
    if(Object.keys(value).sort().join()!==Object.keys(empty()).sort().join())throw new Error('对局确认字段无效');
    if(typeof value.group_verified!=='boolean'||typeof value.evidence_reviewed!=='boolean'||typeof value.result_verified!=='boolean'
      ||!['unknown','left','right'].includes(value.our_side)||![null,'win','loss'].includes(value.result)
      ||typeof value.note!=='string'||value.note.length>4000)throw new Error('对局确认内容无效');
    if(value.result===null){if(value.result_frame_id!==null||value.history_row!==null||value.result_verified)throw new Error('未知结果不能声明已核对证据');}
    else{
      const evidence=match.evidence.find(slot=>slot.frame_id===value.result_frame_id&&['result','history'].includes(slot.role));
      if(!evidence||!value.result_verified||!value.group_verified)throw new Error('请核对同局及胜负来源');
      if(evidence.role==='history'&&(!Number.isSafeInteger(value.history_row)||value.history_row<1||value.history_row>packet.history_row_max))throw new Error('请指定并核对战绩行');
      if(evidence.role==='result'&&value.history_row!==null)throw new Error('结算页不能附战绩行');
    }
  }
  function saveMatch(id,value){validate(id,value);const before=metadata(id);state.matches[id]=copy(value);state.revision++;
    state.history.push({revision:state.revision,match_id:id,before,after:copy(value),at:new Date().toISOString()});}
  function uniqueTruths(judgments){const teams=new Map();for(const item of packet.items){
    const identity=judgments[item.item_id]?.ground_truth_character_id;if(!identity)continue;
    const key=[item.match_id,item.page_type,item.screen_side].join(':');if(!teams.has(key))teams.set(key,new Set());
    if(teams.get(key).has(identity))throw new Error('同侧五卡出现重复的人工身份，请先纠正冲突卡位');teams.get(key).add(identity);
  }}
  function updateDraft(id,value){engine.updateDraft(id,value);if(!engine.state.judgments[id])delete state.missing_reasons[id];state.revision++;}
  function validateReasons(reasons,judgments){
    if(!reasons||typeof reasons!=='object'||Array.isArray(reasons))throw new Error('缺失原因格式无效');
    for(const [id,reason] of Object.entries(reasons)){
      const item=packet.items.find(entry=>entry.item_id===id),record=judgments[id];
      if(!item||!missingReasons.includes(reason)||!['unknown','bad_crop'].includes(record?.verdict)
        ||record.ground_truth_character_id||(['bp_not_locked','bp_unreadable'].includes(reason)&&item.page_type!=='bp_complete'))throw new Error('缺失原因与卡位判卷不符');
    }
  }
  function setMissingReason(id,reason){
    if(!packet.items.some(item=>item.item_id===id))throw new Error('卡位不属于当前批次');
    if(reason===null)delete state.missing_reasons[id];
    else{validateReasons({[id]:reason},engine.state.judgments);state.missing_reasons[id]=reason;}
    state.revision++;
  }
  function judge(id,verdict){
    const item=packet.items.find(entry=>entry.item_id===id),draft=engine.draftFor(id);
    const identity=verdict==='correct'?item.candidates[0]?.character_id:verdict==='wrong'?packet.catalog.find(character=>character.name===draft.answer_name.trim())?.id:null;
    uniqueTruths({...engine.state.judgments,[id]:{ground_truth_character_id:identity}});
    const record=engine.judge(id,verdict);delete state.missing_reasons[id];state.revision++;return record;
  }
  function statistics(subset=packet.items){
    const known=subset.filter(item=>{const record=engine.state.judgments[item.item_id];return record?.region_usable&&record.ground_truth_character_id;});
    const supported=known.filter(item=>item.joint_proposed_character_id);
    const top1=known.filter(item=>item.candidates[0]?.character_id===engine.state.judgments[item.item_id].ground_truth_character_id).length;
    const top3=known.filter(item=>item.candidates.some(candidate=>candidate.character_id===engine.state.judgments[item.item_id].ground_truth_character_id)).length;
    const joint=supported.filter(item=>item.joint_proposed_character_id===engine.state.judgments[item.item_id].ground_truth_character_id).length;
    const teams=new Map();for(const item of subset){const key=[item.match_id,item.page_type,item.screen_side].join(':');if(!teams.has(key))teams.set(key,[]);teams.get(key).push(item);}
    let scoredTeams=0,correctTeams=0;
    for(const team of teams.values()){
      if(team.length!==5||team.some(item=>!known.includes(item)))continue;
      scoredTeams++;correctTeams+=Number(team.every(item=>item.candidates[0]?.character_id===engine.state.judgments[item.item_id].ground_truth_character_id));
    }
    const reviewed=subset.filter(item=>engine.state.judgments[item.item_id]);
    const missing_reason_counts=Object.fromEntries(missingReasons.map(reason=>[reason,subset.filter(item=>state.missing_reasons[item.item_id]===reason).length]));
    return {total:subset.length,reviewed:reviewed.length,known:known.length,unreviewed:subset.length-reviewed.length,missing_reason_counts,
      unknown:reviewed.filter(item=>engine.state.judgments[item.item_id].verdict==='unknown').length,
      bad_crop:reviewed.filter(item=>engine.state.judgments[item.item_id].verdict==='bad_crop').length,
      label_coverage:subset.length?known.length/subset.length:null,top1_correct:top1,top1_accuracy:known.length?top1/known.length:null,
      top3_accuracy:known.length?top3/known.length:null,joint_scored:supported.length,joint_precision:supported.length?joint/supported.length:null,
      proposed_coverage:subset.length?subset.filter(item=>item.joint_proposed_character_id).length/subset.length:null,
      total_teams:teams.size,scored_teams:scoredTeams,team_correct:correctTeams,team_accuracy:scoredTeams?correctTeams/scoredTeams:null};
  }
  function report(){const output={};for(const page of new Set(packet.items.map(item=>item.page_type))){
    output[page]={};for(const partition of ['all','calibration','held_out'])output[page][partition]=statistics(packet.items.filter(item=>item.page_type===page&&(partition==='all'||item.cohort===partition)));}
    return {by_page:output,thresholds_calibrated:false,independent_session_test:false,truth_source:'explicit_human_review',
      note:'未判和未知单独报告；整队全对率仅统计五个身份均有人工真值的队伍，分母及覆盖数单列。'};}
  function summary(id){
    const match=matches.get(id),review=metadata(id),sources=new Map(packet.sources.map(source=>[source.image_id,source]));
    const lineups={};
    for(const side of ['left','right'])lineups['screen_'+side]=Array.from({length:5},(_,offset)=>{
      const item=packet.items.find(item=>item.match_id===id&&item.page_type==='bp_complete'&&item.screen_side===side&&item.slot_index===offset+1);
      const truth=item&&engine.state.judgments[item.item_id];return {slot:offset+1,character_id:truth?.ground_truth_character_id||null,
        name:truth?.ground_truth_character_name||null,status:truth?.ground_truth_character_id?'human_confirmed':'unconfirmed',
        missing_reason:item?(state.missing_reasons[item.item_id]||null):'not_captured',
        frame_id:item?.image_id||null,bbox_px:item?.bbox_px||null};});
    const outcome=review.result?{value:review.result,frame_id:review.result_frame_id,history_row:review.history_row,read_by:'human'}:
      {value:null,frame_id:null,history_row:null,read_by:null};
    const missing=[];if(!review.group_verified)missing.push('group_confirmation');if(!review.evidence_reviewed)missing.push('evidence_review');
    if(review.our_side==='unknown')missing.push('our_side');if(!review.result)missing.push('result');
    if(Object.values(lineups).some(team=>team.length!==5||team.some(slot=>!slot.character_id)))missing.push('lineup_names');
    for(const role of ['lineup','versus','battle'])if(!match.evidence.some(slot=>slot.role===role))missing.push(role+'_frame');
    return {session_id:packet.session_id,candidate_match:match.position,group_confirmation:review.group_verified?'human_confirmed':'unreviewed',
      observed_span_seconds:match.observed_span_seconds,actual_match_duration_seconds:null,our_side:review.our_side,
      evidence:match.evidence.map(slot=>({...slot,association_confirmed:slot.role==='history'?
        review.group_verified&&review.result_verified&&review.result_frame_id===slot.frame_id:review.group_verified,
        sha256:sources.get(slot.frame_id).sha256,captured_at:sources.get(slot.frame_id).captured_at})),
      lineups,result:outcome,missing,review_status:missing.length?'incomplete':'human_reviewed',notes:review.note};
  }
  function exportReview(){state.lastExportedRevision=state.revision;return {kind:'match-session-grading',schema_version:1,
    batch_id:packet.batch_id,prediction_fingerprint:packet.prediction_fingerprint,revision:state.revision,
    exported_at:new Date().toISOString(),character_review:engine.exportReview(),matches:copy(state.matches),history:copy(state.history),missing_reasons:copy(state.missing_reasons),
    summaries:packet.matches.map(match=>summary(match.id)),metrics:report(),automatic_database_write:false,reference_library_modified:false};}
  function importReview(value){
    if(!value||value.kind!=='match-session-grading'||value.schema_version!==1||value.batch_id!==packet.batch_id||value.prediction_fingerprint!==packet.prediction_fingerprint)throw new Error('不是当前冻结批次的判卷文件');
    if(!Number.isSafeInteger(value.revision)||value.revision<0||state.revision>value.revision)throw new Error('旧进度不能覆盖较新修订');
    if(!value.matches||typeof value.matches!=='object'||Array.isArray(value.matches))throw new Error('对局确认格式无效');
    for(const [id,entry] of Object.entries(value.matches))validate(id,entry);
    if(!Array.isArray(value.history)||value.history.length>20000||value.history.some(entry=>!matches.has(entry.match_id)||!Number.isSafeInteger(entry.revision)||entry.revision>value.revision))throw new Error('确认历史无效');
    if(!value.character_review||value.character_review.revision>value.revision)throw new Error('卡位修订与对局修订不符');
    uniqueTruths(value.character_review.judgments||{});
    const reasons=value.missing_reasons===undefined?{}:value.missing_reasons;
    validateReasons(reasons,value.character_review.judgments||{});
    engine.importReview(value.character_review);
    state.matches=Object.assign(Object.create(null),copy(value.matches));state.missing_reasons=Object.assign(Object.create(null),copy(reasons));state.history=copy(value.history);state.revision=value.revision;state.lastExportedRevision=value.revision;
  }
  return {packet,engine,state,metadata,saveMatch,updateDraft,judge,setMissingReason,statistics,report,summary,exportReview,importReview};
}
root.MatchGrading={create};
})(globalThis);
