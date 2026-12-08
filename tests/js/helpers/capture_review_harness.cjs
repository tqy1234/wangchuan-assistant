/* Pure synthetic fixtures: importing this module runs no tests. */
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const assets=path.resolve(__dirname,'../../../tools/review');
const base=fs.readFileSync(path.join(assets,'capture_review.js'),'utf8');
const extension=fs.readFileSync(path.join(assets,'capture_record_review.js'),'utf8')+'\n'+fs.readFileSync(path.join(assets,'capture_record_review_v4.js'),'utf8');
const source=base.replace('  init();\n})();',extension+'\n globalThis.test={getState:()=>state,validate,migrate,classificationReport,matchReview,updateMatch,updateFrame,recordGrade,recordBinding,recordIsComplete,recordAnalysisReady,recordFactsComplete,saveManualResult,confirmedRecordField,confirmAssembledRecord,saveRecordGrade,recordExport,exportData,humanRecordText,effectiveRecordField,assignPick,pendingPickPeople,pickOptions,recordSection,confirmRecordField,acceptVisibleBans,originalRecordField,saveUnknownResult,saveNoBan,recordAssociationCurrent,fieldReviewed,factVerdict,finishRecord};\n  init();\n})();');
function harness(packet,storage=new Map()){
 const dom=new Map(),alerts=[];
 function element(id){if(!dom.has(id))dom.set(id,{id,textContent:id==='capture-review-data'?JSON.stringify(packet):'',
 value:['page-filter','session-filter','frame-status','diagnostic-filter'].includes(id)?'all':id==='frame-view'?'single':'',
 hidden:['modal','matches-view'].includes(id),innerHTML:'',classList:{add(){},remove(){}},
 addEventListener(){},insertAdjacentHTML(){},querySelectorAll(){return[];}});return dom.get(id);}
 const ctx={document:{getElementById:element,querySelectorAll(){return[];},addEventListener(){}},localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
 alert:m=>alerts.push(m),confirm:()=>true,console,TextEncoder};vm.runInNewContext(source,ctx);return {api:ctx.test,element,alerts,storage};
}
const frames=[['bp',1,'bp'],['result',2,'result']].map(([id,sequence,page])=>({frame_id:id,sequence,session_id:'s',sha256:'sha-'+id,image_url:id+'.png',page_proposal:page,mode_proposal:'target',should_capture:'yes',full_model:{page_type:page,max_softmax:.9},session_excluded_model:{page_type:page,max_softmax:.8},prediction_scope:'unseen_session',full_model_training_overlap:false}));
const m={match_id:'m',session_id:'s',first_sequence:1,last_sequence:2,evidence:{bp:{frame_id:'bp'},result:{frame_id:'result'}}};
const bySource=(side,i)=>({item_id:`i:${side}:${i}`,frame_id:'bp',sha256:'sha-bp',role:'bp_process',screen_side:side,slot_index:i,bbox_px:[0,0,10,10],crop_sha256:`crop${side}${i}`});
const people=side=>Array.from({length:5},(_,i)=>({name:side+i,character_id:side+i,status:'proposed',source:bySource(side,i+1),missing_reason:null}));
const unknown=i=>({pick_no:i+1,name:null,character_id:null,source:null,status:'unknown',order_status:'unknown',missing_reason:'lock_sequence_not_observed'});
const teams=Object.fromEntries(['left','right'].map(side=>[side,{final_lineup:people(side),bans:[{...people(side)[0],action_by:side}],picks:Array.from({length:5},(_,i)=>unknown(i))}]));
const items=Object.entries(teams).flatMap(([side,t])=>t.final_lineup.map(p=>({item_id:p.source.item_id,frame_id:'bp',source_sha256:'sha-bp',role:'bp_process',screen_side:side,slot_index:p.source.slot_index,crop_sha256:p.source.crop_sha256,bbox_px:[0,0,10,10],candidates:[]})));
const record={match_id:'m',session_id:'s',first_sequence:1,last_sequence:2,mode:'target',teams,result:{value:'win',source:{frame_id:'result',sha256:'sha-result'}},notes:[],battle:null,process_frames:['bp'],fingerprint:'record'};
const legacy={kind:'capture-review',schema_version:1,batch_id:'b',manifest_fingerprint:'manifest',assembly_fingerprint:'assembly',revision:968,frames:Object.fromEntries(frames.map(f=>[f.frame_id,{status:'confirmed',page_type:f.page_proposal,mode:'target',should_capture:'yes',note:''}])),matches:{},history:[]};
const packet={batch:{batch_id:'b',manifest_fingerprint:'manifest',assembly_fingerprint:'assembly',candidate_fingerprint:'candidate',record_fingerprint:'records',review_rules:[]},frames,matches:[m],initial_review:legacy,identities:{items:[]},match_records:{records:[record],items}};

module.exports={harness,packet,m,people,frames};
