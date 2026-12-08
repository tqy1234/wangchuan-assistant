"""Offline feature/training/evaluation kernel. NumPy is optional, never loaded by capture.

Frozen dataset selection and report orchestration remain in the experiment CLI.
Numerical operations and canonical encoding retain their previous definitions.
"""
from __future__ import annotations
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path

for _key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS'):
    os.environ[_key] = '1'
import numpy as np
from PIL import Image
from wangchuan_collector import anchors

CLASSES = ['bp', 'versus', 'battle', 'other', 'result']


COLS = CLASSES + ['unknown', 'lobby', 'friends']


CONFIG = dict(seed=20261130, epochs=160, learning_rate=.003, l2=.001,
              hidden=48, optimizer='full_batch_Adam', beta1=.9, beta2=.999,
              adam_epsilon=1e-8, class_weight='inverse_training_frequency',
              standard_deviation_floor=.02, standardization='training_fold_only',
              feature='32x18 RGB plus sum absolute gray horizontal/vertical differences; bilinear; /255',
              feature_dimension=2304, threshold=.8, anchor_limit_per_class=3,
              feature_sets=('v1', 'v2'),
              feature_v2='v1 plus per-class anchor max NCC (bp/versus/battle; -1 when absent), top1 and top1-top2 margin; references from the training fold only',
              feature_v2_dimension=2309,
              anchor_selection='sorted(session_id,sequence); unique hash within class; evenly spaced floor indices',
              missing_class_policy='mask logits before softmax; never invent negative-only result training',
              split='leave_one_whole_session_out', cross_session_identical_hash='exclude every occurrence',
              disabled_for_production=True)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def counts(rows):
    c = Counter(r['label'] for r in rows)
    return {k: c[k] for k in CLASSES}


def freeze(path, value):
    if path.exists():
        if json.loads(path.read_text('utf-8')) != value:
            raise ValueError(f'Frozen inputs/config/source changed: {path}; use a separately named experiment directory')
    else:
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', 'utf-8')


def feature(image):
    rgb = np.asarray(image.resize((32, 18), Image.Resampling.BILINEAR), dtype=np.float32) / 255.
    gray = rgb @ np.array([.299, .587, .114], dtype=np.float32)
    edge = np.abs(np.diff(gray, axis=0, prepend=gray[:1])) + np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
    return np.concatenate((rgb.ravel(), edge.ravel()))


def probabilities(x, params, present):
    if 'W1' in params:
        hidden = np.tanh(x @ params['W1'] + params['b1'])
        logits = hidden @ params['W2'] + params['b2']
    else:
        hidden = None
        logits = x @ params['W'] + params['b']
    logits[:, ~present] = -1e9
    logits -= logits.max(axis=1, keepdims=True)
    probs = np.exp(logits)
    probs /= probs.sum(axis=1, keepdims=True)
    return probs, hidden


def train(x, y, kind):
    mean, std = x.mean(axis=0), np.maximum(x.std(axis=0), CONFIG['standard_deviation_floor'])
    x = (x - mean) / std
    frequencies = np.bincount(y, minlength=len(CLASSES))
    present = frequencies > 0
    weights = 1. / frequencies[y].astype(np.float32)
    weights /= weights.sum()
    rng = np.random.default_rng(CONFIG['seed'])
    d, k, h = x.shape[1], len(CLASSES), CONFIG['hidden']
    if kind == 'linear':
        params = dict(W=np.zeros((d, k), np.float32), b=np.zeros(k, np.float32))
    else:
        params = dict(W1=(rng.standard_normal((d, h)) / np.sqrt(d)).astype(np.float32),
                      b1=np.zeros(h, np.float32),
                      W2=(rng.standard_normal((h, k)) / np.sqrt(h)).astype(np.float32), b2=np.zeros(k, np.float32))
    m = {k: np.zeros_like(v) for k, v in params.items()}
    v = {k: np.zeros_like(value) for k, value in params.items()}
    for step in range(1, CONFIG['epochs'] + 1):
        probs, hidden = probabilities(x, params, present)
        delta = probs.copy()
        delta[np.arange(len(y)), y] -= 1
        delta *= weights[:, None]
        if kind == 'linear':
            grads = dict(W=x.T @ delta, b=delta.sum(axis=0))
        else:
            dh = (delta @ params['W2'].T) * (1 - hidden ** 2)
            grads = dict(W2=hidden.T @ delta, b2=delta.sum(axis=0), W1=x.T @ dh, b1=dh.sum(axis=0))
        for key in params:
            grad = grads[key] + (CONFIG['l2'] * params[key] if key.startswith('W') else 0)
            m[key] = .9 * m[key] + .1 * grad
            v[key] = .999 * v[key] + .001 * grad * grad
            params[key] -= CONFIG['learning_rate'] * (m[key] / (1 - .9 ** step)) / (np.sqrt(v[key] / (1 - .999 ** step)) + 1e-8)
    return dict(params=params, mean=mean, std=std, present=present)


def infer(x, model):
    return probabilities((x - model['mean']) / model['std'], model['params'], model['present'])[0]


