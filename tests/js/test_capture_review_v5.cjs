const REVIEW=require('node:path').resolve(__dirname,'../../tools/review');
/* G26 workbench: result evidence and player names stay proposals until a reviewer adopts them. Names are fictional. */
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const {packet:v3Packet,m}=require('./helpers/capture_review_harness.cjs');
const read=name=>fs.readFileSync(path.join(REVIEW,name),'utf8');
const extension=['capture_record_review.js','capture_record_review_v4.js','capture_result_evidence_v5.js'].map(read).join('\n');
const source=read('capture_review.js').replace('  init();\n})();',extension+
 '\n globalThis.test={getState:()=>state,validate,matchReview,updateMatch,saveManualResult,confirmedRecordField,recordGrade,recordExport,exportData,'+
 'adoptResultEvidence,resultEvidencePanel,playersPanel,savePlayer,clearPlayer,resultEvidenceStatus,recordIsComplete,bindResultEvidence,'+
 'reviewTodos,reviewTodosPanel,resultEvidenceMetrics,saveUnknownResult,saveRecordGrade,confirmRecordField,originalRecordField,updateFrame,renderStats,'+
 'getSelectedMatch:()=>selectedMatch};\n  init();\n})();');
function harness(packet,{storage=new Map(),confirmAnswer=true}={}){
 const dom=new Map(),alerts=[],navigation=[];
 const decode=s=>s.replace(/&quot;/g,'"').replace(/&#39;/g,"'").replace(/&lt;/g,'<').replace(/&gt;/g,'>').replace(/&amp;/g,'&');
 function element(id){
  if(!dom.has(id)){
   let html='',queries=new Map();
   const el={id,textContent:id==='capture-review-data'?JSON.stringify(packet):'',
    value:['page-filter','session-filter','frame-status','diagnostic-filter'].includes(id)?'all':id==='frame-view'?'single':'',
    hidden:['modal','matches-view'].includes(id),classList:{add(){},remove(){}},addEventListener(){},
    get innerHTML(){return html;},set innerHTML(value){html=value;queries.clear();},
    insertAdjacentHTML(position,value){el.innerHTML=position==='afterbegin'?value+html:html+value;},
    querySelectorAll(selector){
     if(queries.has(selector))return queries.get(selector);
     const attr=selector.match(/^\[(data-[\w-]+)\]$/)?.[1];if(!attr)return [];
     const buttons=[...html.matchAll(/<button\b([^>]*)>/g)].filter(x=>x[1].includes(attr+'='))
      .map(x=>({dataset:Object.fromEntries([...x[1].matchAll(/data-([\w-]+)="([^"]*)"/g)]
       .map(([,key,value])=>[key.replace(/-([a-z])/g,(_,c)=>c.toUpperCase()),decode(value)]))}));
     queries.set(selector,buttons);return buttons;
    },
    querySelector(selector){
     if(selector==='.record-topbar'&&html.includes('class="record-topbar"'))return {insertAdjacentHTML(position,value){
      el.innerHTML=html.replace(/<div class="record-topbar">[\s\S]*?<\/div>/,bar=>position==='beforebegin'?value+bar:bar+value);
     }};
     if(selector.startsWith('.players [data-player-side=')||selector==='section.result-evidence:not(.players)')
      return {scrollIntoView(){navigation.push(selector);},querySelector:()=>({focus(){navigation.push('focus:'+selector);}})};
     return null;
    }};
   dom.set(id,el);
  }
  return dom.get(id);
 }
 const ctx={document:{getElementById:element,querySelectorAll(){return[];},addEventListener(){}},
  localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
  alert:msg=>alerts.push(msg),confirm:()=>confirmAnswer,console,TextEncoder};
 vm.runInNewContext(source,ctx);return {api:ctx.test,element,alerts,storage,navigation};
}
const copy=v=>JSON.parse(JSON.stringify(v));
const base=copy(v3Packet);
base.batch.record_review_version=4;
base.batch.layout_rule={version:'jinge-bp-left-v1',our_side:'left',own_bp_pick_slots:[5,4,3,2,1]};
for(const p of base.match_records.records[0].teams.left.final_lineup)p.source.role='bp';
base.match_records.records[0].result={value:null,source:null,status:'unknown',missing_reason:'result_not_confirmed'};
// A history snapshot taken later in the same session, outside the match range.
const history={...copy(base.frames[1]),frame_id:'hist',sha256:'sha-hist',sequence:9,image_url:'hist.png',page_proposal:'result'};
base.frames.push(history);base.initial_review.frames.hist={status:'confirmed',page_type:'history',mode:'target',should_capture:'yes',note:''};
const row={level:'history_row',result:'win',frame_id:'hist',sha256:'sha-hist',sequence:9,row_index:2,bbox_px:[300,500,1900,670],
 alignment:{name:true,lineup_top3:4,time:true,ambiguous:false},crop_url:'crops/row2.png',time_text:'3分钟前',opponent_name:'Beta'};
const evidence=(entries,extra={})=>({fingerprint:'f'.repeat(64),proposals:[{match_id:'m',status:'proposal_for_unknown',human_result:null,evidence:entries}],
 uncaptured_rows:[],players:{m:{left:{name:'Alpha',server:'North',votes:5,frames:6},right:{name:'Beta',server:'South',votes:6,frames:6}}},layout_checks:[],...extra});
const withEvidence=(entries,extra)=>({...copy(base),result_evidence:evidence(entries,extra)});

// History-row evidence outside the match range can be adopted and survives reload and rebuilds without the evidence.
const page=withEvidence([row]),h=harness(page),a=h.api;
assert.equal(a.validate(a.getState()),true);
assert.equal(a.confirmedRecordField(m,a.matchReview(m),'result'),null,'evidence is not a fact before adoption');
assert.equal(a.resultEvidenceStatus(m,a.matchReview(m)).status,'pending');
assert.match(a.resultEvidencePanel(m,a.matchReview(m)),/历史战绩行[\s\S]*第 3 行[\s\S]*对手名一致[\s\S]*top-3 4\/5/);
assert.equal(a.adoptResultEvidence(m,0),true);
const adopted=a.confirmedRecordField(m,a.matchReview(m),'result');
assert.equal(adopted.value,'win');assert.equal(adopted.origin,'image_review');
assert.equal(JSON.stringify([adopted.source.frame_id,adopted.source.evidence_level,adopted.source.row_index]),'["hist","history_row",2]');
assert.equal(a.validate(a.getState()),true);
assert.match(a.resultEvidencePanel(m,a.matchReview(m)),/已采用/);
const exported=a.recordExport(m);
assert.equal(exported.result_evidence.status,'agrees');assert.equal(exported.result_evidence.adopted,true);
assert.equal(a.exportData().metrics.result_evidence.adopted,1);
const again=harness(page,{storage:h.storage});assert.equal(again.element('load-warning').textContent,'');
assert.equal(again.api.getState().revision,a.getState().revision,'reload keeps the adopted progress');
assert.equal(again.api.confirmedRecordField(m,again.api.matchReview(m),'result').value,'win');
const plainH=harness(copy(base),{storage:h.storage}),plain=plainH.api;assert.equal(plainH.element('load-warning').textContent,'');
assert.equal(plain.getState().revision,a.getState().revision);
assert.equal(plain.validate(plain.getState()),true,'a page without the evidence keeps adopted results valid');
assert.equal(plain.confirmedRecordField(m,plain.matchReview(m),'result').value,'win');
assert.equal(plain.resultEvidencePanel(m,plain.matchReview(m)),'');
const forged=copy(a.getState());forged.matches.m.record_review.fields.result.correction.source.row_index=3;
assert.equal(a.validate(forged),false,'an entry missing from the frozen evidence is rejected');
const forgedSha=copy(a.getState());forgedSha.matches.m.record_review.fields.result.correction.source.sha256='sha-other';
assert.equal(a.validate(forgedSha),false);
const outside=copy(a.getState());Object.assign(outside.matches.m.record_review.fields.result.correction.source,{evidence_level:'settlement_banner'});
delete outside.matches.m.record_review.fields.result.correction.source.row_index;
assert.equal(plain.validate(outside),false,'settlement evidence outside the match range is rejected');
const seeded=harness({...copy(page),initial_review:a.exportData()});assert.equal(seeded.element('load-warning').textContent,'');
assert.equal(seeded.api.confirmedRecordField(m,seeded.api.matchReview(m),'result').value,'win','an export with adopted evidence can seed a rebuilt page');
console.log('v5: history-row adoption outside the match range, reload, rebuild without evidence, forged sources OK');

// Weak evidence needs an explicit confirmation; conflicts and disagreements are never overwritten silently.
const tone={...row,level:'settlement_tone',frame_id:'result',sha256:'sha-result',sequence:2,redness:0.31};delete tone.row_index;
const declined=harness(withEvidence([tone]),{confirmAnswer:false}).api;
assert.equal(declined.adoptResultEvidence(m,0),false);
assert.equal(declined.confirmedRecordField(m,declined.matchReview(m),'result'),null);
const toneOk=harness(withEvidence([tone])).api;assert.equal(toneOk.adoptResultEvidence(m,0),true);
assert.equal(toneOk.confirmedRecordField(m,toneOk.matchReview(m),'result').source.evidence_level,'settlement_tone');
assert.equal(toneOk.validate(toneOk.getState()),true);
const conflict=harness(withEvidence([row,{...tone,result:'loss'}])),c=conflict.api;
assert.match(c.resultEvidencePanel(m,c.matchReview(m)),/互相矛盾/);
assert.equal(c.adoptResultEvidence(m,0),false);assert.equal(conflict.alerts.length,1);
assert.equal(c.resultEvidenceStatus(m,c.matchReview(m)).status,'conflict');
const human=harness(withEvidence([row]),{confirmAnswer:false}).api;
human.saveManualResult(m,'loss',null,'人工观赛');
assert.match(human.resultEvidencePanel(m,human.matchReview(m)),/不一致，未自动覆盖/);
assert.equal(human.resultEvidenceStatus(m,human.matchReview(m)).status,'disagrees');
assert.equal(human.adoptResultEvidence(m,0),false,'replacing a human result needs confirmation');
assert.equal(human.confirmedRecordField(m,human.matchReview(m),'result').value,'loss');
console.log('v5: weak evidence confirmation, conflict refusal and human-result disagreement OK');

// BP-forfeit rows are hints only.
const hinted=harness(withEvidence([],{uncaptured_rows:[{row_group_id:'row-1',result:'win',opponent_name:'Gamma',opponent_server:'East',
 interval:{text:'0分钟前'},hint:{kind:'possible_bp_forfeit_inside_match',match_ids:['m']},occurrences:[{frame_id:'hist',sequence:9,row_index:0,sha256:'sha-hist'}]}]})).api;
assert.match(hinted.resultEvidencePanel(m,hinted.matchReview(m)),/暂无胜负证据[\s\S]*BP 阶段退出/);
assert.equal(JSON.stringify(hinted.recordExport(m).result_evidence.forfeit_hints),'["row-1"]');
assert.equal(hinted.exportData().metrics.result_evidence.uncaptured_rows,1);
assert.equal(hinted.confirmedRecordField(m,hinted.matchReview(m),'result'),null);

// Player names: OCR candidates need confirmation; edits are recorded as manual; field reviews stay current.
const p=harness(withEvidence([row])),pa=p.api;
assert.match(pa.playersPanel(m,pa.matchReview(m)),/我方[\s\S]*Alpha[\s\S]*对方[\s\S]*Beta[\s\S]*识别候选/);
assert.equal(pa.recordExport(m).players,null);
const gradeBefore=pa.recordGrade(m,pa.matchReview(m),'lineup_left');
assert.equal(pa.savePlayer(m,'left','Alpha','North'),true);
assert.equal(pa.savePlayer(m,'right','Beta2','South'),true);
assert.equal(pa.savePlayer(m,'right','',null),false);
const players=pa.recordExport(m).players;
assert.equal(players.left.origin,'ocr_confirmed');assert.equal(players.right.origin,'manual');assert.equal(players.right.ocr_text,'Beta');
assert.equal(pa.recordGrade(m,pa.matchReview(m),'lineup_left'),gradeBefore,'names do not stale field reviews');
assert.equal(pa.validate(pa.getState()),true);
assert.equal(pa.exportData().metrics.result_evidence.players_confirmed,2);
const pReload=harness(copy(base),{storage:p.storage}).api;assert.equal(pReload.getState().revision,pa.getState().revision);assert.equal(pReload.recordExport(m).players.right.name,'Beta2');
const badPlayers=copy(pa.getState());badPlayers.matches.m.record_review.players.middle=players.left;
assert.equal(pa.validate(badPlayers),false);
const badOrigin=copy(pa.getState());badOrigin.matches.m.record_review.players.left.origin='automatic';
assert.equal(pa.validate(badOrigin),false,'unconfirmed OCR names are not stored');
assert.equal(pa.clearPlayer(m,'right'),true);assert.equal(Object.keys(pa.recordExport(m).players).join(),'left');
console.log('v5: forfeit hints, player-name confirmation/edit provenance, validation and persistence OK');

// A rebuilt packet adds OCR sources and disagreements without changing human confirmations or result adoption.
const newPage=withEvidence([row]),sourceFrame=base.frames[0];
newPage.result_evidence.fingerprint='e'.repeat(64);
const newCandidate=newPage.result_evidence.players.m.right;
Object.assign(newCandidate,{name:'BetaNew',votes:5,frames:6,page_type:'versus',sources:[
 {frame_id:sourceFrame.frame_id,sha256:sourceFrame.sha256,sequence:sourceFrame.sequence,page_type:'versus',ocr_text:'BetaNew\nSouth'}],
 alternatives:[{name:'BetaOther',server:'South',votes:1,sources:[
 {frame_id:sourceFrame.frame_id,sha256:sourceFrame.sha256,sequence:sourceFrame.sequence,page_type:'battle',ocr_text:'<script>unsafe</script>'}]}]});
const upgraded=harness(newPage,{storage:p.storage}),ua=upgraded.api;
assert.equal(upgraded.element('load-warning').textContent,'');
assert.equal(ua.getState().revision,pa.getState().revision);
assert.equal(ua.recordExport(m).players.left.name,'Alpha');
// Confirm a manual opponent on the old page, then change its OCR proposal again.
pa.savePlayer(m,'right','HumanBeta','South');
const retained=harness(newPage,{storage:p.storage}),ra=retained.api;
assert.equal(ra.recordExport(m).players.right.name,'HumanBeta');
assert.equal(ra.recordExport(m).players.right.origin,'manual');
assert.equal(ra.recordGrade(m,ra.matchReview(m),'lineup_left'),gradeBefore);
const rendered=ra.playersPanel(m,ra.matchReview(m));
assert.match(rendered,/value="HumanBeta"/);
assert.match(rendered,/对决页 #/);assert.match(rendered,/战斗页 #/);
assert.match(rendered,/存在不同读法，请看图核对/);assert.match(rendered,/其他读法：BetaOther/);
assert.match(rendered,/&lt;script&gt;unsafe&lt;\/script&gt;/);assert.doesNotMatch(rendered,/<script>/);
const button={dataset:{evidenceFrame:sourceFrame.frame_id}};
ra.bindResultEvidence({querySelectorAll:selector=>selector==='[data-evidence-frame]'?[button]:[]},m);
button.onclick();assert.equal(retained.element('modal-image').src,sourceFrame.image_url);
assert.equal(retained.element('modal').hidden,false);
const noCandidate=harness(withEvidence([],{players:{}})).api;
assert.match(noCandidate.playersPanel(m,noCandidate.matchReview(m)),/本次未提取到候选/);
const reEvidence=harness(newPage,{storage:h.storage}).api;
assert.equal(reEvidence.confirmedRecordField(m,reEvidence.matchReview(m),'result').value,'win');
assert.equal(reEvidence.getState().revision,a.getState().revision);
console.log('v5: OCR page/frame links, escaped disagreements, rebuilt-packet human names and results retained OK');

// G27c: the rendered queue routes into the existing editors/actions, and is recomputed after each live write.
const multi=withEvidence([row]),m2={...copy(m),match_id:'m2'};
multi.matches.push(m2);
multi.match_records.records.push({...copy(multi.match_records.records[0]),match_id:'m2',fingerprint:'record-2'});
multi.result_evidence.proposals.push({...copy(multi.result_evidence.proposals[0]),match_id:'m2'});
multi.result_evidence.players.m2=copy(multi.result_evidence.players.m); // same fictional people, separate confirmations
const frozenMulti=JSON.stringify(multi),q=harness(multi),qa=q.api;
const group=(api,name)=>api.reviewTodos().groups[name];
function clickTodo(h,matchId,target){
 const button=h.element('review-todos').querySelectorAll('[data-review-match]')
  .find(b=>b.dataset.reviewMatch===matchId&&b.dataset.reviewTarget===target);
 assert.ok(button,`rendered queue contains ${matchId}/${target}`);assert.equal(typeof button.onclick,'function');
 button.onclick();
}
assert.equal(group(qa,'players').length,4);
assert.equal(group(qa,'result_proposal').length,2);
assert.equal(group(qa,'fields').length,12);
assert.equal(qa.reviewTodos().reviewedUnknown,0);assert.equal(qa.reviewTodos().unreviewedUnknown,2);
assert.match(q.element('review-todos').innerHTML,/集中复核待办[\s\S]*未审核·胜负未知/);
assert.match(q.element('match-panel').innerHTML,/<div id="review-todos"><\/div><div class="record-topbar">/,
 'the entry is in the visible match panel, before the topbar; compact mode hides the stats aside');
assert.match(qa.reviewTodosPanel(),/^<details class="result-evidence" data-review-todos-panel>/,'the entry is collapsed to preserve the existing compact layout');
const untouched=JSON.stringify(qa.getState()),storageBefore=JSON.stringify([...q.storage]);
q.element('record-editor').hidden=false;
q.element('tab-frames').onclick();
clickTodo(q,'m2','player:left');
assert.equal(qa.getSelectedMatch(),'m2');assert.equal(q.element('matches-view').hidden,false);
assert.equal(q.element('frames-view').hidden,true);assert.equal(q.element('record-editor').hidden,true);
assert.ok(q.navigation.includes('.players [data-player-side="left"]'));
assert.ok(q.navigation.includes('focus:.players [data-player-side="left"]'));
assert.match(q.element('match-panel').innerHTML,/data-save-player="left"/,'existing player editor is rendered');
clickTodo(q,'m2','field:pick_right');
assert.equal(q.element('record-editor').hidden,false);assert.match(q.element('record-editor-body').innerHTML,/data-record-field="pick_right"/);
clickTodo(q,'m','evidence');
assert.equal(qa.getSelectedMatch(),'m');assert.equal(q.element('record-editor').hidden,true);
assert.ok(q.navigation.includes('section.result-evidence:not(.players)'));
assert.equal(JSON.stringify(qa.getState()),untouched,'navigation never confirms players, fields or results');
assert.equal(JSON.stringify([...q.storage]),storageBefore,'queue navigation does not persist anything');
assert.equal(qa.confirmedRecordField(m,qa.matchReview(m),'result'),null);

qa.savePlayer(m,'left','Alpha','North');qa.savePlayer(m,'right','Beta','South');
assert.equal(group(qa,'players').length,2);
assert.ok(group(qa,'players').every(t=>t.match_id==='m2'),'confirmations are never inherited by a same-name match');
assert.doesNotMatch(q.element('review-todos').innerHTML,/data-review-match="m" data-review-target="player:/);
qa.clearPlayer(m,'right');assert.equal(group(qa,'players').length,3);
assert.match(q.element('review-todos').innerHTML,/data-review-match="m" data-review-target="player:right"/);
qa.saveUnknownResult(m,'虚构测试：该局胜负无法确认');
assert.equal(qa.reviewTodos().reviewedUnknown,1);assert.equal(qa.reviewTodos().unreviewedUnknown,1);
assert.match(group(qa,'result_proposal').find(t=>t.match_id==='m').label,/已审核·胜负未知/);
assert.match(group(qa,'result_proposal').find(t=>t.match_id==='m2').label,/未审核·胜负未知/);
assert.equal(qa.confirmedRecordField(m,qa.matchReview(m),'result').value,null,'an explicit unknown is not auto-adopted');
qa.saveManualResult(m2,'win',null,'虚构测试：人工观赛确认');
assert.equal(group(qa,'result_binding').length,1);assert.equal(group(qa,'result_binding')[0].match_id,'m2');
assert.equal(group(qa,'result_proposal').length,1);
const beforeBinding=JSON.stringify(qa.getState());clickTodo(q,'m2','evidence');
assert.equal(JSON.stringify(qa.getState()),beforeBinding,'opening a binding todo does not adopt the matching evidence');
assert.equal(qa.confirmedRecordField(m2,qa.matchReview(m2),'result').source,null);
const adoptButton=q.element('match-panel').querySelectorAll('[data-adopt-evidence]')[0];
assert.equal(typeof adoptButton.onclick,'function');adoptButton.onclick();
assert.equal(qa.confirmedRecordField(m2,qa.matchReview(m2),'result').source.frame_id,'hist');
assert.equal(group(qa,'result_binding').length,0,'only the existing adopt button resolves a binding todo');
assert.doesNotMatch(q.element('review-todos').innerHTML,/data-review-match="m2" data-review-target="evidence"/);
assert.equal(qa.validate(qa.getState()),true);

qa.confirmRecordField(m,'lineup_left');
assert.ok(!group(qa,'fields').some(t=>t.match_id==='m'&&t.target==='field:lineup_left'));
qa.saveRecordGrade(m,'pick_right','missing',qa.originalRecordField(m,'pick_right'));
assert.match(group(qa,'fields').find(t=>t.match_id==='m'&&t.target==='field:pick_right').label,/已审核·仍缺项/);
qa.updateFrame(multi.frames[0],{page_type:'other'});
assert.match(group(qa,'fields').find(t=>t.match_id==='m'&&t.target==='field:lineup_left').label,/待复核·有缺项/);
assert.match(q.element('review-todos').innerHTML,/左侧最终阵容：待复核·有缺项/);
assert.equal(JSON.stringify(multi),frozenMulti,'review and queue actions never mutate the frozen packet/source facts');
assert.deepEqual([...q.storage.keys()],[...h.storage.keys()],'the existing storage key is retained');
assert.equal(Object.hasOwn(qa.getState(),'review_todos'),false,'the queue is never stored in review state');
const queueReload=harness(multi,{storage:q.storage});
assert.equal(queueReload.element('load-warning').textContent,'');
assert.equal(JSON.stringify(queueReload.api.reviewTodos()),JSON.stringify(qa.reviewTodos()),'reload derives the same queue from saved review facts');
q.element('reset').onclick();assert.equal(group(qa,'players').length,4);assert.equal(qa.reviewTodos().reviewedUnknown,0);
assert.match(q.element('review-todos').innerHTML,/玩家待确认：4 项/,'reset refreshes the rendered queue');
console.log('G27c: rendered todo navigation, existing editor/adopt action, live updates, no inherited players or automatic adoption, reset/reload OK');

assert.equal(group(c,'conflict').length,1);assert.equal(group(c,'result_proposal').length,0);
assert.equal(group(human,'conflict').length,1);assert.equal(group(human,'result_binding').length,0);
assert.equal(group(hinted,'forfeit').length,1);assert.equal(group(hinted,'result_proposal').length,0);
assert.equal(group(hinted,'result_binding').length,0,'BP-exit hints are not result evidence');
const old=harness(copy(base)),oa=old.api;
assert.match(old.element('review-todos').innerHTML,/集中复核待办/);
assert.equal(group(oa,'players').length,2);assert.equal(group(oa,'fields').length,6);
for(const k of ['result_proposal','result_binding','conflict','forfeit'])assert.equal(group(oa,k).length,0);
assert.equal(oa.resultEvidenceMetrics().fingerprint,null);assert.equal(oa.resultEvidenceMetrics().uncaptured_rows,0);
oa.saveUnknownResult(m,'虚构测试：旧包未采到结果');
assert.match(old.element('review-todos').innerHTML,/胜负未知：已审核 1 局／未审核 0 局/);
clickTodo(old,'m','player:right');oa.savePlayer(m,'right','Delta','West');
assert.equal(group(oa,'players').length,1);
clickTodo(old,'m','field:ban_left');assert.equal(old.element('record-editor').hidden,false);
assert.equal(oa.validate(oa.getState()),true);assert.equal(Object.hasOwn(oa.exportData(),'result_evidence_fingerprint'),false);
const escapedPacket=copy(base),oddId='m"<fictional>';
escapedPacket.matches[0].match_id=oddId;escapedPacket.match_records.records[0].match_id=oddId;
const escapedQueue=harness(escapedPacket);
assert.match(escapedQueue.element('review-todos').innerHTML,/m&quot;&lt;fictional&gt;/);
assert.doesNotMatch(escapedQueue.element('review-todos').innerHTML,/<fictional>/);
clickTodo(escapedQueue,oddId,'player:left');assert.equal(escapedQueue.api.getSelectedMatch(),oddId);
console.log('G27c: conflict/disagreement and BP-exit categories, no-evidence old packet, reviewed unknown vs unreviewed, escaped match links OK');

const emptyFact=harness(copy(base));
emptyFact.api.saveRecordGrade(m,'ban_left','missing',[]);
assert.equal(emptyFact.api.confirmedRecordField(m,emptyFact.api.matchReview(m),'ban_left').length,0);
assert.ok(group(emptyFact.api,'fields').some(t=>t.target==='field:ban_left'),'empty reviewed arrays remain missing facts');

const {recompute}=require('../../tools/review/verify_capture_review.cjs');
const adapterPacket=withEvidence([row]),adapterState=harness(adapterPacket).api.exportData();
const adapterHtml='<script id="capture-review-data" type="application/json">'+JSON.stringify(adapterPacket)+'</script><script>throw Error("untrusted HTML script executed")</script>';
const adapterBefore=JSON.stringify(adapterState);
assert.equal(recompute(adapterHtml,adapterState).revision,adapterState.revision);
assert.equal(JSON.stringify(adapterState),adapterBefore,'verification does not mutate the original export');
const tampered=copy(adapterState);tampered.assembled_matches[0].human_record.result={value:'win',source:null};
assert.throws(()=>recompute(adapterHtml,tampered),/cache differs from state/,'derived facts cannot override the saved state');
const wrongBatch=copy(adapterState);wrongBatch.manifest_fingerprint='other';
assert.throws(()=>recompute(adapterHtml,wrongBatch),/validation failed/);
console.log('G27 adapter: trusted state recomputation, tampered caches and wrong batch rejected, input HTML scripts ignored OK');

if(process.argv[2]){
 const html=fs.readFileSync(process.argv[2],'utf8'),real=JSON.parse(html.match(/<script id="capture-review-data" type="application\/json">([\s\S]*?)<\/script>/)[1]);
 const rh=harness(real),r=rh.api;
 assert.equal(rh.element('load-warning').textContent,'');assert.equal(r.validate(r.getState()),true);
 const metrics=r.exportData().metrics.result_evidence;
 assert.equal(metrics.agrees+metrics.disagrees+metrics.conflict+metrics.pending+metrics.no_evidence,real.matches.length,'result categories cover every match without assuming human outcomes');
 console.log('Real page:',JSON.stringify({revision:r.getState().revision,...metrics}));
}
