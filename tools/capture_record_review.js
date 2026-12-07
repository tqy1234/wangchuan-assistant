  /* v3: the proposal is assembled before review; human facts remain explicit. */
  function recordFields(){return {mode:'对局模式',ban_left:'左侧栏禁用',ban_right:'右侧栏禁用',pick_left:'左侧第 1–5 手',pick_right:'右侧第 1–5 手',lineup_left:'左侧最终阵容',lineup_right:'右侧最终阵容',result:'对局结果'};}
  function originalRecordField(m,key){
    const record=recordMap.get(m.match_id);if(!record)return null;
    if(key==='mode'||key==='result')return record[key];
    const [kind,side]=key.split('_');
    if(kind==='pick'&&recordPickMap.has(m.match_id))return recordPickMap.get(m.match_id).teams[side].picks;
    return record.teams[side][{ban:'bans',pick:'picks',lineup:'final_lineup'}[kind]];
  }
  function blankRecordReview(){return {association:'unreviewed',association_binding:null,fields:{}};}
  function recordReview(r){return r.record_review||blankRecordReview();}
  function validManualResult(value){
    return Boolean(value&&['win','loss'].includes(value.value)&&value.source===null&&
      value.origin==='human_reported'&&value.status==='manual'&&value.manual_input===true&&value.reported_by==='human_reviewer'&&
      typeof value.reported_at==='string'&&Number.isFinite(Date.parse(value.reported_at))&&
      (value.note===undefined||typeof value.note==='string'&&value.note.length<=4000));
  }
  function resultFactBinding(m,r,value){return sha256(JSON.stringify([batch.record_fingerprint,m.match_id,r.first_sequence,r.last_sequence,value]));}
  function resultFactCurrent(m,r){
    const score=recordReview(r).fields.result;
    return Boolean(score?.fact_confirmed&&score.correction&&score.fact_binding===resultFactBinding(m,r,score.correction));
  }
  function saveManualResult(m,value,source=null,note=''){
    if(!['win','loss',null].includes(value))return;
    const result={value,source:source||null,status:'manual',origin:source?'image_review':'human_reported',
      manual_input:true,reported_by:'human_reviewer',reported_at:new Date().toISOString(),note:note.trim()};
    const original=originalRecordField(m,'result');
    const verdict=original?.value===value?'correct':!original?.value?'missing':'wrong';
    saveRecordGrade(m,'result',verdict,result);
  }
  function recordBinding(m,r,key,legacy=false){
    const members=frames.filter(f=>f.session_id===m.session_id&&r.first_sequence<=f.sequence&&f.sequence<=r.last_sequence)
      .map(f=>[f.frame_id,frameReview(f)]);
    const values=[batch.record_fingerprint,recordMap.get(m.match_id)?.fingerprint,key,
      r.first_sequence,r.last_sequence,r.evidence,r.mode,r.our_side,r.bp_slots,members];
    if(!legacy&&key.startsWith('pick_')&&pickPacket)values.push(pickPacket.fingerprint);
    return sha256(JSON.stringify(values));
  }
  function recordGrade(m,r,key){const score=recordReview(r).fields[key];return !score?'unreviewed':score.binding===recordBinding(m,r,key)?score.verdict:'stale';}
  function currentFieldReview(m,r,key){const score=recordReview(r).fields[key];return score&&score.binding===recordBinding(m,r,key)?score:null;}
  function legacyLineup(m,r,key){
    if(!key.startsWith('lineup_'))return null;
    const side=key.split('_')[1],slots=r.bp_slots.filter(s=>s.screen_side===side);
    if(!slots.some(s=>s.name))return null;
    return slots.map(s=>s.name?{name:s.name,character_id:s.character_id||null,status:'manual',source:s.source||null,missing_reason:null}:
      {name:null,character_id:null,status:'unknown',source:null,missing_reason:s.missing_reason||'identity_not_reviewed'});
  }
  function effectiveRecordField(m,r,key){
    if(key==='result'&&resultFactCurrent(m,r))return recordReview(r).fields.result.correction;
    const score=currentFieldReview(m,r,key);
    if(score?.correction!==null&&score?.correction!==undefined)return score.correction;
    const previous=recordReview(r).fields[key];
    if(key.startsWith('pick_')&&pickPacket&&previous?.correction&&
      (previous.binding===recordBinding(m,r,key,true)||previous.correction_context_binding===recordBinding(m,r,key,true)))return previous.correction;
    const original=originalRecordField(m,key),legacy=legacyLineup(m,r,key);
    return legacy?original.map((p,i)=>legacy[i]?.name?legacy[i]:p):original;
  }
  function confirmedRecordField(m,r,key){
    if(key==='result'&&resultFactCurrent(m,r))return copy(recordReview(r).fields.result.correction);
    const score=currentFieldReview(m,r,key);
    if(score?.verdict==='correct')return copy(score.correction??originalRecordField(m,key));
    if(score?.verdict==='wrong'&&score.correction!==null)return copy(score.correction);
    return legacyLineup(m,r,key);
  }
  function validateRecordValue(key,value,m,r){
    if(key==='mode')return Object.hasOwn(modes,value);
    const sourceOK=(source)=>{
      if(!source)return true;const f=byFrame.get(source.frame_id);
      if(!f||source.sha256!==f.sha256||f.session_id!==m.session_id)return false;
      const inOriginal=m.first_sequence<=f.sequence&&f.sequence<=m.last_sequence;
      const inRevised=r.first_sequence<=f.sequence&&f.sequence<=r.last_sequence;
      if(!inOriginal&&!inRevised)return false;
      if(source.item_id){const item=byItem.get(source.item_id);if(!item||item.frame_id!==f.frame_id)return false;
        if(source.crop_sha256!==item.crop_sha256||JSON.stringify(source.bbox_px)!==JSON.stringify(item.bbox_px))return false;}
      return true;
    };
    if(key==='result')return value&&[null,'win','loss'].includes(value.value)&&sourceOK(value.source)&&
      (value.note===undefined||typeof value.note==='string'&&value.note.length<=4000)&&
      (value.explicit_unknown===undefined||typeof value.explicit_unknown==='boolean')&&
      (!value.explicit_unknown||value.value===null&&value.source===null&&value.origin==='human_reported'&&value.reported_by==='human_reviewer'&&Number.isFinite(Date.parse(value.reported_at)))&&
      (!value.value||Boolean(value.source)||validManualResult(value));
    if(!Array.isArray(value)||value.length>10||(!key.startsWith('ban_')&&value.length!==5))return false;
    const names=[];
    for(const [i,p] of value.entries()){
      if(!p||(p.name!==null&&(typeof p.name!=='string'||!p.name.trim()||p.name.length>100))||!sourceOK(p.source)||p.name&&!p.source)return false;
      if(!p.name&&(typeof p.missing_reason!=='string'||!p.missing_reason||p.missing_reason.length>200))return false;
      if(batch.record_review_version>=4&&key.startsWith('ban_')&&p.ban_state!==undefined&&!['character','none','unknown'].includes(p.ban_state))return false;
      if(batch.record_review_version>=4&&key.startsWith('ban_')&&p.ban_state==='none'){
        if(p.name!==null||p.character_id||!['unknown','left','right'].includes(p.action_by)||!p.source&&!validManualNoBan(p))return false;
        continue;
      }
      if(key.startsWith('pick_')&&(p.pick_no!==i+1||!['proposed','unknown','manual','confirmed'].includes(p.order_status)))return false;
      if(key.startsWith('ban_')&&!['unknown','left','right'].includes(p.action_by))return false;
      if(p.name)names.push(p.name);
    }
    return key.startsWith('ban_')||new Set(names).size===names.length;
  }
  function validateRecordState(v){
    for(const [id,r] of Object.entries(v.matches)){
      const rr=r.record_review;if(!rr)continue;const m=byMatch.get(id);
      if(!rr||!['unreviewed','confirmed','rejected'].includes(rr.association)||
        ![null,'string'].includes(rr.association_binding===null?null:typeof rr.association_binding)||!rr.fields||Array.isArray(rr.fields))return false;
      for(const [key,score] of Object.entries(rr.fields)){
        if(!Object.hasOwn(recordFields(),key)||!score||!['correct','wrong','missing','unsupported'].includes(score.verdict)||
          typeof score.binding!=='string'||score.binding.length!==64||
          (score.correction!==null&&!validateRecordValue(key,score.correction,m,r)))return false;
        if(score.fact_confirmed!==undefined&&typeof score.fact_confirmed!=='boolean')return false;
        if(score.fact_saved!==undefined&&typeof score.fact_saved!=='boolean')return false;
        if(score.correction_context_binding!==undefined&&(typeof score.correction_context_binding!=='string'||score.correction_context_binding.length!==64||!key.startsWith('pick_')))return false;
        if(score.fact_confirmed&&(key!=='result'||!score.correction?.value||typeof score.fact_binding!=='string'||score.fact_binding.length!==64))return false;
      }
    }
    return true;
  }
  function recordAssociationCurrent(m,r){const rr=recordReview(r);return rr.association==='confirmed'&&rr.association_binding===recordBinding(m,r,'association')&&r.our_side!=='unknown';}
  function recordAnalysisReady(m,r){
    if(!recordAssociationCurrent(m,r)||confirmedRecordField(m,r,'mode')!=='target')return false;
    for(const side of ['left','right']){
      const values=confirmedRecordField(m,r,'lineup_'+side);
      if(!values||values.length!==5||!values.every(p=>p.name&&p.source))return false;
    }
    const result=confirmedRecordField(m,r,'result');return Boolean(result?.value&&(result.source||validManualResult(result)));
  }
  function recordFactsComplete(m,r){
    if(!recordAnalysisReady(m,r))return false;
    for(const side of ['left','right'])for(const kind of ['pick','ban']){
      const values=confirmedRecordField(m,r,kind+'_'+side);
      if(!values||!values.every(p=>p.name&&p.source&&(!p.order_status||p.order_status!=='unknown')&&(kind!=='ban'||['left','right'].includes(p.action_by))))return false;
    }
    return true;
  }
  function recordIsComplete(m,r){return recordFactsComplete(m,r)&&Boolean(confirmedRecordField(m,r,'result')?.source);}
  function missingText(reason){return ({own_preselection_is_not_lock_order:'预选立绘不能证明手次',lock_sequence_not_observed:'未取得锁定变化证据',capture_started_after_reveal:'开始采集时已有选人',multiple_reveals_between_saved_frames:'两张图之间多人出现，先后不明',bp_process_not_captured:'未采到 BP 过程',locked_ban_marker_not_captured:'未采到明确禁用标记',ban_portrait_unresolved:'禁用头像待辨认',lineup_source_missing:'未取得阵容来源',identity_unresolved:'人物待辨认',duplicate_identity:'同侧身份冲突',result_not_confirmed:'胜负未确认',identity_not_reviewed:'未核对',not_captured:'未采到',manual_unknown:'人工确认信息不足'})[reason]||reason||'待核对';}
  function peopleText(values,picks=false){return values.map((p,i)=>`${picks?'第'+(i+1)+'手：':''}${p.name||'未知（'+missingText(p.missing_reason)+'）'}${p.name&&p.order_status==='proposed'?'（顺序提案）':''}`).join('、');}
  function recordFieldText(m,key,value){
    if(value===null||value===undefined)return '未核对';
    if(key==='mode')return modes[value]||'模式未知';
    if(key==='result')return `${value.value==='win'?'胜':value.value==='loss'?'负':'未知'}${validManualResult(value)?' · 人工补录（无结果截图）':value.source?' · 有结果页证据':' · 未取得直接结果证据'}${value.note?' · '+value.note:''}`;
    if(key.startsWith('ban_'))return value.map(p=>`${p.name||'未知（'+missingText(p.missing_reason)+'）'} · 禁用方：${{left:'左侧',right:'右侧',unknown:'未确认'}[p.action_by]||'未确认'}`).join('、')||'无记录';
    return peopleText(value,key.startsWith('pick_'))||'无记录';
  }
  function assembledRecordText(m,human=false,r=matchReview(m)){
    const record=recordMap.get(m.match_id),get=key=>human?confirmedRecordField(m,r,key):originalRecordField(m,key);
    return `${human?'人工核对记录':'系统组装提案'} · ${m.match_id}\n${human?'人工':'候选'}区间 #${human?r.first_sequence:record.first_sequence}–${human?r.last_sequence:record.last_sequence}\n`+
      Object.entries(recordFields()).map(([key,label])=>`${label}：${recordFieldText(m,key,get(key))}`).join('\n')+
      `\n战斗证据：${record.battle?'#'+record.battle.sequence+'（需核对本局首张有效帧）':'未取得'}\n禁用按头像标记所在画面侧记录，执行方待核对。\n${record.notes.join('；')}`;
  }
  function humanRecordText(m,r){return assembledRecordText(m,true,r);}
  function recordLegacyField(m,field){
    if(field==='bp')return ['lineup_left','lineup_right','ban_left','ban_right','pick_left','pick_right'].map(k=>recordFields()[k]+'：'+recordFieldText(m,k,originalRecordField(m,k))).join('\n');
    if(field==='mode'||field==='result')return recordFieldText(m,field,originalRecordField(m,field));
    return field==='battle'?'本局首张有效战斗证据仍需核对':'最终阵容已结合 BP 与对决组装，见阵容来源';
  }
  function analysisRecord(m,r){
    if(!recordAnalysisReady(m,r))return null;
    const our=r.our_side,other=our==='left'?'right':'left';
    const team=side=>({characters:confirmedRecordField(m,r,'lineup_'+side),picks:confirmedRecordField(m,r,'pick_'+side)});
    return {match_id:m.match_id,session_id:m.session_id,mode:'target',our_screen_side:our,
      first_sequence:r.first_sequence,last_sequence:r.last_sequence,teams:{our:team(our),opponent:team(other)},
      bans:{left_header:confirmedRecordField(m,r,'ban_left'),right_header:confirmedRecordField(m,r,'ban_right')},
      result:confirmedRecordField(m,r,'result'),facts_complete:recordFactsComplete(m,r),evidence_complete:recordIsComplete(m,r),
      missing_fields:Object.keys(recordFields()).filter(k=>{const value=confirmedRecordField(m,r,k);return value===null||Array.isArray(value)&&value.some(p=>!p.name||p.order_status==='unknown'||p.action_by==='unknown');}),
      source:'explicit_human_review'};
  }
  function recordExport(m){
    const r=matchReview(m),record=recordMap.get(m.match_id);
    return {match_id:m.match_id,proposal:record,pick_proposal:recordPickMap.get(m.match_id)||null,
      pick_proposal_fingerprint:pickPacket?.fingerprint||null,proposal_text:assembledRecordText(m),
      review:copy(recordReview(r)),field_verdicts:Object.fromEntries(Object.keys(recordFields()).map(k=>[k,recordGrade(m,r,k)])),
      human_record:Object.fromEntries(Object.keys(recordFields()).map(k=>[k,confirmedRecordField(m,r,k)])),
      human_text:humanRecordText(m,r),analysis_record:analysisRecord(m,r),analysis_ready:recordAnalysisReady(m,r),facts_complete:recordFactsComplete(m,r),
      evidence_complete:recordIsComplete(m,r),result_provenance:confirmedRecordField(m,r,'result')?.origin|| (confirmedRecordField(m,r,'result')?.source?'image_review':'unconfirmed'),complete:recordIsComplete(m,r)};
  }
  function saveRecordGrade(m,key,verdict,correction=null){
    const r=matchReview(m);if(correction!==null&&!validateRecordValue(key,correction,m,r))return alert('纠错数据无效：姓名需要同局来源，胜负无图补录须明确记录人工来源。');
    const rr=copy(recordReview(r)),prior=rr.fields[key];
    const fact=key==='result'&&Boolean(correction?.value);
    const retained=key==='result'&&correction===null&&resultFactCurrent(m,r);
    rr.fields[key]={verdict,correction:retained?copy(prior.correction):correction,binding:recordBinding(m,r,key),
      proposal_text_sha256:sha256(recordFieldText(m,key,originalRecordField(m,key))),at:new Date().toISOString()};
    if(key.startsWith('pick_')&&correction)rr.fields[key].correction_context_binding=recordBinding(m,r,key,true);
    if(key.startsWith('ban_')&&verdict==='correct'&&correction)rr.fields[key].review_action='accept_visible_ban';
    if(fact||retained){const value=rr.fields[key].correction;rr.fields[key].fact_confirmed=true;rr.fields[key].fact_binding=resultFactBinding(m,r,value);rr.fields[key].review_action='manual_result';}
    updateMatch(m,{record_review:rr});
  }
  function acceptVisibleBans(m,r,key,actors={}){
    const values=copy(effectiveRecordField(m,r,key));
    if(!values.length)return null;
    for(const [i,p] of values.entries()){
      if(!p.name){
        const c=byItem.get(p.source?.item_id)?.candidates.find(c=>c.character_name===p.suggestion);
        if(!c)return null;
        p.name=c.character_name;p.character_id=c.character_id;p.identity_source='accepted_candidate';
      }
      if(!p.source)return null;
      p.status='confirmed';p.suggestion=null;p.missing_reason=null;p.confirmation_source='human_reviewer';
      p.action_by=actors[i]??p.action_by??'unknown';
    }
    return values;
  }
  function confirmRecordField(m,key,actors={}){
    if(!key.startsWith('ban_'))return saveRecordGrade(m,key,'correct');
    const value=acceptVisibleBans(m,matchReview(m),key,actors);
    if(!value){openRecordEditor(m,key);return false;}
    saveRecordGrade(m,key,'correct',value);return true;
  }
  function confirmAssembledRecord(m){
    const r=matchReview(m),record=recordMap.get(m.match_id);
    if(r.first_sequence!==record.first_sequence||r.last_sequence!==record.last_sequence||roles.some(k=>r.evidence[k]!== (m.evidence?.[k]?.frame_id||null)))
      return alert('局边界或主图已改变，冻结组装提案可能过期。请先逐字段核对，不能直接整局确认。');
    const unknown=Object.keys(recordFields()).filter(k=>{const v=effectiveRecordField(m,r,k);return Array.isArray(v)?v.some(p=>!p.name||p.order_status==='unknown'||p.action_by==='unknown'):k==='result'?!v?.value:v==='unknown';});
    if(!confirm(`确认已核对本局关联及以下整局提案？\n${Object.keys(recordFields()).map(k=>recordFields()[k]).join('、')}\n仍有缺失：${unknown.map(k=>recordFields()[k]).join('、')||'无'}\n未知仍保留未知，不会将信息缺失的局标成完整。`))return;
    const rr=copy(recordReview(r));rr.association='confirmed';rr.association_binding=recordBinding(m,r,'association');
    for(const key of Object.keys(recordFields())){
      if(key==='result'&&resultFactCurrent(m,r)){rr.fields.result={...rr.fields.result,binding:recordBinding(m,r,key)};continue;}
      const prior=currentFieldReview(m,r,key);
      if(key.startsWith('ban_')&&prior?.correction){rr.fields[key]=copy(prior);continue;}
      const current=effectiveRecordField(m,r,key),original=originalRecordField(m,key),changed=JSON.stringify(current)!==JSON.stringify(original);
      rr.fields[key]={verdict:changed?'wrong':'correct',correction:changed?copy(current):null,binding:recordBinding(m,r,key),
        proposal_text_sha256:sha256(recordFieldText(m,key,original)),at:new Date().toISOString()};
      if(key.startsWith('pick_')&&changed)rr.fields[key].correction_context_binding=recordBinding(m,r,key,true);
    }
    updateMatch(m,{record_review:rr});
  }
  function sourceOptionsFor(m,source){
    return options([['','无来源'],...frames.filter(f=>f.session_id===m.session_id&&m.first_sequence<=f.sequence&&f.sequence<=m.last_sequence).map(f=>[f.frame_id,'#'+f.sequence+' '+(pages[frameReview(f).page_type||f.page_proposal]||'未知')])],source?.frame_id||'');
  }
  function samePerson(a,b){return Boolean(a?.name&&b?.name&&(a.name===b.name||a.character_id&&a.character_id===b.character_id));}
  function pickOptions(m,r,key){
    const side=key.split('_')[1],pool=[...effectiveRecordField(m,r,'lineup_'+side),...effectiveRecordField(m,r,key)];
    return pool.filter((p,i)=>p.name&&p.source&&!pool.slice(0,i).some(q=>samePerson(p,q)));
  }
  function pendingPickPeople(m,r,key){
    const picks=effectiveRecordField(m,r,key);
    return pickOptions(m,r,key).filter(p=>!picks.some(q=>samePerson(p,q)));
  }
  function assignPick(draft,index,person){
    const result=copy(draft),prior=result[index],other=person?result.findIndex((p,i)=>i!==index&&samePerson(p,person)):-1;
    const hand=(p,i)=>p?.name?{...copy(p),pick_no:i+1,order_status:'manual',status:'manual',missing_reason:null,
      order_basis:'human_assigned_from_roster',order_source:'human_reviewer'}:
      {name:null,character_id:null,source:null,status:'unknown',pick_no:i+1,order_status:'unknown',missing_reason:'manual_unknown'};
    result[index]=hand(person,index);
    if(other>=0)result[other]=hand(prior,other);
    return result;
  }
  let pickEditorDraft=null,pickEditorHand=0;
  function pickChoiceCard(p){return personCard(p,0,false).replace(/ data-record-image="[^"]*"/g,'');}
  function pickCorrectionForm(m,r,key){
    const choices=pickOptions(m,r,key);
    return `<p class="small">点选名士指定到当前手次；选到已占用名士会交换两手。姓名来源是阵容证据，选择顺序由你明确确认。</p>
      <div class="pick-editor-pool">${choices.map(p=>`<button type="button" data-pick-person="${esc(p.name)}">${pickChoiceCard(p)}</button>`).join('')}</div>
      <div class="pick-editor-rows">${pickEditorDraft.map((p,i)=>`<label class="pick-editor-row ${i===pickEditorHand?'active':''}"><input type="radio" name="pick-hand" data-pick-hand="${i}" ${i===pickEditorHand?'checked':''}>第 ${i+1} 手<select data-pick-select="${i}" aria-label="第 ${i+1} 手名士">${options([['','顺序待核对'],...choices.map(p=>[p.name,p.name])],p.name||'')}</select><span>${esc(p.name?'人工指定／待保存':missingText(p.missing_reason))}</span></label>`).join('')}</div>
      <button class="primary" data-save-picks="${key}">保存人工选人顺序</button>`;
  }
  function personCard(p,index,picks,showActor=true){
    const item=byItem.get(p.source?.item_id),f=byFrame.get(p.source?.frame_id);
    return `<div class="assembled-person ${p.name?'':'uncertain'}" title="${esc((p.name||p.suggestion||'待核对')+' · '+missingText(p.missing_reason)+(f?' · 来源 #'+f.sequence:''))}">${item?.crop_url?`<img src="${esc(item.crop_url)}" alt="${esc(p.name||'待核对人物')}本局裁剪" data-record-image="${esc(f?.frame_id||'')}">`:'<span class="missing-portrait">?</span>'}
      <div>${picks?`<span class="pick-number">第 ${index+1} 手</span>`:''}<strong>${esc(p.name|| (p.suggestion?'候选：'+p.suggestion:'待核对'))}</strong>
      <small>${p.name?(p.order_status==='proposed'?'由揭示变化推得 · 待确认':'身份提案'):esc(missingText(p.missing_reason))}</small>
      ${!p.name&&p.suggestion?`<small>低支持候选：${esc(p.suggestion)}</small>`:''}${showActor&&p.action_by!==undefined?`<small class="ban-actor">禁用执行方：${{left:'左侧',right:'右侧',unknown:'待指定'}[p.action_by]||'待指定'}</small>`:''}${f?`<small>来源 #${f.sequence}</small>`:''}</div></div>`;
  }
  function correctionForm(m,r,key){
    const value=effectiveRecordField(m,r,key);
    if(key.startsWith('pick_'))return pickCorrectionForm(m,r,key);
    if(key==='mode')return `<select data-record-value="mode" class="text">${options(Object.entries(modes),value)}</select><button data-save-record="${key}">保存纠错并评为错误</button>`;
    if(key==='result')return `<label>胜负<select data-record-value="result" class="text">${options([['','未知'],['win','胜'],['loss','负']],value?.value||'')}</select></label><label>来源<select data-record-result-source class="text">${sourceOptionsFor(m,value?.source)}</select></label><label>补录说明<input class="text" data-record-result-note maxlength="4000" value="${esc(value?.note||'')}" placeholder="可填写观察依据"></label><button data-save-record="${key}">保存人工结果</button>`;
    const items=value||[];
    return items.map((p,i)=>`<div class="record-edit-row"><label>${key.startsWith('pick_')?'第 '+(i+1)+' 手':'名士 '+(i+1)}<input class="text" maxlength="100" data-record-name="${i}" value="${esc(p.name||'')}" placeholder="未知留空"></label>
      <label>实际来源<select class="text" data-record-source="${i}">${sourceOptionsFor(m,p.source)}</select></label>
      ${key.startsWith('ban_')?`<label>禁用方<select class="text" data-record-ban-actor="${i}">${options([['unknown','未确认'],['left','左侧'],['right','右侧']],p.action_by||'unknown')}</select></label>`:''}<label>未知原因<input class="text" maxlength="200" data-record-reason="${i}" value="${esc(p.missing_reason||'manual_unknown')}"></label>
      <details><summary>查阅来源格 top-5</summary><div class="record-suggestions">${(byItem.get(p.source?.item_id)?.candidates||[]).map(c=>`<button type="button" data-draft-name="${i}" data-draft-value="${esc(c.character_name)}">${esc(c.character_name)}</button>`).join('')||'<span class="small">此来源暂无候选；可从证据详情核对</span>'}</div></details></div>`).join('')+`<button data-save-record="${key}">保存纠错并评为错误</button>`;
  }
  function recordSection(m,r,key){
    const value=effectiveRecordField(m,r,key),grade=recordGrade(m,r,key);
    const label=key.startsWith('ban_')?'禁用':key.startsWith('pick_')?'选人 1–5 手':'最终阵容';
    const pending=key.startsWith('pick_')?pendingPickPeople(m,r,key):[];
    const confirmed=key.startsWith('ban_')?confirmedRecordField(m,r,key):null;
    const sideLabel=side=>r.our_side==='unknown'?(side==='left'?'画面左侧':'画面右侧'):(r.our_side===side?'我方':'对方')+'（'+(side==='left'?'左侧':'右侧')+'）';
    const handCards=key.startsWith('pick_')?value.map((p,i)=>`<div class="pick-hand-card">${p.name?personCard(p,i,true):`<button class="empty-hand" data-edit-record="${key}" data-target-pick="${i}"><span>第 ${i+1} 手</span><strong>顺序待核对</strong></button>`}${p.name?`<button class="edit-hand" data-edit-record="${key}" data-target-pick="${i}">调整</button>`:''}</div>`).join(''):key.startsWith('ban_')?value.map((p,i)=>`<div class="ban-entry">${personCard(p,i,false,false)}<div class="ban-review-control"><span class="ban-confirmation" role="status">${confirmed?.[i]?.name?'名士已确认':'名士待确认'}${confirmed?.[i]?.name&&p.action_by==='unknown'?' · 执行方待指定':''}</span><label>禁用执行方<select data-ban-actor="${i}" aria-label="${recordFields()[key]}的执行方 ${i+1}">${options([['unknown','待指定'],['left',sideLabel('left')],['right',sideLabel('right')]],p.action_by||'unknown')}</select></label><span class="ban-save-hint">选择后点“正确”保存</span></div></div>`).join(''):value.map((p,i)=>personCard(p,i,false)).join('');
    return `<section class="record-section" data-record-field="${key}"><header><h3>${label}</h3><span class="pill">${grades[grade]||grade}</span><div class="record-verdicts"><button data-record-correct="${key}">✓ 正确</button><button data-record-missing="${key}">缺失</button><button data-edit-record="${key}">纠错…</button></div></header>
      <div class="${key.startsWith('lineup_')?'final-lineup':key.startsWith('pick_')?'pick-timeline':'ban-line'}">${handCards}</div>
      ${pending.length?`<div class="pending-picks"><span class="small">已知选人，顺序待核对（下列排列不代表手次）</span><div class="pending-pick-pool">${pending.map(p=>`<button data-edit-record="${key}" title="指定选人手次">${pickChoiceCard(p)}</button>`).join('')}</div><span class="small">${esc([...new Set(value.filter(p=>!p.name).map(p=>missingText(p.missing_reason)))].join('；'))}</span></div>`:''}</section>`;
  }
  function bindRecordActions(container,m,r){
    container.querySelectorAll('[data-record-image]').forEach(b=>b.onclick=()=>showImage(byFrame.get(b.dataset.recordImage)));
    container.querySelectorAll('[data-record-correct]').forEach(b=>b.onclick=()=>{
      const section=b.closest('[data-record-field]'),actors=Object.fromEntries([...section.querySelectorAll('[data-ban-actor], [data-record-ban-actor]')].map(s=>[s.dataset.banActor??s.dataset.recordBanActor,s.value]));
      confirmRecordField(m,b.dataset.recordCorrect,actors);
    });
    container.querySelectorAll('[data-record-missing]').forEach(b=>b.onclick=()=>saveRecordGrade(m,b.dataset.recordMissing,'missing'));
    container.querySelectorAll('[data-record-unsupported]').forEach(b=>b.onclick=()=>saveRecordGrade(m,b.dataset.recordUnsupported,'unsupported'));
    container.querySelectorAll('[data-record-clear]').forEach(b=>b.onclick=()=>{const rr=copy(recordReview(r));delete rr.fields[b.dataset.recordClear];updateMatch(m,{record_review:rr});});
    container.querySelectorAll('[data-save-record]').forEach(b=>b.onclick=()=>{const key=b.dataset.saveRecord,section=b.closest('[data-record-field]'),value=readCorrection(m,r,key,section);
      if(key==='result')saveManualResult(m,value.value,value.source,value.note||'');else saveRecordGrade(m,key,batch.record_review_version>=4?factVerdict(m,key,value):'wrong',value);});
    container.querySelectorAll('[data-draft-name]').forEach(b=>b.onclick=()=>{b.closest('[data-record-field]').querySelector(`[data-record-name="${b.dataset.draftName}"]`).value=b.dataset.draftValue;});
    container.querySelectorAll('[data-edit-record]').forEach(b=>b.onclick=()=>openRecordEditor(m,b.dataset.editRecord,Number(b.dataset.targetPick||0)));
    container.querySelectorAll('[data-pick-hand]').forEach(b=>b.onchange=()=>{pickEditorHand=Number(b.dataset.pickHand);renderPickEditor(m,b.closest('[data-record-field]').dataset.recordField);});
    container.querySelectorAll('[data-pick-person]').forEach(b=>b.onclick=()=>{
      const key=b.closest('[data-record-field]').dataset.recordField;
      pickEditorDraft=assignPick(pickEditorDraft,pickEditorHand,pickOptions(m,matchReview(m),key).find(p=>p.name===b.dataset.pickPerson));
      pickEditorHand=Math.min(4,pickEditorHand+1);renderPickEditor(m,key);
    });
    container.querySelectorAll('[data-pick-select]').forEach(b=>b.onchange=()=>{
      const key=b.closest('[data-record-field]').dataset.recordField;
      pickEditorDraft=assignPick(pickEditorDraft,Number(b.dataset.pickSelect),pickOptions(m,matchReview(m),key).find(p=>p.name===b.value)||null);
      renderPickEditor(m,key);
    });
    container.querySelectorAll('[data-save-picks]').forEach(b=>b.onclick=()=>{
      const key=b.dataset.savePicks,hasUnknown=pickEditorDraft.some(p=>!p.name);
      if(!confirm(`保存人工选人顺序？${hasUnknown?'尚未指定的手次继续保留未知。':'五手顺序将记为你人工确认的事实。'}\n原始系统提案仍保留，阵容图仅作为角色身份来源。`))return;
      saveRecordGrade(m,key,batch.record_review_version>=4?factVerdict(m,key,pickEditorDraft):'wrong',copy(pickEditorDraft));
    });
  }
  function renderPickEditor(m,key){
    const r=matchReview(m);
    $('record-editor-body').innerHTML=`<section data-record-field="${key}">${pickCorrectionForm(m,r,key)}</section>`;
    bindRecordActions($('record-editor-body'),m,r);
  }
  function openRecordEditor(m,key,hand=0){
    const r=matchReview(m);$('record-editor-title').textContent=recordFields()[key];
    if(key.startsWith('pick_')){pickEditorDraft=copy(effectiveRecordField(m,r,key));pickEditorHand=hand;}
    $('record-editor-body').innerHTML=`<section data-record-field="${key}"><p class="small">原提案：${esc(recordFieldText(m,key,originalRecordField(m,key)))}</p>${correctionForm(m,r,key)}<div class="record-verdicts"><button data-record-correct="${key}">原提案正确</button><button data-record-missing="${key}">原提案缺失</button><button data-record-unsupported="${key}">无证据断言</button><button data-record-clear="${key}">撤销本项记录</button></div></section>`;
    bindRecordActions($('record-editor-body'),m,r);$('record-editor').hidden=false;
    $('close-record-editor').onclick=()=>$('record-editor').hidden=true;
    $('record-editor').onclick=e=>{if(e.target===$('record-editor'))$('record-editor').hidden=true;};
  }
  function currentRecordText(m,r){
    return `对局 ${m.match_id} · 我方为${r.our_side==='left'?'左侧':r.our_side==='right'?'右侧':'待核对'}\n`+Object.entries(recordFields()).map(([key,label])=>{
      const confirmed=confirmedRecordField(m,r,key);return label+'：'+recordFieldText(m,key,effectiveRecordField(m,r,key))+(confirmed===null?' ［提案待核对］':'');
    }).join('\n');
  }
  let recordSummaryMode='current';
  function recordSummary(m,r){
    const record=recordMap.get(m.match_id);
    if(recordSummaryMode==='evidence'){
      const ids=[...new Set([...record.process_frames,...roles.map(k=>r.evidence[k]).filter(Boolean)])];
      return `<div class="record-source-strip">${ids.map(fid=>{const f=byFrame.get(fid);return `<button data-record-image="${esc(fid)}"><img loading="lazy" src="${esc(f.image_url)}" alt="证据 #${f.sequence}"><span>#${f.sequence}</span></button>`;}).join('')||'未取得证据'}</div>`;
    }
    const text=recordSummaryMode==='original'?assembledRecordText(m):recordSummaryMode==='human'?humanRecordText(m,r):currentRecordText(m,r);
    return `<div class="text-output">${esc(text)}</div>`;
  }
  function readCorrection(m,r,key,section){
    const current=effectiveRecordField(m,r,key),source=(fid,previous)=>{
      if(!fid)return null;const f=byFrame.get(fid);if(previous?.frame_id===fid)return copy(previous);
      return {frame_id:fid,sha256:f.sha256};
    };
    if(key==='mode')return section.querySelector('[data-record-value]').value;
    if(key==='result'){const ref=source(section.querySelector('[data-record-result-source]').value,current.source);return {...current,value:section.querySelector('[data-record-value]').value||null,source:ref,status:'manual',origin:ref?'image_review':'human_reported',manual_input:true,reported_by:'human_reviewer',reported_at:new Date().toISOString(),note:section.querySelector('[data-record-result-note]')?.value.trim()||''};}
    return current.map((p,i)=>{const name=section.querySelector(`[data-record-name="${i}"]`).value.trim();
      return {...p,name:name||null,character_id:name===p.name?p.character_id:null,status:name?'manual':'unknown',suggestion:null,
        source:source(section.querySelector(`[data-record-source="${i}"]`).value,p.source),
        missing_reason:name?null:section.querySelector(`[data-record-reason="${i}"]`).value.trim()||'manual_unknown',
        ...(key.startsWith('pick_')?{pick_no:i+1,order_status:name?'manual':'unknown'}:{}),...(key.startsWith('ban_')?{action_by:section.querySelector(`[data-record-ban-actor="${i}"]`).value}:{})};});
  }
  function moveRecordMatch(direction,unreviewed=false){
    const index=matches.findIndex(m=>m.match_id===selectedMatch);
    for(let step=1;step<=matches.length;step++){
      const m=matches[(index+direction*step+matches.length)%matches.length],r=matchReview(m);
      if(!unreviewed||Object.keys(recordFields()).some(k=>['unreviewed','stale'].includes(recordGrade(m,r,k)))){selectedMatch=m.match_id;renderMatch();return;}
    }
  }
  let showLegacyRecordEditor=false;
  const legacyRenderStats=renderStats;
  renderStats=function(){
    legacyRenderStats();
    const reviewed=matches.filter(m=>Object.keys(recordFields()).every(k=>!['unreviewed','stale'].includes(recordGrade(m,matchReview(m),k))));
    const complete=matches.filter(m=>recordIsComplete(m,matchReview(m)));
    $('match-stats').innerHTML=stat('整局已核对',reviewed.length+'/'+matches.length)+stat('证据完整',complete.length+'/'+matches.length)+
      '<p class="small">已核对可以仍有缺失；不会把未知禁用或手次算作完整事实。纠错与冻结原文分别保存。</p>';
  };
  const legacyRenderMatch=renderMatch;
  renderMatch=function(){
    document.body?.classList.toggle('compact-record',!showLegacyRecordEditor&&!$('matches-view').hidden);
    $('record-editor').hidden=true;
    if(showLegacyRecordEditor){legacyRenderMatch();$('match-panel').insertAdjacentHTML('afterbegin','<button id="back-record">返回整局记录</button>');$('back-record').onclick=()=>{showLegacyRecordEditor=false;renderMatch();};return;}
    const m=byMatch.get(selectedMatch);if(!m)return;const r=matchReview(m);
    const reviewed=Object.keys(recordFields()).filter(k=>!['unreviewed','stale'].includes(recordGrade(m,r,k))).length;
    const result=effectiveRecordField(m,r,'result'),resultKnown=confirmedRecordField(m,r,'result');
    const provenance=resultFactCurrent(m,r)?(validManualResult(result)?'已人工补录 · 无结果截图':'已人工核对 · 附结果图'):resultKnown?.value?'已核对':result?.value?'系统提案，待确认':'待补录';
    const team=side=>`<section class="assembled-team"><h2>${r.our_side==='unknown'?(side==='left'?'画面左侧':'画面右侧'):r.our_side===side?'我方':'对方'}</h2>${recordSection(m,r,'ban_'+side)}${recordSection(m,r,'pick_'+side)}${recordSection(m,r,'lineup_'+side)}</section>`;
    $('match-list').innerHTML='';
    $('match-panel').innerHTML=`<div class="match-nav"><button id="previous-record">← 上一局</button><select id="record-select" aria-label="切换对局">${options(matches.map((x,i)=>[x.match_id,`${i+1}/${matches.length} · ${x.match_id}`]),m.match_id)}</select><button id="next-record">下一局 →</button><button id="next-record-unreviewed">下一未审</button><span class="pill">${reviewed}/8 已核对</span><span class="pill ${recordAnalysisReady(m,r)?'green':'warn'}">${recordAnalysisReady(m,r)?'核心信息齐，可分析':'核心信息待补齐'}</span><button class="primary" id="confirm-record">确认本局已核对</button></div>
      <div class="record-topbar"><label>模式<select id="record-mode">${options(Object.entries(modes),effectiveRecordField(m,r,'mode'))}</select></label><label>我方<select id="record-our-side">${options([['unknown','待核对'],['left','左侧'],['right','右侧']],r.our_side)}</select></label><label>胜负<select id="manual-result-value">${options([['','未知／待补录'],['win','胜'],['loss','负']],result?.value||'')}</select></label><button class="primary" id="save-manual-result">保存胜负</button><span id="result-provenance" class="small">${esc(provenance)}</span><button data-edit-record="result">结果来源／备注</button><span class="small">${recordFactsComplete(m,r)?'BP事实齐全':'BP仍有缺项'} · ${recordIsComplete(m,r)?'证据齐全':'证据有缺项'}</span></div>
      <div class="assembled-teams">${team('left')}${team('right')}</div>
      <section class="record-summary"><div class="record-summary-tabs">${[['current','当前记录'],['human','已确认文本'],['original','原始提案'],['evidence','证据图']].map(([value,label])=>`<button data-summary="${value}" class="${recordSummaryMode===value?'active':''}">${label}</button>`).join('')}<button id="advanced-record">高级证据编辑</button><span class="small">待核对字段仍为提案；人工补录胜负会注明来源。</span></div><div class="record-summary-body">${recordSummary(m,r)}</div></section>`;
    $('previous-record').onclick=()=>moveRecordMatch(-1);$('next-record').onclick=()=>moveRecordMatch(1);$('next-record-unreviewed').onclick=()=>moveRecordMatch(1,true);
    $('record-select').onchange=e=>{selectedMatch=e.target.value;renderMatch();};
    $('confirm-record').onclick=()=>confirmAssembledRecord(m);
    $('record-our-side').onchange=e=>updateMatch(m,{our_side:e.target.value});
    $('record-mode').onchange=e=>saveRecordGrade(m,'mode',e.target.value===originalRecordField(m,'mode')?'correct':'wrong',e.target.value);
    $('save-manual-result').onclick=()=>saveManualResult(m,$('manual-result-value').value||null,resultKnown?.source||null,result?.note||'');
    $('advanced-record').onclick=()=>{showLegacyRecordEditor=true;renderMatch();};
    $('match-panel').querySelectorAll('[data-summary]').forEach(b=>b.onclick=()=>{recordSummaryMode=b.dataset.summary;renderMatch();});
    bindRecordActions($('match-panel'),m,r);renderStats();
  };
