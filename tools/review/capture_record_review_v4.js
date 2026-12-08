  /* Field-scoped review, explicit absence, and the user's current BP layout rule. */
  function modernRecordReview(){return batch.record_review_version>=4;}
  function frozenRecordField(m,key){
    const record=recordMap.get(m.match_id);if(key==='mode'||key==='result')return record[key];
    const [kind,side]=key.split('_');
    if(kind==='pick'&&recordPickMap.has(m.match_id))return recordPickMap.get(m.match_id).teams[side].picks;
    return record.teams[side][{ban:'bans',pick:'picks',lineup:'final_lineup'}[kind]];
  }
  function originalRecordField(m,key){
    if(modernRecordReview()&&key==='pick_left'&&batch.layout_rule?.version==='jinge-bp-left-v1'){
      const lineup=frozenRecordField(m,'lineup_left');
      if(lineup.length===5&&lineup.every((p,i)=>p.source?.role==='bp'&&p.source.screen_side==='left'&&p.source.slot_index===i+1)&&new Set(lineup.map(p=>p.source.frame_id)).size===1)
        return [...lineup].reverse().map((p,i)=>({...copy(p),pick_no:i+1,order_status:p.name?'proposed':'unknown',order_basis:'user_confirmed_bp_layout',layout_rule:batch.layout_rule.version}));
    }
    return frozenRecordField(m,key);
  }
  function legacyRecordBinding(m,r,key,includePick=true){
    const members=frames.filter(f=>f.session_id===m.session_id&&r.first_sequence<=f.sequence&&f.sequence<=r.last_sequence).map(f=>[f.frame_id,frameReviewFromState(f)]);
    function frameReviewFromState(f){return bindingFrames?(bindingFrames[f.frame_id]||blankFrame()):frameReview(f);}
    const values=[batch.record_fingerprint,recordMap.get(m.match_id)?.fingerprint,key,r.first_sequence,r.last_sequence,r.evidence,r.mode,r.our_side,r.bp_slots,members];
    if(includePick&&key.startsWith('pick_')&&pickPacket)values.push(pickPacket.fingerprint);
    return sha256(JSON.stringify(values));
  }
  // During migration state is not initialized yet. The source sidecar supplies labels.
  var bindingFrames=null;
  function fieldFrame(f){return bindingFrames?.[f.frame_id]||(typeof state!=='undefined'&&state?frameReview(f):blankFrame());}
  function fieldSources(value){
    const rows=Array.isArray(value)?value:[value];
    return rows.flatMap(p=>p&&typeof p==='object'?[p.source?.frame_id,p.previous_frame_id].filter(Boolean):[]);
  }
  function recordBinding(m,r,key,legacy=false){
    if(legacy||!modernRecordReview())return legacyRecordBinding(m,r,key,!legacy);
    const group=['field-v1',m.session_id,m.match_id,r.first_sequence,r.last_sequence];
    if(key==='association')return sha256(JSON.stringify(group));
    const original=originalRecordField(m,key),correction=r.record_review?.fields?.[key]?.correction;
    const rows=[...(Array.isArray(original)?original:[original]),...(Array.isArray(correction)?correction:[correction])];
    const sourceRoles=new Set(rows.map(p=>p?.source?.role));
    const anchors=key==='result'?[r.evidence.result]:key.startsWith('lineup_')||key.startsWith('pick_')?
      [...(sourceRoles.has('bp')?[r.evidence.bp]:[]),...(sourceRoles.has('versus')?[r.evidence.versus]:[])]:[];
    const ids=[...new Set([...fieldSources(original),...fieldSources(correction),...anchors].filter(Boolean))].sort();
    const sources=ids.map(id=>{const f=byFrame.get(id),v=f?fieldFrame(f):{};return [id,f?.sha256,v.page_type||f?.page_proposal||null,v.mode||f?.mode_proposal||null];});
    const side=key.split('_')[1];
    const slots=key.startsWith('lineup_')||key.startsWith('pick_')?r.bp_slots.filter(p=>p.screen_side===side).map(p=>[p.slot_index,p.name,p.missing_reason,p.source||null]):[];
    const version=key==='pick_left'?batch.layout_rule?.version:key==='pick_right'?pickPacket?.fingerprint:null;
    return sha256(JSON.stringify([...group,key,batch.record_fingerprint,key==='mode'?r.mode:null,version,anchors,sources,slots]));
  }
  function legacyResultFactBinding(m,r,value){return sha256(JSON.stringify([batch.record_fingerprint,m.match_id,r.first_sequence,r.last_sequence,value]));}
  function resultFactBinding(m,r,value){
    if(!modernRecordReview())return legacyResultFactBinding(m,r,value);
    const f=value.source&&byFrame.get(value.source.frame_id),v=f?fieldFrame(f):null;
    return sha256(JSON.stringify(['result-v2',m.session_id,m.match_id,r.first_sequence,r.last_sequence,value,
      value.source?[r.evidence.result,f?.sha256,v?.page_type||f?.page_proposal,v?.mode||f?.mode_proposal]:null]));
  }
  function canonicalPerson(p){
    const value=copy(p),ids=canonicalNames.get(value.name);
    if(value.name&&!value.character_id&&ids?.size===1){value.character_id=[...ids][0];value.canonical_mapping={kind:'unique_exact_name',name:value.name,dictionary:batch.candidate_fingerprint};}
    return value;
  }
  function normalizeRecordValue(key,value,at=null){
    if(!Array.isArray(value))return copy(value);
    return value.map(p=>{
      const q=canonicalPerson(p);
      if(key.startsWith('ban_')){
        if(!q.name&&['对方未禁用','我方未禁用','明确未禁用'].includes(q.missing_reason)){
          q.legacy_missing_reason=q.missing_reason;q.ban_state='none';q.status='manual';q.missing_reason='explicit_no_ban';
          q.origin=q.source?'image_review':'human_reported';q.reported_by='human_reviewer';q.reported_at=at||new Date().toISOString();
        }else q.ban_state=q.ban_state==='none'?'none':q.name?'character':'unknown';
      }
      return q;
    });
  }
  function migrateRecordBindings(v){
    // Export-only caches duplicate immutable packets and can exhaust localStorage.
    for(const k of ['exported_at','metrics','frame_reviews','structured_matches','assembled_matches','analysis_records'])delete v[k];
    if(v.record_binding_version==='field-v1')return v;
    bindingFrames=v.frames;
    let rebound=0,stale=0;
    try{
      for(const [id,r] of Object.entries(v.matches)){
        const m=byMatch.get(id),rr=r.record_review;
        const validity=Object.fromEntries(Object.entries(rr?.fields||{}).map(([key,score])=>[key,score.binding===legacyRecordBinding(m,r,key)]));
        const associated=rr?.association==='confirmed'&&rr.association_binding===legacyRecordBinding(m,r,'association');
        const result=rr?.fields?.result,validResult=Boolean(result?.fact_confirmed&&result.correction&&result.fact_binding===legacyResultFactBinding(m,r,result.correction));
        if(r.our_side==='unknown')r.our_side=batch.layout_rule?.our_side||'unknown';
        if(!rr)continue;
        for(const [key,score] of Object.entries(rr.fields)){
          score.previous_binding=score.binding;
          if(score.correction!==null)score.correction=normalizeRecordValue(key,score.correction,score.at);
          // A prior acceptance of unknown hands cannot become acceptance of a new layout proposal.
          if(key==='pick_left'&&score.verdict==='correct'&&score.correction===null&&JSON.stringify(frozenRecordField(m,key))!==JSON.stringify(originalRecordField(m,key)))score.correction=copy(frozenRecordField(m,key));
          if(validity[key]){score.binding=recordBinding(m,r,key);score.binding_version='field-v1';rebound++;}else{score.recheck_required=true;stale++;}
          if(key==='result'&&validResult){score.fact_binding=resultFactBinding(m,r,score.correction);score.fact_version='result-v2';}
          if(key.startsWith('pick_')&&score.correction&&validity[key])score.correction_context_binding=recordBinding(m,r,key);
        }
        if(associated)rr.association_binding=recordBinding(m,r,'association');
      }
      v.record_binding_version='field-v1';v.revision++;
      v.history.push({revision:v.revision,kind:'record_binding_migration',version:'field-v1',rebound_fields:rebound,stale_fields:stale,at:new Date().toISOString()});
      return v;
    }finally{bindingFrames=null;}
  }
  function semanticRecordValue(key,value){
    if(value===null||value===undefined)return null;
    if(key==='mode')return value;
    if(key==='result')return value.value;
    return value.map(p=>key.startsWith('ban_')?[p.ban_state||(p.name?'character':'unknown'),p.name||null,p.action_by||'unknown']:[p.name||null,...(key.startsWith('pick_')?[p.pick_no]:[])]);
  }
  function factVerdict(m,key,value){
    const original=originalRecordField(m,key);
    if(JSON.stringify(semanticRecordValue(key,original))===JSON.stringify(semanticRecordValue(key,value)))return 'correct';
    if(key==='result'&&!original?.value||Array.isArray(original)&&original.some(p=>!p.name&&p.ban_state!=='none'))return 'missing';
    return 'wrong';
  }
  function validManualNoBan(p){return p?.ban_state==='none'&&p.name===null&&!p.character_id&&p.origin==='human_reported'&&p.reported_by==='human_reviewer'&&Number.isFinite(Date.parse(p.reported_at));}
  const v3EffectiveField=effectiveRecordField,v3ConfirmedField=confirmedRecordField,v3SaveGrade=saveRecordGrade;
  effectiveRecordField=function(m,r,key){
    if(!modernRecordReview())return v3EffectiveField(m,r,key);
    if(key==='result'&&resultFactCurrent(m,r))return copy(recordReview(r).fields.result.correction);
    const score=recordReview(r).fields[key];
    if(score?.correction!==null&&score?.correction!==undefined)return normalizeRecordValue(key,score.correction,score.at);
    const original=originalRecordField(m,key),legacy=legacyLineup(m,r,key);
    return normalizeRecordValue(key,legacy?original.map((p,i)=>legacy[i]?.name?legacy[i]:p):original);
  };
  confirmedRecordField=function(m,r,key){
    if(!modernRecordReview())return v3ConfirmedField(m,r,key);
    if(key==='result'&&resultFactCurrent(m,r))return copy(recordReview(r).fields.result.correction);
    const score=currentFieldReview(m,r,key);
    if(score?.correction!==null&&score?.correction!==undefined&&(score.fact_saved||['correct','wrong'].includes(score.verdict)))return normalizeRecordValue(key,score.correction,score.at);
    if(score?.verdict==='correct')return normalizeRecordValue(key,originalRecordField(m,key));
    return recordReview(r).fields[key]?null:legacyLineup(m,r,key);
  };
  saveRecordGrade=function(m,key,verdict,correction=null){
    if(!modernRecordReview())return v3SaveGrade(m,key,verdict,correction);
    const r=matchReview(m),rr=copy(recordReview(r)),prior=rr.fields[key];
    if(correction!==null)correction=normalizeRecordValue(key,correction);
    if(correction!==null&&!validateRecordValue(key,correction,m,r))return alert('保存失败：请核对人物、来源和禁用记录。');
    if(correction===null&&prior?.correction&&currentFieldReview(m,r,key)&&verdict==='correct')correction=copy(prior.correction);
    rr.fields[key]={verdict,correction,binding:'',binding_version:'field-v1',fact_saved:correction!==null,
      proposal_text_sha256:sha256(recordFieldText(m,key,originalRecordField(m,key))),at:new Date().toISOString()};
    const next={...r,record_review:rr};rr.fields[key].binding=recordBinding(m,next,key);
    if(key.startsWith('pick_')&&correction)rr.fields[key].correction_context_binding=rr.fields[key].binding;
    if(key.startsWith('ban_')&&verdict==='correct'&&correction)rr.fields[key].review_action='accept_visible_ban';
    if(key==='result'&&correction?.value){rr.fields[key].fact_confirmed=true;rr.fields[key].fact_binding=resultFactBinding(m,next,correction);rr.fields[key].fact_version='result-v2';rr.fields[key].review_action='manual_result';}
    updateMatch(m,{record_review:rr});return true;
  };
  const v3SaveResult=saveManualResult;
  saveManualResult=function(m,value,source=null,note=''){
    if(!modernRecordReview())return v3SaveResult(m,value,source,note);
    if(!['win','loss'].includes(value))return alert('请先选择胜或负。若确实不知道，请点“记录未知”。');
    return v3SaveResult(m,value,source,note);
  };
  function saveUnknownResult(m,note=''){
    const value={value:null,source:null,status:'manual',origin:'human_reported',explicit_unknown:true,reported_by:'human_reviewer',reported_at:new Date().toISOString(),note:note.trim()};
    return saveRecordGrade(m,'result','missing',value);
  }
  function saveNoBan(m,key,actors={}){
    if(!confirm('明确记录本局未禁用？如果只是没拍到或看不清，请选择“缺失”。'))return;
    const current=effectiveRecordField(m,matchReview(m),key);
    const value=[{name:null,character_id:null,source:null,status:'manual',ban_state:'none',missing_reason:'explicit_no_ban',action_by:actors[0]??current[0]?.action_by??'unknown',origin:'human_reported',reported_by:'human_reviewer',reported_at:new Date().toISOString()}];
    return saveRecordGrade(m,key,factVerdict(m,key,value),value);
  }
  const v3FactsComplete=recordFactsComplete,v3EvidenceComplete=recordIsComplete;
  recordFactsComplete=function(m,r){
    if(!modernRecordReview())return v3FactsComplete(m,r);
    if(!recordAnalysisReady(m,r))return false;
    for(const side of ['left','right']){
      const picks=confirmedRecordField(m,r,'pick_'+side),bans=confirmedRecordField(m,r,'ban_'+side);
      if(!picks?.every(p=>p.name&&p.source&&p.order_status!=='unknown')||picks.length!==5)return false;
      if(!bans?.length||!bans.every(p=>['left','right'].includes(p.action_by)&&(p.ban_state==='none'?(p.source||validManualNoBan(p)):p.name&&p.source)))return false;
    }return true;
  };
  recordIsComplete=function(m,r){
    if(!modernRecordReview())return v3EvidenceComplete(m,r);
    return recordFactsComplete(m,r)&&Boolean(confirmedRecordField(m,r,'result')?.source)&&['left','right'].every(side=>confirmedRecordField(m,r,'ban_'+side).every(p=>p.source));
  };
  const v3FieldText=recordFieldText;
  recordFieldText=function(m,key,value){
    if(!modernRecordReview())return v3FieldText(m,key,value);
    if(key==='result'&&value&&!value.value)return value.explicit_unknown?'明确记录：胜负未知'+(value.note?' · '+value.note:''):'胜负尚未补齐'+(value.note?' · '+value.note:'');
    if(key.startsWith('ban_')&&value)return value.map(p=>`${p.ban_state==='none'?'明确未禁用':p.name||'禁用记录未知'} · 执行方：${{left:'左侧',right:'右侧',unknown:'待指定'}[p.action_by]||'待指定'}${p.ban_state==='none'&&!p.source?'（人工记录）':''}`).join('；');
    return v3FieldText(m,key,value);
  };
  function fieldReviewed(m,r,key){
    if(['unreviewed','stale'].includes(recordGrade(m,r,key)))return false;
    if(key==='result'){const v=confirmedRecordField(m,r,key);if(v&&!v.value&&!v.explicit_unknown)return false;}
    return true;
  }
  function missingRecordFields(m,r){
    return Object.keys(recordFields()).filter(key=>{const v=confirmedRecordField(m,r,key);
      if(key==='result')return !v?.value;if(key==='mode')return v!=='target';
      return !v||v.some(p=>key.startsWith('ban_')?(p.ban_state!=='none'&&!p.name||p.action_by==='unknown'):!p.name||p.order_status==='unknown');
    });
  }
  const v3ConfirmAll=confirmAssembledRecord;
  confirmAssembledRecord=function(m){
    if(!modernRecordReview())return v3ConfirmAll(m);
    const r=matchReview(m),record=recordMap.get(m.match_id);
    if(r.first_sequence!==record.first_sequence||r.last_sequence!==record.last_sequence||roles.some(k=>r.evidence[k]!== (m.evidence?.[k]?.frame_id||null)))return alert('局边界或主图已改变，请逐项核对来源后再完成本局。');
    const pending=Object.keys(recordFields()).filter(k=>!fieldReviewed(m,r,k));
    if(!confirm(`确认当前对局关联，并核对剩余提案：${pending.map(k=>recordFields()[k]).join('、')||'无'}？\n已有单项记录将保留，缺失不会补造。`))return;
    const rr=copy(recordReview(r));rr.association='confirmed';
    for(const key of pending){
      // A blank result needs an explicit unknown action, never a guessed win/loss.
      if(key==='result'&&!effectiveRecordField(m,r,key)?.value)continue;
      if(recordReview(r).fields[key]?.recheck_required)continue;
      const current=effectiveRecordField(m,r,key);
      rr.fields[key]={verdict:factVerdict(m,key,current),correction:copy(current),fact_saved:true,binding:'',binding_version:'field-v1',at:new Date().toISOString()};
    }
    const next={...r,record_review:rr};rr.association_binding=recordBinding(m,next,'association');
    for(const key of pending)if(rr.fields[key]&&rr.fields[key]!==r.record_review?.fields?.[key]&&!rr.fields[key].binding)rr.fields[key].binding=recordBinding(m,next,key);
    updateMatch(m,{record_review:rr});
  };
  function finishRecord(m){
    const r=matchReview(m),pending=Object.keys(recordFields()).filter(k=>!fieldReviewed(m,r,k));
    if(pending.length)return alert('仍有待核对项：'+pending.map(k=>recordFields()[k]).join('、')+'。单项保存即可，不必重新确认已判内容。');
    const rr=copy(recordReview(r));rr.association='confirmed';rr.association_binding=recordBinding(m,r,'association');updateMatch(m,{record_review:rr});moveRecordMatch(1,true);
  }
  const v3MoveRecord=moveRecordMatch;
  moveRecordMatch=function(direction,unreviewed=false){
    if(!modernRecordReview())return v3MoveRecord(direction,unreviewed);
    const index=matches.findIndex(m=>m.match_id===selectedMatch);
    for(let step=1;step<=matches.length;step++){
      const m=matches[(index+direction*step+matches.length)%matches.length],r=matchReview(m);
      if(!unreviewed||!recordAssociationCurrent(m,r)||Object.keys(recordFields()).some(k=>!fieldReviewed(m,r,k))){selectedMatch=m.match_id;renderMatch();return;}
    }
  };
  const v3ConfirmField=confirmRecordField;
  confirmRecordField=function(m,key,actors={}){
    if(!modernRecordReview())return v3ConfirmField(m,key,actors);
    const r=matchReview(m),value=effectiveRecordField(m,r,key);
    if(!key.startsWith('ban_'))return saveRecordGrade(m,key,factVerdict(m,key,value),value);
    if(value.every(p=>p.ban_state==='none'))return saveRecordGrade(m,key,factVerdict(m,key,value),value.map((p,i)=>({...p,action_by:actors[i]??p.action_by})));
    return v3ConfirmField(m,key,actors);
  };
  const v3RecordExport=recordExport;
  const v3AnalysisRecord=analysisRecord;
  analysisRecord=function(m,r){const value=v3AnalysisRecord(m,r);if(value&&modernRecordReview())value.missing_fields=missingRecordFields(m,r);return value;};
  recordExport=function(m){
    const data=v3RecordExport(m);if(!modernRecordReview())return data;
    const r=matchReview(m),result=confirmedRecordField(m,r,'result');
    data.layout_rule=copy(batch.layout_rule);data.layout_pick_proposal=copy(originalRecordField(m,'pick_left'));
    data.fact_comparison=Object.fromEntries(Object.keys(recordFields()).map(k=>[k,confirmedRecordField(m,r,k)===null?'unreviewed':factVerdict(m,k,confirmedRecordField(m,r,k))]));
    data.remaining_fields=missingRecordFields(m,r);
    data.result_provenance=result?.value?(result.origin||(result.source?'image_review':'unconfirmed')):result?.explicit_unknown?'explicit_unknown':'unconfirmed';
    data.review_complete=recordAssociationCurrent(m,r)&&Object.keys(recordFields()).every(k=>fieldReviewed(m,r,k));
    return data;
  };
  const v3ExportData=exportData;
  exportData=function(){
    const data=v3ExportData();if(!modernRecordReview())return data;
    data.record_binding_version='field-v1';
    const records=data.assembled_matches;
    data.metrics.assembled_review.reviewed=records.filter(r=>r.review_complete).length;
    data.metrics.assembled_review.explicit_unknown_results=records.filter(r=>r.result_provenance==='explicit_unknown').length;
    data.metrics.assembled_review.manual_results=records.filter(r=>r.result_provenance==='human_reported'&&r.human_record.result?.value).length;
    data.metrics.confirmed_matches=matches.filter(m=>recordAssociationCurrent(m,matchReview(m))).length;
    data.metrics.confirmed_target_matches=matches.filter(m=>recordAssociationCurrent(m,matchReview(m))&&confirmedRecordField(m,matchReview(m),'mode')==='target').length;
    return data;
  };
  const v3CorrectionForm=correctionForm,v3ReadCorrection=readCorrection,v3PersonCard=personCard,v3RecordSection=recordSection;
  personCard=function(p,index,picks,showActor=true){
    if(modernRecordReview()&&p.ban_state==='none')return '<div class="confirmed-no-ban">明确未禁用<span>人工已记录</span></div>';
    return v3PersonCard(p,index,picks,showActor);
  };
  correctionForm=function(m,r,key){
    let html=v3CorrectionForm(m,r,key);if(!modernRecordReview())return html;
    if(key==='result')return html+'<button data-save-unknown-result>记录胜负未知／保存原因</button>';
    if(!key.startsWith('ban_'))return html;
    let i=0;const values=effectiveRecordField(m,r,key);
    return html.replace(/<div class="record-edit-row">/g,()=>{const n=i++;return `<div class="record-edit-row"><label>禁用记录<select data-ban-state="${n}">${options([['character','禁用名士'],['none','明确未禁用'],['unknown','没采到／无法确认']],values[n].ban_state||'unknown')}</select></label>`;});
  };
  readCorrection=function(m,r,key,section){
    const value=v3ReadCorrection(m,r,key,section);if(!modernRecordReview()||!key.startsWith('ban_'))return value;
    return value.map((p,i)=>{
      const state=section.querySelector(`[data-ban-state="${i}"]`).value;
      if(state==='none')return {...p,name:null,character_id:null,ban_state:'none',missing_reason:'explicit_no_ban',origin:p.source?'image_review':'human_reported',reported_by:'human_reviewer',reported_at:new Date().toISOString()};
      return canonicalPerson({...p,ban_state:p.name?'character':'unknown'});
    });
  };
  recordSection=function(m,r,key){
    let html=v3RecordSection(m,r,key);if(!modernRecordReview())return html;
    const grade=recordGrade(m,r,key),known=confirmedRecordField(m,r,key);
    const label=grade==='stale'?'待复核':!fieldReviewed(m,r,key)?(key==='result'?'待补录':'待审核'):missingRecordFields(m,r).includes(key)?'已审核·有缺项':'已确认';
    html=html.replace(/<span class="pill">[^<]*<\/span>/,`<span class="pill" title="原提案评分：${grades[grade]||grade}">${label}</span>`);
    html=html.replace(`data-record-correct="${key}">✓ 正确`, `data-record-correct="${key}">确认此项`);
    html=html.replaceAll('选择后点“正确”保存','选择后点“确认此项”保存');
    if(key.startsWith('ban_')){
      html=html.replace(`<button data-record-missing="${key}">`,`<button data-save-no-ban="${key}">未禁用</button><button data-record-missing="${key}">`);
      if(known?.every(p=>p.ban_state==='none'))html=html.replaceAll('名士待确认','已确认未禁用');
    }
    return html;
  };
  const v3BindActions=bindRecordActions;
  bindRecordActions=function(container,m,r){
    v3BindActions(container,m,r);if(!modernRecordReview())return;
    container.querySelectorAll('[data-save-no-ban]').forEach(b=>b.onclick=()=>{
      const section=b.closest('[data-record-field]'),actors=Object.fromEntries([...section.querySelectorAll('[data-ban-actor]')].map(s=>[s.dataset.banActor,s.value]));saveNoBan(m,b.dataset.saveNoBan,actors);
    });
    container.querySelectorAll('[data-save-unknown-result]').forEach(b=>b.onclick=()=>saveUnknownResult(m,b.closest('[data-record-field]').querySelector('[data-record-result-note]')?.value||''));
    container.querySelectorAll('[data-ban-state]').forEach(s=>s.onchange=()=>{
      const row=s.closest('.record-edit-row');
      if(s.value!=='character'){row.querySelector('[data-record-name]').value='';row.querySelector('[data-record-source]').value='';row.querySelector('[data-record-reason]').value=s.value==='none'?'explicit_no_ban':'manual_unknown';}
    });
  };
  const v3RenderMatch=renderMatch;
  renderMatch=function(){
    v3RenderMatch();if(!modernRecordReview()||showLegacyRecordEditor)return;
    document.body?.classList.add('field-review');
    const m=byMatch.get(selectedMatch);if(!m)return;const r=matchReview(m),known=confirmedRecordField(m,r,'result');
    const count=$('match-panel').querySelector?.('.match-nav .pill');if(count)count.textContent=Object.keys(recordFields()).filter(k=>fieldReviewed(m,r,k)).length+'/8 已核对';
    $('confirm-record').textContent='核对剩余提案';
    $('confirm-record').insertAdjacentHTML?.('afterend','<button id="finish-record" class="primary">完成本局并下一局</button>');
    $('finish-record').onclick=()=>finishRecord(m);
    $('save-manual-result').insertAdjacentHTML?.('afterend','<button id="record-unknown-result">记录未知</button>');
    $('record-unknown-result').onclick=()=>saveUnknownResult(m,known?.note||'人工确认胜负未知');
    if(!known?.value)$('result-provenance').textContent=known?.explicit_unknown?'已明确记录：胜负未知':'胜负待补齐；备注不代表已录入';
    const pending=Object.keys(recordFields()).filter(k=>!fieldReviewed(m,r,k)).map(k=>recordFields()[k]),missing=missingRecordFields(m,r).map(k=>recordFields()[k]);
    $('match-panel').insertAdjacentHTML('beforeend',`<div class="record-remaining" role="status">待审核：${esc(pending.join('、')||'无')}。事实缺项：${esc(missing.join('、')||'无')}。${recordAssociationCurrent(m,r)?'局关联已核对；单项保存即时生效。':'完成本局时核对局关联。'}</div>`);
  };
  const v3RenderStats=renderStats;
  renderStats=function(){
    v3RenderStats();if(!modernRecordReview())return;
    const complete=matches.filter(m=>recordAssociationCurrent(m,matchReview(m))&&Object.keys(recordFields()).every(k=>fieldReviewed(m,matchReview(m),k)));
    $('match-stats').innerHTML=stat('整局已核对',complete.length+'/'+matches.length)+stat('可分析',matches.filter(m=>recordAnalysisReady(m,matchReview(m))).length+'/'+matches.length)+
      '<p class="small">已核对与事实齐全分别统计；单项保存即时生效。</p>';
  };
