import { useEffect, useRef, useState } from 'react';
import { ApiError, errorMessage, originalImageUrl, request, write } from './api';
import './annotation-workbench.css';

type Character = { id: string; name: string };
type AnnotationSummary = { id: string; case_id: string; source_filename: string; status: string; label_count: number; known_count: number; unique_character_count: number; template_count: number; production_templates_enabled: number; revision: number; created_at: string; duplicate?: boolean };
type Annotation = AnnotationSummary & { source: { width: number; height: number; sha256: string; image_url: string }; slots: { slot_id: string; screen_side: string; slot_index: number; character_id: string | null; character_name: string | null; note: string | null; skin: unknown; crop_url: string; template_enabled: false }[] };
type Candidate = { character_id: string; character_name: string; score: number; reference_crop_url: string; reference_slot_id: string; variant_note: string | null };
type Review = { outcome: 'confirmed' | 'unknown'; character_id: string | null; character_name: string | null; note: string | null; revision: number };
type RunSlot = { slot_id: string; screen_side: string; slot_index: number; bbox_px: number[]; crop_url: string; character_id: null; decision: 'needs_review'; reason: string; candidates: Candidate[]; review: Review | null };
type RunSummary = { id: string; source_filename: string; status: string; created_at: string; reviewed_count: number; revision: number };
type Run = RunSummary & { status: 'succeeded' | 'running' | 'failed'; reference_annotation_id: string; source: { image_url: string; width: number; height: number }; corpus_size: number; corpus_character_count: number; evaluation_status: 'unlabeled_holdout' | 'human_reviewed_unscored'; warnings: string[]; slots: RunSlot[] };
type Draft = { choice: string; note: string; checked: boolean };
const pathFor = (base: string, id: string) => `${base}/${encodeURIComponent(id)}`;
const sideName = (side: string) => side === 'left' ? '左侧' : side === 'right' ? '右侧' : side;
const statusName = (status: string) => ({ succeeded: '候选待人工核对', running: '处理中', failed: '处理失败' }[status] ?? status);
const skinText = (skin: unknown) => typeof skin === 'string' ? skin : skin ? JSON.stringify(skin) : '';

// Each read owns its cancellation signal; replacing a saved run invalidates any older read.
function useRead<T>(path: string | null, version = 0): { data?: T; error?: string; loading: boolean; replace: (data: T) => void } {
  const [state, setState] = useState<{ path: string | null; version: number; data?: T; error?: string; loading: boolean }>({ path: null, version: -1, loading: false });
  const controller = useRef<AbortController | null>(null);
  useEffect(() => {
    const current = new AbortController(); controller.current = current;
    setState({ path, version, loading: !!path });
    if (path) void request<T>(path, { signal: current.signal }).then(data => {
      if (!current.signal.aborted) setState({ path, version, data, loading: false });
    }).catch(error => {
      if (!current.signal.aborted) setState({ path, version, error: errorMessage(error), loading: false });
    });
    return () => current.abort();
  }, [path, version]);
  return {
    ...(state.path === path && state.version === version ? state : { loading: !!path }),
    replace: (data: T) => { controller.current?.abort(); setState({ path, version, data, loading: false }); },
  };
}

function SafeImage({ path, label }: { path: string; label: string }) {
  const [failedPath, setFailedPath] = useState<string | null>(null);
  const url = originalImageUrl(path);
  if (!url || failedPath === path) return <span className="awb-image-error" role="status">{label}无法显示：{url ? '加载失败，请刷新详情。' : '地址未通过同源校验。'}</span>;
  return <a className="awb-image" href={url} target="_blank" rel="noopener noreferrer"><img src={url} alt={label} loading="lazy" onError={() => setFailedPath(path)} /></a>;
}

