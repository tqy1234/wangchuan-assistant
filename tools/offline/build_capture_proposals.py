"""Read-only MLP page proposals and explicit match assembly; never confirms human facts.

classify freezes all capture frames and seed-v1 draft labels. assemble consumes an
explicit, hash-bound visual proposal, keeping its decisions separate from the MLP.
No UI, collector changes, database writes, or automatic reference promotion.
"""
from __future__ import annotations

import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'backend/src'), str(Path(__file__).resolve().parent)]


import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import sqlite3

from wangchuan_offline import page_models as model_core
from wangchuan_offline.page_models import CLASSES, CONFIG, canonical, digest, feature, freeze, infer, np, train
from PIL import Image

VERSION = 'capture_proposals_v1'
TARGETS = {'bp', 'versus', 'battle', 'result'}
ROLES = ('bp', 'versus', 'battle', 'result')


def write(path, value):
    freeze(path, value)


def read_lines(path):
    return [json.loads(line) for line in path.read_text('utf-8').splitlines() if line.strip()]


def write_lines(path, rows):
    content = ''.join(json.dumps(row, ensure_ascii=False, sort_keys=True) + '\n' for row in rows)
    if path.exists() and path.read_text('utf-8') != content:
        raise ValueError(f'Refusing to replace frozen proposals: {path}')
    path.write_text(content, 'utf-8')


def inside(data, relative):
    path = (data / relative).resolve()
    if not path.is_relative_to(data.resolve()):
        raise ValueError('Evidence path outside data directory')
    return path


def inventory(data):
    with closing(sqlite3.connect((data / 'assistant.db').as_uri() + '?mode=ro', uri=True)) as conn:
        conn.execute('PRAGMA query_only=ON')
        conn.execute('BEGIN')
        sessions = []
        for sid, start, end, status, raw, expected in conn.execute('''
            SELECT s.id,s.started_at,s.ended_at,s.status,s.data_json,c.expected_frames
            FROM capture_sessions s LEFT JOIN collector_sessions c ON c.id=s.id ORDER BY s.started_at,s.id'''):
            meta = json.loads(raw)
            sessions.append(dict(session_id=sid, remote_session_id=meta.get('remote_session_id'),
                                 started_at=start, ended_at=end, status=status, expected_frames=expected))
        rows = []
        for sid, fid, eid, seq, captured, raw, rel, sha, width, height in conn.execute('''
            SELECT f.session_id,f.id,f.evidence_id,f.position,f.captured_at,f.data_json,
                   e.relative_path,e.sha256,e.width,e.height
            FROM capture_frames f JOIN evidence e ON e.id=f.evidence_id
            JOIN capture_sessions s ON s.id=f.session_id ORDER BY s.started_at,s.id,f.position'''):
            d = json.loads(raw)
            if (d.get('id') != fid or d.get('sequence') != seq or d.get('sha256') != sha
                    or d.get('relative_path') != rel or d.get('evidence_id') != eid):
                raise ValueError(f'Database frame/evidence disagreement: {sid}:{seq}')
            rows.append(dict(session_id=sid, frame_id=fid, evidence_id=eid, sequence=seq,
                             captured_at=captured, relative_path=rel, sha256=sha, width=width, height=height,
                             collector_page_type=d.get('page_type'), collector_page_hint=d.get('page_hint')))
    if not rows:
        raise ValueError('No capture frames')
    for session in sessions:
        seqs = [r['sequence'] for r in rows if r['session_id'] == session['session_id']]
        session['frame_count'] = len(seqs)
        session['sequence_contiguous'] = seqs == list(range(1, len(seqs) + 1))
        session['complete_transfer'] = (session['status'] == 'received' and session['sequence_contiguous']
                                        and session['expected_frames'] == len(seqs))
    return rows, sessions


def label_inventory(data, rows):
    mapping = {(r['session_id'], r['sequence']): r for r in rows}
    labels, files, seen = [], {}, set()
    # These two files are frozen seed-v1 inputs. New review proposals never become training data implicitly.
    for name in ('2026-11-29-four-sessions.jsonl', '2026-11-30-b0689-draft.jsonl'):
        path = data / 'annotations/page-labels' / name
        files[str(path.relative_to(data))] = digest(path)
        for item in read_lines(path):
            key = item['session_id'], item['sequence']
            if key in seen or key not in mapping or item['label'] not in CLASSES:
                raise ValueError(f'Invalid/duplicate annotation: {key}')
            seen.add(key)
            if item['image_sha256'] != mapping[key]['sha256']:
                raise ValueError(f'Annotation hash mismatch: {key}')
            labels.append(item)
    hash_sessions = defaultdict(set)
    for row in rows:
        hash_sessions[row['sha256']].add(row['session_id'])
    shared = {sha for sha, sessions in hash_sessions.items() if len(sessions) > 1}
    eligible = [item for item in labels if item.get('training_eligible', True)
                and item['image_sha256'] not in shared]
    if not eligible:
        raise ValueError('No eligible training labels')
    return labels, eligible, files, sorted(shared)


