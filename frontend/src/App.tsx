import { useEffect, useRef, useState } from 'react';
import AnnotationWorkbench from './AnnotationWorkbench';
import CaptureWorkbench from './CaptureWorkbench';
import CollectorConnections from './CollectorConnections';
import {
  api, errorMessage, isAbort, originalImageUrl,
  type Batch, type Character, type EvidenceItem, type Health, type SourceKind,
} from './api';

const MiB = 1024 * 1024;
const MAX_FILES = 20;
const MAX_FILE_SIZE = 20 * MiB;
const MAX_TOTAL_SIZE = 100 * MiB;
const sourceNames: Record<string, string> = {
  manual: '手动导入', phone: '手机截图', mumu: 'MuMu 截图文件',
};

function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < MiB) return `${(size / 1024).toFixed(1)} KiB`;
  return `${(size / MiB).toFixed(1)} MiB`;
}

function formatDate(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
    year: 'numeric', hour12: false,
  }).format(date);
}

function verificationLabel(status: string): string {
  const labels: Record<string, string> = {
    needs_review: '待核验', unverified: '未核验', pending: '待核验',
    verified: '已核验', source_only: '仅来源记录',
  };
  return labels[status] ?? `核验状态：${status}`;
}

function ErrorNotice({ message }: { message: string | null }) {
  return message ? <p className="error-notice" role="alert">{message}</p> : null;
}

function OriginalImage({ item, className }: { item: EvidenceItem; className?: string }) {
  const [failed, setFailed] = useState(false);
  const url = originalImageUrl(item.image_url);
  if (!url || failed) {
    return <div className={`image-fallback ${className ?? ''}`}>原图暂时无法加载，请刷新批次后重试。</div>;
  }
  return <img className={className} src={url} alt={item.filename} loading="lazy" onError={() => setFailed(true)} />;
}

