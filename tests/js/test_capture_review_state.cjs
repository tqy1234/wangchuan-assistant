const REVIEW=require('node:path').resolve(__dirname,'../../tools/review');
/* Exercise the offline review state without a browser or production data. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');

const source = fs.readFileSync(path.join(REVIEW, 'capture_review.js'), 'utf8')
  .replace('  init();\n})();', '  globalThis.__test = {updateFrame, updateMatch, classificationReport, matchReview, grade, binding, sha256, validate, migrate, selectCandidate, candidateText, text, keyboard, frameReview, filteredFrames, confirmFrame, state};\n  init();\n})();');
const frame = (id, seq, page, mode = 'unknown') => ({
  frame_id:id, session_id:'session', sequence:seq, sha256:'hash-'+id, image_url:'evidence/'+id+'.png',
  page_proposal:page, mode_proposal:mode, should_capture:page==='result'?'yes':'no', collector_page_hint:'unknown', match_id:'m1',
  full_model:{page_type:page,max_softmax:0.8,top1:page},
  session_excluded_model:{page_type:page,max_softmax:0.7},
  full_model_training_overlap:false,prediction_scope:'unseen_session',
});
const frames=[frame('other',1,'other'),frame('result',2,'result','target')];
const match={match_id:'m1',session_id:'session',first_sequence:1,last_sequence:2,
  evidence:{result:{frame_id:'result'}},frame_ids:['other','result']};
const batch={batch_id:'test',manifest_fingerprint:'manifest',assembly_fingerprint:'assembly'};
const dom=new Map();
function element(id){if(!dom.has(id))dom.set(id,{id,textContent:id==='capture-review-data'?JSON.stringify({batch,frames,matches:[match]}):'',
  value:['page-filter','frame-status','session-filter','diagnostic-filter'].includes(id)?'all':'',innerHTML:'',hidden:id==='modal',
  classList:{add(){},remove(){}},addEventListener(){},insertAdjacentHTML(){},querySelectorAll(){return[];}});return dom.get(id);}
const storage=new Map();
const context={document:{addEventListener(){},getElementById:element,querySelectorAll(){return[];}},
  localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
  alert:message=>{throw new Error('Unexpected alert: '+message)},console,TextEncoder};
vm.runInNewContext(source,context);
const core=context.__test;
assert.equal(core.sha256('测试-abc'),crypto.createHash('sha256').update('测试-abc').digest('hex'));
assert.equal(core.classificationReport().page_truth,0);
core.updateFrame(frames[0],{},true);
assert.equal(core.state.frames.other.status,'confirmed','unknown mode cannot suppress clear other page truth');
assert.equal(core.classificationReport().page_truth,1);
assert.equal(core.classificationReport().models.full_model_untrained_hash.correct,1);
assert.equal(core.classificationReport().mode_known,0);
core.updateFrame(frames[0],{page_type:'battle'});
assert.equal(core.state.frames.other.status,'unreviewed','editing reopens the frame');
assert.equal(core.classificationReport().page_truth,0);
assert.throws(()=>core.updateMatch(match,{status:'confirmed',mode:'target'}),/逐图核对/);
core.updateFrame(frames[1],{},true);
core.updateMatch(match,{status:'confirmed',mode:'target',result:'win'});
const r=core.matchReview(match),binding=core.binding(match,r,'result');
core.updateMatch(match,{scores:{result:{verdict:'correct',binding}}});
assert.equal(core.grade(match,core.matchReview(match),'result'),'correct');
core.updateMatch(match,{text_fields:{...core.matchReview(match).text_fields,result:'胜方结算'}});
assert.equal(core.grade(match,core.matchReview(match),'result'),'stale','text edit invalidates old grade');
assert.equal(core.validate(JSON.parse(JSON.stringify(core.state))),true);
const forged=JSON.parse(JSON.stringify(core.state));forged.assembly_fingerprint='other';
assert.equal(core.validate(forged),false,'wrong assembly cannot be imported');
const wrongEvidence=JSON.parse(JSON.stringify(core.state));wrongEvidence.matches.m1.evidence.result='other';
assert.equal(core.validate(wrongEvidence),false,'selected result requires an explicitly reviewed result page');
core.updateFrame(frames[1],{should_capture:'no'});
assert.equal(core.matchReview(match).status,'unreviewed','changing selected evidence reopens the match');
assert.equal(core.validate(JSON.parse(JSON.stringify(core.state))),true,'reopened state survives reload validation');
console.log('Capture review state: page truth, scope and stale grades OK');