def score(prob):
    top = int(prob.argmax())
    maximum = float(prob[top])
    return dict(top1=CLASSES[top], max_softmax=maximum,
                page_type=CLASSES[top] if maximum >= CONFIG['threshold'] else 'unknown',
                scores={key: float(value) for key, value in zip(CLASSES, prob)},
                threshold=CONFIG['threshold'], score_is_calibrated_probability=False)


def classify(data, output):
    output.mkdir(parents=True, exist_ok=True)
    rows, sessions = inventory(data)
    labels, eligible, files, shared = label_inventory(data, rows)
    config = {k: CONFIG[k] for k in ('seed', 'epochs', 'learning_rate', 'l2', 'hidden', 'optimizer',
              'standard_deviation_floor', 'feature', 'feature_dimension', 'threshold', 'missing_class_policy')}
    manifest = dict(version=VERSION, sessions=sessions, frames=rows, draft_labels=labels,
                    training_labels=eligible, label_files=files, config=config,
                    excluded_cross_session_hashes=shared, disabled_for_production=True,
                    source_sha256={Path(__file__).name: digest(Path(__file__)),
                                   'backend/src/wangchuan_offline/page_models.py': digest(Path(model_core.__file__))})
    manifest['fingerprint'] = hashlib.sha256(canonical(manifest)).hexdigest()
    write(output / 'manifest.json', manifest)
    xs = []
    for i, row in enumerate(rows):
        path = inside(data, row['relative_path'])
        if digest(path) != row['sha256']:
            raise ValueError(f'Evidence hash mismatch: {row["frame_id"]}')
        with Image.open(path) as image:
            if image.size != (row['width'], row['height']):
                raise ValueError('Evidence dimensions mismatch')
            xs.append(feature(image.convert('RGB')))
        if (i + 1) % 100 == 0:
            print(f'Verified and decoded {i+1}/{len(rows)}', flush=True)
    x = np.stack(xs)
    row_index = {(r['session_id'], r['sequence']): i for i, r in enumerate(rows)}
    indices = [row_index[(r['session_id'], r['sequence'])] for r in eligible]
    y = np.array([CLASSES.index(r['label']) for r in eligible])
    train_x = x[indices]
    full = train(train_x, y, 'mlp')
    all_probs = infer(x, full)
    models = output / 'models'
    models.mkdir(exist_ok=True)

    def save_model(name, model, training):
        fp = hashlib.sha256(canonical(training)).hexdigest()
        np.savez_compressed(models / (name + '.disabled.npz'), **model['params'],
                            mean=model['mean'], std=model['std'], present=model['present'],
                            classes=np.array(CLASSES), disabled_for_production=np.array(True),
                            training_fingerprint=np.array(fp), manifest_fingerprint=np.array(manifest['fingerprint']))
        return dict(model_id=name, training_fingerprint=fp, training_count=len(training),
                    training_session_ids=sorted({r['session_id'] for r in training}),
                    missing_training_classes=[c for c in CLASSES if not any(r['label'] == c for r in training)])

    full_meta = save_model('full-draft-v1', full, eligible)
    holdouts, model_info = {}, [full_meta]
    for sid in sorted({r['session_id'] for r in eligible}):
        keep = [i for i, r in enumerate(eligible) if r['session_id'] != sid]
        training = [eligible[i] for i in keep]
        model = train(train_x[keep], y[keep], 'mlp')
        meta = save_model('holdout-' + sid, model, training)
        test = [i for i, r in enumerate(rows) if r['session_id'] == sid]
        probs = infer(x[test], model)
        for i, p in zip(test, probs):
            holdouts[i] = dict(**score(p), **meta)
        model_info.append(meta)
        print(f'Finished whole-session holdout {sid}', flush=True)
    draft_map = {(r['session_id'], r['sequence']): r for r in labels}
    training_hashes = {r['image_sha256'] for r in eligible}
    predictions = []
    for i, row in enumerate(rows):
        key = row['session_id'], row['sequence']
        proposal = dict(row, draft_label=draft_map.get(key), review_status='unreviewed',
                        user_confirmed=False, full_model=dict(**score(all_probs[i]), **full_meta),
                        full_model_training_overlap=row['sha256'] in training_hashes)
        proposal['session_excluded_model'] = holdouts.get(i, dict(**score(all_probs[i]), **full_meta))
        proposal['prediction_scope'] = 'whole_session_holdout' if i in holdouts else 'unseen_session'
        predictions.append(proposal)
    write_lines(output / 'predictions.jsonl', predictions)
    write(output / 'models.json', model_info)
    summary = dict(frames=len(rows), session_count=len(sessions), image_hashes_verified=len(rows),
                   eligible_training_drafts=len(eligible), user_confirmed_training_labels=sum(r.get('user_confirmed') is True for r in eligible),
                   manifest_fingerprint=manifest['fingerprint'], classification_accuracy=None,
                   sessions=[dict(s, full_model_counts=dict(Counter(r['full_model']['page_type'] for r in predictions if r['session_id']==s['session_id'])),
                                  session_excluded_counts=dict(Counter(r['session_excluded_model']['page_type'] for r in predictions if r['session_id']==s['session_id'])))
                             for s in sessions])
    write(output / 'classification-summary.json', summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def capture_decision(page, mode, selected):
    if page not in TARGETS | {'other', 'unknown'} or mode not in {'target', 'non_target', 'unknown'}:
        raise ValueError('Invalid page/mode proposal')
    if page == 'other' or mode == 'non_target':
        return 'no', 'outside_demo_scope'
    if page == 'unknown' or mode == 'unknown':
        return 'review', 'page_or_mode_unconfirmed'
    if selected:
        return 'yes', 'selected_match_evidence'
    return 'no', 'redundant_or_incomplete_candidate'


def assemble(data, output, proposal_path):
    manifest = json.loads((output / 'manifest.json').read_text('utf-8'))
    predictions = read_lines(output / 'predictions.jsonl')
    proposal = json.loads(proposal_path.read_text('utf-8'))
    if proposal['manifest_fingerprint'] != manifest['fingerprint']:
        raise ValueError('Assembly proposal has wrong input fingerprint')
    mapping = {(r['session_id'], r['sequence']): r for r in predictions}
    overlays = {}
    for item in proposal.get('frames', []):
        key = item['session_id'], item['sequence']
        if key in overlays or key not in mapping or item['sha256'] != mapping[key]['sha256']:
            raise ValueError('Duplicate, unknown or hash-mismatched visual proposal')
        if item.get('user_confirmed') or item.get('review_status') == 'confirmed':
            raise ValueError('Assistant assembly cannot claim human confirmation')
        overlays[key] = item
    combined = []
    for row in predictions:
        item = overlays.get((row['session_id'], row['sequence']), {})
        draft = row.get('draft_label') or {}
        page = item.get('page_type', draft.get('label', row['full_model']['page_type']))
        combined.append(dict(row, page_proposal=page, mode_proposal=item.get('mode', 'unknown'),
                             proposal_basis='assistant_visual_review' if item else 'existing_assistant_draft' if draft else 'mlp_full_draft_v1',
                             visual_note=item.get('note', ''), subtype=item.get('subtype', draft.get('subtype')),
                             match_id=None, selected_for_match=False, assembly_roles=[]))
    mapping = {(r['session_id'], r['sequence']): r for r in combined}
    matches, assigned, selected_ids = [], set(), set()
    for spec in proposal.get('matches', []):
        sid, first, last = spec['session_id'], spec['first_sequence'], spec['last_sequence']
        mid = spec['match_id']
        if mid in {m['match_id'] for m in matches} or type(first) is not int or type(last) is not int or first > last:
            raise ValueError('Invalid match ID/range')
        members = [mapping.get((sid, seq)) for seq in range(first, last + 1)]
        if not members or any(r is None for r in members):
            raise ValueError('Match range crosses a gap or a session boundary')
        ids = {r['frame_id'] for r in members}
        if ids & assigned:
            raise ValueError('A frame cannot belong to two candidate matches')
        assigned |= ids
        evidence = {}
        for role, seq in spec.get('selected', {}).items():
            if role not in ROLES or type(seq) is not int or not first <= seq <= last:
                raise ValueError('Evidence role/sequence outside candidate match')
            row = mapping[(sid, seq)]
            if row['page_proposal'] != role or row['mode_proposal'] != 'target':
                raise ValueError('Selected evidence must match target page and mode proposal')
            if row['frame_id'] in selected_ids:
                raise ValueError('Duplicate selected evidence')
            selected_ids.add(row['frame_id'])
            row['selected_for_match'] = True
            row['assembly_roles'].append(role)
            evidence[role] = {k: row[k] for k in ('frame_id', 'session_id', 'sequence', 'sha256', 'relative_path')}
        sequence_order = [evidence[k]['sequence'] for k in ROLES if k in evidence]
        if sequence_order != sorted(sequence_order):
            raise ValueError('Evidence chronology must be BP -> versus -> battle -> result')
        outcome = spec.get('result_proposal')
        if outcome not in (None, 'win', 'loss') or outcome is not None and 'result' not in evidence:
            raise ValueError('Win/loss requires direct result evidence')
        for row in members:
            row['match_id'] = mid
        missing = [role for role in ROLES if role not in evidence]
        slots = []
        for side in ('left', 'right'):
            for slot in range(1, 6):
                slots.append(dict(screen_side=side, slot_index=slot, character_id=None, character_name=None,
                                  missing_reason='identity_not_reviewed' if 'bp' in evidence else 'not_captured',
                                  evidence=evidence.get('bp'), review_status='unreviewed'))
        matches.append(dict(match_id=mid, session_id=sid, first_sequence=first, last_sequence=last,
                            frame_ids=[r['frame_id'] for r in members], evidence=evidence,
                            mode_proposal=spec.get('mode_proposal', 'unknown'), mode_confirmed=False,
                            group_confirmation='unreviewed', our_side=None, bp_slots=slots,
                            bp_completion_proposal=spec.get('bp_completion_proposal', 'unknown'),
                            result=None, result_proposal=outcome, result_evidence=evidence.get('result'),
                            missing_roles=missing, notes=spec.get('notes', ''), text_review_status='unreviewed',
                            candidate_four_roles_present=not missing, confirmed_four_roles_complete=False))
    for row in combined:
        row['should_capture'], row['capture_reason'] = capture_decision(row['page_proposal'], row['mode_proposal'], row['selected_for_match'])
    identity = hashlib.sha256(canonical(dict(proposal=proposal, predictions_sha256=digest(output / 'predictions.jsonl'),
                                            source_sha256=digest(Path(__file__))))).hexdigest()
    folder = output / 'assemblies' / identity[:16]
    folder.mkdir(parents=True, exist_ok=True)
    write(folder / 'assembly-input.json', proposal)
    write_lines(folder / 'frames.jsonl', combined)
    write(folder / 'matches.json', dict(schema_version=1, kind='unconfirmed-match-proposals',
          fingerprint=identity, manifest_fingerprint=manifest['fingerprint'], matches=matches,
          ungrouped_frame_ids=[r['frame_id'] for r in combined if r['match_id'] is None]))
    lines = ['# 多批次对局文本草稿', '', '所有分组、页面和胜负均待人工确认；MLP原始输出保留于 predictions.jsonl。', '',
             f'共 {len(combined)} 张帧，{len(matches)} 个候选局；人工确认局数 0。', '']
    for match in matches:
        lines += [f'## {match["match_id"]}', '',
                  f'会话 `{match["session_id"]}`，序号 {match["first_sequence"]}–{match["last_sequence"]}；分组待确认。', '',
                  f'结果：未知；目视提案：{match["result_proposal"] or "无明确胜败证据"}。', '',
                  f'BP双方十槽身份及我方侧待审核；完成度提案：{match["bp_completion_proposal"]}。', '']
        for role in ROLES:
            ref = match['evidence'].get(role)
            lines.append(f'- {role}：[{ref["sequence"]}]({inside(data, ref["relative_path"])})；frame_id={ref["frame_id"]}；sha256={ref["sha256"]}' if ref else f'- {role}：未选到可用证据。')
        lines += ['', match['notes'], '']
    text = '\n'.join(lines)
    path = folder / 'matches.md'
    if path.exists() and path.read_text('utf-8') != text:
        raise ValueError('Refusing to overwrite match text')
    path.write_text(text, 'utf-8')
    summary = dict(frame_count=len(combined), grouped_frames=len(assigned), ungrouped_frames=len(combined)-len(assigned),
                   matches=len(matches), selected_frames=len(selected_ids),
                   should_capture=dict(Counter(r['should_capture'] for r in combined)),
                   page_proposals=dict(Counter(r['page_proposal'] for r in combined)), human_reviewed_frames=0,
                   human_confirmed_matches=0, text_accuracy=None, assembly_fingerprint=identity,
                   text_sha256=digest(path), output=str(folder))
    write(folder / 'summary.json', summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('classify', 'assemble'))
    parser.add_argument('--data-dir', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--proposal', type=Path)
    args = parser.parse_args()
    if args.command == 'classify':
        classify(args.data_dir.resolve(), args.output_dir.resolve())
    else:
        if args.proposal is None:
            parser.error('assemble requires --proposal')
        assemble(args.data_dir.resolve(), args.output_dir.resolve(), args.proposal)


if __name__ == '__main__':
    main()