function ImageViewer({ item, onClose }: { item: EvidenceItem; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const url = originalImageUrl(item.image_url);
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => { element?.close(); };
  }, []);
  return (
    <dialog ref={dialog} className="image-dialog" aria-labelledby="image-title" onCancel={onClose}>
      <div className="dialog-header">
        <div><h2 id="image-title">{item.filename}</h2><p>原图已保存，等待核对</p></div>
        <button type="button" onClick={onClose} autoFocus>关闭原图</button>
      </div>
      <div className="original-stage"><OriginalImage key={item.image_url} item={item} /></div>
      <div className="image-metadata">
        <dl>
          <div><dt>尺寸</dt><dd>{item.width} × {item.height} px</dd></div>
          <div><dt>大小 / 类型</dt><dd>{formatBytes(item.byte_size)} / {item.media_type}</dd></div>
          <div><dt>重复检查</dt><dd>{item.duplicate ? '重复图片，保留本次导入关联' : '本次未标记重复'}</dd></div>
          <div><dt>SHA-256</dt><dd className="hash">{item.sha256}</dd></div>
        </dl>
        {url && <a href={url} target="_blank" rel="noopener noreferrer">在新标签页查看原图</a>}
      </div>
    </dialog>
  );
}

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [healthLoading, setHealthLoading] = useState(true);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [characters, setCharacters] = useState<Character[]>([]);
  const [characterTotal, setCharacterTotal] = useState<number | null>(null);
  const [catalogLoading, setCatalogLoading] = useState(true);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [batches, setBatches] = useState<Batch[]>([]);
  const [batchesLoading, setBatchesLoading] = useState(true);
  const [batchesError, setBatchesError] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [batch, setBatch] = useState<Batch | null>(null);
  const [batchLoading, setBatchLoading] = useState(false);
  const [batchError, setBatchError] = useState<string | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [source, setSource] = useState<SourceKind>('manual');
  const [fileError, setFileError] = useState<string | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [importError, setImportError] = useState<string | null>(null);
  const [uploadNotice, setUploadNotice] = useState<string | null>(null);
  const [importNotice, setImportNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<'upload' | 'catalog' | null>(null);
  const writeLock = useRef(false);
  const [dragging, setDragging] = useState(false);
  const dragDepth = useRef(0);
  const [revision, setRevision] = useState(0);
  const [viewing, setViewing] = useState<EvidenceItem | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setHealthLoading(true);
    setHealthError(null);
    setBatchesLoading(true);
    setBatchesError(null);
    void api.health(signal).then(result => {
      if (!signal.aborted) setHealth(result);
    }).catch(error => {
      if (!signal.aborted && !isAbort(error)) {
        setHealth(null);
        setHealthError(errorMessage(error));
      }
    }).finally(() => { if (!signal.aborted) setHealthLoading(false); });
    void api.imports(signal).then(result => {
      if (signal.aborted) return;
      setBatches(result.items);
      setSelectedId(previous => previous ?? result.items[0]?.id ?? null);
    }).catch(error => {
      if (!signal.aborted && !isAbort(error)) setBatchesError(errorMessage(error));
    }).finally(() => { if (!signal.aborted) setBatchesLoading(false); });
    return () => controller.abort();
  }, [revision]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setCatalogLoading(true);
    setCatalogError(null);
    const timer = window.setTimeout(() => {
      void api.characters(query.trim(), signal).then(result => {
        if (signal.aborted) return;
        setCharacters(result.items);
        setCharacterTotal(result.total);
      }).catch(error => {
        if (!signal.aborted && !isAbort(error)) {
          setCharacters([]);
          setCharacterTotal(null);
          setCatalogError(errorMessage(error));
        }
      }).finally(() => { if (!signal.aborted) setCatalogLoading(false); });
    }, 280);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [query, revision]);

  useEffect(() => {
    setBatch(null);
    setBatchError(null);
    setViewing(null);
    if (!selectedId) { setBatchLoading(false); return; }
    const controller = new AbortController();
    const { signal } = controller;
    setBatchLoading(true);
    void api.batch(selectedId, signal).then(result => {
      if (!signal.aborted) setBatch(result);
    }).catch(error => {
      if (!signal.aborted && !isAbort(error)) setBatchError(errorMessage(error));
    }).finally(() => { if (!signal.aborted) setBatchLoading(false); });
    return () => controller.abort();
  }, [selectedId, revision]);

  const writesDisabled = busy !== null;
  const canImportCatalog = health?.capabilities.catalog === true;
  const canUpload = health?.capabilities.image_import === true;
  const totalBytes = files.reduce((sum, file) => sum + file.size, 0);
  const currentBatch = batch?.id === selectedId ? batch : null;

  function addFiles(incoming: File[]) {
    if (writeLock.current || incoming.length === 0) return;
    const next = [...files, ...incoming];
    let issue: string | null = null;
    if (next.length > MAX_FILES) issue = '一次最多导入 20 张图片，请移除部分图片后重选。';
    else if (incoming.some(file => !file.type.startsWith('image/'))) issue = '请选择图片文件；无法确定图片类型的文件请先转换为 PNG 或 JPEG。';
    else if (incoming.some(file => file.size === 0)) issue = '存在空文件，请移除后重新选择。';
    else if (incoming.some(file => file.size > MAX_FILE_SIZE)) issue = '每张图片不能超过 20 MiB，请压缩超限图片后重选。';
    else if (next.reduce((sum, file) => sum + file.size, 0) > MAX_TOTAL_SIZE) issue = '图片总大小超过 100 MiB，请分批导入。';
    setFileError(issue);
    if (issue) return;
    setFiles(next);
    setUploadNotice(null);
    setUploadError(null);
  }

  async function importCatalog() {
    if (writeLock.current || !canImportCatalog) return;
    writeLock.current = true;
    setBusy('catalog');
    setImportError(null);
    setImportNotice(null);
    try {
      const result = await api.importCatalog();
      setImportNotice(`来源快照导入完成：新增 ${result.created} 条，已有 ${result.existing} 条，总计 ${result.total} 条。来源：${result.source}`);
    } catch (error) {
      setImportError(`${errorMessage(error)} 请先刷新目录确认结果，再决定是否重试。`);
    } finally {
      writeLock.current = false;
      setBusy(null);
      setRevision(value => value + 1);
    }
  }

  async function upload() {
    if (writeLock.current || !canUpload || files.length === 0) return;
    writeLock.current = true;
    setBusy('upload');
    setUploadError(null);
    setUploadNotice(null);
    setFileError(null);
    try {
      const result = await api.upload(files, source);
      setFiles([]);
      setSelectedId(result.id);
      setUploadNotice(`已保存本批次 ${result.items.length} 张原图，等待核对。识别与对局分组暂未接入。`);
    } catch (error) {
      setUploadError(`${errorMessage(error)} 所选文件已保留；请先刷新历史批次确认是否已保存，再决定是否重试。`);
    } finally {
      writeLock.current = false;
      setBusy(null);
      setRevision(value => value + 1);
    }
  }

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main">跳至采集工作台</a>
      <aside className="sidebar">
        <a className="brand" href="#main" aria-label="忘川 BP 助手首页">
          <span className="brand-seal" aria-hidden="true">川</span>
          <span><strong>忘川</strong><span className="brand-subtitle">个人 BP 助手</span></span>
        </a>
        <p className="sidebar-caption">新区 · 个人名士池 · 五选五</p>
        <nav aria-label="主导航">
          <a className="nav-active" href="#collectors" aria-current="page"><span aria-hidden="true">▣</span>Windows 接入</a>
          <a href="#capture">采集会话</a>
          <a href="#catalog">名士目录</a>
          <a href="#history">历史导入</a>
          <a href="#annotations">标注与候选复核</a>
        </nav>
        <div className="future-nav">
          <p>后续能力</p>
          <span>实时 BP <small>未接入</small></span>
          <span>对手档案 <small>未接入</small></span>
          <span>知识与规则 <small>未接入</small></span>
        </div>
        <div className="sidebar-note"><strong>先留原图，再核对</strong><p>保存证据是第一步。名士、选人顺序与结果，均需后续核验。</p></div>
      </aside>

      <div className="workspace">
        <header className="topbar">
          <div className="service-state" role="status"><span className={`status-dot ${health ? 'online' : ''}`} />
            {healthLoading ? '正在检查本地服务' : health ? `本地服务可用 · v${health.version}` : '本地服务未连接'}
          </div>
          <button type="button" className="button-quiet" disabled={healthLoading || batchesLoading || writesDisabled} onClick={() => setRevision(value => value + 1)}>刷新数据</button>
        </header>
        <main id="main" tabIndex={-1}>
          <div className="page-heading"><div><h1>采集工作台</h1><p>将关键截图留在本地，为每一次核对保留依据。</p></div><span className="phase-label">标注与候选复核</span></div>
          <ErrorNotice message={healthError} />
          <section className="capability-bar" aria-label="实际能力状态">
            <span><i className={health?.capabilities.catalog ? 'available' : ''} />名士目录 <b>{health ? health.capabilities.catalog ? '可用' : '未接入' : '待检查'}</b></span>
            <span><i className={health?.capabilities.image_import ? 'available' : ''} />图片保存 <b>{health ? health.capabilities.image_import ? '可用' : '未接入' : '待检查'}</b></span>
            <span>BP 候选复核 <b>{health?.capabilities.bp_candidate_retrieval ? '实验可用' : '未连接'}</b></span>
            <span>OCR 识别 <b>{health?.capabilities.ocr ? '服务可用，本页未接入' : '未接入'}</b></span>
            <span>Windows 采集接收 <b>{health?.capabilities.collector_receive ? '可配对或离线导入' : '未连接'}</b></span>
          </section>
          <div className="scope-notice"><span aria-hidden="true">!</span><p>{health?.capabilities.bp_candidate_retrieval ? '可持续保存 MuMu 截图并生成候选对局组，也可标注入库与实验候选复核。页面归组、名士身份、选人顺序与胜负均须人工核对。' : '可先保存原图。标注与候选复核需要新版后端；若接口未连接，请重启本地服务。'}</p></div>
          <dl className="counts" aria-label="服务记录数量">
            <div><dt>名士目录</dt><dd>{health?.counts.characters ?? '—'}<small>条</small></dd></div>
            <div><dt>已存原图</dt><dd>{health?.counts.evidence ?? '—'}<small>张</small></dd></div>
            <div><dt>导入批次</dt><dd>{health?.counts.imports ?? '—'}<small>批</small></dd></div>
          </dl>

          <CollectorConnections />
          <CaptureWorkbench />
          <AnnotationWorkbench onSaved={() => setRevision(value => value + 1)} />
          <div className="content-grid">
            <section className="panel catalog-panel" id="catalog" aria-labelledby="catalog-title">
              <div className="section-heading"><div><h2 id="catalog-title">名士目录</h2><p>来源身份目录，游戏机制待核验</p></div></div>
              <button type="button" className="button-secondary import-button" disabled={writesDisabled || !canImportCatalog} onClick={() => void importCatalog()}>{busy === 'catalog' ? '正在导入来源快照…' : '导入来源快照'}</button>
              <p className="field-hint">读取本地来源快照；重复导入由服务端处理。来源文件缺失时会显示服务返回的原因。</p>
              <ErrorNotice message={importError} />
              {importNotice && <p className="success-notice" role="status">{importNotice}</p>}
              <label className="search-label" htmlFor="catalog-search">搜索名士</label>
              <div className="search-box"><span aria-hidden="true">⌕</span><input id="catalog-search" type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="输入名士姓名" autoComplete="off" /></div>
              <div className="catalog-summary" role="status">{catalogLoading ? '正在查询目录…' : characterTotal === null ? '目录暂不可用' : `找到 ${characterTotal} 条，展示 ${characters.length} 条`}</div>
              <ErrorNotice message={catalogError} />
              <div className="character-list" aria-busy={catalogLoading}>
                {!catalogLoading && !catalogError && characters.length === 0 && <div className="empty-state"><strong>{query.trim() ? '未找到匹配名士' : '目录中还没有名士'}</strong><p>{query.trim() ? '尝试其他姓名，或清空搜索。' : '导入本地来源快照后，可在此检索。'}</p></div>}
                {!catalogLoading && characters.map(character => <article className="character-row" key={character.id}>
                  <div><h3>{character.name}</h3><span className="review-label">{verificationLabel(character.verification_status)}</span></div>
                  <p>{character.source_name}<span>来源 ID：{character.source_id}</span></p>
                </article>)}
              </div>
              <p className="catalog-footnote">来源目录不等同于已验证的技能、数值或当前游戏全量。</p>
            </section>

            <div className="collection-column">
              <section className="panel upload-panel" aria-labelledby="upload-title">
                <div className="section-heading"><div><h2 id="upload-title">导入关键截图</h2><p>BP 完成图、结算图或其他需要保留的证据</p></div><span className="tag">多图导入</span></div>
                <fieldset className="source-picker" disabled={writesDisabled}><legend>图片来源</legend>
                  {(['manual', 'phone', 'mumu'] as const).map(kind => <label key={kind}><input type="radio" name="source" value={kind} checked={source === kind} onChange={() => setSource(kind)} /><span>{sourceNames[kind]}</span></label>)}
                </fieldset>
                <p className="field-hint">此处 MuMu 选项标记已导出文件的来源；连接模拟器请使用上方“MuMu 持续采集”。</p>
                <div className={`dropzone ${dragging ? 'dragging' : ''} ${writesDisabled ? 'disabled' : ''}`}
                  onDragEnter={event => { event.preventDefault(); if (writeLock.current) return; dragDepth.current += 1; setDragging(true); }}
                  onDragOver={event => { event.preventDefault(); event.dataTransfer.dropEffect = writesDisabled ? 'none' : 'copy'; }}
                  onDragLeave={event => { event.preventDefault(); dragDepth.current = Math.max(0, dragDepth.current - 1); if (!dragDepth.current) setDragging(false); }}
                  onDrop={event => { event.preventDefault(); dragDepth.current = 0; setDragging(false); addFiles(Array.from(event.dataTransfer.files)); }}>
                  <div className="upload-glyph" aria-hidden="true"><svg viewBox="0 0 40 40" fill="none"><rect x="5" y="10" width="30" height="24" rx="4" /><path d="M20 26V4m-7 7 7-7 7 7M8 28l7-7 5 5 5-4 7 7" /></svg></div>
                  <strong>{dragging ? '松开以添加图片' : '拖放图片到这里'}</strong><p>或从本机选择多张截图</p>
                  <input ref={fileInput} className="visually-hidden" tabIndex={-1} type="file" accept="image/*" multiple disabled={writesDisabled} aria-label="选择图片文件" onChange={event => { addFiles(Array.from(event.target.files ?? [])); event.target.value = ''; }} />
                  <button type="button" className="button-secondary" disabled={writesDisabled} onClick={() => fileInput.current?.click()}>选择图片</button>
                  <small>每张 ≤ 20 MiB · 每批 ≤ 20 张 · 请求总量 ≤ 100 MiB</small>
                </div>
                <ErrorNotice message={fileError} />
                {files.length > 0 && <div className="file-queue"><div className="queue-heading"><strong>待上传 {files.length} 张 / {formatBytes(totalBytes)}</strong><button type="button" className="text-button" disabled={writesDisabled} onClick={() => { setFiles([]); setFileError(null); }}>清空选择</button></div><ul>{files.map((file, index) => <li key={`${index}-${file.name}-${file.lastModified}`}><span title={file.name}>{file.name}</span><small>{formatBytes(file.size)}</small><button type="button" className="text-button" disabled={writesDisabled} aria-label={`移除 ${file.name}`} onClick={() => { setFiles(previous => previous.filter((_, position) => position !== index)); setFileError(null); }}>移除</button></li>)}</ul></div>}
                <div className="upload-footer"><p>原图由本地服务保存。表单也占用请求大小，请为 100 MiB 上限留出余量。</p><button type="button" className="button-primary" disabled={writesDisabled || !canUpload || files.length === 0} onClick={() => void upload()}>{busy === 'upload' ? '正在保存原图…' : `保存${files.length ? ` ${files.length} 张` : ''}原图`}</button></div>
                <ErrorNotice message={uploadError} />
                {uploadNotice && <p className="success-notice" role="status">{uploadNotice}</p>}
              </section>

              <section className="panel history-panel" id="history" aria-labelledby="history-title">
                <div className="section-heading"><div><h2 id="history-title">历史导入批次</h2><p>按批次查看原图，不推断图片属于同一局</p></div><span className="muted">{batchesLoading ? '正在刷新…' : batchesError ? '读取失败' : `${batches.length} 批`}</span></div>
                <ErrorNotice message={batchesError} />
                {batchesError && batches.length > 0 && <p className="field-hint">下方是上次读取的批次，请刷新后确认最新记录。</p>}
                {!batchesLoading && !batchesError && batches.length === 0 && <div className="empty-state"><strong>还没有导入批次</strong><p>选择图片并保存后，批次与原图会出现在这里。</p></div>}
                <div className="batch-list" aria-label="选择导入批次" aria-busy={batchesLoading}>{batches.map(item => <button type="button" key={item.id} className={`batch-row ${selectedId === item.id ? 'selected' : ''}`} aria-pressed={selectedId === item.id} onClick={() => setSelectedId(item.id)}><span><strong>{sourceNames[item.source_kind] ?? item.source_kind}</strong><time dateTime={item.created_at}>{formatDate(item.created_at)}</time><span className="batch-id">批次 {item.id}</span></span><span><b>{item.items.length} 张</b><small>等待核对</small></span></button>)}</div>
                <div className="batch-detail" aria-busy={batchLoading}>
                  {batchLoading && <p className="loading-state" role="status">正在读取批次原图…</p>}
                  <ErrorNotice message={batchError} />
                  {batchError && <button type="button" className="button-secondary" onClick={() => setRevision(value => value + 1)}>重新加载批次</button>}
                  {!selectedId && batches.length > 0 && <p className="muted">选择一个批次查看原图。</p>}
                  {currentBatch && !batchLoading && <>
                    <div className="detail-heading"><h3>批次原图 <span>{currentBatch.items.length} 张</span></h3><span className="tag amber">等待核对</span></div>
                    <p className="detail-id">批次 ID：{currentBatch.id}</p>
                    <p className="field-hint">原图已保存，等待核对。点击图片查看原尺寸与文件信息。</p>
                    {currentBatch.items.length === 0 && <p className="empty-state">此批次未返回原图记录，请刷新后确认。</p>}
                    <div className="evidence-grid">{currentBatch.items.map(item => <article className="evidence-card" key={item.id}><button type="button" className="evidence-button" aria-label={`查看原图：${item.filename}`} onClick={() => setViewing(item)}><OriginalImage key={`${item.id}-${revision}`} item={item} className="evidence-thumbnail" /><span className="image-action">查看原图</span></button><div className="evidence-caption"><h4 title={item.filename}>{item.filename}</h4><p>{item.width} × {item.height} · {formatBytes(item.byte_size)}</p><span>{item.duplicate ? '重复图片 · 本批次已关联' : '原图已保存，等待核对'}</span></div></article>)}</div>
                  </>}
                </div>
              </section>
            </div>
          </div>
          <footer className="page-footer"><span>忘川个人 BP 助手</span><span>本地服务保存数据 · 页面不使用浏览器存储</span></footer>
        </main>
      </div>
      {viewing && <ImageViewer key={viewing.id} item={viewing} onClose={() => setViewing(null)} />}
    </div>
  );
}
