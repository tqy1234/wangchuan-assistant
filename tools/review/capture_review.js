/* Offline capture grading. Frozen predictions never become human truth implicitly. */
(function () {
  'use strict';
  const packet = JSON.parse(document.getElementById('capture-review-data').textContent);
  const {batch, frames, matches} = packet;
  const recordPacket = packet.match_records || null;
  const recordMap = new Map((recordPacket?.records||[]).map(r=>[r.match_id,r]));
  const pickPacket = packet.pick_proposals || null;
  const recordPickMap = new Map((pickPacket?.records||[]).map(r=>[r.match_id,r]));
  const byFrame = new Map(frames.map(f => [f.frame_id, f]));
  const byMatch = new Map(matches.map(m => [m.match_id, m]));
  const $ = id => document.getElementById(id);
  const copy = value => JSON.parse(JSON.stringify(value));
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const pages = {bp:'BP', versus:'对决', battle:'战斗', result:'结果', other:'其他', unknown:'未知',history:'战绩列表'};
  const subtypes = {'':'未标注',bp_select:'选人',bp_ban:'禁用',bp_adjust:'阵容调整（有对手阵容条）',bp_complete:'完整终态'};
  const identityItems = packet.identities?.items || [];
  const byItem = new Map([...identityItems,...(recordPacket?.items||[])].map(i=>[i.item_id,i]));
  const canonicalNames = new Map();
  for(const p of packet.character_dictionary||[]){if(!canonicalNames.has(p.name))canonicalNames.set(p.name,new Set());canonicalNames.get(p.name).add(p.character_id);}
  const modes = {target:'目标模式', non_target:'非目标模式', unknown:'模式未知'};
  const roles = ['bp','versus','battle','result'];
  const missingReasons={identity_not_reviewed:'未核对',bp_not_locked:'尚未锁定',bp_unreadable:'拍到但不可读',not_captured:'未采到',unknown_character:'角色未知'};
  const fields = {mode:'模式', bp:'BP双方及完成度', versus:'对决信息', battle:'战斗证据', result:'结果'};
  const grades = {unreviewed:'未评分', correct:'正确', wrong:'错误', missing:'缺失', unsupported:'无证据断言', stale:'已过期'};
  const SHA_K=[0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
    0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
    0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
    0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
    0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
    0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2];
  function sha256(value) {
    const input=new TextEncoder().encode(value),length=input.length,bytes=new Uint8Array(Math.ceil((length+9)/64)*64);
    bytes.set(input);bytes[length]=0x80;
    const view=new DataView(bytes.buffer),bits=BigInt(length)*8n;
    view.setUint32(bytes.length-8,Number(bits>>32n));view.setUint32(bytes.length-4,Number(bits&0xffffffffn));
    const h=[0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19];
    const rotr=(x,n)=>(x>>>n)|(x<<(32-n));
    for(let offset=0;offset<bytes.length;offset+=64){
      const w=new Uint32Array(64);for(let i=0;i<16;i++)w[i]=view.getUint32(offset+i*4);
      for(let i=16;i<64;i++){const a=w[i-15],b=w[i-2];w[i]=(w[i-16]+(rotr(a,7)^rotr(a,18)^(a>>>3))+w[i-7]+(rotr(b,17)^rotr(b,19)^(b>>>10)))>>>0;}
      let [a,b,c,d,e,f,g,j]=h;
      for(let i=0;i<64;i++){
        const t1=(j+(rotr(e,6)^rotr(e,11)^rotr(e,25))+((e&f)^(~e&g))+SHA_K[i]+w[i])>>>0;
        const t2=((rotr(a,2)^rotr(a,13)^rotr(a,22))+((a&b)^(a&c)^(b&c)))>>>0;
        j=g;g=f;f=e;e=(d+t1)>>>0;d=c;c=b;b=a;a=(t1+t2)>>>0;
      }
      for(const [i,x] of [a,b,c,d,e,f,g,j].entries())h[i]=(h[i]+x)>>>0;
    }
    return h.map(x=>x.toString(16).padStart(8,'0')).join('');
  }
  const key = ['wc','human',recordPacket?'v3':'v2',batch.batch_id,batch.assembly_fingerprint,batch.candidate_fingerprint||'none',...(recordPacket?[batch.record_fingerprint]:[])].join(':');
  const fresh = () => ({kind:'capture-review',schema_version:recordPacket?3:2,batch_id:batch.batch_id,
    manifest_fingerprint:batch.manifest_fingerprint,assembly_fingerprint:batch.assembly_fingerprint,
    candidate_fingerprint:batch.candidate_fingerprint||null,review_rules:batch.review_rules||[],
    record_fingerprint:recordPacket?batch.record_fingerprint:null,
    ...(batch.record_review_version>=4?{record_binding_version:'field-v1'}:{}),
    revision:0,frames:{},matches:{},history:[]});
  const blankFrame = () => ({status:'unreviewed',page_type:null,mode:null,should_capture:null,note:'',bp_subtype:''});
  const blankSlots = hasBp => ['left','right'].flatMap(side=>Array.from({length:5},(_,i)=>({screen_side:side,slot_index:i+1,name:null,missing_reason:hasBp?'identity_not_reviewed':'not_captured'})));
  const blankMatch = m => ({status:'unreviewed',mode:'unknown',our_side:batch.layout_rule?.our_side||'unknown',result:null,
    first_sequence:m.first_sequence,last_sequence:m.last_sequence,bp_completion:'unknown',bp_identity:'',
    bp_slots:blankSlots(Boolean(m.evidence?.bp)),
    evidence:Object.fromEntries(roles.map(role => [role,m.evidence?.[role]?.frame_id || null])),
    text_fields:Object.fromEntries(Object.keys(fields).map(field => [field,''])),scores:{},note:''});
  function migrate(v) {
    if(!validate(v))throw new Error('批次、来源或人工记录校验失败');
    const result=copy(v);
    if(result.schema_version===1){
      result.schema_version=2;result.candidate_fingerprint=batch.candidate_fingerprint||null;
      result.review_rules=batch.review_rules||[];result.revision++;
      result.history.push({revision:result.revision,kind:'migration',from_schema:1,to_schema:2,
        source_revision:v.revision,source_state_sha256:sha256(JSON.stringify(v)),at:new Date().toISOString()});
      // Old score bindings intentionally remain unchanged and therefore become stale.
    }
    if(recordPacket&&result.schema_version===2){
      result.schema_version=3;result.record_fingerprint=batch.record_fingerprint;result.revision++;
      result.history.push({revision:result.revision,kind:'migration',from_schema:2,to_schema:3,
        source_revision:v.revision,source_state_sha256:sha256(JSON.stringify(v)),at:new Date().toISOString()});
    }
    if(recordPacket&&batch.record_review_version>=4)return migrateRecordBindings(result);
    return result;
  }
  let state,loadWarning='';
  try {
    const saved=JSON.parse(localStorage.getItem(key)||'null');
    const seed=packet.initial_review?migrate(packet.initial_review):fresh();
    const restored=saved&&validate(saved)?migrate(saved):null;
    state=restored&&restored.revision>=seed.revision?restored:seed;
    if(saved&&!validate(saved))loadWarning='本地记录校验失败，已加载随页冻结的判卷；请保留原导出核对。';
  } catch(e) {state=fresh();loadWarning='进度载入失败：'+e.message+'；请导入原判卷 JSON。';}
  let selectedMatch = matches[0]?.match_id || null, shownPage = 0, focusedFrame = frames[0]?.frame_id;
  const frameReview = f => state.frames[f.frame_id] || blankFrame();
  const matchReview = m => state.matches[m.match_id] || blankMatch(m);
  function validate(v) {
    if (!v || v.kind !== 'capture-review' || ![1,2,3].includes(v.schema_version) || v.batch_id !== batch.batch_id ||
      v.manifest_fingerprint !== batch.manifest_fingerprint || v.assembly_fingerprint !== batch.assembly_fingerprint ||
      !Number.isSafeInteger(v.revision) || v.revision < 0 || !v.frames || Array.isArray(v.frames) ||
      !v.matches || Array.isArray(v.matches) || !Array.isArray(v.history) || v.history.length > 100000) return false;
    if(v.schema_version>=2 && (v.candidate_fingerprint!==(batch.candidate_fingerprint||null) ||
      JSON.stringify(v.review_rules)!==JSON.stringify(batch.review_rules||[])))return false;
    if(v.schema_version===3&&(!recordPacket||v.record_fingerprint!==batch.record_fingerprint))return false;
    for (const [id,r] of Object.entries(v.frames)) {
      if (!byFrame.has(id) || !r || !['unreviewed','confirmed','unable'].includes(r.status) ||
        (r.page_type !== null && !Object.hasOwn(pages,r.page_type)) ||
        (r.mode !== null && !Object.hasOwn(modes,r.mode)) ||
        (r.should_capture !== null && !['yes','no','review'].includes(r.should_capture)) ||
        typeof r.note !== 'string' || r.note.length > 4000) return false;
      if(r.bp_subtype!==undefined && (!Object.hasOwn(subtypes,r.bp_subtype)||r.bp_subtype&&r.page_type!=='bp'))return false;
      if (r.status !== 'unreviewed' && (!r.page_type || !r.mode || !r.should_capture)) return false;
      if (r.status==='confirmed' && r.page_type==='unknown')return false;
    }
    for (const [id,r] of Object.entries(v.matches)) {
      const m=byMatch.get(id);
      if (!m || !r || !['unreviewed','confirmed','rejected','unable'].includes(r.status) ||
        !Object.hasOwn(modes,r.mode) || !['unknown','left','right'].includes(r.our_side) ||
        ![null,'win','loss'].includes(r.result) || !['unknown','complete','incomplete'].includes(r.bp_completion) ||
        !Number.isSafeInteger(r.first_sequence) || !Number.isSafeInteger(r.last_sequence) ||
        r.first_sequence > r.last_sequence || typeof r.bp_identity !== 'string' || r.bp_identity.length > 4000 ||
        typeof r.note !== 'string' || r.note.length > 4000 || !r.evidence || !r.text_fields || !r.scores) return false;
      for (const role of roles) {
        const fid=r.evidence[role];
        if (fid !== null && (!byFrame.has(fid) || byFrame.get(fid).session_id !== m.session_id ||
          byFrame.get(fid).sequence < r.first_sequence || byFrame.get(fid).sequence > r.last_sequence)) return false;
      }
      if (r.result && !r.evidence.result) return false;
      if (r.status==='confirmed' && r.mode!=='target')return false;
      if (r.status==='confirmed' && !evidenceReadyFor(v.frames,r))return false;
      if (!Array.isArray(r.bp_slots) || r.bp_slots.length!==10 || r.bp_slots.some((slot,i)=>
        !slot || slot.screen_side!==(i<5?'left':'right') || slot.slot_index!==i%5+1 ||
        (slot.name!==null && (typeof slot.name!=='string'||!slot.name.trim()||slot.name.length>100)) ||
        (slot.name===null && !Object.hasOwn(missingReasons,slot.missing_reason)) ||
        (slot.name!==null && slot.missing_reason!==null))) return false;
      for(const slot of r.bp_slots) {
        if(slot.identity_source!==undefined&&!['candidate','manual',null].includes(slot.identity_source))return false;
        if(slot.source){
          const f=byFrame.get(slot.source.frame_id);
          if(!f||slot.source.sha256!==f.sha256||![r.evidence.bp,r.evidence.versus].includes(f.frame_id))return false;
          if(slot.source.item_id){const item=byItem.get(slot.source.item_id);
            if(!item||item.match_id!==id||item.frame_id!==f.frame_id)return false;
            const expected=sourceRef(item);
            if(Object.keys(expected).some(k=>JSON.stringify(slot.source[k])!==JSON.stringify(expected[k])))return false;
            if(slot.identity_source==='candidate'&&!item.candidates.some(c=>c.character_id===slot.character_id&&c.character_name===slot.name))return false;
          }else if(slot.identity_source==='candidate')return false;
        }else if(slot.identity_source==='candidate')return false;
      }
      if(v.schema_version>=2)for(const side of ['left','right']){
        const names=r.bp_slots.filter(s=>s.screen_side===side&&s.name).map(s=>s.name);
        if(new Set(names).size!==names.length)return false;
      }
      if(v.schema_version>=2&&r.status==='confirmed'&&r.bp_slots.some(s=>
        s.name?!s.source:s.missing_reason==='identity_not_reviewed'))return false;
      for (const field of Object.keys(fields)) if (typeof r.text_fields[field] !== 'string' || r.text_fields[field].length > 4000) return false;
      for (const [field,score] of Object.entries(r.scores))
        if (!Object.hasOwn(fields,field) || !score || !Object.hasOwn(grades,score.verdict) || typeof score.binding !== 'string') return false;
    }
    const confirmed=Object.entries(v.matches).filter(([,r])=>r.status==='confirmed');
    for (let i=0;i<confirmed.length;i++) for(let j=i+1;j<confirmed.length;j++) {
      const [aId,a]=confirmed[i],[bId,b]=confirmed[j];
      if (byMatch.get(aId).session_id===byMatch.get(bId).session_id && a.first_sequence<=b.last_sequence && b.first_sequence<=a.last_sequence)return false;
    }
    if(v.schema_version===3&&!validateRecordState(v))return false;
    return true;
  }
  function write(kind,id,before,after) {
    if (kind === 'frame') state.frames[id]=after; else state.matches[id]=after;
    state.revision++;
    state.history.push({revision:state.revision,kind,id,before,after:copy(after),at:new Date().toISOString()});
    persist();
    renderStats();
  }
  function persist() {
    try {localStorage.setItem(key,JSON.stringify(state));$('save-warning').textContent='';return true;}
    catch {$('save-warning').textContent=' 自动保存失败，请立即导出评卷 JSON。';return false;}
  }
  function updateFrame(f,patch,confirm=false) {
    const before=copy(frameReview(f));
    const after={...before,...patch};
    if(patch.bp_subtype&&!after.page_type)after.page_type=f.page_proposal||f.full_model.page_type;
    if(patch.page_type!==undefined&&patch.page_type!=='bp')after.bp_subtype='';
    if (confirm) {
      after.page_type ||= f.page_proposal || f.full_model.page_type;
      after.mode ||= f.mode_proposal || 'unknown';
      after.should_capture ||= f.should_capture || 'review';
      // Page classification is independently scoreable even when mode or capture policy remains unresolved.
      after.status = after.page_type === 'unknown' ? 'unable' : 'confirmed';
    } else if(!(batch.record_review_version>=4&&Object.keys(patch).every(k=>k==='note')))after.status='unreviewed';
    for (const m of matches) {
      const current=state.matches[m.match_id];
      if (!current || current.status!=='confirmed' || !Object.values(current.evidence).includes(f.frame_id)) continue;
      const previous=copy(current),reopened={...current,status:'unreviewed'};
      state.matches[m.match_id]=reopened;
      state.revision++;
      state.history.push({revision:state.revision,kind:'match',id:m.match_id,before:previous,after:copy(reopened),
        reason:'selected_evidence_reopened',at:new Date().toISOString()});
    }
    write('frame',f.frame_id,before,after);
    renderFrames(); renderMatch();
  }
  function updateMatch(m,patch) {
    const before=copy(matchReview(m)),after={...before,...patch};
    if(patch.evidence)after.bp_slots=after.bp_slots.map(s=>s.source&&![after.evidence.bp,after.evidence.versus].includes(s.source.frame_id)?
      {...s,name:null,character_id:null,source:null,identity_source:null,missing_reason:'identity_not_reviewed'}:s);
    if(patch.evidence&&(before.evidence.bp!==after.evidence.bp||before.evidence.versus!==after.evidence.versus))
      after.bp_slots=after.bp_slots.map(s=>s.name&&!s.source?{...s,name:null,character_id:null,identity_source:null,missing_reason:'identity_not_reviewed'}:s);
    if (before.status==='confirmed' && patch.status===undefined &&
      Object.keys(patch).some(key=>!['scores','text_fields','note'].includes(key))) after.status='unreviewed';
    if (!Number.isSafeInteger(after.first_sequence) || !Number.isSafeInteger(after.last_sequence) || after.first_sequence>after.last_sequence)
      return alert('边界序号无效');
    for (const fid of Object.values(after.evidence)) {
      if (fid===null) continue;
      const f=byFrame.get(fid);
      if (!f || f.session_id!==m.session_id || f.sequence<after.first_sequence || f.sequence>after.last_sequence)
        return alert('证据必须在同会话且属于当前边界');
    }
    if (after.result && !after.evidence.result) return alert('确认胜负前请选同局的结果页证据');
    if (after.status==='confirmed' && (after.mode!=='target'||!evidenceReady(after)))
      return alert('先确认目标模式，并逐图核对所有已选证据的页面、模式和采集建议');
    if(after.status==='confirmed'&&after.bp_slots.some(s=>!s.name&&s.missing_reason==='identity_not_reviewed'))
      return alert('请逐槽核对姓名或明确缺失原因，不能保留“未核对”后确认整局');
    if(after.status==='confirmed'&&after.bp_slots.some(s=>s.name&&!s.source))
      return alert('已填姓名必须有对应的 BP 或对决原图来源，请重新核对姓名');
    if (after.status==='confirmed' && matches.some(other=>other.match_id!==m.match_id&&other.session_id===m.session_id&&
      matchReview(other).status==='confirmed'&&after.first_sequence<=matchReview(other).last_sequence&&matchReview(other).first_sequence<=after.last_sequence))
      return alert('两个已确认对局不能共享同一段时间线，请先修订边界');
    write('match',m.match_id,before,after);
    renderMatch();
  }
  function options(entries,current) {return entries.map(([value,label])=>`<option value="${esc(value)}"${current===value?' selected':''}>${esc(label)}</option>`).join('');}
  function evidenceReadyFor(reviewedFrames,r) {return Object.values(r.evidence).some(Boolean)&&roles.every(role=>{const fid=r.evidence[role];if(!fid)return true;const review=reviewedFrames[fid];return review?.status==='confirmed'&&review.page_type===role&&review.mode==='target'&&review.should_capture==='yes';});}
  function evidenceReady(r) {return evidenceReadyFor(state.frames,r);}
  function stat(label,value) {return `<span><b>${esc(value)}</b>${esc(label)}</span>`;}
  function binding(m,r,field) {
    const evidence=roles.map(role=>{const fid=r.evidence[role];return fid?[role,fid,byFrame.get(fid)?.sha256]:[role,null];});
    const memberReviews=frames.filter(f=>f.session_id===m.session_id && f.sequence>=r.first_sequence && f.sequence<=r.last_sequence)
      .map(f=>[f.frame_id,frameReview(f)]);
    return sha256(JSON.stringify([batch.assembly_fingerprint,batch.candidate_fingerprint||null,candidateField(m,field),m.match_id,r.status,r.mode,r.our_side,r.result,
      r.bp_completion,r.bp_identity,r.bp_slots,r.first_sequence,r.last_sequence,field,r.text_fields[field],evidence,memberReviews]));
  }
  function grade(m,r,field) {
    const record=r.scores[field];
    return !record?'unreviewed':record.binding===binding(m,r,field)?record.verdict:'stale';
  }
  function renderStats() {
    const reviewed=frames.filter(f=>frameReview(f).status!=='unreviewed');
    const usable=reviewed.filter(f=>frameReview(f).status==='confirmed');
    const outOfTraining=usable.filter(f=>frameReview(f).page_type!=='history'&&!f.full_model_training_overlap);
    const holdout=usable.filter(f=>frameReview(f).page_type!=='history'&&f.prediction_scope==='whole_session_holdout');
    const countCorrect=(items,model)=>items.filter(f=>f[model].page_type===frameReview(f).page_type).length;
    const confirmed=matches.filter(m=>matchReview(m).status==='confirmed'&&evidenceReady(matchReview(m)));
    const scores=confirmed.flatMap(m=>Object.keys(fields).map(field=>grade(m,matchReview(m),field)));
    $('frame-stats').innerHTML=[stat('已判帧',reviewed.length+'/'+frames.length),
      stat('有明确真值',usable.length),stat('战绩列表单列',usable.filter(f=>frameReview(f).page_type==='history').length),stat('全量模型未训练帧',countCorrect(outOfTraining,'full_model')+'/'+outOfTraining.length),
      stat('整会话留出',countCorrect(holdout,'session_excluded_model')+'/'+holdout.length),
      stat('确认的候选局',confirmed.length+'/'+matches.length)].join('');
    $('match-stats').innerHTML=[stat('确认局',confirmed.length+'/'+matches.length),
      stat('目标模式已确认',confirmed.filter(m=>matchReview(m).mode==='target').length),
      stat('文本评分',scores.filter(x=>['correct','wrong','missing','unsupported'].includes(x)).length+'/'+(confirmed.length*Object.keys(fields).length)),
      stat('正确/错误',scores.filter(x=>x==='correct').length+'/'+scores.filter(x=>x==='wrong').length),
      stat('缺失/无证据',scores.filter(x=>x==='missing').length+'/'+scores.filter(x=>x==='unsupported').length)].join('');
    const labels=Object.keys(pages);
    const matrix=(items,modelKey,title)=>{const rows=labels.map(truth=>{const cells=labels.map(pred=>{const n=items.filter(f=>frameReview(f).page_type===truth&&f[modelKey].page_type===pred).length;return `<td>${n||'·'}</td>`;}).join('');return `<tr><th>${pages[truth]}</th>${cells}</tr>`;}).join('');return `<h4>${title}（${items.length} 张已确认）</h4><table><thead><tr><th>人工真值 ↓ / 模型 →</th>${labels.map(x=>`<th>${pages[x]}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table>`;};
    $('confusion').innerHTML=matrix(outOfTraining,'full_model','全量草稿 MLP，排除训练哈希')+matrix(holdout,'session_excluded_model','整会话留出 MLP');
    $('caption').textContent=`${batch.batch_id} · ${frames.length} 张 · ${matches.length} 个候选局 · 版本 ${state.revision}`;
  }
  function frameCard(f) {
    const r=frameReview(f),full=f.full_model,held=f.session_excluded_model;
    const baseline={page_type:f.page_proposal||full.page_type,mode:f.mode_proposal||'unknown',should_capture:f.should_capture||'review'};
    const selects=[['page_type','页面类别',pages],['mode','游戏模式',modes],
      ['should_capture','本局是否保留',{yes:'应采集',no:'不应采集',review:'无法判断'}]];
    return `<article class="frame-card ${r.status!=='unreviewed'?'reviewed':''}">
      <img class="preview" loading="lazy" data-image="${esc(f.frame_id)}" src="${esc(f.image_url)}" alt="截图 ${esc(f.sequence)}">
      <div class="frame-head"><strong>${esc(f.session_id.slice(0,8))} · #${f.sequence}</strong><span class="pill">${r.status==='confirmed'?'已确认':r.status==='unable'?'无法确认':'未审'}</span></div>
      <div class="frame-meta">MLP ${esc(pages[full.page_type])} ${(full.max_softmax??0).toFixed(3)}；整会话留出 ${esc(pages[held.page_type])} ${(held.max_softmax??0).toFixed(3)}<br>助手 ${esc(pages[f.page_proposal])} / ${esc(modes[f.mode_proposal])}；${f.match_id?esc(f.match_id):'未分组'}</div>
      <div class="frame-controls">${selects.map(([field,label,values])=>`<label>${label}<select aria-label="${label}" data-frame="${esc(f.frame_id)}" data-field="${field}">${options([['',`采用草稿：${values[baseline[field]]||'未知'}`],...Object.entries(values)],r[field]||'')}</select></label>`).join('')}
      <label>BP阶段<select aria-label="BP阶段" data-frame="${esc(f.frame_id)}" data-field="bp_subtype" ${(r.page_type||baseline.page_type)==='bp'?'':'disabled'}>${options(Object.entries(subtypes),r.bp_subtype||'')}</select></label>
      <label class="frame-note">备注<input class="text" data-frame="${esc(f.frame_id)}" data-field="note" value="${esc(r.note)}" placeholder="缺槽、调整页、重复或无法判断的原因"></label>
      <button class="primary" data-confirm-frame="${esc(f.frame_id)}">确认本图并继续 ↵</button></div>
      <div class="scorebar">训练内=${f.full_model_training_overlap?'是':'否'}；${esc(f.prediction_scope)}；SHA ${esc(f.sha256.slice(0,12))}…</div></article>`;
  }
  function filteredFrames() {
    const filter=$('page-filter').value,session=$('session-filter').value,status=$('frame-status').value;
    const search=$('frame-search').value.trim().toLowerCase(),diagnostic=$('diagnostic-filter').value;
    return frames.filter(f=>{const r=frameReview(f),page=r.page_type||f.page_proposal;
      return (filter==='all'||page===filter)&&(session==='all'||f.session_id===session)&&
        (status==='all'||status==='reviewed'&&r.status!=='unreviewed'||status===r.status)&&
        (!diagnostic||diagnostic==='all'||diagnostic==='low'&&(f.full_model.max_softmax??0)<0.8||
          diagnostic==='disagree'&&r.status==='confirmed'&&r.page_type!==f.full_model.page_type)&&
        (!search||`${f.frame_id} ${f.sequence} ${f.session_id} ${page}`.toLowerCase().includes(search));});
  }
  function nextFrame(f,unreviewed=false,direction=1) {
    const visible=filteredFrames(),index=visible.findIndex(x=>x.frame_id===f?.frame_id);
    for(let step=1;step<=visible.length;step++) {
      const candidate=visible[(Math.max(0,index)+direction*step+visible.length)%visible.length];
      if(candidate&&candidate.frame_id!==f?.frame_id&&(!unreviewed||frameReview(candidate).status==='unreviewed'))return candidate;
    }
    return null;
  }
  function confirmFrame(f) {
    const next=nextFrame(f,true);
    if(next)focusedFrame=next.frame_id;
    updateFrame(f,{},true);
    if(!next)$('frame-feedback').textContent='当前筛选范围没有下一张未审图片。';
  }
  function moveFrame(direction) {
    const f=nextFrame(byFrame.get(focusedFrame),false,direction);
    if(f){focusedFrame=f.frame_id;renderFrames();}
  }
  function renderFrames() {
    const visible=filteredFrames(),grid=$('frame-view').value==='grid';
    if(!visible.some(f=>f.frame_id===focusedFrame))focusedFrame=visible[0]?.frame_id;
    const totalPages=Math.max(1,Math.ceil(visible.length/24));shownPage=Math.min(shownPage,totalPages-1);
    const focusIndex=visible.findIndex(f=>f.frame_id===focusedFrame);
    $('frame-count').textContent=`筛选 ${visible.length}/${frames.length} · 当前 ${focusIndex+1}/${visible.length}`;
    $('frame-grid').className=grid?'grid':'single-frame';
    $('frame-grid').innerHTML=(grid?visible.slice(shownPage*24,shownPage*24+24):visible.filter(f=>f.frame_id===focusedFrame)).map(frameCard).join('')||'<p class="empty">没有符合条件的图片</p>';
    document.querySelectorAll('[data-frame]').forEach(select=>select.addEventListener('change',()=>{
      const f=byFrame.get(select.dataset.frame);focusedFrame=f.frame_id;
      updateFrame(f,{[select.dataset.field]:select.value||(['note','bp_subtype'].includes(select.dataset.field)?'':null)});
    }));
    document.querySelectorAll('[data-confirm-frame]').forEach(button=>button.addEventListener('click',()=>confirmFrame(byFrame.get(button.dataset.confirmFrame))));
    document.querySelectorAll('#frame-grid [data-image]').forEach(img=>img.addEventListener('click',()=>showImage(byFrame.get(img.dataset.image))));
    const navigation=$('frame-pagination');navigation.innerHTML=grid?
      `<button id="previous-page" ${shownPage===0?'disabled':''}>上一页</button><span>${shownPage+1}/${totalPages}</span><button id="next-page" ${shownPage===totalPages-1?'disabled':''}>下一页</button>`:
      '<button id="previous-page">← 上一张</button><button id="next-unreviewed">下一张未审</button><button id="next-page">下一张 →</button>';
    $('previous-page').onclick=()=>{if(grid){shownPage--;renderFrames();}else moveFrame(-1);};
    $('next-page').onclick=()=>{if(grid){shownPage++;renderFrames();}else moveFrame(1);};
    if(!grid)$('next-unreviewed').onclick=()=>{const next=nextFrame(byFrame.get(focusedFrame),true);if(next){focusedFrame=next.frame_id;renderFrames();}};
  }
  function keyboard(event) {
    if(event.defaultPrevented||event.ctrlKey||event.metaKey||event.isComposing)return;
    if(!$('modal').hidden){if(event.key==='Escape'){$('modal').hidden=true;event.preventDefault();}return;}
    if(recordPacket&&!$('record-editor').hidden){if(event.key==='Escape'){$('record-editor').hidden=true;event.preventDefault();}return;}
    const tag=event.target?.tagName;
    if(['INPUT','TEXTAREA','SELECT','BUTTON'].includes(tag)||event.target?.isContentEditable)return;
    if($('frames-view').hidden){
      if(event.key==='ArrowLeft'||event.key==='ArrowRight'){event.preventDefault();moveMatch(event.key==='ArrowLeft'?-1:1);}
      const role={b:'bp',v:'versus',w:'battle',r:'result'}[event.key.toLowerCase()];
      if(role){event.preventDefault();const m=byMatch.get(selectedMatch);if(m)showImage(byFrame.get(matchReview(m).evidence[role]));}
      return;
    }
    const f=byFrame.get(focusedFrame);if(!f)return;
    let patch=null,keyName=event.altKey&&/^Key[TNU]$/.test(event.code||'')?event.code.slice(3).toLowerCase():event.key.toLowerCase();
    if(event.altKey&&['t','n','u'].includes(keyName))patch={mode:{t:'target',n:'non_target',u:'unknown'}[keyName]};
    else if(!event.altKey&&/^[1-7]$/.test(event.key))patch={page_type:Object.keys(pages)[Number(event.key)-1]};
    else if(!event.altKey&&['y','n','r'].includes(keyName))patch={should_capture:{y:'yes',n:'no',r:'review'}[keyName]};
    if(patch){event.preventDefault();updateFrame(f,patch);}
    else if(event.key==='Enter'){event.preventDefault();confirmFrame(f);}
    else if(event.key==='ArrowLeft'||event.key==='ArrowUp'){event.preventDefault();moveFrame(-1);}
    else if(event.key==='ArrowRight'||event.key==='ArrowDown'){event.preventDefault();moveFrame(1);}
  }
  function showImage(f) {if(!f)return;$('modal-image').src=f.image_url;$('modal-caption').textContent=`${f.session_id} · #${f.sequence} · ${f.frame_id} · SHA256 ${f.sha256}`;$('modal').hidden=false;}
  function text(m,r) {
    if(recordPacket)return humanRecordText(m,r);
    const ref=role=>{const f=byFrame.get(r.evidence[role]);return f?`#${f.sequence} [${f.frame_id}] SHA256 ${f.sha256}`:'未取得证据';};
    const slots=side=>r.bp_slots.filter(slot=>slot.screen_side===side).map(slot=>`${slot.slot_index}:${slot.name||'null('+slot.missing_reason+')'}${slot.source?` [来源 ${slot.source.frame_id} SHA256 ${slot.source.sha256}${slot.source.item_id?' 格 '+slot.source.item_id:''}]`:''}`).join('，');
    return `候选局 ${m.match_id}\n会话 ${m.session_id} · 序号 ${r.first_sequence}–${r.last_sequence} · 分组 ${r.status}\n模式 ${r.mode} · 我方 ${r.our_side}\nBP ${ref('bp')} · 终态 ${r.bp_completion}\n左侧 ${slots('left')}\n右侧 ${slots('right')}\n对决 ${ref('versus')}\n战斗 ${ref('battle')}\n结果 ${ref('result')} · ${r.result||'null（未确认）'}\n字段文本：${Object.entries(fields).map(([key,label])=>`${label}=${r.text_fields[key]||'null'}`).join('；')}`;
  }
  function frozenItems(m,role) {return identityItems.filter(i=>i.match_id===m.match_id&&i.role===role);}
  function identitySummary(m,role) {
    const items=frozenItems(m,role);
    if(!items.length)return '未取得角色候选（无来源或未生成）';
    return items.map(i=>{
      const selected=i.candidates.find(c=>c.character_id===i.joint_proposed_character_id);
      const choice=selected||i.candidates[0];
      return `${i.screen_side==='left'?'左':'右'}${i.slot_index}：${choice?choice.character_name+'（几何分 '+(choice.geometry_score??0)+'，'+(selected?'互斥候选':'低支持候选')+'，未确认）':'null：'+(i.unavailable_reason||'无可靠候选')}`;
    }).join('；');
  }
  function candidateField(m,field) {
    if(recordPacket)return recordLegacyField(m,field);
    const role=field==='mode'?null:field,evidence=role?m.evidence?.[role]:null;
    const location=evidence?`#${evidence.sequence} [${evidence.frame_id}] SHA256 ${evidence.sha256}`:'未取得证据';
    if(field==='mode')return `提案：模式 ${m.mode_proposal||'unknown'}；来源为候选时间线，未经人工确认`;
    if(field==='bp')return `提案：BP ${location}；终态 ${m.bp_completion_proposal||'unknown'}；${identitySummary(m,'bp')}`;
    if(field==='versus')return `提案：对决 ${location}；${identitySummary(m,'versus')}`;
    if(field==='battle')return `提案：战斗 ${location}；${evidence?'旧主图候选，需人工核对是否本局首张有效战斗帧':'缺少战斗证据'}；规则 first-valid-battle-v1`;
    return `提案：结果 ${location}；胜负 ${m.result_proposal||'unknown'}（既有目视提案，未确认）；标题文字未提取，不据此自动确认胜负`;
  }
  function candidateText(m) {if(recordPacket)return assembledRecordText(m);return `候选局 ${m.match_id} · 会话 ${m.session_id} · 原候选区间 #${m.first_sequence}–${m.last_sequence}\n${Object.keys(fields).map(field=>candidateField(m,field)).join('\n')}`;}
  function classificationReport() {
    const reviewed=frames.filter(f=>frameReview(f).status!=='unreviewed');
    const scoreable=reviewed.filter(f=>frameReview(f).status==='confirmed');
    const result={frames:frames.length,reviewed:reviewed.length,page_truth:scoreable.length,
      history_truth:scoreable.filter(f=>frameReview(f).page_type==='history').length,
      mode_known:reviewed.filter(f=>frameReview(f).mode!=='unknown').length,
      capture_known:reviewed.filter(f=>['yes','no'].includes(frameReview(f).should_capture)).length,
      source:'explicit_human_review',models:{}};
    for (const [key,subset] of [['full_model_untrained_hash',scoreable.filter(f=>!f.full_model_training_overlap)],
      ['whole_session_holdout',scoreable.filter(f=>f.prediction_scope==='whole_session_holdout')]]) {
      const field=key==='whole_session_holdout'?'session_excluded_model':'full_model';
      const comparable=subset.filter(f=>frameReview(f).page_type!=='history');
      const confusion={};let correct=0;
      for (const f of comparable) {
        const truth=frameReview(f).page_type,prediction=f[field].page_type;
        confusion[truth] ||= {};confusion[truth][prediction]=(confusion[truth][prediction]||0)+1;
        if (truth===prediction) correct++;
      }
      const unmasked=comparable.filter(f=>!(f[field].missing_training_classes||[]).length);
      result.models[key]={denominator:comparable.length,correct,accuracy:comparable.length?correct/comparable.length:null,confusion,
        excluded_history:subset.length-comparable.length,masked_fold_frames:comparable.length-unmasked.length,
        without_masked_fold:{denominator:unmasked.length,correct:unmasked.filter(f=>f[field].page_type===frameReview(f).page_type).length},
        scope:'history excluded (not a supported model class); masked-fold raw results retained and separated'};
    }
    const capture=reviewed.filter(f=>['yes','no'].includes(frameReview(f).should_capture));
    result.capture_proposal={denominator:capture.length,correct:capture.filter(f=>f.should_capture===frameReview(f).should_capture).length,
      abstained:capture.filter(f=>f.should_capture==='review').length};
    result.sessions=Object.fromEntries([...new Set(frames.map(f=>f.session_id))].map(sid=>{
      const samples=scoreable.filter(f=>f.session_id===sid);
      const held=samples.filter(f=>frameReview(f).page_type!=='history'&&f.prediction_scope==='whole_session_holdout');
      const full=samples.filter(f=>frameReview(f).page_type!=='history'&&!f.full_model_training_overlap);
      return [sid,{frames:frames.filter(f=>f.session_id===sid).length,human_page_truth:samples.length,
        history_truth:samples.filter(f=>frameReview(f).page_type==='history').length,
        full_untrained:{correct:full.filter(f=>f.full_model.page_type===frameReview(f).page_type).length,denominator:full.length},
        whole_session_holdout:{correct:held.filter(f=>f.session_excluded_model.page_type===frameReview(f).page_type).length,denominator:held.length}}];
    }));
    return result;
  }
  function moveMatch(direction,unreviewed=false) {
    if(recordPacket)return moveRecordMatch(direction,unreviewed);
    let index=matches.findIndex(m=>m.match_id===selectedMatch);
    for(let step=1;step<=matches.length;step++){
      const m=matches[(index+direction*step+matches.length)%matches.length];
      if(m&&(!unreviewed||matchReview(m).status!=='confirmed')){selectedMatch=m.match_id;renderMatch();return;}
    }
  }
  function availableItems(m,r) {return identityItems.filter(i=>i.match_id===m.match_id&&i.frame_id===r.evidence[i.role]);}
  function slotItem(m,r,slot,index) {
    if(slot.source?.item_id)return byItem.get(slot.source.item_id)||null;
    if(slot.source)return null;
    return availableItems(m,r).find(i=>i.role===(r.evidence.bp?'bp':'versus')&&i.screen_side===slot.screen_side&&i.slot_index===slot.slot_index)||null;
  }
  function sourceRef(item) {return {frame_id:item.frame_id,sha256:item.source_sha256,item_id:item.item_id,
    role:item.role,screen_side:item.screen_side,slot_index:item.slot_index,bbox_px:item.bbox_px,crop_sha256:item.crop_sha256||null};}
  function updateSlot(m,index,patch) {
    const r=matchReview(m),slots=copy(r.bp_slots),slot={...slots[index],...patch};
    if(slot.name&&slot.name.length>100)return alert('姓名不能超过 100 字');
    if(slot.name&&slots.some((s,i)=>i!==index&&s.screen_side===slot.screen_side&&s.name===slot.name))return alert('同侧名士不能重复，请核对候选与来源格');
    slots[index]=slot;updateMatch(m,{bp_slots:slots});
  }
  function selectCandidate(m,index,itemId,characterId) {
    const r=matchReview(m),item=byItem.get(itemId);
    if(!item||item.match_id!==m.match_id||r.evidence[item.role]!==item.frame_id)return alert('候选来源已改变，请核对当前证据');
    const candidate=item.candidates.find(c=>c.character_id===characterId);if(!candidate)return;
    updateSlot(m,index,{name:candidate.character_name,character_id:candidate.character_id,missing_reason:null,
      identity_source:'candidate',source:sourceRef(item)});
  }
  function slotCard(m,r,slot,index) {
    const item=slotItem(m,r,slot,index),items=availableItems(m,r);
    const sourceOptions=items.map(i=>[i.item_id,`${pages[i.role]} #${byFrame.get(i.frame_id)?.sequence} ${i.screen_side==='left'?'左':'右'}${i.slot_index}`]);
    const crop=item?.crop_url?`<img class="slot-crop" src="${esc(item.crop_url)}" alt="${slot.screen_side} ${slot.slot_index}来源裁剪" data-crop="${esc(item.item_id)}">`:
      `<div class="empty">${esc(item?.unavailable_reason||'当前来源未生成裁剪；可查看原图手动填写')}</div>`;
    const choices=item?.candidates.map(c=>`<button class="candidate ${slot.character_id===c.character_id?'active':''}" data-candidate="${index}" data-item="${esc(item.item_id)}" data-character="${esc(c.character_id)}">
      ${esc(c.character_name)} <small>几何 ${esc(c.geometry_score??0)}${c.geometry_supported?' · 有支持':' · 低支持'}${c.character_id===item.joint_proposed_character_id?' · 互斥提案':''}</small></button>`).join('')||'<p class="small">暂无候选，请人工核对</p>';
    const references=item?.candidates.map(c=>`<figure><img loading="lazy" src="${esc(c.reference_url||'')}" alt="百科参考 ${esc(c.character_name)}"><figcaption>${esc(c.character_name)}</figcaption></figure>`).join('')||'';
    return `<article class="slot-card"><h4>${slot.screen_side==='left'?'左':'右'} ${slot.slot_index} · ${esc(slot.name||'待核对')}</h4>
      <label class="field">核对所用来源格<select class="text" data-slot-source="${index}">${options([['','原图／未指定裁剪'],...sourceOptions],item?.item_id||'')}</select></label>
      <div class="slot-body">${crop}<div class="candidate-list">${choices}</div></div>
      <details><summary class="small">查看百科参考图（候选未经确认）</summary><div class="references">${references}</div></details>
      <label class="field">人工姓名<input maxlength="100" class="text" data-slot-name="${index}" value="${esc(slot.name||'')}" placeholder="点选候选或手动输入"></label>
      <label class="small">缺失原因<select class="text" data-slot-reason="${index}" ${slot.name?'disabled':''}>${options(Object.entries(missingReasons),slot.missing_reason||'identity_not_reviewed')}</select></label>
      <div class="small">记录方式：${slot.identity_source==='candidate'?'人工点选候选':slot.name?'人工填写':'尚未确认'}${item?' · 来源 SHA '+esc(item.source_sha256.slice(0,12))+'…':''}</div></article>`;
  }
  function renderMatch() {
    $('match-list').innerHTML=matches.map(m=>`<button data-select-match="${esc(m.match_id)}" class="${selectedMatch===m.match_id?'selected':''}">${esc(m.match_id)} · ${matchReview(m).status==='confirmed'?(evidenceReady(matchReview(m))?'已确认':'证据待复核'):'待审'}</button>`).join('');
    document.querySelectorAll('[data-select-match]').forEach(b=>b.onclick=()=>{selectedMatch=b.dataset.selectMatch;renderMatch();});
    const m=byMatch.get(selectedMatch);if(!m)return;
    const r=matchReview(m),position=matches.indexOf(m)+1;
    const evidence=roles.map(role=>{const f=byFrame.get(r.evidence[role]);const candidates=frames.filter(x=>x.session_id===m.session_id&&x.sequence>=r.first_sequence&&x.sequence<=r.last_sequence);
      return `<article class="evidence"><h3>${esc(pages[role])} ${f?'#'+f.sequence:''}</h3><img class="preview" data-match-image="${esc(f?.frame_id||'')}" src="${esc(f?.image_url||'')}" alt="${esc(pages[role])}截图" ${f?'':'hidden'}>
      <label class="small">主图<select data-evidence="${role}"><option value="">未选</option>${options(candidates.map(x=>[x.frame_id,`#${x.sequence} ${pages[frameReview(x).page_type||x.page_proposal]||'未知'}`]),r.evidence[role])}</select></label>
      <div class="small">${f?esc(f.sha256.slice(0,16))+'… · '+(frameReview(f).status==='confirmed'?'逐图已确认':'逐图待核对'):'缺少证据'}</div>
      ${f?`<button data-review-evidence="${esc(f.frame_id)}">核对这张图的类别与保留建议</button>`:''}</article>`;}).join('');
    const scoreRows=Object.entries(fields).map(([field,label])=>`<div class="score-row"><strong>${esc(label)}<small class="small proposal-field">${esc(candidateField(m,field))}</small></strong>
      <select aria-label="${esc(label)}评分" data-grade="${field}">${options(Object.entries(grades).filter(([v])=>v!=='stale'||grade(m,r,field)==='stale'),grade(m,r,field))}</select>
      <textarea maxlength="4000" class="text" data-text="${field}" placeholder="${esc(label)}的人工纠错／理由">${esc(r.text_fields[field])}</textarea></div>`).join('');
    const sides=['left','right'].map(side=>`<section><h3>${side==='left'?'画面左侧':'画面右侧'} · ${r.our_side==='unknown'?'我方侧待确认':r.our_side===side?'我方':'对方'}</h3>${r.bp_slots.map((slot,i)=>slot.screen_side===side?slotCard(m,r,slot,i):'').join('')}</section>`).join('');
    const effectiveStatus=r.status==='confirmed'&&!evidenceReady(r)?'unreviewed':r.status;
    const names=r.bp_slots.filter(s=>s.name||s.missing_reason!=='identity_not_reviewed').length;
    $('match-panel').innerHTML=`<div class="match-nav"><button id="previous-match">← 上一局</button><strong>${esc(m.match_id)} · ${position}/${matches.length}</strong><button id="next-match">下一局 →</button><button id="next-unreviewed-match">下一未审局</button><span class="pill">十槽已处理 ${names}/10 · ${esc(effectiveStatus)}</span></div>
      <p class="small">原提案 #${m.first_sequence}–${m.last_sequence}；先核对同局、证据和十槽，再评分。候选点击是人工选择，不会自动确认整局。</p>
      <div class="evidence-grid">${evidence}</div><div class="checks"><label>分组<select id="group-status">${options([['unreviewed','未审'],['confirmed','同一局已确认'],['rejected','排除'],['unable','无法判断']],effectiveStatus)}</select></label>
      <label>模式<select id="match-mode">${options(Object.entries(modes),r.mode)}</select></label>
      <label>我方<select id="our-side">${options([['unknown','未知'],['left','左'],['right','右']],r.our_side)}</select></label>
      <label>胜负<select id="match-result">${options([['','未知'],['win','胜'],['loss','败']],r.result||'')}</select></label>
      <label>BP终态<select id="bp-completion">${options([['unknown','未知'],['complete','十槽完整'],['incomplete','不完整']],r.bp_completion)}</select></label></div>
      <div class="checks"><label>起始序号<input class="text" type="number" id="first-sequence" value="${r.first_sequence}"></label><label>结束序号<input class="text" type="number" id="last-sequence" value="${r.last_sequence}"></label></div>
      <div class="section"><h3>双方十槽：裁剪与名士候选</h3><p class="notice">BP 与对决的角色排序可能不同，请先核对来源格；不会按序号自动拼接。几何分不是概率。换主图后未生成候选的图片可手填，原候选不能冒充新图结果。</p><div class="slot-columns">${sides}</div></div>
      <label class="field">BP补充说明</label><input class="text" id="bp-identity" value="${esc(r.bp_identity)}" placeholder="缺槽、调整补充页等观察">
      <label class="field">备注／无法确认原因</label><textarea id="match-note">${esc(r.note)}</textarea>
      <div class="section"><h3>第二轮：对冻结提案逐字段评分</h3><p class="small">评分针对冻结提案；人工纠错另存。修订事实、来源或候选版本后旧评分过期。</p>${scoreRows}
      <details><summary>查看完整冻结提案</summary><div class="text-output">${esc(candidateText(m))}</div></details>
      <h4>人工核对后的结构化文本</h4><div class="text-output">${esc(text(m,r))}</div></div>`;
    $('previous-match').onclick=()=>moveMatch(-1);$('next-match').onclick=()=>moveMatch(1);$('next-unreviewed-match').onclick=()=>moveMatch(1,true);
    $('match-panel').querySelectorAll('[data-match-image]').forEach(img=>img.onclick=()=>showImage(byFrame.get(img.dataset.matchImage)));
    $('match-panel').querySelectorAll('[data-review-evidence]').forEach(b=>b.onclick=()=>{
      focusedFrame=b.dataset.reviewEvidence;for(const id of ['page-filter','session-filter','frame-status','diagnostic-filter'])$(id).value='all';
      $('frame-search').value='';$('frame-view').value='single';$('tab-frames').onclick();renderFrames();
    });
    $('match-panel').querySelectorAll('[data-crop]').forEach(img=>img.onclick=()=>{const item=byItem.get(img.dataset.crop);showImage(byFrame.get(item.frame_id));});
    $('match-panel').querySelectorAll('[data-evidence]').forEach(s=>s.onchange=()=>updateMatch(m,{evidence:{...r.evidence,[s.dataset.evidence]:s.value||null}}));
    for(const [id,prop,transform] of [['group-status','status',x=>x],['match-mode','mode',x=>x],['our-side','our_side',x=>x],['match-result','result',x=>x||null],['bp-completion','bp_completion',x=>x],['first-sequence','first_sequence',Number],['last-sequence','last_sequence',Number],['bp-identity','bp_identity',x=>x],['match-note','note',x=>x]])
      $(id).onchange=e=>updateMatch(m,{[prop]:transform(e.target.value)});
    $('match-panel').querySelectorAll('[data-text]').forEach(i=>i.onchange=()=>updateMatch(m,{text_fields:{...r.text_fields,[i.dataset.text]:i.value}}));
    $('match-panel').querySelectorAll('[data-candidate]').forEach(b=>b.onclick=()=>selectCandidate(m,Number(b.dataset.candidate),b.dataset.item,b.dataset.character));
    $('match-panel').querySelectorAll('[data-slot-source]').forEach(s=>s.onchange=()=>{const item=byItem.get(s.value);updateSlot(m,Number(s.dataset.slotSource),
      {name:null,character_id:null,identity_source:null,missing_reason:'identity_not_reviewed',source:item?sourceRef(item):null});});
    $('match-panel').querySelectorAll('[data-slot-name]').forEach(i=>i.onchange=()=>{
      const index=Number(i.dataset.slotName),slot=r.bp_slots[index],item=slotItem(m,r,slot,index),name=i.value.trim();
      const frame=byFrame.get(r.evidence.bp||r.evidence.versus);
      updateSlot(m,index,{name:name||null,character_id:null,identity_source:name?'manual':null,
        source:item?sourceRef(item):frame?{frame_id:frame.frame_id,sha256:frame.sha256}:null,missing_reason:name?null:'identity_not_reviewed'});
    });
    $('match-panel').querySelectorAll('[data-slot-reason]').forEach(i=>i.onchange=()=>updateSlot(m,Number(i.dataset.slotReason),{missing_reason:i.value}));
    $('match-panel').querySelectorAll('[data-grade]').forEach(s=>s.onchange=()=>{
      const field=s.dataset.grade,verdict=s.value;
      updateMatch(m,{scores:{...r.scores,[field]:{verdict,binding:binding(m,r,field),candidate_text_sha256:sha256(candidateField(m,field)),at:new Date().toISOString()}}});
    });
    renderStats();
  }
  function exportData() {
    const data=copy(state);data.exported_at=new Date().toISOString();
    data.metrics={classification:classificationReport(),
      confirmed_matches:matches.filter(m=>matchReview(m).status==='confirmed'&&evidenceReady(matchReview(m))).length,
      confirmed_target_matches:matches.filter(m=>matchReview(m).status==='confirmed'&&evidenceReady(matchReview(m))&&matchReview(m).mode==='target').length,
      model_accuracy_scope:'confirmed human page labels; full model excludes training hashes; holdout excludes whole session'};
    data.frame_reviews=frames.map(f=>({frame_id:f.frame_id,session_id:f.session_id,sequence:f.sequence,sha256:f.sha256,
      human:copy(frameReview(f)),mlp_full:f.full_model.page_type,mlp_session_excluded:f.session_excluded_model.page_type,
      scope:f.prediction_scope,training_overlap:f.full_model_training_overlap}));
    data.structured_matches=matches.map(m=>({match_id:m.match_id,session_id:m.session_id,...copy(matchReview(m)),
      confirmation_current:matchReview(m).status==='confirmed'&&evidenceReady(matchReview(m)),
      candidate_text:candidateText(m),human_text:text(m,matchReview(m)),
      evidence_refs:Object.fromEntries(roles.map(role=>{const f=byFrame.get(matchReview(m).evidence[role]);return [role,f?{frame_id:f.frame_id,sha256:f.sha256,sequence:f.sequence}:null];})),
      bp_slot_source:(()=>{const f=byFrame.get(matchReview(m).evidence.bp);return f?{frame_id:f.frame_id,sha256:f.sha256}:null;})()}));
    if(recordPacket){data.record_fingerprint=batch.record_fingerprint;data.assembled_matches=matches.map(recordExport);data.analysis_records=data.assembled_matches.filter(x=>x.analysis_ready).map(x=>x.analysis_record);data.metrics.assembled_review={reviewed:data.assembled_matches.filter(x=>Object.values(x.field_verdicts).every(v=>!['unreviewed','stale'].includes(v))).length,complete:data.assembled_matches.filter(x=>x.complete).length,analysis_ready:data.assembled_matches.filter(x=>x.analysis_ready).length,facts_complete:data.assembled_matches.filter(x=>x.facts_complete).length,manual_results:data.assembled_matches.filter(x=>x.result_provenance==='human_reported').length};}
    return data;
  }
  function exportFile() {
    const data=exportData();
    const blob=new Blob([JSON.stringify(data,null,2)],{type:'application/json;charset=utf-8'}),url=URL.createObjectURL(blob),a=document.createElement('a');
    a.href=url;a.download=`capture-review-${batch.batch_id}-r${state.revision}.json`;document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1500);
  }
  function importFile(file) {
    const reader=new FileReader();reader.onload=()=>{try{const candidate=JSON.parse(String(reader.result));if(!validate(candidate))throw new Error('批次、来源或记录校验失败');
      const migrated=migrate(candidate);
      if(migrated.revision<state.revision)throw new Error('导入版本较旧');state=migrated;persist();renderStats();renderFrames();renderMatch();
      alert('进度已恢复。');}catch(e){alert('导入失败，当前进度未变：'+e.message);}};reader.readAsText(file,'utf-8');
  }
  function init() {
    for(const [value,label] of Object.entries(pages))$('page-filter').insertAdjacentHTML('beforeend',`<option value="${value}">${label}</option>`);
    for(const id of new Set(frames.map(f=>f.session_id)))$('session-filter').insertAdjacentHTML('beforeend',`<option value="${id}">${esc(id.slice(0,8))}</option>`);
    $('fingerprints').textContent=`manifest ${batch.manifest_fingerprint.slice(0,16)}… / assembly ${batch.assembly_fingerprint.slice(0,16)}…`;
    for(const id of ['page-filter','frame-status','session-filter','frame-search','diagnostic-filter','frame-view'])$(id).addEventListener(id==='frame-search'?'input':'change',()=>{shownPage=0;renderFrames();});
    $('tab-frames').onclick=()=>{document.body?.classList.remove('compact-record');$('frames-view').hidden=false;$('matches-view').hidden=true;$('tab-frames').classList.add('selected');$('tab-matches').classList.remove('selected');};
    $('tab-matches').onclick=()=>{$('matches-view').hidden=false;$('frames-view').hidden=true;$('tab-matches').classList.add('selected');$('tab-frames').classList.remove('selected');renderMatch();};
    $('export').onclick=exportFile;$('import').onclick=()=>$('file').click();$('file').onchange=e=>{if(e.target.files[0])importFile(e.target.files[0]);e.target.value='';};
    $('reset').onclick=()=>{if(confirm('恢复到随页初始判卷？后续本地修改会清空，已导出 JSON 不受影响。')){state=packet.initial_review?migrate(packet.initial_review):fresh();persist();renderStats();renderFrames();renderMatch();}};
    $('close-modal').onclick=()=>$('modal').hidden=true;$('modal').onclick=e=>{if(e.target===$('modal'))$('modal').hidden=true;};
    document.addEventListener('keydown',keyboard);
    $('load-warning').textContent=loadWarning;
    if(packet.initial_review)$('migration-status').textContent=`已携带原判卷 r${packet.initial_review.revision}；当前载入 r${state.revision}。原始 JSON 保留，迁移不增加人工确认。`;
    persist();
    renderStats();renderFrames();renderMatch();
    if(recordPacket)$('tab-matches').onclick();
  }
  init();
})();
