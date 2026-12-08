'use strict';
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const root=path.resolve(__dirname,'..');
const context=vm.createContext({});
new vm.Script(fs.readFileSync(path.join(__dirname,'grading_state.js'),'utf8')).runInContext(context);
const ROLES={bp_art:'bp_frame',versus_art:'versus_card',history_avatar:'avatar',battle_action_avatar:'avatar',battle_active_portrait:'avatar',award_avatar:'avatar'};

function analyze(packet,review,existingClaims=null){
  const engine=context.GradingCore.createEngine(packet);
  engine.importReview(review); // Revalidate rather than trusting the exported statistics.
  const sources=new Map(packet.sources.map(s=>[s.image_id,s]));
  const cases=[],materials=new Map(),excluded={ungraded:0,unknown:0,bad_crop:0,wrong_without_truth:0,unsupported_role:0};
  const diagnostics={crop_issues:[],uncertain:[],supported_but_wrong:[],rejected_but_top1_correct:[],rerank_errors:[],retrieval_misses:[],wrong_without_truth:[]};
  for(const item of packet.items){
    const record=engine.state.judgments[item.item_id];
    if(!record){excluded.ungraded++;continue;}
    const source=sources.get(item.image_id);
    const ids=item.candidates.map(c=>c.character_id);
    const row={item_id:item.item_id,source:source.filename,source_sha256:source.sha256,
      page_type:item.page_type,region_kind:item.region_kind,cohort:item.cohort,quality_flags:item.quality_flags,
      verdict:record.verdict,true_character_id:record.ground_truth_character_id,true_character_name:record.ground_truth_character_name,
      original_top1_id:ids[0]||null,original_top1_name:item.candidates[0]?.character_name||null,
      model_decision:item.decision,note:record.note,crop_path:item.crop_path,crop_sha256:item.crop_sha256,
      bbox_px:item.bbox_px,grading_revision:record.revision};
    cases.push(row);
    if(record.verdict==='bad_crop'){excluded.bad_crop++;diagnostics.crop_issues.push(row);continue;}
    if(record.verdict==='unknown'){excluded.unknown++;diagnostics.uncertain.push(row);continue;}
    if(record.verdict==='wrong'){
      if(item.decision==='geometry_supported_candidate')diagnostics.supported_but_wrong.push(row);
      if(!record.ground_truth_character_id){excluded.wrong_without_truth++;diagnostics.wrong_without_truth.push(row);continue;}
      if(ids.includes(record.ground_truth_character_id))diagnostics.rerank_errors.push(row);
      else diagnostics.retrieval_misses.push(row);
    }
    if(record.verdict==='correct'&&item.decision!=='geometry_supported_candidate')diagnostics.rejected_but_top1_correct.push(row);
    if(!record.region_usable||!record.ground_truth_character_id)continue;
    const role=ROLES[item.region_kind];
    if(!role){excluded.unsupported_role++;continue;}
    const key=[record.ground_truth_character_id,item.crop_sha256,role].join('|');
    const origin={kind:'grading_review',batch_id:packet.batch_id,prediction_fingerprint:packet.prediction_fingerprint,
      item_id:item.item_id,decision_revision:record.revision,source_sha256:source.sha256,
      source_filename:source.filename,source_page_type:item.page_type,bbox_px:item.bbox_px,
      cohort:item.cohort,verdict:record.verdict,note:record.note};
    if(materials.has(key)){materials.get(key).origins.push(origin);continue;}
    const matching=(existingClaims||[]).filter(claim=>claim.is_effective!==false&&claim.sha256===item.crop_sha256);
    const conflicts=matching.filter(claim=>claim.character_id!==record.ground_truth_character_id);
    materials.set(key,{character_id:record.ground_truth_character_id,character_name:record.ground_truth_character_name,
      image_role:role,page_context:item.region_kind,role_confirmation:'derived_pending_batch_confirmation',
      proposed_appearance_kind:record.note.trim()==='照影'?'zhaoying':'unknown',appearance_name:null,
      appearance_claim_source:record.note.trim()==='照影'?'human_note':null,
      relative_path:item.crop_path,sha256:item.crop_sha256,quality_flags:item.quality_flags,
      label_state:conflicts.length?'conflict':'human_confirmed',reference_state:'disabled',
      eligible_for_reference:false,requires_role_confirmation:true,
      prior_claims_checked:existingClaims!==null,
      reused_prior_claim:existingClaims===null?null:matching.some(c=>c.character_id===record.ground_truth_character_id&&c.image_role===role),
      identity_conflicts:conflicts,origins:[origin]});
  }
  const fresh=packet.items.filter(i=>i.cohort==='new_unlabeled');
  const nonDuplicate=packet.items.filter(i=>!['regression_known','duplicate_variant'].includes(i.cohort));
  const result={kind:'grading-analysis',schema_version:1,batch_id:packet.batch_id,prediction_fingerprint:packet.prediction_fingerprint,
    statistics:{overall:engine.statistics(),fresh_uploads:engine.statistics(fresh),unlabeled_nonduplicate:engine.statistics(nonDuplicate),
      by_page:engine.grouped('page_type'),by_region:engine.grouped('region_kind'),by_cohort:engine.grouped('cohort'),
      low_or_partial:engine.statistics(packet.items.filter(i=>i.quality_flags.some(f=>['low_resolution','very_low_resolution','partial_crop','partial_source_row'].includes(f))))},
    diagnostic_counts:Object.fromEntries(Object.entries(diagnostics).map(([key,value])=>[key,value.length])),diagnostics,
    statistical_unit:'displayed person region, not independent match',generalization_established:false};
  const plan={kind:'visual-material-intake-proposal',schema_version:1,batch_id:packet.batch_id,
    database_changes_applied:false,prior_claims_checked:existingClaims!==null,
    role_mapping_requires_confirmation:true,production_reference_activation:false,
    proposed_material_count:materials.size,confirmed_region_count:[...materials.values()].reduce((sum,m)=>sum+m.origins.length,0),
    excluded,materials:[...materials.values()]};
  plan.unique_character_count=new Set(plan.materials.map(m=>m.character_id)).size;
  plan.by_role=Object.fromEntries([...new Set(plan.materials.map(m=>m.image_role))].map(role=>[role,plan.materials.filter(m=>m.image_role===role).length]));
  plan.reused_material_count=existingClaims===null?null:plan.materials.filter(m=>m.reused_prior_claim).length;
  plan.identity_conflict_material_count=existingClaims===null?null:plan.materials.filter(m=>m.identity_conflicts.length).length;
  plan.proposed_new_material_count=existingClaims===null?null:plan.materials.filter(m=>!m.reused_prior_claim&&!m.identity_conflicts.length).length;
  return {analysis:result,intake_plan:plan};
}