export default function AnnotationWorkbench({ onSaved }: { onSaved?: () => void } = {}) {
  const [listsVersion, setListsVersion] = useState(0), [detailVersion, setDetailVersion] = useState(0);
  const [referenceId, setReferenceId] = useState(''), [runId, setRunId] = useState('');
  const annotations = useRead<{ items: AnnotationSummary[] }>('/api/annotations', listsVersion);
  const runs = useRead<{ items: RunSummary[] }>('/api/recognition/runs', listsVersion);
  const catalog = useRead<{ items: Character[]; total: number }>('/api/characters?limit=200', listsVersion);
  const reference = useRead<Annotation>(referenceId ? pathFor('/api/annotations', referenceId) : null, detailVersion);
  const runRead = useRead<Run>(runId ? pathFor('/api/recognition/runs', runId) : null, detailVersion);
  const [annotationFile, setAnnotationFile] = useState<File | null>(null), [originalFile, setOriginalFile] = useState<File | null>(null);
  const [targetFile, setTargetFile] = useState<File | null>(null), [layoutConfirmed, setLayoutConfirmed] = useState(false);
  const [mySide, setMySide] = useState(''), [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [busy, setBusy] = useState(''), [error, setError] = useState(''), [notice, setNotice] = useState('');
  const [conflict, setConflict] = useState(false);
  const writeLock = useRef(false), lifecycle = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController(); lifecycle.current = controller;
    return () => controller.abort();
  }, []);
  useEffect(() => { setDrafts({}); setLayoutConfirmed(false); setConflict(false); setError(''); }, [referenceId, runId, detailVersion]);
  const run = runRead.data, characters = catalog.data?.items ?? [];
  const fullCatalog = !!catalog.data && catalog.data.total === characters.length;
  const validLayout = !!run && run.slots.length === 10 && new Set(run.slots.map(slot => slot.slot_id)).size === 10
    && ['left', 'right'].every(side => run.slots.filter(slot => slot.screen_side === side).length === 5);
  const complete = run?.status === 'succeeded' && validLayout && run.slots.every(slot => !!slot.review);
  const draftFor = (slot: RunSlot): Draft => drafts[slot.slot_id] ?? {
    choice: slot.review?.outcome === 'unknown' ? 'unknown' : slot.review?.character_id ? `character:${slot.review.character_id}` : '',
    note: slot.review?.note ?? '', checked: false,
  };
  const patch = (slot: RunSlot, changes: Partial<Draft>) => setDrafts(prev => ({ ...prev, [slot.slot_id]: { ...draftFor(slot), ...changes } }));
  function refreshDetails() { setDrafts({}); setDetailVersion(value => value + 1); }
  function selectReference(id: string) {
    if (id === referenceId) refreshDetails();
    setReferenceId(id); setRunId(''); setDrafts({}); setLayoutConfirmed(false); setNotice('');
  }
  function selectRun(id: string) {
    if (id === runId) refreshDetails();
    setRunId(id); setDrafts({}); setLayoutConfirmed(false); setNotice('');
  }
  async function perform<T>(label: string, operation: (signal: AbortSignal) => Promise<T>, commit: (result: T) => void, notify = false) {
    if (writeLock.current || !lifecycle.current) return;
    const signal = lifecycle.current.signal;
    writeLock.current = true; setBusy(label); setError(''); setNotice('');
    try {
      const result = await operation(signal);
      if (signal.aborted) return;
      commit(result);
      if (notify) { setListsVersion(value => value + 1); onSaved?.(); }
    } catch (cause) {
      if (!signal.aborted) {
        const collided = label === '保存复核' && cause instanceof ApiError && cause.status === 409;
        setConflict(collided);
        setError(collided ? '记录已变化（409）。请点击“刷新详情”，读取最新复核后重新确认；本次未自动重试。' : `${errorMessage(cause)} 请先刷新记录确认结果，再决定是否重新操作。`);
      }
    } finally { writeLock.current = false; if (!signal.aborted) setBusy(''); }
  }
  function importAnnotation() {
    if (!annotationFile || !originalFile) return;
    const body = new FormData(); body.append('annotation', annotationFile); body.append('image', originalFile);
    void perform('入库', () => write<AnnotationSummary>('/api/annotations/import', body), result => {
      setReferenceId(result.id); setRunId(''); setNotice(result.duplicate ? '标注已存在，已打开入库记录。' : '标注已入库，生产模板仍关闭。');
    }, true);
  }
  function createRun() {
    if (!targetFile || !reference.data || !layoutConfirmed) return;
    const body = new FormData(); body.append('image', targetFile); body.append('reference_annotation_id', referenceId);
    body.append('layout_confirmed', 'true'); if (mySide) body.append('my_screen_side', mySide);
    void perform('生成候选', () => write<Run>('/api/recognition/runs', body), result => { setRunId(result.id); }, true);
  }
  function saveReview(slot: RunSlot) {
    if (!run || run.status !== 'succeeded' || conflict || !validLayout) return;
    const draft = draftFor(slot), unknown = draft.choice === 'unknown';
    const characterId = draft.choice.startsWith('character:') ? draft.choice.slice(10) : null;
    if (!draft.checked || (!unknown && (!fullCatalog || !characters.some(item => item.id === characterId))) || (unknown && !draft.note.trim())) return;
    const body = { slot_id: slot.slot_id, expected_revision: run.revision, outcome: unknown ? 'unknown' : 'confirmed', character_id: unknown ? null : characterId, note: draft.note.trim(), bbox_reviewed: true };
    void perform('保存复核', () => write<Run>(`${pathFor('/api/recognition/runs', run.id)}/reviews`, JSON.stringify(body), { 'Content-Type': 'application/json' }), result => {
      runRead.replace(result); setDrafts(prev => { const next = { ...prev }; delete next[slot.slot_id]; return next; });
      setNotice(`${sideName(slot.screen_side)}槽位 ${slot.slot_index} 已保存。再次修改需重新核对裁剪。`);
    }, true);
  }
  function exportAnnotation() {
    if (!run || !complete) return;
    void perform('导出', signal => request<unknown>(`${pathFor('/api/recognition/runs', run.id)}/annotation`, { signal }), result => {
      const url = URL.createObjectURL(new Blob([JSON.stringify(result, null, 2)], { type: 'application/json' }));
      const link = document.createElement('a'); link.href = url; link.download = `bp-${run.id.replace(/[^a-zA-Z0-9_-]/g, '_')}.json`;
      document.body.append(link); link.click(); link.remove(); window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setNotice('已生成标注 JSON 下载。');
    });
  }
  return <section id="annotations" className="panel awb-workbench" aria-labelledby="awb-title">
    <header className="awb-heading"><div><h2 id="awb-title">BP 标注与候选复核</h2><p>参考入库、实验比对，再逐槽保存人工结论。</p></div><span className="awb-tag">生产模板关闭</span></header>
    <p className="awb-warning">首批参考库仅覆盖 6 名士，无法覆盖全目录及不同皮肤、照影与布局。候选相似度未经校准，不代表识别结论；未标注留出图尚无评估结果。</p>
    <div className="awb-entry-grid">
      <fieldset className="awb-entry" disabled={!!busy}><legend>已核对标注入库</legend>
        <label>已核对 JSON<input type="file" accept=".json,application/json" onChange={event => setAnnotationFile(event.target.files?.[0] ?? null)} /></label>
        <label>与 JSON 对应的原图<input type="file" accept="image/*" onChange={event => setOriginalFile(event.target.files?.[0] ?? null)} /></label>
        <button className="awb-primary" type="button" disabled={!annotationFile || !originalFile} onClick={importAnnotation}>入库标注与原图</button>
      </fieldset>
      <fieldset className="awb-entry" disabled={!!busy}><legend>另一张完成页生成实验候选</legend>
        <label>已入库参考标注<select value={referenceId} onChange={event => selectReference(event.target.value)}><option value="">请选择参考标注</option>{annotations.data?.items.map(item => <option key={item.id} value={item.id}>{item.case_id} / {item.source_filename}（{item.unique_character_count} 名士）</option>)}</select></label>
        <label>另一张 BP 原图<input type="file" accept="image/*" onChange={event => { setTargetFile(event.target.files?.[0] ?? null); setLayoutConfirmed(false); }} /></label>
        <label>我的屏幕侧<select value={mySide} onChange={event => setMySide(event.target.value)}><option value="">不指定</option><option value="left">左侧</option><option value="right">右侧</option></select></label>
        <label className="awb-check"><input type="checkbox" checked={layoutConfirmed} onChange={event => setLayoutConfirmed(event.target.checked)} />我确认是同玩法 BP 完成页且布局一致</label>
        <button className="awb-primary" type="button" disabled={!reference.data || !targetFile || !layoutConfirmed} onClick={createRun}>生成实验候选</button>
      </fieldset>
    </div>
    <div className="awb-feedback" aria-live="polite">{busy && <p>正在{busy}，请等待结果…</p>}{notice && <p>{notice}</p>}</div>
    {error && <p className="awb-error" role="alert">{error}</p>}
    <div className="awb-heading awb-divider"><h3>已保存的记录</h3><button type="button" disabled={!!busy || annotations.loading || runs.loading || catalog.loading} onClick={() => setListsVersion(value => value + 1)}>刷新列表与目录</button></div>
    <div className="awb-history">
      <div>
        <h4>参考标注</h4>
        {annotations.loading ? <p>正在读取参考库…</p>
          : annotations.error ? <p className="awb-error" role="alert">{annotations.error}</p>
          : annotations.data?.items.length === 0 ? <p className="awb-empty">参考库为空。请上传已核对 JSON 和对应原图入库。</p>
          : <ul>{annotations.data?.items.map(item => <li key={item.id}>
            <button type="button" aria-pressed={referenceId === item.id} disabled={!!busy} onClick={() => selectReference(item.id)}>
              {item.source_filename}
              <small>{item.created_at} · {item.known_count}/{item.label_count} 已知 · {item.unique_character_count} 名士 · 修订 {item.revision}</small>
            </button>
          </li>)}</ul>}
      </div>
      <div>
        <h4>实验与复核</h4>
        {runs.loading ? <p>正在读取实验记录…</p>
          : runs.error ? <p className="awb-error" role="alert">{runs.error}</p>
          : runs.data?.items.length === 0 ? <p className="awb-empty">还没有实验记录。选择参考标注和另一张原图开始。</p>
          : <ul>{runs.data?.items.map(item => <li key={item.id}>
            <button type="button" aria-pressed={runId === item.id} disabled={!!busy} onClick={() => selectRun(item.id)}>
              {item.source_filename}
              <small>{item.created_at} · {statusName(item.status)} · 已复核 {item.reviewed_count}/10 · 修订 {item.revision}</small>
            </button>
          </li>)}</ul>}
      </div>
    </div>
    {(referenceId || runId) && <div className="awb-heading awb-divider"><h3>标注与实验详情</h3><button type="button" disabled={!!busy || reference.loading || runRead.loading} onClick={refreshDetails}>刷新详情</button></div>}
    {reference.loading && <p role="status">正在读取参考详情…</p>}{reference.error && <p className="awb-error" role="alert">参考详情：{reference.error}</p>}
    {reference.data && <details className="awb-reference"><summary>参考：{reference.data.source_filename}（{reference.data.unique_character_count} 名士，{reference.data.label_count} 槽）</summary>
      <p>修订 {reference.data.revision}；生产模板{reference.data.production_templates_enabled ? '状态异常：后端报告已开启，请检查服务配置' : '关闭'}。备注与皮肤信息保留如下。</p>
      <SafeImage key={reference.data.source.image_url} path={reference.data.source.image_url} label="参考原图" />
      <div className="awb-reference-slots">{reference.data.slots.map(slot => <div key={slot.slot_id}><SafeImage key={slot.crop_url} path={slot.crop_url} label={`参考${sideName(slot.screen_side)}槽位 ${slot.slot_index}`} /><p>{sideName(slot.screen_side)} {slot.slot_index}：{slot.character_name ?? '未知'}{slot.note && `；${slot.note}`}{skinText(slot.skin) && `；皮肤：${skinText(slot.skin)}`}</p></div>)}</div>
    </details>}
    {catalog.error && <p className="awb-error" role="alert">名士目录：{catalog.error}。可刷新目录后重试。</p>}
    {catalog.data && !fullCatalog && <p className="awb-error" role="alert">目录仅返回 {characters.length}/{catalog.data.total} 名士；请刷新或检查服务分页，目录完整后才能确认名士，仍可记录未知原因。</p>}
    {runRead.loading && <p role="status">正在恢复实验与已存复核…</p>}{runRead.error && <p className="awb-error" role="alert">实验详情：{runRead.error}</p>}
    {!runId && <p className="awb-empty">选择一条实验记录可恢复已保存复核。生成候选后将在此显示实际裁剪与候选。</p>}
    {run && <div className="awb-run">
      <div className="awb-heading"><div><h3>{run.source_filename}</h3><p>{statusName(run.status)}；已复核 {run.reviewed_count}/10；修订 {run.revision}</p><p>参考记录：{run.reference_annotation_id}；当前语料 {run.corpus_size} 个裁剪、{run.corpus_character_count} 名士。</p></div><button type="button" disabled={!!busy || !complete || conflict} onClick={exportAnnotation}>导出标注 JSON</button></div>
      <SafeImage key={run.source.image_url} path={run.source.image_url} label="待复核原图（点击放大）" />
      <p className="awb-hint">请对照原图检查裁剪；十槽全部保存复核后可导出。已存结论会恢复，保存前必须再次确认裁剪。照影等变体备注请保留在复核备注中。</p>
      {run.warnings.map((warning, index) => <p className="awb-warning" key={index}>{warning}</p>)}
      {run.status !== 'succeeded' ? <p className="awb-empty">{run.status === 'running' ? '实验仍在处理中，请稍后点击“刷新详情”。' : '实验失败，请查看提示并核对图片与布局；不会自动重新提交。'}</p> : <>
        {!validLayout && <p className="awb-error" role="alert">槽位数据不完整或重复：预期左右各五槽，共十个独立槽位。请刷新详情或检查服务，当前禁止保存与导出。</p>}
        <div className="awb-slots">{['left', 'right'].map(side => <div className="awb-side" key={side}><h4>{sideName(side)}五槽</h4>{run.slots.filter(slot => slot.screen_side === side).sort((a, b) => a.slot_index - b.slot_index).map(slot => {
          const draft = draftFor(slot), unknown = draft.choice === 'unknown';
          const validChoice = unknown ? !!draft.note.trim() : fullCatalog && characters.some(item => `character:${item.id}` === draft.choice);
          return <article className="awb-slot" key={slot.slot_id}>
            <h4>槽位 {slot.slot_index}<span>{slot.review ? '已存复核' : '待人工复核'}</span></h4>
            <SafeImage key={slot.crop_url} path={slot.crop_url} label={`${sideName(side)}槽位 ${slot.slot_index} 裁剪`} />
            <p className="awb-hint">{slot.reason || '请核对裁剪并人工选择。'}</p>
            <p className="awb-hint">前三候选 · 相似度（未校准）</p>
            {slot.candidates.length ? <ol className="awb-candidates">{slot.candidates.slice(0, 3).map((candidate, index) => <li key={`${candidate.reference_slot_id}-${index}`}><SafeImage key={candidate.reference_crop_url} path={candidate.reference_crop_url} label={`${candidate.character_name} 参考裁剪`} /><div>{candidate.character_name}<strong>{Number.isFinite(candidate.score) ? candidate.score.toFixed(4) : '无有效分值'}</strong>{candidate.variant_note && <small>{candidate.variant_note}</small>}</div></li>)}</ol> : <p className="awb-empty">没有候选，请从全目录选择或记录未知原因。</p>}
            {slot.review && <p className="awb-saved">已保存：{slot.review.outcome === 'unknown' ? '未知' : slot.review.character_name ?? slot.review.character_id}；{slot.review.note || '无备注'}</p>}
            <fieldset className="awb-review" disabled={!!busy || conflict || !validLayout}>
              <label>人工结论<select value={draft.choice} onChange={event => {
                patch(slot, { choice: event.target.value, checked: false });
              }}><option value="">请选择名士或未知</option><option value="unknown">未知（必须填写原因）</option>{characters.map(item => <option value={`character:${item.id}`} key={item.id}>{item.name}</option>)}</select></label>
              <label>{unknown ? '未知原因（必填）' : '复核备注（保留照影等变体说明）'}<textarea rows={2} value={draft.note} onChange={event => patch(slot, { note: event.target.value })} /></label>
              <label className="awb-check"><input type="checkbox" checked={draft.checked} onChange={event => patch(slot, { checked: event.target.checked })} />我已对照原图核对该槽裁剪</label>
              <button type="button" className="awb-primary" disabled={!validChoice || !draft.checked} onClick={() => saveReview(slot)}>保存此槽复核</button>
            </fieldset>
          </article>;
        })}</div>)}</div>
      </>}
    </div>}
  </section>;
}
