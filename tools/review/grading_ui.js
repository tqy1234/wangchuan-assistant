/* Self-contained offline grading UI. No network writes or browser storage. */
(function(){
'use strict';
const BUNDLE=JSON.parse(document.getElementById('grading-data').textContent);
const packet=BUNDLE.packet,media=BUNDLE.media,engine=GradingCore.createEngine(packet);
const $=id=>document.getElementById(id),sources=new Map(packet.sources.map(s=>[s.image_id,s]));
const PAGES={bp_complete:'BP 完成页',versus:'对决卡面',history_list:'历史战绩',battle:'战斗头像',victory_awards:'胜利称号页',unclassified:'待校准页面'};
const COHORTS={new_unlabeled:'新上传图',previous_unlabeled:'之前已见、未标注',regression_known:'旧标注回归',duplicate_variant:'近重复变体'};
const FLAGS={low_resolution:'低分辨率',very_low_resolution:'极低分辨率',partial_crop:'裁剪有截断',partial_source_row:'源战绩行不完整',small_original:'小尺寸原图',battle_ui:'战斗界面',may_repeat_action_avatar:'可能与行动条重复'};
const VERDICTS={correct:'已判对',wrong:'已判错',unknown:'无法判断',bad_crop:'裁剪有问题'};
const order={bp_complete:0,versus:1,history_list:2,battle:3,victory_awards:4};
const ordered=packet.items.slice().sort((a,b)=>((a.cohort==='regression_known'?10:a.cohort==='duplicate_variant'?20:0)+(order[a.page_type]??9))-((b.cohort==='regression_known'?10:b.cohort==='duplicate_variant'?20:0)+(order[b.page_type]??9))||a.image_id.localeCompare(b.image_id)||packet.items.indexOf(a)-packet.items.indexOf(b));
const filters={page:'all',cohort:'all',image:'all',status:'all'};
let selected=ordered[0]?.item_id||null,lastSource=null,lastSave=-Infinity,messageText='',messageError=false;
const percent=value=>value===null?'—':(100*value).toFixed(1)+'%';
const current=()=>packet.items.find(item=>item.item_id===selected);
function visible(){return ordered.filter(item=>{
  const judgment=engine.state.judgments[item.item_id];
  return (filters.page==='all'||item.page_type===filters.page)&&(filters.cohort==='all'||item.cohort===filters.cohort)&&(filters.image==='all'||item.image_id===filters.image)&&
    (filters.status==='all'||filters.status==='ungraded'&&!judgment||filters.status==='low_quality'&&item.quality_flags.some(f=>['low_resolution','very_low_resolution','partial_crop','partial_source_row'].includes(f))||judgment?.verdict===filters.status);
});}
function message(text='',error=false){messageText=text;messageError=error;$('message').textContent=text;$('message').className='message'+(error?' error':'');}
function metric(label,value){const node=document.createElement('span'),strong=document.createElement('b');strong.textContent=value;node.append(strong,document.createTextNode(label));$('metrics').appendChild(node);}
function renderStats(){
  const all=engine.statistics(),list=visible(),subset=engine.statistics(list);
  $('progress').textContent=`全批已判 ${all.reviewed} / ${all.total}；当前筛选 ${list.length} 题`;
  $('save-state').textContent=engine.state.revision===engine.state.lastExportedRevision?'当前进度已导出或从文件恢复':'有未导出修改，请保存进度';
  if(engine.state.revision===0&&engine.state.lastExportedRevision<0)$('save-state').textContent='尚未判卷';
  $('metrics').replaceChildren();metric('首候选一致率',`${percent(subset.top1_rate)}（${subset.correct}/${subset.scoreable}）`);
  metric('Top3 真值覆盖',`${percent(subset.top3_rate)}（${subset.top3_hits}/${subset.top3_labeled}）`);
  metric('对／错',`${subset.correct} / ${subset.wrong}`);metric('未知／坏裁剪',`${subset.unknown} / ${subset.bad_crop}`);
  metric('有几何支持，非正确率',`${subset.geometry_supported}/${subset.total}`);
  $('undo').disabled=!engine.state.undoStack.length;
  const table=$('summary-table');table.replaceChildren();
  for(const [page,stats] of Object.entries(engine.grouped('page_type'))){const row=document.createElement('tr');for(const value of [PAGES[page]||page,`${stats.total} / ${stats.reviewed}`,`${stats.correct} / ${stats.wrong}`,`${stats.unknown} / ${stats.bad_crop}`,`${percent(stats.top1_rate)}（${stats.scoreable}题）`]){const td=document.createElement('td');td.textContent=value;row.appendChild(td);}table.appendChild(row);}
}
function renderQueue(){
  const list=visible(),queue=$('queue');queue.replaceChildren();
  $('queue-summary').textContent=`当前筛选题目导航（${list.length}题）`;
  for(const [index,item] of list.entries()){
    const button=document.createElement('button');button.type='button';button.textContent=String(index+1);
    button.title=sources.get(item.image_id).filename+' '+item.region_label;
    const verdict=engine.state.judgments[item.item_id]?.verdict;
    button.className=(item.item_id===selected?'current ':'')+(verdict==='correct'?'done':verdict==='wrong'?'incorrect':verdict?'uncertain':'');
    button.setAttribute('aria-label',`${index+1} ${item.region_label} ${VERDICTS[verdict]||'未判'}`);
    button.addEventListener('click',()=>select(item.item_id));queue.appendChild(button);
  }
  const at=list.findIndex(item=>item.item_id===selected);$('position').textContent=list.length?`${Math.max(0,at)+1} / ${list.length}`:'0 / 0';
}
function showImage(src,title,note){if(!src){message('该图片没有预览。',true);return;}$('dialog-image').src=src;$('dialog-title').textContent=title;$('dialog-note').textContent=note||'';$('image-dialog').showModal();}
function renderSaved(){const record=selected?engine.state.judgments[selected]:null;$('saved-record').hidden=!record;if(record)$('saved-record').textContent=`${VERDICTS[record.verdict]}${record.ground_truth_character_name?'；正确名士：'+record.ground_truth_character_name:''}${record.note?'；'+record.note:''}`;$('judgment-tag').textContent=VERDICTS[record?.verdict]||'未判';$('judgment-tag').className='tag '+(record?.verdict==='correct'?'good':'warn');}
function renderSource(source,item){
  if(lastSource!==source.image_id){$('source-preview').src=media.sources[source.image_id];lastSource=source.image_id;}
  document.querySelectorAll('.source-box').forEach(node=>node.remove());
  source.regions.forEach((region,index)=>{const button=document.createElement('button');button.type='button';button.className='source-box'+(region.region_id===item.region_id?' selected':'');
    const [x0,y0,x1,y1]=region.bbox_px;Object.assign(button.style,{left:100*x0/source.width+'%',top:100*y0/source.height+'%',width:100*(x1-x0)/source.width+'%',height:100*(y1-y0)/source.height+'%'});
    button.title=region.region_label;button.setAttribute('aria-label',region.region_label);if(region.region_id===item.region_id){const label=document.createElement('span');label.textContent=String(index+1);button.appendChild(label);}
    button.addEventListener('click',()=>{filters.image='all';$('image-filter').value='all';filters.status='all';$('status-filter').value='all';select(source.image_id+':'+region.region_id);});$('source-stage').appendChild(button);
  });
  $('source-meta').textContent=`原图 ${source.width}×${source.height}；裁剪框 ${item.bbox_px.join(', ')}；本图另有 ${source.skipped_regions.length} 个极小截断片段未出题。预览图可能缩小，识别来自原始像素。`;
}
function renderQuestion(){
  const list=visible();if(!list.some(item=>item.item_id===selected))selected=list[0]?.item_id||null;
  $('empty').hidden=!!selected;$('work').hidden=!selected;if(!selected)return;
  const item=current(),source=sources.get(item.image_id),draft=engine.draftFor(selected),top=item.candidates[0];
  $('region-title').textContent=`${PAGES[item.page_type]} · ${item.region_label}`;
  $('source-heading').textContent=source.filename+'；'+COHORTS[source.cohort];
  $('quality-tags').replaceChildren();for(const text of [...item.quality_flags.map(f=>FLAGS[f]||f),item.decision==='geometry_supported_candidate'?'有几何支持，待人工判定':'未通过几何校验／模型拒识']){const span=document.createElement('span');span.className='tag warn';span.textContent=text;$('quality-tags').appendChild(span);}
  $('query-crop').src=media.crops[selected];$('crop-caption').textContent=`原始裁剪 ${item.original_crop_size.join('×')} 像素${item.query_upscale>1?'；匹配时插值放大×'+item.query_upscale.toFixed(2):''}`;
  const focus=top?media.focus?.[selected]?.[top.asset_id]:null;
  $('top-reference').hidden=!top;if(top)$('top-reference').src=focus||media.assets[top.asset_id];else $('top-reference').removeAttribute('src');
  $('top-name').textContent=top?top.character_name:'没有可用候选';
  $('top-evidence').textContent=top?`${top.skin_name||'主立绘'}；几何内点 ${top.inliers}，一致比例 ${top.inlier_ratio.toFixed(3)}；非概率`:'可记录漏识或无法判断，不会强制赋名';
  $('candidate-grid').replaceChildren();item.candidates.forEach((candidate,index)=>{
    const button=document.createElement('button');button.type='button';button.className='candidate-card';
    const img=document.createElement('img');img.alt=candidate.character_name+'百科参考';img.src=media.focus?.[selected]?.[candidate.asset_id]||media.assets[candidate.asset_id];
    const name=document.createElement('strong');name.textContent=`${index+1} ${candidate.character_name}`;
    const detail=document.createElement('small');detail.textContent=`${candidate.skin_name||'主立绘'}；内点 ${candidate.inliers}`;
    button.append(img,name,detail);button.addEventListener('click',()=>{changeDraft({answer_name:candidate.character_name});$('answer-name').value=candidate.character_name;message('已填写正确名士，请点击判对／判错保存。');});$('candidate-grid').appendChild(button);
  });
  $('answer-name').value=draft.answer_name;$('note').value=draft.note;$('usable').checked=draft.usable;
  $('judge-correct').disabled=!top;renderSaved();renderSource(source,item);
}
function renderAll(){renderQuestion();renderStats();renderQueue();}
function select(id){selected=id;message();renderAll();}
function changeDraft(patch){try{engine.updateDraft(selected,patch);if(!visible().some(item=>item.item_id===selected)){filters.status='all';$('status-filter').value='all';}renderSaved();renderStats();renderQueue();message();}catch(error){message(error.message,true);}}
function judge(verdict){
  try{
    const previous=selected;engine.judge(selected,verdict);
    let list=visible();
    if(filters.status!=='all'&&!list.some(item=>item.item_id===previous)){filters.status='all';$('status-filter').value='all';list=visible();}
    message(`${VERDICTS[verdict]}已保存：${current().region_label}`);
    if($('auto-next').checked){
      const at=list.findIndex(item=>item.item_id===previous);
      const after=list.slice(at+1).concat(list.slice(0,Math.max(0,at)));
      const next=after.find(item=>!engine.state.judgments[item.item_id]);
      if(next){selected=next.item_id;message(`${VERDICTS[verdict]}已保存，已跳到下一道未判题。`);}
    }
    renderAll();
  }catch(error){message(error.message,true);}
}
function step(direction){const list=visible();if(!list.length)return;const at=list.findIndex(item=>item.item_id===selected);selected=list[(Math.max(0,at)+direction+list.length)%list.length].item_id;message();renderAll();}
function exportFile(){
  try{
    const payload=engine.exportReview(),blob=new Blob([JSON.stringify(payload,null,2)],{type:'application/json;charset=utf-8'});
    const url=URL.createObjectURL(blob),link=document.createElement('a');
    link.href=url;link.download=`grading-${packet.batch_id}-${String(engine.state.revision).padStart(4,'0')}.json`;document.body.appendChild(link);link.click();link.remove();
    setTimeout(()=>URL.revokeObjectURL(url),1500);message('判卷／进度已导出为 JSON；可稍后用“导入进度”继续。');renderStats();
  }catch(error){message(error.message,true);}
}
function importFile(file){
  if(!file)return;
  const unsaved=engine.state.revision!==engine.state.lastExportedRevision;
  if(unsaved&&!window.confirm('当前有未导出的修改，导入会替换现有进度。确定继续吗？'))return;
  const reader=new FileReader();
  reader.onload=()=>{try{const stats=engine.importReview(JSON.parse(String(reader.result)));selected=null;message(`已恢复判卷：${stats.reviewed}/${stats.total} 题。`);renderAll();}catch(error){message(`导入失败，现有进度未改变：${error.message}`,true);}};
  reader.onerror=()=>message('无法读取该文件。',true);reader.readAsText(file,'utf-8');$('import-file').value='';
}
function onKey(event){
  if(event.ctrlKey||event.metaKey||event.altKey||$('image-dialog').open)return;
  if(/^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName)||event.target.isContentEditable)return;
  const key=event.key.toLowerCase();
  if(key==='v'){event.preventDefault();changeDraft({usable:!engine.draftFor(selected).usable});$('usable').checked=engine.draftFor(selected).usable;}
  else if(key==='1'&&current().candidates.length){event.preventDefault();judge('correct');}
  else if(key==='2'){event.preventDefault();judge('wrong');}
  else if(key==='3'){event.preventDefault();judge('unknown');}
  else if(key==='4'){event.preventDefault();judge('bad_crop');}
  else if(event.key==='ArrowLeft'){event.preventDefault();step(-1);}
  else if(event.key==='ArrowRight'){event.preventDefault();step(1);}
}
function bind(){
  for(const id of ['page-filter','cohort-filter','image-filter','status-filter'])$(id).addEventListener('change',event=>{filters[id.replace('-filter','')]=event.target.value;selected=null;message();renderAll();});
  $('answer-name').addEventListener('input',event=>changeDraft({answer_name:event.target.value}));
  $('note').addEventListener('input',event=>changeDraft({note:event.target.value}));
  $('usable').addEventListener('change',event=>changeDraft({usable:event.target.checked}));
  document.querySelectorAll('[data-reason]').forEach(button=>button.addEventListener('click',()=>{changeDraft({note:button.dataset.reason});$('note').value=button.dataset.reason;}));
  $('judge-correct').addEventListener('click',()=>judge('correct'));$('judge-wrong').addEventListener('click',()=>judge('wrong'));
  $('judge-unknown').addEventListener('click',()=>judge('unknown'));$('judge-bad').addEventListener('click',()=>judge('bad_crop'));
  $('previous').addEventListener('click',()=>step(-1));$('next').addEventListener('click',()=>step(1));
  $('undo').addEventListener('click',()=>{const id=engine.undo();if(id){selected=id;message('已撤销上一笔。');}renderAll();});
  $('clear').addEventListener('click',()=>{try{engine.clear(selected);message('已清除该题判卷。');renderAll();}catch(error){message(error.message,true);}});
  $('export').addEventListener('click',exportFile);$('import-button').addEventListener('click',()=>$('import-file').click());
  $('import-file').addEventListener('change',event=>importFile(event.target.files?.[0]));
  $('open-crop').addEventListener('click',()=>showImage(media.crops[selected],current().region_label,$('crop-caption').textContent));
  $('open-wiki').addEventListener('click',()=>showImage(media.focus?.[selected]?.[current().candidates[0].asset_id]||media.assets[current().candidates[0].asset_id],'百科参考：'+current().candidates[0].character_name,$('top-evidence').textContent));
  $('open-source').addEventListener('click',()=>{const source=sources.get(current().image_id);showImage(media.sources[source.image_id],source.filename,`原图 ${source.width}×${source.height}；预览已缩小。`);});
  $('close-dialog').addEventListener('click',()=>$('image-dialog').close());
  $('image-dialog').addEventListener('click',event=>{if(event.target===$('image-dialog'))$('image-dialog').close();});
  document.addEventListener('keydown',onKey);
}
function populate(){
  for(const page of new Set(packet.items.map(item=>item.page_type))){const option=document.createElement('option');option.value=page;option.textContent=PAGES[page]||page;$('page-filter').appendChild(option);}
  for(const source of packet.sources){const option=document.createElement('option');option.value=source.image_id;option.textContent=`${PAGES[source.page_type]} · ${source.filename}`;$('image-filter').appendChild(option);}
  for(const character of packet.catalog){const option=document.createElement('option');option.value=character.name;$('character-list').appendChild(option);}
  $('batch-caption').textContent=`批次 ${packet.batch_id} · ${packet.summary.images} 图 ${packet.summary.regions} 区域 · 百科参考 ${packet.reference_asset_count} 图`;
  const regions={bp_art:'BP 立绘',versus_art:'对决卡面',history_avatar:'战绩头像',battle_action_avatar:'行动条头像',battle_active_portrait:'战斗当前头像',award_avatar:'称号头像'};
  const skipped=packet.sources.filter(source=>source.skipped_regions.length).map(source=>`${source.filename}：${source.skipped_regions.map(region=>region.region_id).join('、')}`);
  const coverage=document.createElement('div');
  coverage.innerHTML=`<p>本批 ${packet.summary.images} 张截图，共 ${packet.summary.regions} 个人物区域：${Object.entries(packet.summary.region_types).map(([kind,count])=>(regions[kind]||kind)+count).join('、')}。另有 ${packet.summary.skipped_fragments} 个只剩极少像素的截断片段未出题。</p><p>参考库：百科 ${packet.reference_asset_count} 张图、${packet.reference_character_count} 名士；游戏人物标注未参与匹配。匹配前过小的裁剪只做插值放大，不增加真实细节。几何支持表示局部对应通过一致性检查，不是正确率。</p><p>样本分组：新上传图；之前已见、未标注；旧标注回归（需重新人工判，不自动算对）；近重复变体（同一战绩画面的不同版本，单独统计）。</p>${skipped.length?`<p>跳过的截断片段：${skipped.join('；')}</p>`:''}<p>预测指纹 ${packet.prediction_fingerprint}。导入的判卷文件必须匹配此指纹。</p>`;
  $('coverage').appendChild(coverage);
}
populate();bind();renderAll();
globalThis.__gradingDebug={engine,judge,select,step,visible,renderAll};
})();
