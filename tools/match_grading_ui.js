(function(){
'use strict';
const bundle=JSON.parse(document.getElementById('match-data').textContent),packet=bundle.packet;
const review=MatchGrading.create(packet),bySource=new Map(packet.sources.map(source=>[source.image_id,source]));
const lookup=id=>document.getElementById(id),storageKey='match-grading:'+packet.prediction_fingerprint;
let selected=packet.matches[0].id;
const roleNames={lineup:'BP 阵容',versus:'对决',battle:'战斗',result:'结算',history:'共享战绩 · 对应行待核对'};
const rate=value=>value===null?'待人工真值':(value*100).toFixed(1)+'%';
function element(tag,text,className){const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(className)node.className=className;return node;}
function notice(text){lookup('error').textContent=text;}
function persist(){
  try{localStorage.setItem(storageKey,JSON.stringify(review.exportReview()));lookup('status').textContent='本机进度已保存 · 修订 '+review.state.revision;}
  catch(error){lookup('status').textContent='浏览器未保存进度，请立即导出 JSON';}
}
function renderStatus(){
  lookup('summary').textContent=JSON.stringify(review.summary(selected),null,2);
  lookup('report').textContent=JSON.stringify(review.report(),null,2);
  const page=lookup('page').value,stats=review.statistics(packet.items.filter(item=>item.page_type===page));
  lookup('metrics').textContent=`本页面类型：已判 ${stats.reviewed}/${stats.total}；有身份真值 ${stats.known}；未知 ${stats.unknown}；坏裁剪 ${stats.bad_crop}。首选准确率 ${rate(stats.top1_accuracy)}；Top3 ${rate(stats.top3_accuracy)}；整队全对率 ${rate(stats.team_accuracy)}（已评 ${stats.scored_teams}/${stats.total_teams} 队）。`;
  for(const button of lookup('matches').children){const match=packet.matches.find(item=>item.id===button.dataset.id);
    const stats=review.statistics(packet.items.filter(item=>item.match_id===match.id&&item.page_type==='bp_complete'));
    button.textContent=`第 ${match.position} 局 · BP ${stats.reviewed}/10`;
    button.classList.toggle('active',match.id===selected);}
}
function renderMatch(){
  const match=packet.matches.find(item=>item.id===selected),metadata=review.metadata(selected);
  lookup('heading').textContent=`第 ${match.position} 局 · ${match.partition==='held_out'?'保留集':'校准集'} · ${match.evidence.length} 张主图`;
  lookup('images').replaceChildren();lookup('source-links').replaceChildren();
  for(const slot of match.evidence){const source=bySource.get(slot.frame_id),figure=element('figure'),anchor=element('a');
    figure.id='evidence-'+slot.frame_id;
    const sourceLink=element('a',roleNames[slot.role]+' #'+source.sequence);sourceLink.href='#'+figure.id;lookup('source-links').append(sourceLink);
    anchor.href=bundle.display[slot.frame_id].original;anchor.target='_blank';anchor.rel='noopener noreferrer';
    const image=element('img');image.src=bundle.display[slot.frame_id].preview;image.alt=roleNames[slot.role]+'完整画面';image.loading='lazy';
    image.addEventListener('error',()=>notice('截图加载失败。请保持网页与原数据目录的相对位置，勿在缺图时确认。'));
    anchor.append(image);figure.append(anchor,element('figcaption',`${roleNames[slot.role]} · #${source.sequence} · ${source.width}×${source.height} · 点击查看原 PNG`));lookup('images').append(figure);}
  lookup('group-verified').checked=metadata.group_verified;lookup('evidence-reviewed').checked=metadata.evidence_reviewed;
  lookup('our-side').value=metadata.our_side;lookup('result').value=metadata.result||'unknown';lookup('result-verified').checked=metadata.result_verified;
  lookup('history-row').value=metadata.history_row||'';lookup('match-note').value=metadata.note;
  lookup('result-source').replaceChildren(element('option','选择胜负证据'));
  lookup('result-source').firstChild.value='';
  for(const slot of match.evidence.filter(slot=>['result','history'].includes(slot.role))){const option=element('option',roleNames[slot.role]+' #'+slot.sequence);option.value=slot.frame_id;lookup('result-source').append(option);}
  lookup('result-source').value=metadata.result_frame_id||'';notice('');renderCards();renderStatus();
}
function renderCards(){
  lookup('cards').replaceChildren();const page=lookup('page').value,blind=lookup('blind').checked;
  for(const item of packet.items.filter(item=>item.match_id===selected&&item.page_type===page)){
    const record=review.engine.state.judgments[item.item_id],draft=review.engine.draftFor(item.item_id);
    const card=element('article',undefined,'card'+(record?' done':''));card.dataset.item=item.item_id;
    const crop=element('img');crop.src=item.crop_path;crop.className='crop';crop.alt=`${item.screen_side} ${item.slot_index} 卡位原图裁剪`;
    card.append(crop,element('h3',`${item.screen_side==='left'?'屏幕左侧':'屏幕右侧'} · 第 ${item.slot_index} 槽`));
    card.append(element('small',record?`已判：${record.ground_truth_character_name||record.verdict}`:'待判 · 候选未经确认'));
    if(!blind){
      for(const [position,candidate] of item.candidates.entries())card.append(element('div',`${position+1}. ${candidate.character_name} · ${candidate.skin_name||'主立绘'} · 内点 ${candidate.inliers} / 比例 ${candidate.inlier_ratio}`, 'candidate'));
      const joint=item.candidates.find(candidate=>candidate.character_id===item.joint_proposed_character_id);
      card.append(element('small','互斥联合候选：'+(joint?.character_name||'未知')+'（非概率）'));
      const top=item.candidates[0];if(top&&bundle.references[top.asset_id]){const reference=element('img');reference.src=bundle.references[top.asset_id];reference.className='reference';reference.alt='百科首选参考';card.append(reference);}
    }
    const name=element('input');name.type='text';name.setAttribute('list','catalog');name.value=draft.answer_name;name.placeholder='选择或输入目录全名';name.maxLength=100;
    const note=element('input');note.type='text';note.placeholder='未知／坏裁剪原因或核对说明';note.value=draft.note;note.maxLength=4000;
    const usable=element('input');usable.type='checkbox';usable.checked=draft.usable;
    const usableLabel=element('label');usableLabel.append(usable,document.createTextNode(' 裁剪足以判断名士'));
    const update=()=>{review.updateDraft(item.item_id,{answer_name:name.value,note:note.value,usable:usable.checked});persist();renderStatus();};
    name.addEventListener('input',update);note.addEventListener('input',update);usable.addEventListener('change',update);
    const reason=element('select');reason.setAttribute('aria-label','无法判断的原因');
    for(const [value,title] of [['','原因未说明'],...(page==='bp_complete'?[['bp_not_locked','BP 尚未锁定（选择中）'],['bp_unreadable','BP 卡面不可读']]:[]),['versus_pending','等待对决页人工核验'],['not_captured','所需画面未采到']]){
      const option=element('option',title);option.value=value;reason.append(option);
    }
    reason.value=review.state.missing_reasons[item.item_id]||'';
    reason.addEventListener('change',()=>{try{if(['unknown','bad_crop'].includes(record?.verdict)){review.setMissingReason(item.item_id,reason.value||null);persist();renderStatus();}}catch(error){notice(error.message);}});
    card.append(name,note,usableLabel,reason);const buttons=element('div',undefined,'bar');
    const actions=[['确认姓名',()=>{const truth=packet.catalog.find(character=>character.name===name.value.trim());if(!truth)throw new Error('请先选择目录中的名士全名');return truth.id===item.candidates[0]?.character_id?'correct':'wrong';}],
      ['无法判断',()=> 'unknown'],['裁剪有问题',()=> 'bad_crop']];
    if(!blind&&item.candidates[0])actions.unshift(['首选正确',()=>{if(!usable.checked)throw new Error('请先确认裁剪足以判断名士');review.updateDraft(item.item_id,{answer_name:item.candidates[0].character_name,note:note.value,usable:usable.checked});return 'correct';}]);
    for(const [title,verdict] of actions){const button=element('button',title);button.addEventListener('click',()=>{try{
      const result=verdict();
      if(['unknown','bad_crop'].includes(result)&&reason.value&&!note.value.trim())review.updateDraft(item.item_id,{note:reason.value});
      review.judge(item.item_id,result);
      if(['unknown','bad_crop'].includes(result))review.setMissingReason(item.item_id,reason.value||null);
      persist();renderCards();renderStatus();notice('');
    }catch(error){persist();renderCards();renderStatus();notice(error.message);}});buttons.append(button);}
    card.append(buttons);lookup('cards').append(card);
  }
}
lookup('save-match').addEventListener('click',()=>{try{
  const result=lookup('result').value;review.saveMatch(selected,{group_verified:lookup('group-verified').checked,
    evidence_reviewed:lookup('evidence-reviewed').checked,our_side:lookup('our-side').value,result:result==='unknown'?null:result,
    result_frame_id:result==='unknown'?null:lookup('result-source').value,
    history_row:result==='unknown'||!lookup('history-row').value?null:Number(lookup('history-row').value),
    result_verified:result==='unknown'?false:lookup('result-verified').checked,note:lookup('match-note').value});persist();renderStatus();notice('');
}catch(error){notice(error.message);}});
lookup('export').addEventListener('click',()=>{const payload=review.exportReview();
  const anchor=element('a');anchor.href=URL.createObjectURL(new Blob([JSON.stringify(payload,null,2)],{type:'application/json'}));
  anchor.download=`match-review-${packet.batch_id}-r${payload.revision}.json`;anchor.click();setTimeout(()=>URL.revokeObjectURL(anchor.href),1000);persist();});
lookup('import').addEventListener('click',()=>lookup('file').click());
lookup('file').addEventListener('change',async()=>{try{const file=lookup('file').files[0];if(!file)return;if(file.size>10*1024*1024)throw new Error('判卷文件超过 10 MiB');review.importReview(JSON.parse(await file.text()));persist();renderMatch();}catch(error){notice(error.message);}finally{lookup('file').value='';}});
lookup('page').addEventListener('change',()=>{renderCards();renderStatus();});lookup('blind').addEventListener('change',renderCards);
for(const character of packet.catalog){const option=element('option');option.value=character.name;lookup('catalog').append(option);}
for(const match of packet.matches){const button=element('button');button.dataset.id=match.id;button.addEventListener('click',()=>{selected=match.id;renderMatch();});lookup('matches').append(button);}
try{const saved=localStorage.getItem(storageKey);if(saved){review.importReview(JSON.parse(saved));lookup('status').textContent='已恢复本机进度 · 修订 '+review.state.revision;}}catch(error){lookup('status').textContent='进度恢复失败，请从已导出的 JSON 恢复';}
renderMatch();globalThis.__matchGradingDebug={review,renderMatch,renderCards};
})();
