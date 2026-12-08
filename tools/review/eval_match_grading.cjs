'use strict';
const fs=require('node:fs'),crypto=require('node:crypto');
require('./grading_state.js');require('./match_grading_state.js');
function canonical(value){
  if(typeof value==='number'){
    if(!Number.isFinite(value)||Math.abs(value)>Number.MAX_SAFE_INTEGER)throw new Error('非有限或过大数值');
    const bytes=new ArrayBuffer(8);new DataView(bytes).setFloat64(0,value,false);
    return ['number',[...new Uint8Array(bytes)].map(byte=>byte.toString(16).padStart(2,'0')).join('')];
  }
  if(typeof value==='boolean')return ['bool',value];
  if(Array.isArray(value))return ['array',value.map(canonical)];
  if(value&&typeof value==='object')return ['object',Object.keys(value).sort().map(key=>[key,canonical(value[key])])];
  return value===null?['null']:['string',value];
}
function evaluate(packet,submission){
  const {prediction_fingerprint,generated_at,...payload}=packet;
  const digest=crypto.createHash('sha256').update(JSON.stringify(canonical(payload))).digest('hex');
  if(digest!==prediction_fingerprint)throw new Error('冻结预测的内容指纹不符');
  const review=MatchGrading.create(packet);if(submission)review.importReview(submission);
  return {batch_id:packet.batch_id,...review.report()};
}
module.exports={evaluate,canonical};
if(require.main===module){
  const [packetPath,reviewPath]=process.argv.slice(2);if(!packetPath)throw new Error('用法：node tools/review/eval_match_grading.cjs predictions.json [review.json]');
  const report=evaluate(JSON.parse(fs.readFileSync(packetPath,'utf8')),reviewPath?JSON.parse(fs.readFileSync(reviewPath,'utf8')):null);
  console.log(JSON.stringify(report,null,2));
}
