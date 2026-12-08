"""Frozen, read-only-data LOSO experiment. Outputs are disabled for production."""
from __future__ import annotations

import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'backend/src'), str(Path(__file__).resolve().parent)]


import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
import platform
import sqlite3
import time

# Set before importing numpy; small matrices should not spawn a BLAS thread pool.
for _key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS'):
    os.environ[_key] = '1'
import numpy as np
from PIL import Image
import PIL

from wangchuan_collector import anchors
from wangchuan_collector.anchors_builtin import BUILTIN_ANCHORS
from wangchuan_collector.pages import Pages
from wangchuan_offline import page_models as model_core
from wangchuan_offline.page_models import (
    CLASSES, COLS, CONFIG, canonical, digest, counts, freeze, feature, probabilities,
    train, infer, evaluate, compare_feature_sets, references, anchor_scores,
    anchor_vector, score_predictions, timing,
)

LATEST = '107298cb-ca9f-58e2-9fb0-1b7360b27886'


def load(data, output):
    labels = [data / 'annotations/page-labels' / name for name in
              ['2026-11-29-four-sessions.jsonl', '2026-11-30-b0689-draft.jsonl']]
    conn = sqlite3.connect((data / 'assistant.db').as_uri() + '?mode=ro', uri=True)
    try:
        conn.execute('PRAGMA query_only=ON')
        dbrows = conn.execute('SELECT f.session_id,f.position,f.data_json,e.relative_path,e.sha256 '
                              'FROM capture_frames f JOIN evidence e ON e.id=f.evidence_id').fetchall()
        db_total = conn.execute('SELECT count(*), count(DISTINCT session_id) FROM capture_frames').fetchone()
    finally:
        conn.close()
    mapping = {(s, n): (json.loads(raw), p, sha) for s, n, raw, p, sha in dbrows}
    rows, seen = [], set()
    for label_file in labels:
        for line in label_file.read_text('utf-8').splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            key = item['session_id'], item['sequence']
            if key in seen or item['label'] not in CLASSES:
                raise ValueError(f'Duplicate/invalid label {key}')
            seen.add(key)
            frame, relative, sha = mapping[key]
            if frame.get('sequence', key[1]) != key[1]:
                raise ValueError(f'Frame sequence disagrees with DB position: {key}')
            image_path = (data / relative).resolve()
            if not image_path.is_relative_to(data) or digest(image_path) != sha or sha != item['image_sha256']:
                raise ValueError(f'Evidence/hash mismatch: {key}')
            rows.append(dict(item, evidence_relative_path=relative,
                             label_source=str(label_file.relative_to(data)),
                             exclusion_reason=None if item.get('training_eligible', True) else 'training_eligible=false'))
    rows.sort(key=lambda r: (r['session_id'], r['sequence']))
    if len(rows) != 362 or sum(r['exclusion_reason'] is None for r in rows) != 361:
        raise ValueError('seed-v1 expects 362 annotations, 361 eligible before hash exclusions')
    hash_sessions = defaultdict(set)
    for row in rows:
        hash_sessions[row['image_sha256']].add(row['session_id'])
    shared = {h for h, sessions in hash_sessions.items() if len(sessions) > 1}
    for row in rows:
        if row['image_sha256'] in shared:
            row['exclusion_reason'] = 'cross_session_identical_hash'
    used = [r for r in rows if r['exclusion_reason'] is None]
    sessions = sorted({r['session_id'] for r in used})
    if len(sessions) != 5:
        raise ValueError('Expected five annotated sessions')
    files = [Path(__file__).resolve(), Path(model_core.__file__).resolve()] + [ROOT / 'backend/src/wangchuan_collector' / name for name in
                 ['__init__.py', 'anchors.py', 'anchors_builtin.py', 'pages.py', 'defaults.py', 'store.py']]
    groups = [dict(session_id=s, counts=counts([r for r in used if r['session_id'] == s]),
                   test_keys=[[r['session_id'], r['sequence'], r['image_sha256']] for r in used if r['session_id'] == s])
              for s in sessions]
    manifest = dict(config=CONFIG, classes=CLASSES, rows=rows, folds=groups,
                    label_sha256={str(p.relative_to(data)): digest(p) for p in labels},
                    source_sha256={str(p.relative_to(ROOT)): digest(p) for p in files},
                    group_fingerprint=hashlib.sha256(canonical(groups)).hexdigest(),
                    database_snapshot_counts=dict(frames=db_total[0], sessions=db_total[1]),
                    annotated_rows=len(rows), used_rows=len(used), cross_session_shared_hashes=sorted(shared),
                    user_confirmed_count=sum(r.get('user_confirmed') is True for r in rows))
    manifest['fingerprint'] = hashlib.sha256(canonical(manifest)).hexdigest()
    freeze(output / 'manifest.json', manifest)
    return manifest, used, sessions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, default=ROOT / 'runtime-data')
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'runtime-data/page-model-experiment/seed-v1')
    args = parser.parse_args()
    started = time.perf_counter()
    data, output = args.data_dir.resolve(), args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    manifest, rows, sessions = load(data, output)
    print(f'Frozen {len(rows)} eligible frames / {len(sessions)} sessions: {manifest["group_fingerprint"]}', flush=True)
    profile_dir = output / 'builtin-reference-no-profiles'
    if profile_dir.exists():
        raise ValueError('Builtin reference directory must not exist')
    pages = Pages(profile_dir)
    xs, signatures, aspects, builtin = [], [], [], []
    for row in rows:
        with Image.open(data / row['evidence_relative_path']) as raw:
            image = raw.convert('RGB')
        xs.append(feature(image))
        signatures.append({k: anchors.signature(image, a) for k, a in anchors.ANCHORS.items()})
        aspects.append(image.width / image.height)
        if row['session_id'] == LATEST:
            page, score = pages.classify(image)
            builtin.append(dict(sequence=row['sequence'], truth=row['label'], pages_native=page,
                                pages_fixed_08=page if score >= .8 else 'unknown', pages_score=float(score),
                                anchors_predictions=score_predictions(anchor_scores(signatures[-1], aspects[-1], BUILTIN_ANCHORS))))
        image.close()
    x_base = np.stack(xs)
    labels = [r['label'] for r in rows]
    y = np.array([CLASSES.index(k) for k in labels])
    folds, aggregate, last_models = [], defaultdict(lambda: [[], []]), {}
    for session in sessions:
        train_idx = [i for i, r in enumerate(rows) if r['session_id'] != session]
        test_idx = [i for i, r in enumerate(rows) if r['session_id'] == session]
        truth = [labels[i] for i in test_idx]
        train_counts = counts([rows[i] for i in train_idx])
        refs, chosen = references(rows, train_idx, signatures, aspects)
        # Anchor features depend on this fold's references, so they are rebuilt per fold.
        vectors = np.stack([anchor_vector(signatures[i], aspects[i], refs) for i in range(len(rows))])
        feature_sets = {'v1': x_base, 'v2': np.concatenate((x_base, vectors), axis=1)}
        predictions = {}
        fold = dict(held_out_session=session, train_n=len(train_idx), test_n=len(test_idx), train_counts=train_counts,
                    test_counts=counts([rows[i] for i in test_idx]), missing_training_classes=[k for k, v in train_counts.items() if not v],
                    anchors_unrepresentable_classes=['other', 'result'],
                    anchors_missing_reference_classes=[k for k in anchors.ANCHORS if not any(r['page_type'] == k for r in refs)],
                    anchor_references=chosen, training_seconds={})
        for name, x in feature_sets.items():
            for kind in ['linear', 'mlp']:
                before = time.perf_counter()
                model = train(x[train_idx], y[train_idx], kind)
                fold['training_seconds'][f'{name}_{kind}'] = time.perf_counter() - before
                probs = infer(x[test_idx], model)
                predicted = [CLASSES[k] for k in probs.argmax(axis=1)]
                confidence = probs.max(axis=1)
                prefix = kind if name == 'v1' else f'{name}_{kind}'
                predictions[prefix + '_argmax'] = predicted
                predictions[prefix + '_fixed_08'] = [p if c >= .8 else 'unknown' for p, c in zip(predicted, confidence)]
                fold[prefix + '_max_softmax'] = confidence.tolist()
                last_models[(name, kind)] = model
        ap = [score_predictions(anchor_scores(signatures[i], aspects[i], refs)) for i in test_idx]
        for j, suffix in enumerate(['argmax', 'fixed_08', 'native']):
            predictions['fold_anchors_' + suffix] = [v[j] for v in ap]
        fold['metrics'] = {k: evaluate(truth, pred) for k, pred in predictions.items()}
        fold['prediction_rows'] = [dict(sequence=rows[i]['sequence'], truth=labels[i],
                                        predictions={k: p[j] for k, p in predictions.items()}) for j, i in enumerate(test_idx)]
        for k, pred in predictions.items():
            aggregate[k][0].extend(truth)
            aggregate[k][1].extend(pred)
        folds.append(fold)
        print(f'Finished holdout {session}: train={len(train_idx)} test={len(test_idx)} missing={fold["missing_training_classes"]}', flush=True)
    saved = {'disabled_for_production': np.array(True), 'held_out_session': np.array(sessions[-1]),
             'classes': np.array(CLASSES), 'manifest_fingerprint': np.array(manifest['fingerprint'])}
    for (name, kind), model in last_models.items():
        label = kind if name == 'v1' else f'{name}_{kind}'
        saved[label + '_feature_set'] = np.array(name)
        for key in ['mean', 'std', 'present']:
            saved[label + '_' + key] = model[key]
        for key, value in model['params'].items():
            saved[label + '_' + key] = value
    np.savez_compressed(output / 'last-fold-models.disabled.npz', **saved)
    # One warmup, then 20 individual decoded RGB feature+inference calls, no batching.
    latency = defaultdict(list)
    bench_idx = np.linspace(0, len(rows) - 1, 20, dtype=int)
    for j, i in enumerate([int(bench_idx[0])] + bench_idx.tolist()):
        with Image.open(data / rows[i]['evidence_relative_path']) as raw:
            image = raw.convert('RGB')
        base = feature(image)
        vector = anchor_vector({page: anchors.signature(image, anchor) for page, anchor in anchors.ANCHORS.items()},
                               image.width / image.height, refs)
        by_set = {'v1': base[None, :], 'v2': np.concatenate((base, vector))[None, :]}
        operations = {f'{name}_{kind}': (lambda m=model, row=by_set[name]: infer(row, m))
                      for (name, kind), model in last_models.items()}
        operations.update(fold_anchors=lambda: anchors.classify(anchors.score(image, refs)),
                          builtin_anchors=lambda: anchors.classify(anchors.score(image, BUILTIN_ANCHORS)),
                          builtin_pages=lambda: pages.classify(image))
        for kind, operation in operations.items():
            before = time.perf_counter()
            operation()
            elapsed = (time.perf_counter() - before) * 1000
            if j:
                latency[kind].append(elapsed)
        image.close()
    builtin_metrics = {}
    bt = [v['truth'] for v in builtin]
    for kind in ['pages_native', 'pages_fixed_08']:
        builtin_metrics[kind] = evaluate(bt, [v[kind] for v in builtin])
    for j, suffix in enumerate(['argmax', 'fixed_08', 'native']):
        builtin_metrics['anchors_' + suffix] = evaluate(bt, [v['anchors_predictions'][j] for v in builtin])
    result_fold = next(f for f in folds if f['held_out_session'] == LATEST)
    result_gap = [v for v in result_fold['prediction_rows'] if v['truth'] == 'result']
    aggregated = {k: evaluate(*v) for k, v in aggregate.items()}
    metrics = dict(disabled_for_production=True, manifest_fingerprint=manifest['fingerprint'],
                   group_fingerprint=manifest['group_fingerprint'], config=CONFIG,
                   environment=dict(python=platform.python_version(), numpy=np.__version__, pillow=PIL.__version__,
                                    platform=platform.platform(), machine=platform.machine(), blas_threads=1),
                   folds=folds, aggregate=aggregated,
                   builtin_reference=dict(held_out_session=LATEST, reference_contamination=True,
                       note='Builtins may derive from old 147 frames; only newest session reported. Prior ROI/threshold design may also use old sessions; no independent blind-test claim.',
                       metrics=builtin_metrics, predictions=builtin),
                   result_coverage_gap=dict(held_out_session=LATEST, training_result_count=result_fold['train_counts']['result'],
                                            test_result_count=len(result_gap), predictions=result_gap),
                   latency=dict(scope='Linux; decoded RGB in memory; single-image feature+inference, excludes file IO/PNG decode; one warmup, 20 deterministic images; final-fold models/references',
                                methods={k: timing(v) for k, v in latency.items()}),
                   comparison=compare_feature_sets(aggregated),
                   saved_model=dict(file='last-fold-models.disabled.npz', held_out_session=sessions[-1],
                                    not_full_data_fit=True, disabled_for_production=True,
                                    trainable_parameters={f'{name}_{kind}': sum(v.size for v in m['params'].values())
                                                         for (name, kind), m in last_models.items()},
                                    standardization_scalars={name: 2 * value.shape[1] for name, value in feature_sets.items()},
                                    file_bytes=(output / 'last-fold-models.disabled.npz').stat().st_size),
                   elapsed_seconds=time.perf_counter() - started)
    (output / 'metrics.json').write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + '\n', 'utf-8')
    write_report(output, manifest, metrics)
    print(json.dumps(dict(elapsed_seconds=metrics['elapsed_seconds'], result_gap=metrics['result_coverage_gap'],
                         aggregate={k: {a: v[a] for a in ['accuracy','correct','n','other_false_accept_target','target_rejected_unknown','target_predicted_other']} for k,v in metrics['aggregate'].items()},
                         comparison=metrics['comparison'],
                         latency=metrics['latency'], saved_model=metrics['saved_model']), ensure_ascii=False, indent=2))


