'use strict';
const REVIEW=require('node:path').resolve(__dirname,'../../tools/review');
/* node tests/js/test_grading_state.cjs — pure grading engine checks, no browser needed. */

const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const source = fs.readFileSync(path.join(REVIEW, 'grading_state.js'), 'utf8');
const context = vm.createContext({});
new vm.Script(source).runInContext(context);
const { createEngine } = context.GradingCore;

const catalog = [{ id: 'a', name: '甲' }, { id: 'b', name: '乙' }, { id: 'c', name: '丙' }];
const candidate = id => ({ character_id: id, character_name: catalog.find(c => c.id === id).name, asset_id: 'asset-' + id });
function packet() {
  return {
    batch_id: 'batch-1', prediction_fingerprint: 'fp-1', reference_asset_count: 3, reference_character_count: 3,
    sources: [{ image_id: 'img1', sha256: 's1' }],
    catalog,
    items: [
      { item_id: 'img1:r1', image_id: 'img1', page_type: 'bp_complete', cohort: 'new_unlabeled', region_kind: 'bp_art', quality_flags: [], decision: 'geometry_supported_candidate', candidates: [candidate('a'), candidate('b')] },
      { item_id: 'img1:r2', image_id: 'img1', page_type: 'bp_complete', cohort: 'new_unlabeled', region_kind: 'bp_art', quality_flags: ['low_resolution'], decision: 'unknown', candidates: [candidate('b')] },
      { item_id: 'img1:r3', image_id: 'img1', page_type: 'versus', cohort: 'regression_known', region_kind: 'versus_art', quality_flags: [], decision: 'unknown', candidates: [] },
    ],
  };
}

const data = packet();
const engine = createEngine(data);
assert.equal(engine.statistics().total, 3);
assert.equal(engine.statistics().reviewed, 0);
assert.equal(engine.statistics().top1_rate, null);
assert.equal(engine.state.lastExportedRevision, -1);

// Predictions are frozen against accidental edits.
assert.throws(() => { data.items[0].candidates[0].character_name = '篡改'; }, TypeError);
assert.throws(() => { data.items[0].candidates.push(candidate('c')); }, TypeError);

// Judging requires the crop to be declared usable.
assert.throws(() => engine.judge('img1:r1', 'correct'), /确认裁剪/);
engine.updateDraft('img1:r1', { usable: true });
engine.judge('img1:r1', 'correct');
let stats = engine.statistics();
assert.equal(stats.correct, 1);
assert.equal(stats.top1_rate, 1);
assert.equal(stats.supported_precision, 1);
assert.equal(engine.exportReview().judgments['img1:r1'].ground_truth_character_id, 'a');

// Editing a judged item reopens it without losing the revision trail.
engine.updateDraft('img1:r1', { note: '再看看' });
assert.equal(engine.state.judgments['img1:r1'], undefined);
assert.equal(engine.statistics().reviewed, 0);
assert.ok(engine.state.history.some(event => event.action === 'reopen'));
assert.equal(engine.undo(), 'img1:r1');
assert.equal(engine.state.judgments['img1:r1'].verdict, 'correct');

// Wrong-answer corrections must not contradict the original top candidate.
engine.updateDraft('img1:r2', { usable: true, answer_name: '乙' });
assert.throws(() => engine.judge('img1:r2', 'wrong'), /矛盾/);
engine.updateDraft('img1:r2', { answer_name: '丙' });
engine.judge('img1:r2', 'wrong');
stats = engine.statistics();
assert.equal(stats.wrong, 1);
assert.equal(stats.top3_hits, 1);
assert.equal(stats.top3_rate, 0.5);
assert.equal(stats.rejected_but_known, 1);

// Unknown and bad-crop verdicts need a reason and leave the scoring denominator.
assert.throws(() => engine.judge('img1:r3', 'unknown'), /原因/);
engine.updateDraft('img1:r3', { note: '太小看不清' });
engine.judge('img1:r3', 'unknown');
engine.updateDraft('img1:r3', { note: '裁剪偏移' });
engine.judge('img1:r3', 'bad_crop');
stats = engine.statistics();
assert.equal(stats.scoreable, 2);
assert.equal(stats.bad_crop, 1);
assert.equal(engine.grouped('cohort').regression_known.bad_crop, 1);

// A missed detection with a supplied truth is recorded as wrong, not unknown.
engine.clear('img1:r3');
engine.updateDraft('img1:r3', { usable: true, answer_name: '丙' });
engine.judge('img1:r3', 'wrong');
assert.equal(engine.state.judgments['img1:r3'].original_top1_id, null);

// Export → fresh engine → identical judgments; foreign or stale files are rejected.
const exported = engine.exportReview();
assert.equal(exported.original_predictions_modified, false);
const restored = createEngine(packet());
restored.importReview(JSON.parse(JSON.stringify(exported)));
assert.deepEqual(Object.keys(restored.state.judgments).sort(), Object.keys(engine.state.judgments).sort());
assert.equal(restored.statistics().wrong, 2);
assert.throws(() => restored.importReview({ ...exported, prediction_fingerprint: 'other' }), /批次/);
assert.throws(() => restored.importReview({ ...exported, batch_id: 'other' }), /批次/);
assert.throws(() => restored.importReview({ ...exported, source_fingerprints: [{ image_id: 'img1', sha256: 'changed' }] }), /原图/);
restored.updateDraft('img1:r1', { note: '未导出的新修改' });
const stale = JSON.parse(JSON.stringify(exported));
stale.revision -= 1;
assert.throws(() => restored.importReview(stale), /未导出/);
assert.equal(restored.state.judgments['img1:r2'].verdict, 'wrong', 'failed imports leave progress intact');
const tampered = JSON.parse(JSON.stringify(exported));
tampered.judgments['img1:r1'].ground_truth_character_id = 'b';
assert.throws(() => createEngine(packet()).importReview(tampered), /不一致|矛盾|名士|判对/);
console.log('PASS: frozen predictions, usable gate, reopen/undo, contradiction checks, unknown reasons, missed detections, scoring denominators, grouped stats, export/import round-trip and stale/foreign/tampered rejection.');
