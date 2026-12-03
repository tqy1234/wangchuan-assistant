/* Read a frozen packet as data; execute only the repository's trusted review engine.
   No browser, storage, OCR, screenshots or production writes are involved. */
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
function recompute(page,review){
 const match=page.match(/<script\b[^>]*\bid=["']capture-review-data["'][^>]*>([\s\S]*?)<\/script>/i);
 if(!match)throw Error('frozen review packet not found');
 const packet=JSON.parse(match[1]);
 // Initial loading belongs to the page baseline; install the requested state after all v5 validators load.
 const read=n=>fs.readFileSync(path.join(__dirname,n),'utf8');
 const extensions=['capture_record_review.js','capture_record_review_v4.js','capture_result_evidence_v5.js'].map(read).join('\n');
 const marker='  init();\n})();';
 const base=read('capture_review.js');
 if(base.split(marker).length!==2)throw Error('review engine hook changed');
 const source=base.replace(marker,extensions+`\n
 if(!validate(globalThis.inputReview))throw Error('review state validation failed');
 state=migrate(globalThis.inputReview);
 globalThis.outputReview=exportData();
 })();`);
 const context={inputReview:review,TextEncoder,console:{log(){}},
  document:{getElementById:id=>({textContent:id==='capture-review-data'?JSON.stringify(packet):''})},
  localStorage:{getItem:()=>null,setItem(){throw Error('unexpected persist');}},
  alert(){throw Error('unexpected review alert');},confirm(){throw Error('unexpected confirmation');}};
 vm.runInNewContext(source,context,{timeout:30000});
 const result=JSON.parse(JSON.stringify(context.outputReview));
 // Derived caches cannot override the saved state; reject stale or edited exports.
 for(const key of ['assembled_matches','structured_matches','analysis_records','metrics']){
  if(JSON.stringify(review[key])!==JSON.stringify(result[key]))throw Error('review cache differs from state: '+key);
 }
 const packetFrames=new Map(packet.frames.map(f=>[f.frame_id,f]));
 for(const f of result.frame_reviews){
  const source=packetFrames.get(f.frame_id);
  if(!source||source.sha256!==f.sha256)throw Error('frame fingerprint mismatch');
  if(source.captured_at)f.captured_at=source.captured_at;
 }
 return result;
}
module.exports={recompute};
if(require.main===module){
 try{
  const [pageFile,reviewFile]=process.argv.slice(2);
  if(!pageFile||!reviewFile)throw Error('usage: node verify_capture_review.cjs REVIEW_PAGE REVIEW_EXPORT');
  process.stdout.write(JSON.stringify(recompute(fs.readFileSync(pageFile,'utf8'),JSON.parse(fs.readFileSync(reviewFile,'utf8')))));
 }catch(error){console.error(error.message);process.exitCode=1;}
}