def write_report(output, manifest, metrics):
    text = ['# seed-v1 与 seed-v2：五会话离线分类对照', '',
            '本轮一次固定参数运行；所有权重 disabled_for_production，不接入采集器或主库。', '',
            f"数据：主库快照 {manifest['database_snapshot_counts']}；362 条已有草稿标签，361 条标记可训练；实际纳入 {manifest['used_rows']}。338 张未标会话不参与。用户确认标签数 {manifest['user_confirmed_count']}。标签来自 assistant_visual_review，仍需人工复核，不能把这些准确率当作已确认真值的性能。",
            f"跨会话相同哈希全量排除：{len(manifest['cross_session_shared_hashes'])} 个哈希；seq212 因 training_eligible=false 排除。全部标签（含排除项）均通过 session_id/sequence→Evidence 映射和 SHA256 验证。未随机拆帧。近重复、同对手/队伍、同设备与 UI 条件尚未充分排除，样本不是独立同分布，未作逐帧独立置信区间。", '',
            f"分组 fingerprint：`{manifest['group_fingerprint']}`；完整 manifest fingerprint：`{manifest['fingerprint']}`。manifest 同时冻结来源/代码哈希、逐图标签及路径、整会话折和预先确定的参数。重跑时任何冻结项变化即拒绝覆盖。", '',
            '特征为 32×18 RGB 加灰度双方向绝对差分，共 2304 维。每折仅训练数据估计均值/标准差；标准差下限 .02。线性 softmax 与 tanh 48 隐层 MLP，160 个 full-batch Adam epoch，学习率 .003，L2 .001（仅权重），固定 seed=20261130，训练类频率反比加权。缺类 logits 屏蔽；result 不作为无正样本的伪负类训练。softmax 最大值不是校准概率，.8 为预先固定拒识阈值，无测试集调参或模型挑选。', '',
            '主锚点对照：训练折各类去重后按 session_id/sequence 排序均匀取最多 3 张，排除 no_hud_transition 与非16:9；仅表示 bp/versus/battle，other/result 无法表示。native 使用现有各类阈值及 .15 margin；fixed_08 使用统一 .8、不附加 margin；argmax 无拒识。ROI/原阈值可能在旧会话上设计过，因此即使锚点参考按折拟合，也不能声称完整算法独立盲测。', '',
            '五类真值保持 bp/versus/battle/other/result；unknown 只作拒识，绝不等同 other。目标页计数定义为 bp/versus/battle/result；other误接收指 other→目标页，目标拒识指目标→unknown，目标漏收还包括目标→other/lobby/friends。错误目标页归类另列。builtin 原生 lobby/friends 保留独立输出列，不擅自改成 other。', '',
            '## 五折合并（每图恰一次测试）', '',
            '| 方法 | 正确/总数 | 准确率 | 宏召回 | 接受覆盖 | 接受后准确率 | other→目标 | 目标→unknown | 目标→other |',
            '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for name, v in metrics['aggregate'].items():
        text.append(f"| {name} | {v['correct']}/{v['n']} | {v['accuracy']:.3%} | {v['macro_recall']:.3%} | {v['coverage']:.3%} | {v['accepted_accuracy']:.3%} | {v['other_false_accept_target']}/{v['other_denominator']} | {v['target_rejected_unknown']}/{v['target_denominator']} | {v['target_predicted_other']}/{v['target_denominator']} |")
    cmp = metrics['comparison']
    text += ['', '## L1 验收判定（tech-spec 8.17.5）', '',
             f"规则：{cmp['rule']}。", '',
             f"判定：**{cmp['verdict']}**。result 状态：{cmp['result_status']}。", '',
             '| 组合 | v1 准确率 | v2 准确率 | Δ准确率 | Δother→目标 | Δ目标→unknown | v2 逐类召回（bp/versus/battle） |',
             '|---|---:|---:|---:|---:|---:|---|']
    for name, pair in cmp['pairs'].items():
        recalls = pair['candidate']['per_class_recall']
        recall_text = ' / '.join('未测' if v is None else f'{v:.1%}' for v in recalls.values())
        text.append(f"| {name} | {pair['baseline']['accuracy']:.2%} | {pair['candidate']['accuracy']:.2%} | "
                    f"{pair['delta_accuracy']:+.2%} | {pair['delta_other_false_accept']:+d} | "
                    f"{pair['delta_target_rejected_unknown']:+d} | {recall_text} |")
    text += ['', '## result 无训练覆盖', '',
             '仅最新会话有 4 张 result；该会话作为测试折时训练 result=0，模型不能学习此类。其他四折虽训练中包含这 4 张，但测试没有 result，因此没有任何“训练见过 result 且跨会话测试 result”的证据。所有折 missing_training_classes 见下表及 metrics.json。', '',
             '```json', json.dumps(metrics['result_coverage_gap'], ensure_ascii=False, indent=2), '```', '',
             '## 按折分母与混淆矩阵', '', '矩阵行是真值；列依次为 ' + ', '.join(COLS) + '。每行附真值分母，unknown 不计正确。']
    for fold in metrics['folds']:
        text += ['', f"### 留出 {fold['held_out_session']}", '',
                 f"训练 {fold['train_n']}，测试 {fold['test_n']}；训练分布 {fold['train_counts']}；missing_training_classes={fold['missing_training_classes']}。"]
        for name, v in fold['metrics'].items():
            text += ['', f'**{name}**', '', '| 真值 | n | ' + ' | '.join(COLS) + ' |',
                     '|---|' + '---:|' * (len(COLS) + 1)]
            for i, label in enumerate(CLASSES):
                text.append('| ' + label + ' | ' + str(v['per_class'][label]['denominator']) + ' | ' + ' | '.join(map(str, v['confusion'][i])) + ' |')
    text += ['', '## 冻结 builtin 参考（仅最新会话）', '',
             '明确 reference contamination：旧 147 张可能参与 builtin 制作；只报告最新 b0689 会话作为参考。它与训练折拟合锚点主对照分开，不是五折独立盲测；Pages 使用全新不存在的配置目录，仅读默认值，不加载用户校准文件。', '',
             '| 方法 | 正确/总数 | other→目标 | 目标→unknown |', '|---|---:|---:|---:|']
    for name, v in metrics['builtin_reference']['metrics'].items():
        text.append(f"| {name} | {v['correct']}/{v['n']} | {v['other_false_accept_target']}/{v['other_denominator']} | {v['target_rejected_unknown']}/{v['target_denominator']} |")
        text += ['', '```json', json.dumps(dict(row_labels=CLASSES, column_labels=COLS, confusion=v['confusion'], per_class=v['per_class']), ensure_ascii=False), '```', '']
    text += ['', '## 测时、权重与复跑', '', metrics['latency']['scope'], '',
             '| 方法 | 单图中位数 ms | p95 ms |', '|---|---:|---:|']
    for name, v in metrics['latency']['methods'].items():
        text.append(f"| {name} | {v['median_ms']:.3f} | {v['p95_ms']:.3f} |")
    text += ['', f"环境：{metrics['environment']}。训练参数量与保存说明：{metrics['saved_model']}。标准化额外 4608 个浮点值；锚点参考与预处理不是神经网络参数。未额外拟合全量权重，只存字典序最后一折两模型。总运行耗时 {metrics['elapsed_seconds']:.3f} 秒（不含最终 JSON/报告写入）。", '',
             '```bash', f'{sys.executable} -I {Path(__file__).resolve()}', '```', '',
             '同一命令复用冻结 manifest 并重算结果；测时受宿主负载影响，跨 NumPy/BLAS 平台可能有微小浮点差异。模型 npz 含均值/标准差、类别掩码、类别顺序、训练折和 fingerprint；可用本工具 infer 函数离线加载，禁止作为生产候选自动启用。', '',
             '本实验是已保存静态图的页面分类测试。没有真实观察流，不执行采集回放，不宣称满足每局 3–5 张、关键帧覆盖或选帧闭环达标。下一步应先人工核标签，并增加独立会话的 result 与近重复/同对手核查；本轮未按测试结果调整参数。']
    (output / 'analysis.md').write_text('\n'.join(text) + '\n', 'utf-8')


if __name__ == '__main__':
    main()