function markdown(output){
  const {analysis:a,intake_plan:p}=output;
  const ratio=(hits,total)=>total?`${(100*hits/total).toFixed(1)}%（${hits}/${total}）`:'—（分母0）';
  const pages={bp_complete:'BP 完成页',versus:'对决卡面',history_list:'历史战绩',battle:'战斗头像',victory_awards:'称号头像'};
  const row=(name,s)=>`| ${name} | ${s.total}/${s.reviewed} | ${s.correct}/${s.wrong} | ${s.unknown}/${s.bad_crop} | ${ratio(s.correct,s.scoreable)} | ${ratio(s.top3_hits,s.top3_labeled)} | ${s.supported_correct}/${s.supported_judged} |`;
  const rows=Object.entries(a.statistics.by_page).map(([name,s])=>row(pages[name]||name,s)).join('\n');
  const overall=a.statistics.overall,fresh=a.statistics.fresh_uploads,clean=a.statistics.unlabeled_nonduplicate;
  return `# 人工判卷分析\n\n批次：${a.batch_id}。逐题记录已重新校验，以下不是读取文件中可编辑的统计汇总。\n\n有效判卷 ${overall.reviewed}/${overall.total}：对 ${overall.correct}，错 ${overall.wrong}，无法判断 ${overall.unknown}，坏裁剪 ${overall.bad_crop}，未判 ${overall.ungraded}。\n\n| 页面 | 总区域/已判 | 对/错 | 未知/坏剪 | 首候选一致率 | Top3真值覆盖 | 几何支持且对/可判 |\n| --- | ---: | ---: | ---: | --- | --- | ---: |\n${rows}\n\n总体首候选：${ratio(overall.correct,overall.scoreable)}；Top3：${ratio(overall.top3_hits,overall.top3_labeled)}。新上传组首候选：${ratio(fresh.correct,fresh.scoreable)}；剔除旧回归与近重复后的首候选：${ratio(clean.correct,clean.scoreable)}。这些是区域统计，不是独立对局或盲测准确率。\n\n## 错误与拒识\n\n几何支持但判错 ${a.diagnostic_counts.supported_but_wrong}；被几何规则拒绝、但第一候选实际正确 ${a.diagnostic_counts.rejected_but_top1_correct}。有几何支持的候选在该批中的人判一致计数为 ${overall.supported_correct}/${overall.supported_judged}，不等于对未来输入的零错误保证。\n\n坏裁剪 ${a.diagnostic_counts.crop_issues}；真值在 Top3 但不居首 ${a.diagnostic_counts.rerank_errors}；明确真值未进 Top3 ${a.diagnostic_counts.retrieval_misses}；判错而缺真值 ${a.diagnostic_counts.wrong_without_truth}。诊断类别可能交叉，不能求和当总错题。\n\n## 角色素材归档预览\n\n可准备 ${p.confirmed_region_count} 个确认区域，按角色/文件哈希/用途合并为 ${p.proposed_material_count} 项，涉及 ${p.unique_character_count} 名士；用途分布：${Object.entries(p.by_role).map(([key,value])=>key+' '+value).join('、')}。\n\n${p.prior_claims_checked?`已与传入的来源声明快照比较：复用 ${p.reused_material_count}，新增 ${p.proposed_new_material_count}，精确哈希身份冲突 ${p.identity_conflict_material_count}。`:'尚未提供现有素材声明快照，不能断言没有冲突。'}用途仍需批量确认，所有参考保持 disabled，数据库未改；正式提交必须事务内重查文件和最新修订。\n\nunknown、bad_crop、缺真值的 wrong 和未判题不挂角色。Top3 分母只含明确真值；质量标记用于分层，不预先判定低清必错。\n`;
}
function main(){
  const argv=process.argv.slice(2),grading=argv[0];
  if(!grading||grading==='--help'){console.log('Usage: node tools/review/analyze_grading_results.cjs <grading.json> [--claims existing-claims.json] [--output directory]');return;}
  const review=JSON.parse(fs.readFileSync(grading,'utf8'));
  const base=path.join(root,'runtime-data','grading-batches');
  const packets=fs.readdirSync(base,{withFileTypes:true}).filter(e=>e.isDirectory()).map(e=>path.join(base,e.name,'predictions.json')).filter(fs.existsSync);
  const packet=packets.map(p=>JSON.parse(fs.readFileSync(p,'utf8'))).find(p=>p.batch_id===review.batch_id&&p.prediction_fingerprint===review.prediction_fingerprint);
  if(!packet)throw new Error('没有找到相同批次和预测指纹的冻结数据，未生成分析。');
  const value=key=>{const i=argv.indexOf(key);return i<0?null:argv[i+1];};
  const claims=value('--claims')?JSON.parse(fs.readFileSync(value('--claims'),'utf8')):null;
  const result=analyze(packet,review,claims);
  const crypto=require('node:crypto'),hash=crypto.createHash('sha256').update(fs.readFileSync(grading)).digest('hex');
  result.analysis.grading_file_sha256=hash;
  const output=value('--output')||path.join(root,'runtime-data','grading-analysis',packet.batch_id.replace(/[^a-zA-Z0-9_-]/g,'_'),hash.slice(0,12));
  fs.mkdirSync(output,{recursive:true});
  fs.writeFileSync(path.join(output,'analysis.json'),JSON.stringify(result.analysis,null,2));
  fs.writeFileSync(path.join(output,'material-intake.proposal.json'),JSON.stringify(result.intake_plan,null,2));
  fs.writeFileSync(path.join(output,'analysis.md'),markdown(result));
  console.log(JSON.stringify({output,statistics:result.analysis.statistics.overall,diagnostic_counts:result.analysis.diagnostic_counts,proposed_material_count:result.intake_plan.proposed_material_count},null,2));
}
module.exports={analyze,ROLES,markdown};
if(require.main===module){try{main();}catch(error){console.error(error.message);process.exitCode=1;}}
