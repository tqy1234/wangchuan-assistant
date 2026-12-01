/* Offline capture grading. Frozen predictions never become human truth implicitly. */
(function () {
  'use strict';
  const packet = JSON.parse(document.getElementById('capture-review-data').textContent);
  const {batch, frames, matches} = packet;
  const byFrame = new Map(frames.map(f => [f.frame_id, f]));
  const byMatch = new Map(matches.map(m => [m.match_id, m]));
  const $ = id => document.getElementById(id);
  const copy = value => JSON.parse(JSON.stringify(value));
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const pages = {bp:'BP', versus:'对决', battle:'战斗', result:'结果', other:'其他', unknown:'未知'};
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
  const key = 'wangchuan.capture-review.' + batch.batch_id + '.' + batch.assembly_fingerprint;
  const fresh = () => ({kind:'capture-review',schema_version:1,batch_id:batch.batch_id,
    manifest_fingerprint:batch.manifest_fingerprint,assembly_fingerprint:batch.assembly_fingerprint,
    revision:0,frames:{},matches:{},history:[]});
  const blankFrame = () => ({status:'unreviewed',page_type:null,mode:null,should_capture:null,note:''});
  const blankSlots = hasBp => ['left','right'].flatMap(side=>Array.from({length:5},(_,i)=>({screen_side:side,slot_index:i+1,name:null,missing_reason:hasBp?'identity_not_reviewed':'not_captured'})));
  const blankMatch = m => ({status:'unreviewed',mode:'unknown',our_side:'unknown',result:null,
    first_sequence:m.first_sequence,last_sequence:m.last_sequence,bp_completion:'unknown',bp_identity:'',
    bp_slots:blankSlots(Boolean(m.evidence?.bp)),
    evidence:Object.fromEntries(roles.map(role => [role,m.evidence?.[role]?.frame_id || null])),
    text_fields:Object.fromEntries(Object.keys(fields).map(field => [field,''])),scores:{},note:''});
  let state;
  try { const saved = JSON.parse(localStorage.getItem(key) || 'null'); state = validate(saved) ? saved : fresh(); }
  catch { state = fresh(); }
  let selectedMatch = matches[0]?.match_id || null, shownPage = 0;
  const frameReview = f => state.frames[f.frame_id] || blankFrame();
  const matchReview = m => state.matches[m.match_id] || blankMatch(m);
  function validate(v) {
    if (!v || v.kind !== 'capture-review' || v.schema_version !== 1 || v.batch_id !== batch.batch_id ||
      v.manifest_fingerprint !== batch.manifest_fingerprint || v.assembly_fingerprint !== batch.assembly_fingerprint ||
      !Number.isSafeInteger(v.revision) || v.revision < 0 || !v.frames || Array.isArray(v.frames) ||
      !v.matches || Array.isArray(v.matches) || !Array.isArray(v.history) || v.history.length > 100000) return false;
    for (const [id,r] of Object.entries(v.frames)) {
      if (!byFrame.has(id) || !r || !['unreviewed','confirmed','unable'].includes(r.status) ||
        (r.page_type !== null && !Object.hasOwn(pages,r.page_type)) ||
        (r.mode !== null && !Object.hasOwn(modes,r.mode)) ||
        (r.should_capture !== null && !['yes','no','review'].includes(r.should_capture)) ||
        typeof r.note !== 'string' || r.note.length > 4000) return false;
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
      for (const field of Object.keys(fields)) if (typeof r.text_fields[field] !== 'string' || r.text_fields[field].length > 4000) return false;
      for (const [field,score] of Object.entries(r.scores))
        if (!Object.hasOwn(fields,field) || !score || !Object.hasOwn(grades,score.verdict) || typeof score.binding !== 'string') return false;
    }
    const confirmed=Object.entries(v.matches).filter(([,r])=>r.status==='confirmed');
    for (let i=0;i<confirmed.length;i++) for(let j=i+1;j<confirmed.length;j++) {
      const [aId,a]=confirmed[i],[bId,b]=confirmed[j];
      if (byMatch.get(aId).session_id===byMatch.get(bId).session_id && a.first_sequence<=b.last_sequence && b.first_sequence<=a.last_sequence)return false;
    }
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
    if (confirm) {
      after.page_type ||= f.page_proposal || f.full_model.page_type;
      after.mode ||= f.mode_proposal || 'unknown';
      after.should_capture ||= f.should_capture || 'review';
      // Page classification is independently scoreable even when mode or capture policy remains unresolved.
      after.status = after.page_type === 'unknown' ? 'unable' : 'confirmed';
    } else after.status='unreviewed';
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
    return sha256(JSON.stringify([batch.assembly_fingerprint,m.match_id,r.status,r.mode,r.our_side,r.result,
      r.bp_completion,r.bp_identity,r.bp_slots,r.first_sequence,r.last_sequence,field,r.text_fields[field],evidence,memberReviews]));
  }
  function grade(m,r,field) {
    const record=r.scores[field];
    return !record?'unreviewed':record.binding===binding(m,r,field)?record.verdict:'stale';
  }
  function renderStats() {
    const reviewed=frames.filter(f=>frameReview(f).status!=='unreviewed');
    const usable=reviewed.filter(f=>frameReview(f).status==='confirmed');
    const outOfTraining=usable.filter(f=>!f.full_model_training_overlap);
    const holdout=usable.filter(f=>f.prediction_scope==='whole_session_holdout');
    const countCorrect=(items,model)=>items.filter(f=>f[model].page_type===frameReview(f).page_type).length;
    const confirmed=matches.filter(m=>matchReview(m).status==='confirmed'&&evidenceReady(matchReview(m)));
    const scores=confirmed.flatMap(m=>Object.keys(fields).map(field=>grade(m,matchReview(m),field)));
    $('frame-stats').innerHTML=[stat('已判帧',reviewed.length+'/'+frames.length),
      stat('有明确真值',usable.length),stat('全量模型未训练帧',countCorrect(outOfTraining,'full_model')+'/'+outOfTraining.length),
      stat('整会话留出',countCorrect(holdout,'session_excluded_model')+'/'+holdout.length),
      stat('确认的候选局',confirmed.length+'/'+matches.length)].join('');
    $('match-stats').innerHTML=[stat('确认局',confirmed.length+'/'+matches.length),
      stat('目标模式已确认',confirmed.filter(m=>matchReview(m).mode==='target').length),
      stat('文本评分',scores.filter(x=>['correct','wrong','missing','unsupported'].includes(x)).length+'/'+(confirmed.length*Object.keys(fields).length)),
      stat('正确/错误',scores.filter(x=>x==='correct').length+'/'+scores.filter(x=>x==='wrong').length),
      stat('缺失/无证据',scores.filter(x=>x==='missing').length+'/'+scores.filter(x=>x==='unsupported').length)].join('');
    const labels=['bp','versus','battle','result','other','unknown'];
    const matrix=(items,modelKey,title)=>{const rows=labels.map(truth=>{const cells=labels.map(pred=>{const n=items.filter(f=>frameReview(f).page_type===truth&&f[modelKey].page_type===pred).length;return `<td>${n||'·'}</td>`;}).join('');return `<tr><th>${pages[truth]}</th>${cells}</tr>`;}).join('');return `<h4>${title}（${items.length} 张已确认）</h4><table><thead><tr><th>人工真值 ↓ / 模型 →</th>${labels.map(x=>`<th>${pages[x]}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table>`;};
    $('confusion').innerHTML=matrix(outOfTraining,'full_model','全量草稿 MLP，排除训练哈希')+matrix(holdout,'session_excluded_model','整会话留出 MLP');
    $('caption').textContent=`${batch.batch_id} · ${frames.length} 张 · ${matches.length} 个候选局 · 版本 ${state.revision}`;
  }
  function frameCard(f) {
    const r=frameReview(f),full=f.full_model,held=f.session_excluded_model;
    return `<article class="frame-card ${r.status!=='unreviewed'?'reviewed':''}">
      <img class="preview" loading="lazy" data-image="${esc(f.frame_id)}" src="${esc(f.image_url)}" alt="截图 ${esc(f.sequence)}">
      <div class="frame-head"><strong>${esc(f.session_id.slice(0,8))} · #${f.sequence}</strong><span class="pill ${r.status==='confirmed'?'green':r.status==='unable'?'warn':''}">${r.status==='confirmed'?'已确认':r.status==='unable'?'无法确认':'未审'}</span></div>
      <div class="frame-meta">MLP ${esc(pages[full.page_type])} ${(full.max_softmax??0).toFixed(3)}；整会话留出 ${esc(pages[held.page_type])} ${(held.max_softmax??0).toFixed(3)}<br>助手 ${esc(pages[f.page_proposal])} / ${esc(modes[f.mode_proposal])}；采集器 ${esc(f.collector_page_hint||'unknown')}；${f.match_id?esc(f.match_id):'未分组'}</div>
      <div class="row"><select data-frame="${esc(f.frame_id)}" data-field="page_type">${options([['','沿用助手提案'],...Object.entries(pages)],r.page_type)}</select>
      <select data-frame="${esc(f.frame_id)}" data-field="mode">${options([['','沿用助手提案'],...Object.entries(modes)],r.mode)}</select></div>
      <div class="row"><select data-frame="${esc(f.frame_id)}" data-field="should_capture">${options([['','沿用助手提案'],['yes','应采集'],['no','不应采集'],['review','无法判断']],r.should_capture)}</select>
      <button data-confirm-frame="${esc(f.frame_id)}">确认本图</button></div>
      <div class="scorebar">top1=${esc(full.top1)}；训练内=${f.full_model_training_overlap?'是':'否'}；${esc(f.prediction_scope)}；SHA ${esc(f.sha256.slice(0,12))}…</div></article>`;
  }
  function renderFrames() {
    const filter=$('page-filter').value,session=$('session-filter').value,status=$('frame-status').value,search=$('frame-search').value.trim().toLowerCase();
    const visible=frames.filter(f=>{const r=frameReview(f),page=r.page_type||f.page_proposal;
      return (filter==='all'||page===filter)&&(session==='all'||f.session_id===session)&&
        (status==='all'||status==='reviewed'&&r.status!=='unreviewed'||status===r.status)&&
        (!search||`${f.frame_id} ${f.sequence} ${f.session_id} ${page}`.toLowerCase().includes(search));});
    const totalPages=Math.max(1,Math.ceil(visible.length/48));shownPage=Math.min(shownPage,totalPages-1);
    $('frame-count').textContent=`显示 ${visible.length}/${frames.length} · 第 ${shownPage+1}/${totalPages} 页`;
    $('frame-grid').innerHTML=visible.slice(shownPage*48,shownPage*48+48).map(frameCard).join('');
    document.querySelectorAll('[data-frame]').forEach(select=>select.addEventListener('change',()=>{
      const f=byFrame.get(select.dataset.frame);updateFrame(f,{[select.dataset.field]:select.value||null});
    }));
    document.querySelectorAll('[data-confirm-frame]').forEach(button=>button.addEventListener('click',()=>updateFrame(byFrame.get(button.dataset.confirmFrame),{},true)));
    document.querySelectorAll('#frame-grid [data-image]').forEach(img=>img.addEventListener('click',()=>showImage(byFrame.get(img.dataset.image))));
    const navigation=$('frame-pagination');navigation.innerHTML=`<button id="previous-page" ${shownPage===0?'disabled':''}>上一页</button><span>${shownPage+1} / ${totalPages}</span><button id="next-page" ${shownPage===totalPages-1?'disabled':''}>下一页</button>`;
    $('previous-page').onclick=()=>{shownPage--;renderFrames();};$('next-page').onclick=()=>{shownPage++;renderFrames();};
  }
  function showImage(f) {if(!f)return;$('modal-image').src=f.image_url;$('modal-caption').textContent=`${f.session_id} · #${f.sequence} · ${f.frame_id} · SHA256 ${f.sha256}`;$('modal').hidden=false;}
  function text(m,r) {
    const ref=role=>{const f=byFrame.get(r.evidence[role]);return f?`#${f.sequence} [${f.frame_id}] SHA256 ${f.sha256}`:'未取得证据';};
    const slots=side=>r.bp_slots.filter(slot=>slot.screen_side===side).map(slot=>`${slot.slot_index}:${slot.name||'null('+slot.missing_reason+')'}`).join('，');
    return `候选局 ${m.match_id}\n会话 ${m.session_id} · 序号 ${r.first_sequence}–${r.last_sequence} · 分组 ${r.status}\n模式 ${r.mode} · 我方 ${r.our_side}\nBP ${ref('bp')} · 终态 ${r.bp_completion}\n左侧 ${slots('left')}\n右侧 ${slots('right')}\n对决 ${ref('versus')}\n战斗 ${ref('battle')}\n结果 ${ref('result')} · ${r.result||'null（未确认）'}\n字段文本：${Object.entries(fields).map(([key,label])=>`${label}=${r.text_fields[key]||'null'}`).join('；')}`;
  }
  function candidateField(m,field) {
    const role=field==='mode'?null:field;
    const evidence=role?m.evidence?.[role]:null;
    const location=evidence?`#${evidence.sequence} [${evidence.frame_id}] SHA256 ${evidence.sha256}`:'缺少证据';
    if(field==='mode')return `模式提案：${m.mode_proposal||'unknown'}；来源为候选时间线，未经人工确认`;
    if(field==='bp')return `BP：${location}；终态提案 ${m.bp_completion_proposal||'unknown'}；双侧角色均未自动确认`;
    if(field==='result')return `结果：${location}；胜负提案 ${m.result_proposal||'unknown'}（未确认）`;
    return `${pages[field]}：${location}；内容未自动提取`;
  }
  function candidateText(m) {return `候选局 ${m.match_id} · 会话 ${m.session_id} · 原候选区间 #${m.first_sequence}–${m.last_sequence}\n${Object.keys(fields).map(field=>candidateField(m,field)).join('\n')}`;}
  function classificationReport() {
    const reviewed=frames.filter(f=>frameReview(f).status!=='unreviewed');
    const scoreable=reviewed.filter(f=>frameReview(f).status==='confirmed');
    const result={frames:frames.length,reviewed:reviewed.length,page_truth:scoreable.length,
      mode_known:reviewed.filter(f=>frameReview(f).mode!=='unknown').length,
      capture_known:reviewed.filter(f=>['yes','no'].includes(frameReview(f).should_capture)).length,
      source:'explicit_human_review',models:{}};
    for (const [key,subset] of [['full_model_untrained_hash',scoreable.filter(f=>!f.full_model_training_overlap)],
      ['whole_session_holdout',scoreable.filter(f=>f.prediction_scope==='whole_session_holdout')]]) {
      const field=key==='whole_session_holdout'?'session_excluded_model':'full_model';
      const confusion={};let correct=0;
      for (const f of subset) {
        const truth=frameReview(f).page_type,prediction=f[field].page_type;
        confusion[truth] ||= {};confusion[truth][prediction]=(confusion[truth][prediction]||0)+1;
        if (truth===prediction) correct++;
      }
      result.models[key]={denominator:subset.length,correct,accuracy:subset.length?correct/subset.length:null,confusion};
    }
    const capture=reviewed.filter(f=>['yes','no'].includes(frameReview(f).should_capture));
    result.capture_proposal={denominator:capture.length,correct:capture.filter(f=>f.should_capture===frameReview(f).should_capture).length,
      abstained:capture.filter(f=>f.should_capture==='review').length};
    result.sessions=Object.fromEntries([...new Set(frames.map(f=>f.session_id))].map(sid=>{
      const samples=scoreable.filter(f=>f.session_id===sid);
      const held=samples.filter(f=>f.prediction_scope==='whole_session_holdout');
      const full=samples.filter(f=>!f.full_model_training_overlap);
      return [sid,{frames:frames.filter(f=>f.session_id===sid).length,human_page_truth:samples.length,
        full_untrained:{correct:full.filter(f=>f.full_model.page_type===frameReview(f).page_type).length,denominator:full.length},
        whole_session_holdout:{correct:held.filter(f=>f.session_excluded_model.page_type===frameReview(f).page_type).length,denominator:held.length}}];
    }));
    return result;
  }
  function renderMatch() {
    $('match-list').innerHTML=matches.map(m=>`<button data-select-match="${esc(m.match_id)}" class="${selectedMatch===m.match_id?'selected':''}">${esc(m.match_id)} · ${matchReview(m).status==='confirmed'?(evidenceReady(matchReview(m))?'已确认':'证据待复核'):'待审'}</button>`).join('');
    document.querySelectorAll('[data-select-match]').forEach(b=>b.onclick=()=>{selectedMatch=b.dataset.selectMatch;renderMatch();});
    const m=byMatch.get(selectedMatch);if(!m)return;
    const r=matchReview(m);
    const evidence=roles.map(role=>{const f=byFrame.get(r.evidence[role]);const candidates=frames.filter(x=>x.session_id===m.session_id&&x.sequence>=r.first_sequence&&x.sequence<=r.last_sequence);
      return `<article class="evidence"><h3>${esc(pages[role])}</h3><img class="preview" data-match-image="${esc(f?.frame_id||'')}" src="${esc(f?.image_url||'')}" alt="${esc(pages[role])}截图" ${f?'':'hidden'}>
      <select data-evidence="${role}"><option value="">未选</option>${options(candidates.map(x=>[x.frame_id,`#${x.sequence} ${pages[x.page_proposal]||x.page_proposal}`]),r.evidence[role])}</select>
      <div class="small">${f?esc(f.sha256.slice(0,16))+'…':'缺少证据'}</div></article>`;}).join('');
    const scoreRows=Object.entries(fields).map(([field,label])=>`<div class="score-row"><strong>${esc(label)}<small class="small" style="display:block;font-weight:400">${esc(candidateField(m,field))}</small></strong>
      <select data-grade="${field}">${options(Object.entries(grades).filter(([v])=>v!=='stale'||grade(m,r,field)==='stale'),grade(m,r,field))}</select>
      <input class="text" data-text="${field}" value="${esc(r.text_fields[field])}" placeholder="${esc(label)}的人工纠错／理由"></div>`).join('');
    const slotRows=r.bp_slots.map((slot,i)=>`<div class="score-row"><strong>${slot.screen_side==='left'?'左':'右'} ${slot.slot_index}</strong>
      <input class="text" data-slot-name="${i}" value="${esc(slot.name||'')}" placeholder="姓名，未知留空">
      <select data-slot-reason="${i}" ${slot.name?'disabled':''}>${options(Object.entries(missingReasons),slot.missing_reason||'identity_not_reviewed')}</select></div>`).join('');
    const effectiveStatus=r.status==='confirmed'&&!evidenceReady(r)?'unreviewed':r.status;
    $('match-panel').innerHTML=`<h2>${esc(m.match_id)} <span class="pill ${effectiveStatus==='confirmed'?'green':'warn'}">${effectiveStatus==='unreviewed'&&r.status==='confirmed'?'证据变化，待重新确认':esc(effectiveStatus)}</span></h2>
      <p class="small">原提案 #${m.first_sequence}–${m.last_sequence}；所有字段仍需人工核对。</p>
      <div class="evidence-grid">${evidence}</div><div class="checks"><label>分组<select id="group-status">${options([['unreviewed','未审'],['confirmed','同一局已确认'],['rejected','排除'],['unable','无法判断']],effectiveStatus)}</select></label>
      <label>模式<select id="match-mode">${options(Object.entries(modes),r.mode)}</select></label>
      <label>我方<select id="our-side">${options([['unknown','未知'],['left','左'],['right','右']],r.our_side)}</select></label>
      <label>胜负<select id="match-result">${options([['','未知'],['win','胜'],['loss','败']],r.result||'')}</select></label>
      <label>BP终态<select id="bp-completion">${options([['unknown','未知'],['complete','十槽完整'],['incomplete','不完整']],r.bp_completion)}</select></label></div>
      <div class="checks"><label>起始序号<input class="text" type="number" id="first-sequence" value="${r.first_sequence}"></label><label>结束序号<input class="text" type="number" id="last-sequence" value="${r.last_sequence}"></label></div>
      <div class="section"><h3>BP 双方十槽（每格保留姓名或缺失原因）</h3><p class="small">姓名来自选中的 BP 原图；仍未审阅的槽位保持“未核对”。</p>${slotRows}</div>
      <label class="field">BP补充说明</label><input class="text" id="bp-identity" value="${esc(r.bp_identity)}" placeholder="无法归入单个槽位的观察">
      <label class="field">备注／无法确认原因</label><textarea id="match-note">${esc(r.note)}</textarea>
      <div class="section"><h3>第二轮：对冻结的助手文本逐字段评分</h3><p class="small">评分针对下方冻结提案；右侧输入记录人工纠错。修订第一轮事实后，旧评分自动过期。</p>${scoreRows}
      <h4>助手原始文本（不随评卷改变）</h4><div class="text-output">${esc(candidateText(m))}</div>
      <h4>人工核对后的结构化文本</h4><div class="text-output">${esc(text(m,r))}</div></div>`;
    $('match-panel').querySelectorAll('[data-match-image]').forEach(img=>img.onclick=()=>showImage(byFrame.get(img.dataset.matchImage)));
    $('match-panel').querySelectorAll('[data-evidence]').forEach(s=>s.onchange=()=>updateMatch(m,{evidence:{...r.evidence,[s.dataset.evidence]:s.value||null}}));
    for(const [id,prop,transform] of [['group-status','status',x=>x],['match-mode','mode',x=>x],['our-side','our_side',x=>x],['match-result','result',x=>x||null],['bp-completion','bp_completion',x=>x],['first-sequence','first_sequence',Number],['last-sequence','last_sequence',Number],['bp-identity','bp_identity',x=>x],['match-note','note',x=>x]])
      $(id).onchange=e=>updateMatch(m,{[prop]:transform(e.target.value)});
    $('match-panel').querySelectorAll('[data-text]').forEach(i=>i.onchange=()=>updateMatch(m,{text_fields:{...r.text_fields,[i.dataset.text]:i.value}}));
    $('match-panel').querySelectorAll('[data-slot-name]').forEach(i=>i.onchange=()=>{
      const slots=copy(r.bp_slots),index=Number(i.dataset.slotName),name=i.value.trim();slots[index]={...slots[index],name:name||null,missing_reason:name?null:'identity_not_reviewed'};
      updateMatch(m,{bp_slots:slots});
    });
    $('match-panel').querySelectorAll('[data-slot-reason]').forEach(i=>i.onchange=()=>{
      const slots=copy(r.bp_slots),index=Number(i.dataset.slotReason);slots[index].missing_reason=i.value;
      updateMatch(m,{bp_slots:slots});
    });
    $('match-panel').querySelectorAll('[data-grade]').forEach(s=>s.onchange=()=>{
      const field=s.dataset.grade,verdict=s.value;
      updateMatch(m,{scores:{...r.scores,[field]:{verdict,binding:binding(m,r,field),at:new Date().toISOString()}}});
    });
    renderStats();
  }
  function exportFile() {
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
    const blob=new Blob([JSON.stringify(data,null,2)],{type:'application/json;charset=utf-8'}),url=URL.createObjectURL(blob),a=document.createElement('a');
    a.href=url;a.download=`capture-review-${batch.batch_id}-r${state.revision}.json`;document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1500);
  }
  function importFile(file) {
    const reader=new FileReader();reader.onload=()=>{try{const candidate=JSON.parse(String(reader.result));if(!validate(candidate))throw new Error('批次、来源或记录校验失败');
      if(candidate.revision<state.revision)throw new Error('导入版本较旧');state=candidate;persist();renderStats();renderFrames();renderMatch();
      alert('进度已恢复。');}catch(e){alert('导入失败，当前进度未变：'+e.message);}};reader.readAsText(file,'utf-8');
  }
  function init() {
    for(const [value,label] of Object.entries(pages))$('page-filter').insertAdjacentHTML('beforeend',`<option value="${value}">${label}</option>`);
    for(const id of new Set(frames.map(f=>f.session_id)))$('session-filter').insertAdjacentHTML('beforeend',`<option value="${id}">${esc(id.slice(0,8))}</option>`);
    $('fingerprints').textContent=`manifest ${batch.manifest_fingerprint.slice(0,16)}… / assembly ${batch.assembly_fingerprint.slice(0,16)}…`;
    for(const id of ['page-filter','frame-status','session-filter','frame-search'])$(id).addEventListener(id==='frame-search'?'input':'change',()=>{shownPage=0;renderFrames();});
    $('tab-frames').onclick=()=>{$('frames-view').hidden=false;$('matches-view').hidden=true;$('tab-frames').classList.add('selected');$('tab-matches').classList.remove('selected');};
    $('tab-matches').onclick=()=>{$('matches-view').hidden=false;$('frames-view').hidden=true;$('tab-matches').classList.add('selected');$('tab-frames').classList.remove('selected');renderMatch();};
    $('export').onclick=exportFile;$('import').onclick=()=>$('file').click();$('file').onchange=e=>{if(e.target.files[0])importFile(e.target.files[0]);e.target.value='';};
    $('reset').onclick=()=>{if(confirm('清空当前浏览器进度？已导出 JSON 不受影响。')){state=fresh();try{localStorage.removeItem(key);}catch{}$('save-warning').textContent='';renderStats();renderFrames();renderMatch();}};
    $('close-modal').onclick=()=>$('modal').hidden=true;$('modal').onclick=e=>{if(e.target===$('modal'))$('modal').hidden=true;};
    renderStats();renderFrames();renderMatch();
  }
  init();
})();