def evaluate(truth, pred):
    matrix = [[sum(a == row and b == col for a, b in zip(truth, pred)) for col in COLS] for row in CLASSES]
    per_class = {}
    for i, label in enumerate(CLASSES):
        denominator = truth.count(label)
        predicted = pred.count(label)
        per_class[label] = dict(denominator=denominator, correct=matrix[i][i],
                               recall=matrix[i][i] / denominator if denominator else None,
                               predicted=predicted, precision=matrix[i][i] / predicted if predicted else None)
    targets = set(CLASSES) - {'other'}
    accepted = sum(p != 'unknown' for p in pred)
    correct = sum(t == p for t, p in zip(truth, pred))
    return dict(n=len(truth), row_labels=CLASSES, column_labels=COLS, confusion=matrix, per_class=per_class,
                correct=correct, accuracy=correct / len(truth),
                macro_recall=float(np.mean([v['recall'] for v in per_class.values() if v['denominator']])),
                accepted=accepted, coverage=accepted / len(truth),
                accepted_accuracy=correct / accepted if accepted else None,
                other_denominator=truth.count('other'),
                other_false_accept_target=sum(t == 'other' and p in targets for t, p in zip(truth, pred)),
                other_rejected_unknown=sum(t == 'other' and p == 'unknown' for t, p in zip(truth, pred)),
                target_denominator=sum(t in targets for t in truth),
                target_rejected_unknown=sum(t in targets and p == 'unknown' for t, p in zip(truth, pred)),
                target_predicted_other=sum(t in targets and p == 'other' for t, p in zip(truth, pred)),
                target_missed_acceptance=sum(t in targets and p not in targets for t, p in zip(truth, pred)),
                target_wrong_target=sum(t in targets and p in targets and t != p for t, p in zip(truth, pred)))


def compare_feature_sets(aggregated):
    """Apply the L1 acceptance rule in tech-spec 8.17.5 to every v1/v2 pair."""
    def row(name):
        v = aggregated.get(name)
        if v is None:
            return None
        return dict(correct=v['correct'], n=v['n'], accuracy=v['accuracy'], macro_recall=v['macro_recall'],
                    other_false_accept=v['other_false_accept_target'], other_denominator=v['other_denominator'],
                    target_rejected_unknown=v['target_rejected_unknown'], target_denominator=v['target_denominator'],
                    target_predicted_other=v['target_predicted_other'], coverage=v['coverage'],
                    accepted_accuracy=v['accepted_accuracy'],
                    per_class_recall={k: v['per_class'][k]['recall'] for k in ('bp', 'versus', 'battle')})

    pairs = {}
    for kind in ('linear', 'mlp'):
        for suffix in ('argmax', 'fixed_08'):
            baseline, candidate = row(f'{kind}_{suffix}'), row(f'v2_{kind}_{suffix}')
            if baseline is None or candidate is None:
                continue
            improves = (candidate['accuracy'] >= baseline['accuracy']
                        and candidate['other_false_accept'] <= baseline['other_false_accept']
                        and candidate['target_rejected_unknown'] <= baseline['target_rejected_unknown'])
            pairs[f'{kind}_{suffix}'] = dict(
                baseline=baseline, candidate=candidate,
                delta_accuracy=candidate['accuracy'] - baseline['accuracy'],
                delta_other_false_accept=candidate['other_false_accept'] - baseline['other_false_accept'],
                delta_target_rejected_unknown=(candidate['target_rejected_unknown']
                                               - baseline['target_rejected_unknown']),
                candidate_not_worse=improves,
                per_class_recall_gate={k: (None if v is None else v >= .95)
                                       for k, v in candidate['per_class_recall'].items()})
    decided = [v['candidate_not_worse'] for v in pairs.values()]
    return dict(rule='v2 is a candidate only if accuracy >= v1, other->target not up and target->unknown not up',
                pairs=pairs,
                verdict=('candidate' if decided and all(decided) else
                         'no_gain' if decided else 'unmeasured'),
                result_status='unmeasured: no fold trains on result and tests result in another session')


def references(rows, indices, signatures, aspects):
    chosen, refs = [], []
    for page in anchors.ANCHORS:
        candidates, seen = [], set()
        for i in indices:
            row = rows[i]
            if row['label'] != page or row.get('subtype') == 'no_hud_transition' or abs(aspects[i] / (16 / 9) - 1) > .08:
                continue
            if row['image_sha256'] not in seen:
                candidates.append(i)
                seen.add(row['image_sha256'])
        picks = np.linspace(0, len(candidates) - 1, min(3, len(candidates)), dtype=int) if candidates else []
        for offset in picks:
            i = candidates[offset]
            refs.append(dict(page_type=page, signature=signatures[i][page]))
            chosen.append(dict(page_type=page, session_id=rows[i]['session_id'], sequence=rows[i]['sequence'], image_sha256=rows[i]['image_sha256']))
    return refs, chosen


def anchor_scores(signature, aspect, refs):
    if abs(aspect / (16 / 9) - 1) > .08:
        return {}
    scores = {}
    for ref in refs:
        page = ref['page_type']
        scores[page] = max(scores.get(page, -1.), anchors.ncc(signature[page], ref['signature']))
    return scores


def anchor_vector(signature, aspect, refs):
    """Fixed-width anchor features: one score per anchor class, then top1 and its margin.

    Scores come only from training-fold references; a class with no reference stays at -1 so the
    model can tell "no evidence" apart from "evidence against", and the test fold never leaks.
    """
    scores = anchor_scores(signature, aspect, refs)
    values = [scores.get(page, -1.) for page in anchors.ANCHORS]
    if scores:
        ranked = sorted(scores.values(), reverse=True)
        top, margin = ranked[0], ranked[0] - ranked[1] if len(ranked) > 1 else 0.
    else:
        top, margin = -1., 0.
    return np.array(values + [top, margin], dtype=np.float32)


def score_predictions(scores):
    if not scores:
        return 'unknown', 'unknown', 'unknown'
    best = max(scores, key=scores.get)
    return best, best if scores[best] >= .8 else 'unknown', anchors.classify(scores)[0]


def timing(values):
    return dict(n=len(values), median_ms=float(np.median(values)), p95_ms=float(np.percentile(values, 95)))
