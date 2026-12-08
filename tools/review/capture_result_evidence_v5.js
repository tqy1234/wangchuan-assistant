  /* v5 (G26): frozen result evidence and OCR player names are proposals. Adopting one is an explicit human save;
     conflicts are shown, never resolved automatically. The storage key is unchanged. */
  const resultEvidence=packet.result_evidence||null;
  const evidenceByMatch=new Map((resultEvidence?.proposals||[]).map(p=>[p.match_id,p]));
  const evidenceLevels={settlement_banner:'结算横幅',settlement_banner_reference:'结算横幅（参考帧）',history_row:'历史战绩行',
    settlement_tone:'结算底色候选',score_delta:'积分变化',human_reported:'人工补录'};
  const strongEvidence=new Set(['settlement_banner','settlement_banner_reference']);
  const resultLabels={win:'胜',loss:'负'};
  const playerSides=['left','right'];
  function forfeitHints(m){return (resultEvidence?.uncaptured_rows||[]).filter(row=>row.hint?.match_ids?.includes(m.match_id));}
  function evidenceSource(entry){
    return {frame_id:entry.frame_id,sha256:entry.sha256,evidence_level:entry.level,bbox_px:copy(entry.bbox_px),
      ...(Number.isInteger(entry.row_index)?{row_index:entry.row_index}:{}),result_evidence_fingerprint:resultEvidence.fingerprint};
  }
  function evidenceListed(m,source,value){
    return Boolean(evidenceByMatch.get(m.match_id)?.evidence.some(e=>e.frame_id===source.frame_id&&e.sha256===source.sha256&&
      e.level===source.evidence_level&&e.result===value&&(e.row_index??null)===(source.row_index??null)));
  }
  function resultEvidenceStatus(m,r){
    const known=confirmedRecordField(m,r,'result'),results=[...new Set((evidenceByMatch.get(m.match_id)?.evidence||[]).map(e=>e.result))];
    const adopted=Boolean(known?.source?.result_evidence_fingerprint);
    if(!results.length)return {status:'no_evidence',results,adopted};
    if(results.length>1)return {status:'conflict',results,adopted};
    if(!known?.value)return {status:'pending',results,adopted};
    return {status:known.value===results[0]?'agrees':'disagrees',results,adopted};
  }
  const v4ValidateRecordValue=validateRecordValue;
  validateRecordValue=function(key,value,m,r){
    const source=key==='result'?value?.source:null;
    if(!source?.evidence_level)return v4ValidateRecordValue(key,value,m,r);
    const f=byFrame.get(source.frame_id);
    if(!Object.hasOwn(evidenceLevels,source.evidence_level)||typeof source.result_evidence_fingerprint!=='string'||
      !f||f.sha256!==source.sha256||value.origin!=='image_review'||!['win','loss'].includes(value.value))return false;
    if(source.evidence_level==='history_row'&&!Number.isInteger(source.row_index))return false;
    // While the page carries the same frozen evidence, an adopted entry must still be listed for this match.
    if(resultEvidence&&source.result_evidence_fingerprint===resultEvidence.fingerprint&&!evidenceListed(m,source,value.value))return false;
    const inRange=f.session_id===m.session_id&&[[m.first_sequence,m.last_sequence],[r.first_sequence,r.last_sequence]].some(([a,b])=>a<=f.sequence&&f.sequence<=b);
    if(inRange)return v4ValidateRecordValue(key,value,m,r);
    if(source.evidence_level!=='history_row')return false;
    // History snapshots are taken after the match, so they are checked against the frozen alignment, not the match range.
    return v4ValidateRecordValue(key,{...value,source:null,origin:'human_reported'},m,r);
  };
  function validPlayer(p){
    return Boolean(p&&typeof p.name==='string'&&p.name.trim()&&p.name.length<=40&&
      (p.server===null||typeof p.server==='string'&&p.server.length<=40)&&['ocr_confirmed','manual'].includes(p.origin)&&
      (p.ocr_text===null||typeof p.ocr_text==='string'&&p.ocr_text.length<=100)&&p.confirmed_by==='human_reviewer'&&
      typeof p.confirmed_at==='string'&&Number.isFinite(Date.parse(p.confirmed_at))&&
      (p.result_evidence_fingerprint===undefined||typeof p.result_evidence_fingerprint==='string'));
  }
  const v4ValidateRecordState=validateRecordState;
  validateRecordState=function(v){
    if(!v4ValidateRecordState(v))return false;
    for(const r of Object.values(v.matches)){
      const players=r.record_review?.players;if(players===undefined)continue;
      if(!players||typeof players!=='object'||Array.isArray(players)||Object.keys(players).some(k=>!playerSides.includes(k))||
        Object.values(players).some(p=>!validPlayer(p)))return false;
    }
    return true;
  };
  // The base loader ran before this layer replaced the validators; retry so adopted history-row sources survive reloads.
  if(loadWarning&&recordPacket){
    try{
      const saved=JSON.parse(localStorage.getItem(key)||'null');
      const seed=packet.initial_review?migrate(packet.initial_review):fresh();
      const restored=saved&&validate(saved)?migrate(saved):null;
      state=restored&&restored.revision>=seed.revision?restored:seed;
      loadWarning=saved&&!validate(saved)?'本地记录校验失败，已加载随页冻结的判卷；请保留原导出核对。':'';
    }catch(e){/* keep the base loader's outcome and warning */}
  }
  function adoptResultEvidence(m,index){
    const proposal=evidenceByMatch.get(m.match_id),entry=proposal?.evidence[index];if(!entry)return false;
    if(new Set(proposal.evidence.map(e=>e.result)).size>1){alert('本局证据互相矛盾，不能一键采用。请看原图后用“保存胜负”人工录入。');return false;}
    const level=evidenceLevels[entry.level]||entry.level,known=confirmedRecordField(m,matchReview(m),'result');
    if(!strongEvidence.has(entry.level)&&!confirm(`${level}不是结算横幅，请先看裁图或原图。确认本局为“${resultLabels[entry.result]}”？`))return false;
    if(known?.value&&known.value!==entry.result&&!confirm(`已确认的胜负是“${resultLabels[known.value]}”，证据为“${resultLabels[entry.result]}”。确定改为证据结果？`))return false;
    const f=byFrame.get(entry.frame_id),note=`采用${level} #${f?.sequence??'?'}${entry.level==='history_row'?` 第${entry.row_index+1}行`:''}`;
    const before=state.revision;saveManualResult(m,entry.result,evidenceSource(entry),note);return state.revision!==before;
  }
  function evidenceDetail(e){
    if(e.level==='history_row'){
      const a=e.alignment||{},name=a.name===true?'对手名一致':a.name===false?'对手名不一致':'对手名未读到';
      return `第 ${e.row_index+1} 行 · ${esc(e.time_text||'')} · ${name} · 阵容 top-3 ${esc(a.lineup_top3??'?')}/5 · 时间${a.time?'吻合':'不吻合'}${a.ambiguous?' · 有相近候选':''}`;
    }
    if(e.level==='settlement_tone')return `横幅未匹配，按两侧底色判断（红度 ${esc(e.redness??'?')}）`;
    return `横幅相似度 胜 ${esc(e.banner_win??'?')} / 负 ${esc(e.banner_loss??'?')}${e.level==='settlement_banner_reference'?' · 该帧本身是参考样本':''}`;
  }
  function resultEvidencePanel(m,r){
    if(!resultEvidence)return '';
    const proposal=evidenceByMatch.get(m.match_id),known=confirmedRecordField(m,r,'result'),state5=resultEvidenceStatus(m,r);
    const adopted=known?.source?.result_evidence_fingerprint?known.source:null;
    const items=(proposal?.evidence||[]).map((e,i)=>{
      const f=byFrame.get(e.frame_id),used=adopted&&adopted.frame_id===e.frame_id&&(adopted.row_index??null)===(e.row_index??null)&&known.value===e.result;
      return `<div class="result-evidence-item">${e.crop_url?`<img src="${esc(e.crop_url)}" alt="证据裁图" data-evidence-frame="${esc(e.frame_id)}" title="点击查看原图">`:''}
        <div><b>${resultLabels[e.result]}</b> <span class="pill ${strongEvidence.has(e.level)?'green':'warn'}">${esc(evidenceLevels[e.level]||e.level)}</span>
        <button class="link" data-evidence-frame="${esc(e.frame_id)}">#${esc(f?.sequence??'?')}</button><br><span class="small">${evidenceDetail(e)}</span></div>
        <button data-adopt-evidence="${i}" ${used||state5.status==='conflict'?'disabled':''}>${used?'已采用':'采用'}</button></div>`;
    }).join('');
    const warn=state5.status==='conflict'?'<p class="result-evidence-warn">⚠ 本局证据互相矛盾，未自动采用，请看原图人工判断。</p>':
      state5.status==='disagrees'?`<p class="result-evidence-warn">⚠ 证据为“${resultLabels[state5.results[0]]}”，与已确认的“${resultLabels[known.value]}”不一致，未自动覆盖。</p>`:'';
    const hints=forfeitHints(m).map(row=>`<p class="small">提示：历史战绩里有一行“${esc(row.interval?.text||'')} · ${resultLabels[row.result]||'?'}”落在本局时间内但没对上，可能是对手在 BP 阶段退出的那一局（不计为本局胜负）。</p>`).join('');
    return `<section class="result-evidence"><header><b>胜负证据</b><span class="small">冻结 ${esc(resultEvidence.fingerprint.slice(0,12))} · 只作提案，点“采用”才保存</span></header>
      ${items||'<p class="small">暂无胜负证据：没有结算帧，也没有能对上的历史战绩行。</p>'}${warn}${hints}</section>`;
  }
  function playerCandidate(m,side){return resultEvidence?.players?.[m.match_id]?.[side]||null;}
  const playerPageLabels={bp:'BP 页',battle:'战斗页',versus:'对决页'};
  function playerCandidateSources(c){
    if(!c)return '';
    const variants=[c,...(c.alternatives||[])];
    const sources=variants.flatMap(v=>v.sources||[]);
    if(!sources.length)return `<span class="small">${c.page_type?`来源：${esc(playerPageLabels[c.page_type]||c.page_type)} · `:''}旧证据包未记录逐帧来源</span>`;
    const pages=[...new Set(sources.map(s=>playerPageLabels[s.page_type]||s.page_type))].map(esc).join('、');
    const readings=variants.map((v,i)=>`<div><b>${i?'其他读法':'当前候选'}：${esc(v.name)}${v.server?`（${esc(v.server)}）`:''}</b> · ${esc(v.votes)} 帧
      ${(v.sources||[]).map(s=>`<div><button class="link" data-evidence-frame="${esc(s.frame_id)}">${esc(playerPageLabels[s.page_type]||s.page_type)} #${esc(s.sequence)}</button>
      <span class="small">${esc(s.ocr_text||'')}</span></div>`).join('')}</div>`).join('');
    return `<details class="player-sources"><summary>来源：${pages} · ${sources.length} 帧${variants.length>1?' · 存在不同读法，请看图核对':''}</summary>${readings}</details>`;
  }
  function playersPanel(m,r){
    const saved=recordReview(r).players||{};
    const row=side=>{
      const c=playerCandidate(m,side),s=saved[side],role=r.our_side==='unknown'?(side==='left'?'画面左侧':'画面右侧'):r.our_side===side?'我方':'对方';
      const status=s?(s.origin==='manual'?'已确认（人工修改）':'已确认'):c?`识别候选 · ${esc(c.votes)}/${esc(c.frames)} 帧一致`:'本次未提取到候选，可看图或手动填写';
      return `<div class="player-row" data-player-side="${side}"><span>${role}</span><input data-player-name value="${esc(s?.name??c?.name??'')}" placeholder="角色名" maxlength="40">
        <input data-player-server value="${esc(s?.server??c?.server??'')}" placeholder="服务器" maxlength="40"><button data-save-player="${side}">${s?'更新':'确认'}</button>
        ${s?`<button data-clear-player="${side}">撤销</button>`:''}<span class="small">${status}</span>${playerCandidateSources(c)}</div>`;
    };
    return `<section class="result-evidence players"><header><b>角色名</b><span class="small">从 BP／战斗页顶部及对决页头像下方识别；候选需核对，确认后才进入身份库</span></header>${row('left')}${row('right')}</section>`;
  }
  function savePlayer(m,side,name,server){
    name=String(name??'').trim();server=String(server??'').trim()||null;
    if(!playerSides.includes(side)||!name||name.length>40||server&&server.length>40){alert('角色名需为 1–40 字，服务器不超过 40 字。');return false;}
    const c=playerCandidate(m,side),r=matchReview(m),rr=copy(recordReview(r));
    rr.players={...(rr.players||{}),[side]:{name,server,origin:c&&c.name===name&&(c.server||null)===server?'ocr_confirmed':'manual',
      ocr_text:c?.name??null,confirmed_by:'human_reviewer',confirmed_at:new Date().toISOString(),
      ...(resultEvidence?{result_evidence_fingerprint:resultEvidence.fingerprint}:{})}};
    updateMatch(m,{record_review:rr});return true;
  }
  function clearPlayer(m,side){
    const r=matchReview(m),rr=copy(recordReview(r));if(!rr.players?.[side])return false;
    delete rr.players[side];if(!Object.keys(rr.players).length)delete rr.players;updateMatch(m,{record_review:rr});return true;
  }
  function bindResultEvidence(container,m){
    container.querySelectorAll('[data-adopt-evidence]').forEach(b=>b.onclick=()=>adoptResultEvidence(m,Number(b.dataset.adoptEvidence)));
    container.querySelectorAll('[data-evidence-frame]').forEach(b=>b.onclick=()=>showImage(byFrame.get(b.dataset.evidenceFrame)));
    container.querySelectorAll('[data-save-player]').forEach(b=>b.onclick=()=>{const row=b.closest('[data-player-side]');
      savePlayer(m,b.dataset.savePlayer,row.querySelector('[data-player-name]').value,row.querySelector('[data-player-server]').value);});
    container.querySelectorAll('[data-clear-player]').forEach(b=>b.onclick=()=>clearPlayer(m,b.dataset.clearPlayer));
  }
  const v4RenderMatchForEvidence=renderMatch;
  renderMatch=function(){
    v4RenderMatchForEvidence();if(!modernRecordReview()||showLegacyRecordEditor)return;
    const m=byMatch.get(selectedMatch);if(!m)return;const r=matchReview(m);
    const bar=$('match-panel').querySelector?.('.record-topbar');if(!bar)return;
    bar.insertAdjacentHTML('beforebegin','<div id="review-todos"></div>');renderReviewTodos();
    bar.insertAdjacentHTML('afterend',resultEvidencePanel(m,r)+playersPanel(m,r));bindResultEvidence($('match-panel'),m);
  };
  function uncapturedList(){
    const rows=resultEvidence?.uncaptured_rows||[];if(!rows.length)return '';
    return `<details class="uncaptured-rows"><summary>历史战绩里未采集的对局：${rows.length} 条（只读，不建局、不计入统计）</summary><ul>${rows.map(row=>{
      const occ=row.occurrences[0];
      return `<li>${resultLabels[row.result]||'?'} · 对手 ${esc(row.opponent_name||'未读到')}${row.opponent_server?`（${esc(row.opponent_server)}）`:''} · ${esc(row.interval?.text||'')}
        · ${row.occurrences.length} 张快照${row.hint?` · 可能是 BP 退出（${esc(row.hint.match_ids.join('、'))}）`:''} <button class="link" data-evidence-frame="${esc(occ.frame_id)}">看图 #${esc(occ.sequence)}</button></li>`;}).join('')}</ul></details>`;
  }
  // G27c: derive the queue from this page's live review, never from another match or a stored queue.
  const reviewTodoLabels={players:'玩家待确认',result_proposal:'未知胜负有提案',result_binding:'人工胜负可补图绑定',
    conflict:'证据冲突／与人工结果不一致',fields:'阵容／手次／禁用缺项',forfeit:'BP 退出提示'};
  function reviewTodos(){
    const groups=Object.fromEntries(Object.keys(reviewTodoLabels).map(k=>[k,[]]));
    let reviewedUnknown=0,unreviewedUnknown=0;
    for(const m of matches){
      const r=matchReview(m),players=recordReview(r).players||{},known=confirmedRecordField(m,r,'result'),status=resultEvidenceStatus(m,r);
      const add=(group,label,target)=>groups[group].push({match_id:m.match_id,label,target});
      for(const side of playerSides)if(!validPlayer(players[side]))
        add('players',`${side==='left'?'左侧':'右侧'}玩家未确认${playerCandidate(m,side)?'（有识别候选）':''}`,'player:'+side);
      if(!known?.value){
        const reviewed=fieldReviewed(m,r,'result'),label=reviewed?'已审核·胜负未知':'未审核·胜负未知';
        if(reviewed)reviewedUnknown++;else unreviewedUnknown++;
        if(status.status==='pending')add('result_proposal',label+'，有提案待核对','evidence');
      }
      if(status.status==='agrees'&&known?.origin==='human_reported'&&!known.source&&
        (evidenceByMatch.get(m.match_id)?.evidence||[]).some(e=>byFrame.has(e.frame_id)))
        add('result_binding',`人工已确认“${resultLabels[known.value]}”，有一致图可补绑定`,'evidence');
      if(['conflict','disagrees'].includes(status.status))
        add('conflict',status.status==='conflict'?'证据互相矛盾，请看图人工判断':'证据与已确认胜负不一致','evidence');
      const missingFacts=new Set(missingRecordFields(m,r).filter(k=>/^(lineup|pick|ban)_/.test(k)));
      for(const key of Object.keys(recordFields()).filter(k=>/^(lineup|pick|ban)_/.test(k))){
        const value=confirmedRecordField(m,r,key);
        if(!Array.isArray(value)||!value.length||!key.startsWith('ban_')&&value.length!==5)missingFacts.add(key);
      }
      for(const key of missingFacts){
        const label=fieldReviewed(m,r,key)?'已审核·仍缺项':recordGrade(m,r,key)==='stale'?'待复核·有缺项':'未审核·有缺项';
        add('fields',recordFields()[key]+'：'+label,'field:'+key);
      }
      if(forfeitHints(m).length)add('forfeit',`${forfeitHints(m).length} 条可能的 BP 退出提示（不计为本局胜负）`,'evidence');
    }
    return {groups,reviewedUnknown,unreviewedUnknown};
  }
  function reviewTodosPanel(){
    const {groups,reviewedUnknown,unreviewedUnknown}=reviewTodos(),items=Object.values(groups).flat();
    return `<details class="result-evidence" data-review-todos-panel>
      <summary><b>集中复核待办</b> <span class="small">${new Set(items.map(x=>x.match_id)).size} 局 · ${items.length} 项</span></summary>
      <p class="small">胜负未知：已审核 ${reviewedUnknown} 局／未审核 ${unreviewedUnknown} 局。点击只跳局定位；核对后使用原有确认、保存或采用按钮。</p>
      ${Object.entries(groups).map(([group,rows])=>`<details class="uncaptured-rows"><summary>${reviewTodoLabels[group]}：${rows.length} 项</summary>
        ${rows.length?`<ul>${rows.map(t=>`<li><button class="link" data-review-match="${esc(t.match_id)}" data-review-target="${esc(t.target)}">${esc(t.match_id)} · ${esc(t.label)}</button></li>`).join('')}</ul>`:'<p class="small">暂无此类待办。</p>'}</details>`).join('')}
      </details>`;
  }
  function renderReviewTodos(){
    const container=$('review-todos');if(!container)return;
    container.innerHTML=reviewTodosPanel();bindReviewTodos(container);
  }
  function openReviewTodo(matchId,target){
    const m=byMatch.get(matchId);if(!m)return false;
    selectedMatch=m.match_id;showLegacyRecordEditor=false;$('record-editor').hidden=true;
    $('tab-matches').onclick();
    if(target.startsWith('field:')){
      const key=target.slice(6);if(Object.hasOwn(recordFields(),key))openRecordEditor(m,key);
    }else{
      const side=target.startsWith('player:')?target.slice(7):null;
      const section=$('match-panel').querySelector?.(playerSides.includes(side)?`.players [data-player-side="${side}"]`:'section.result-evidence:not(.players)');
      section?.scrollIntoView?.({block:'nearest'});
      section?.querySelector?.(side?'[data-player-name]':'[data-adopt-evidence]')?.focus?.();
    }
    return true;
  }
  function bindReviewTodos(container){
    container.querySelectorAll?.('[data-review-match]').forEach(b=>b.onclick=()=>openReviewTodo(b.dataset.reviewMatch,b.dataset.reviewTarget));
  }
  function resultEvidenceMetrics(){
    const statuses=matches.map(m=>resultEvidenceStatus(m,matchReview(m)));
    const count=s=>statuses.filter(x=>x.status===s).length;
    return {fingerprint:resultEvidence?.fingerprint??null,with_evidence:statuses.filter(x=>x.results.length).length,adopted:statuses.filter(x=>x.adopted).length,
      agrees:count('agrees'),disagrees:count('disagrees'),conflict:count('conflict'),pending:count('pending'),no_evidence:count('no_evidence'),
      uncaptured_rows:(resultEvidence?.uncaptured_rows||[]).length,
      players_confirmed:matches.reduce((n,m)=>n+Object.keys(recordReview(matchReview(m)).players||{}).length,0)};
  }
  const v4RenderStatsForEvidence=renderStats;
  renderStats=function(){
    v4RenderStatsForEvidence();if(!modernRecordReview())return;
    if(resultEvidence){
      const x=resultEvidenceMetrics();
      $('match-stats').innerHTML+=stat('有胜负证据',x.with_evidence+'/'+matches.length)+stat('已采用证据',x.adopted)+stat('待采用',x.pending)+
        stat('证据冲突/不一致',x.conflict+'/'+x.disagrees)+stat('已确认角色名',x.players_confirmed)+uncapturedList();
    }
    renderReviewTodos();
    $('match-stats').querySelectorAll?.('[data-evidence-frame]').forEach(b=>b.onclick=()=>showImage(byFrame.get(b.dataset.evidenceFrame)));
  };
  const v4RecordExportForEvidence=recordExport;
  recordExport=function(m){
    const out=v4RecordExportForEvidence(m),r=matchReview(m);out.players=copy(recordReview(r).players||null);
    if(resultEvidence)out.result_evidence={fingerprint:resultEvidence.fingerprint,...resultEvidenceStatus(m,r),forfeit_hints:forfeitHints(m).map(x=>x.row_group_id)};
    return out;
  };
  const v4ExportDataForEvidence=exportData;
  exportData=function(){
    const data=v4ExportDataForEvidence();
    if(resultEvidence){data.result_evidence_fingerprint=resultEvidence.fingerprint;data.metrics.result_evidence=resultEvidenceMetrics();}
    return data;
  };
