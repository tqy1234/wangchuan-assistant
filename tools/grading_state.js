/* Pure grading state. Predictions are frozen; human verdicts are separate. */
(function(root){
'use strict';
const copy=value=>JSON.parse(JSON.stringify(value));
function freeze(value){if(value&&typeof value==='object'&&!Object.isFrozen(value)){Object.values(value).forEach(freeze);Object.freeze(value);}return value;}
function createEngine(packet){
  freeze(packet);
  const items=new Map(packet.items.map(item=>[item.item_id,item]));
  const catalog=new Map(packet.catalog.map(c=>[c.id,c]));
  const names=new Map(packet.catalog.map(c=>[c.name,c]));
  const state={judgments:Object.create(null),drafts:Object.create(null),history:[],undoStack:[],revision:0,lastExportedRevision:-1};
  const now=()=>new Date().toISOString();
  function itemFor(id){const item=items.get(id);if(!item)throw new Error('题目不属于当前批次。');return item;}
  function draftFor(id){itemFor(id);return state.drafts[id]||{answer_name:'',note:'',usable:false};}
  function event(action,id,before,after){state.revision++;state.history.push({revision:state.revision,action,item_id:id,before:copy(before),after:copy(after),at:now()});}
  function updateDraft(id,patch){
    itemFor(id);const before=copy(draftFor(id));
    for(const key of Object.keys(patch))if(!['answer_name','note','usable'].includes(key))throw new Error('草稿字段无效。');
    const next={...before,...patch};
    if(typeof next.answer_name!=='string'||next.answer_name.length>100||typeof next.note!=='string'||next.note.length>4000||typeof next.usable!=='boolean')throw new Error('输入格式或长度无效。');
    if(JSON.stringify(before)===JSON.stringify(next))return;
    if(state.judgments[id]){state.undoStack.push({id,judgment:copy(state.judgments[id]),draft:copy(before)});event('reopen',id,state.judgments[id],null);delete state.judgments[id];}
    else state.revision++;
    state.drafts[id]=next;
  }
  function validateRecord(id,record){
    const item=itemFor(id),first=item.candidates[0]||null;
    if(!['correct','wrong','unknown','bad_crop'].includes(record.verdict))throw new Error('判卷类型无效。');
    if(record.item_id!==id||record.original_top1_id!==(first?first.character_id:null))throw new Error('判卷与原始第一候选不一致。');
    if(typeof record.note!=='string'||record.note.length>4000||typeof record.region_usable!=='boolean')throw new Error('判卷字段无效。');
    const truth=record.ground_truth_character_id;
    if(truth!==null&&!catalog.has(truth))throw new Error('正确名士不在当前目录中。');
    if(record.verdict==='correct'&&(!first||truth!==first.character_id||!record.region_usable))throw new Error('判对必须有第一候选并确认裁剪可判。');
    if(record.verdict==='wrong'&&(!record.region_usable||truth!==null&&first&&truth===first.character_id))throw new Error('纠正结果与判错声明矛盾。');
    if(record.verdict==='wrong'&&!first&&!truth)throw new Error('没有候选时，请填写正确名士以记录漏识，或标记无法判断。');
    if(['unknown','bad_crop'].includes(record.verdict)&&(truth!==null||!record.note.trim()))throw new Error('无法判断或裁剪有问题须填写原因。');
    if(record.verdict==='bad_crop'&&record.region_usable)throw new Error('坏裁剪不能同时声明可判。');
    if(record.ground_truth_character_name!==null&&record.ground_truth_character_name!==catalog.get(truth)?.name)throw new Error('名士名称与ID不一致。');
  }
  function judge(id,verdict){
    const item=itemFor(id),draft=copy(draftFor(id)),first=item.candidates[0]||null;
    const selected=draft.answer_name.trim()?names.get(draft.answer_name.trim()):null;
    if(['correct','wrong'].includes(verdict)&&draft.answer_name.trim()&&!selected)throw new Error('请从名士目录选择完整姓名。');
    if(['correct','wrong'].includes(verdict)&&!draft.usable)throw new Error('请先确认裁剪足以判定人物。');
    if(verdict==='correct'&&selected&&selected.id!==first?.character_id)throw new Error('填写的正确名士不是第一候选，应判错并保存纠正。');
    let truth=verdict==='correct'?(first?.character_id||null):verdict==='wrong'?(selected?.id||null):null;
    const record={item_id:id,verdict,ground_truth_character_id:truth,ground_truth_character_name:catalog.get(truth)?.name||null,
      original_top1_id:first?.character_id||null,note:draft.note.trim(),region_usable:verdict==='bad_crop'?false:draft.usable,
      updated_at:now(),revision:state.revision+1};
    validateRecord(id,record);
    state.undoStack.push({id,judgment:copy(state.judgments[id]||null),draft:copy(draftFor(id))});
    event('judge',id,state.judgments[id]||null,record);state.judgments[id]=record;
    state.drafts[id]={answer_name:record.ground_truth_character_name||'',note:record.note,usable:record.region_usable};
    return copy(record);
  }
  function clear(id){itemFor(id);state.undoStack.push({id,judgment:copy(state.judgments[id]||null),draft:copy(draftFor(id))});event('clear',id,state.judgments[id]||null,null);delete state.judgments[id];delete state.drafts[id];}
  function undo(){const previous=state.undoStack.pop();if(!previous)return null;event('undo',previous.id,state.judgments[previous.id]||null,previous.judgment);if(previous.judgment)state.judgments[previous.id]=previous.judgment;else delete state.judgments[previous.id];state.drafts[previous.id]=previous.draft;return previous.id;}
  function statistics(subset=packet.items){
    const out={total:subset.length,reviewed:0,correct:0,wrong:0,unknown:0,bad_crop:0,scoreable:0,
      top3_labeled:0,top3_hits:0,geometry_supported:0,supported_judged:0,supported_correct:0,rejected_but_known:0};
    for(const item of subset){
      const supported=item.decision==='geometry_supported_candidate';out.geometry_supported+=Number(supported);
      const record=state.judgments[item.item_id];if(!record)continue;
      out.reviewed++;out[record.verdict]++;
      if(['correct','wrong'].includes(record.verdict)){
        out.scoreable++;
        if(supported){out.supported_judged++;out.supported_correct+=Number(record.verdict==='correct');}
        if(record.ground_truth_character_id){
          out.top3_labeled++;
          out.top3_hits+=Number(item.candidates.some(c=>c.character_id===record.ground_truth_character_id));
          out.rejected_but_known+=Number(!supported);
        }
      }
    }
    return {...out,ungraded:out.total-out.reviewed,top1_rate:out.scoreable?out.correct/out.scoreable:null,
      top3_rate:out.top3_labeled?out.top3_hits/out.top3_labeled:null,
      supported_precision:out.supported_judged?out.supported_correct/out.supported_judged:null};
  }
  function grouped(field){const output={};for(const key of new Set(packet.items.map(item=>item[field])))output[key]=statistics(packet.items.filter(item=>item[field]===key));return output;}
  function exportReview(){
    const output={kind:'wiki-vector-grading',schema_version:1,batch_id:packet.batch_id,
      prediction_fingerprint:packet.prediction_fingerprint,exported_at:now(),revision:state.revision,
      source_fingerprints:packet.sources.map(s=>({image_id:s.image_id,sha256:s.sha256})),
      judgments:copy(state.judgments),drafts:copy(state.drafts),history:copy(state.history),
      statistics:{overall:statistics(),by_page:grouped('page_type'),by_region:grouped('region_kind'),by_cohort:grouped('cohort')},
      scoring_note:'仅已判对/错进入首候选分母；Top3仅统计明确正确身份；区域不是独立对局。',
      original_predictions_modified:false,automatic_database_write:false};
    state.lastExportedRevision=state.revision;return output;
  }
  function importReview(payload){
    if(!payload||payload.kind!=='wiki-vector-grading'||payload.schema_version!==1||payload.batch_id!==packet.batch_id||payload.prediction_fingerprint!==packet.prediction_fingerprint)throw new Error('不是当前截图/预测批次的判卷文件，未覆盖现有进度。');
    if(!Number.isSafeInteger(payload.revision)||payload.revision<0)throw new Error('判卷修订版本无效。');
    if(state.revision>payload.revision&&state.revision!==state.lastExportedRevision)throw new Error('导入文件比当前未导出的修改旧。请先导出当前进度，再恢复旧文件。');
    const expected=JSON.stringify(packet.sources.map(s=>[s.image_id,s.sha256]).sort());
    if(!Array.isArray(payload.source_fingerprints)||JSON.stringify(payload.source_fingerprints.map(s=>[s.image_id,s.sha256]).sort())!==expected)throw new Error('原图指纹清单与当前批次不符。');
    if(!payload.judgments||typeof payload.judgments!=='object'||Array.isArray(payload.judgments)||!payload.drafts||typeof payload.drafts!=='object'||Array.isArray(payload.drafts))throw new Error('判卷内容格式无效。');
    const judgments=Object.create(null),drafts=Object.create(null);
    for(const [id,record] of Object.entries(payload.judgments)){
      validateRecord(id,record);
      if(!Number.isSafeInteger(record.revision)||record.revision<1||record.revision>payload.revision||typeof record.updated_at!=='string'||!Number.isFinite(Date.parse(record.updated_at)))throw new Error('单题修订或时间无效。');
      judgments[id]=copy(record);
    }
    for(const [id,draft] of Object.entries(payload.drafts)){
      itemFor(id);
      if(!draft||typeof draft.answer_name!=='string'||draft.answer_name.length>100||typeof draft.note!=='string'||draft.note.length>4000||typeof draft.usable!=='boolean')throw new Error('未保存草稿格式无效。');
      drafts[id]={answer_name:draft.answer_name,note:draft.note,usable:draft.usable};
    }
    const history=payload.history||[];
    if(!Array.isArray(history)||history.length>20000||history.some(e=>!items.has(e.item_id)||!['judge','reopen','clear','undo'].includes(e.action)))throw new Error('判卷历史格式无效。');
    state.judgments=judgments;state.drafts=drafts;state.history=copy(history);state.undoStack=[];
    state.revision=payload.revision;state.lastExportedRevision=state.revision;
    return statistics();
  }
  return {state,packet,draftFor,updateDraft,judge,clear,undo,statistics,grouped,exportReview,importReview};
}
root.GradingCore={createEngine};
})(globalThis);
