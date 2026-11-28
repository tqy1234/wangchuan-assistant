import { useEffect, useRef, useState } from 'react';
import { errorMessage, request, write } from './api';
import './capture-workbench.css';

type PageType = 'bp' | 'versus' | 'result' | 'history' | 'battle' | 'unknown';
type Session = {
  id: string; status: 'running' | 'reconnecting' | 'stopping' | 'stopped' | 'interrupted' | 'failed' | 'limit_reached' | 'receiving' | 'received';
  device_id: string; started_at: string; ended_at: string | null;
  last_observed_at: string | null; last_saved_at: string | null;
  observed_frames: number; saved_frames: number; stored_bytes: number;
  error: string | null; message: string; options: Record<string, number>; source_kind?: string;
};
type Group = {
  id: string; status: 'needs_review'; started_at: string; ended_at: string | null;
  reason: string; pages: string[]; frame_count: number; coverage: 'candidate_set' | 'partial';
};
type Frame = {
  id: string; captured_at: string; group_id: string; page_type: PageType; page_score: number;
  sha256: string; relative_path: string; width: number; height: number; reason: string;
};
type Discovery = { available: boolean; executable: string | null; devices: { id: string; state: string; label: string }[]; message: string };
type Detail = { session: Session; groups: Group[]; frames: Frame[] };
type Options = { poll_seconds: number; save_interval_seconds: number; heartbeat_seconds: number; max_hours: number; max_storage_mb: number };
const defaults: Options = { poll_seconds: 2, save_interval_seconds: 6, heartbeat_seconds: 30, max_hours: 4, max_storage_mb: 4096 };
const pageNames: Record<PageType, string> = { bp: 'BP', versus: '对阵', result: '结算', history: '战绩', battle: '战斗', unknown: '未分类' };
const statusNames: Record<Session['status'], string> = {
  running: '正在采集', reconnecting: '设备断连，等待重连', stopping: '正在停止', stopped: '已停止',
  interrupted: '采集中断', failed: '采集失败', limit_reached: '已达采集上限',
  receiving: '正在接收 Windows 截图', received: '远端会话已接收',
};
const sessionPath = (id: string) => `/api/capture/sessions/${encodeURIComponent(id)}`;
const active = (session: Session) => ['running', 'reconnecting', 'stopping'].includes(session.status);
function time(value: string | null) {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false });
}
function bytes(value: number) { return `${(value / 1024 / 1024).toFixed(1)} MiB`; }
function upsert(items: Session[], session: Session) {
  return [session, ...items.filter(item => item.id !== session.id)].sort((a, b) => b.started_at.localeCompare(a.started_at));
}
function optionsError(options: Options) {
  const checks: [number, number, number, string][] = [
    [options.poll_seconds, 1, 10, '观察间隔'], [options.save_interval_seconds, 2, 60, '变化帧保存间隔'],
    [options.heartbeat_seconds, 10, 120, '保底保存间隔'], [options.max_hours, .1, 12, '最长采集时间'],
    [options.max_storage_mb, 128, 16384, '容量上限'],
  ];
  for (const [value, min, max, label] of checks) {
    if (!Number.isFinite(value) || value < min || value > max) return `${label}须在 ${min}–${max} 之间。`;
  }
  if (options.save_interval_seconds < options.poll_seconds) return '变化帧保存间隔不能小于观察间隔。';
  if (options.heartbeat_seconds < options.save_interval_seconds) return '保底保存间隔不能小于变化帧保存间隔。';
  return '';
}

function CaptureImage({ sessionId, frame }: { sessionId: string; frame: Frame }) {
  const [failed, setFailed] = useState(false);
  const url = `${sessionPath(sessionId)}/frames/${encodeURIComponent(frame.id)}/image`;
  return <article className="cwb-frame">
    {failed ? <div className="cwb-image-failed">截图加载失败，请刷新会话后重试。</div>
      : <a href={url} target="_blank" rel="noopener noreferrer" aria-label={`查看${pageNames[frame.page_type]}原图，${time(frame.captured_at)}`}>
        <img src={url} alt={`${pageNames[frame.page_type]}候选截图`} loading="lazy" onError={() => setFailed(true)} />
        <span>查看原图</span>
      </a>}
    <div><strong>{pageNames[frame.page_type]}</strong><time dateTime={frame.captured_at}>{time(frame.captured_at)}</time>
      <small>{frame.width} × {frame.height} px</small>{frame.reason && <p>{frame.reason}</p>}</div>
  </article>;
}

export default function CaptureWorkbench() {
  const [discovery, setDiscovery] = useState<Discovery | null>(null), [deviceId, setDeviceId] = useState('');
  const [discovering, setDiscovering] = useState(false), [discoveryError, setDiscoveryError] = useState('');
  const [sessions, setSessions] = useState<Session[]>([]), [selectedId, setSelectedId] = useState('');
  const [listReady, setListReady] = useState(false), [listError, setListError] = useState('');
  const [detail, setDetail] = useState<Detail | null>(null), [detailError, setDetailError] = useState('');
  const [detailLoading, setDetailLoading] = useState(false), [revision, setRevision] = useState(0);
  const [options, setOptions] = useState<Options>(defaults);
  const [busy, setBusy] = useState(''), [actionError, setActionError] = useState(''), [notice, setNotice] = useState('');
  const [profilePage, setProfilePage] = useState<Exclude<PageType, 'unknown'>>('bp');
  const [profileBusy, setProfileBusy] = useState(false), [profileMessage, setProfileMessage] = useState(''), [profileError, setProfileError] = useState('');
  const lifecycle = useRef<AbortController | null>(null), controlLock = useRef(false), discoverLock = useRef(false), profileLock = useRef(false);
  const epoch = useRef(0), selected = useRef(''), selectionVersion = useRef(0);
  function chooseSession(id: string) { selected.current = id; selectionVersion.current += 1; setSelectedId(id); }
  useEffect(() => {
    const controller = new AbortController(); lifecycle.current = controller;
    return () => { controller.abort(); };
  }, []);

  // Recursive timers prevent overlapping reads; epochs discard reads started before a control action.
  useEffect(() => {
    const controller = new AbortController(); let timer: number | undefined;
    async function poll() {
      const version = epoch.current;
      try {
        const result = await request<{ items: Session[] }>('/api/capture/sessions', { signal: controller.signal });
        if (controller.signal.aborted || version !== epoch.current) return;
        const items = [...result.items].sort((a, b) => b.started_at.localeCompare(a.started_at));
        setSessions(items); setListError(''); setListReady(true);
        if (!selected.current && items.length) chooseSession(items[0].id);
      } catch (cause) {
        if (!controller.signal.aborted && version === epoch.current) { setListError(errorMessage(cause)); setListReady(true); }
      } finally { if (!controller.signal.aborted) timer = window.setTimeout(() => void poll(), 3000); }
    }
    void poll();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [revision]);

  useEffect(() => {
    setDetail(null); setDetailError(''); setDetailLoading(!!selectedId);
    if (!selectedId) return;
    const controller = new AbortController(); let timer: number | undefined;
    async function poll() {
      const version = epoch.current;
      try {
        const result = await request<Detail>(sessionPath(selectedId), { signal: controller.signal });
        if (controller.signal.aborted || version !== epoch.current || selected.current !== selectedId) return;
        setDetail(result); setDetailError(''); setDetailLoading(false);
      } catch (cause) {
        if (!controller.signal.aborted && version === epoch.current) { setDetailError(errorMessage(cause)); setDetailLoading(false); }
      } finally { if (!controller.signal.aborted) timer = window.setTimeout(() => void poll(), 3000); }
    }
    void poll();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [selectedId, revision]);

  const current = detail?.session.id === selectedId ? detail : null;
  const knownSessions = current ? upsert(sessions, current.session) : sessions;
  const liveSessions = knownSessions.filter(active);
  const connected = discovery?.devices.filter(device => device.state === 'device') ?? [];
  const selectedDevice = connected.find(device => device.id === deviceId);
  const validation = optionsError(options);

  async function discover() {
    if (discoverLock.current || !lifecycle.current) return;
    const signal = lifecycle.current.signal; discoverLock.current = true; setDiscovering(true); setDiscoveryError('');
    try {
      const result = await write<Discovery>('/api/capture/discover');
      if (signal.aborted) return;
      setDiscovery(result);
      setDeviceId(previous => result.devices.some(item => item.id === previous && item.state === 'device') ? previous : result.devices.find(item => item.state === 'device')?.id ?? '');
    } catch (cause) { if (!signal.aborted) setDiscoveryError(errorMessage(cause)); }
    finally { discoverLock.current = false; if (!signal.aborted) setDiscovering(false); }
  }
  async function control(kind: 'start' | 'stop', target?: Session) {
    if (controlLock.current || !lifecycle.current || (kind === 'start' && (!selectedDevice || validation || !listReady || listError || liveSessions.length))) return;
    if (kind === 'stop' && (!target || !active(target) || target.status === 'stopping')) return;
    const signal = lifecycle.current.signal, selectionAtStart = selectionVersion.current;
    controlLock.current = true; epoch.current += 1; setBusy(kind === 'start' ? 'start' : target!.id); setActionError(''); setNotice('');
    try {
      const result = kind === 'start'
        ? await write<Session>('/api/capture/sessions', JSON.stringify({ device_id: deviceId, ...options }), { 'Content-Type': 'application/json' })
        : await write<Session>(`${sessionPath(target!.id)}/stop`);
      if (signal.aborted) return;
      epoch.current += 1; setSessions(previous => upsert(previous, result));
      setDetail(previous => previous?.session.id === result.id ? { ...previous, session: result } : previous);
      if (kind === 'start' && selectionAtStart === selectionVersion.current) chooseSession(result.id);
      setNotice(`会话 ${result.id}：${statusNames[result.status]}。${result.message}`);
    } catch (cause) {
      if (!signal.aborted) setActionError(`${errorMessage(cause)} 操作结果尚未确认，请查看刷新后的会话状态，再决定是否重试。`);
    } finally {
      controlLock.current = false; epoch.current += 1;
      if (!signal.aborted) { setBusy(''); setRevision(value => value + 1); }
    }
  }
  async function calibrate() {
    if (profileLock.current || !selectedDevice || !lifecycle.current) return;
    const signal = lifecycle.current.signal; profileLock.current = true; setProfileBusy(true); setProfileMessage(''); setProfileError('');
    try {
      const result = await write<{ page_type: Exclude<PageType, 'unknown'>; message: string }>('/api/capture/profiles', JSON.stringify({ device_id: deviceId, page_type: profilePage }), { 'Content-Type': 'application/json' });
      if (!signal.aborted) setProfileMessage(`${pageNames[result.page_type]}：${result.message}`);
    } catch (cause) { if (!signal.aborted) setProfileError(errorMessage(cause)); }
    finally { profileLock.current = false; if (!signal.aborted) setProfileBusy(false); }
  }

  return <section id="capture" className="panel cwb-workbench" aria-labelledby="cwb-title">
    <header className="cwb-heading"><div><h2 id="cwb-title">MuMu 持续采集</h2><p>在 Windows 打开 MuMu 和游戏，开始后照常玩。自动留图，结束后复核候选对局。</p></div><span className="tag amber">候选待核对</span></header>
    <div className="cwb-controls">
      <button type="button" className="button-secondary" disabled={discovering} onClick={() => void discover()}>{discovering ? '正在发现模拟器…' : '发现模拟器'}</button>
      <label className="cwb-device">采集设备<select value={deviceId} disabled={!discovery || discovering || busy === 'start'} onChange={event => { setDeviceId(event.target.value); setProfileMessage(''); }}>
        <option value="">{connected.length ? '请选择设备' : '先发现已连接的设备'}</option>
        {discovery?.devices.map(device => <option key={device.id} value={device.id} disabled={device.state !== 'device'}>{device.label || device.id}（{device.id} / {device.state}）</option>)}
      </select></label>
      <button type="button" className="button-primary" disabled={!!busy || !selectedDevice || !discovery?.available || !!validation || !listReady || !!listError || liveSessions.length > 0} onClick={() => void control('start')}>{busy === 'start' ? '正在开始…' : '开始持续采集'}</button>
    </div>
    {!discovery && <p className="cwb-hint">先点击“发现模拟器”，选择设备后开始；页面不会自动开始采集。</p>}
    {discovery && <p className="cwb-hint" role="status">{discovery.message}{!discovery.available && ' 请先按提示检查 MuMu / ADB，再重新发现。'}{discovery.available && !connected.length && ' 暂无可采集设备，请启动 MuMu，确认 ADB 已开启后重新发现。'}</p>}
    {discoveryError && <p className="error-notice" role="alert">{discoveryError}</p>}
    <details className="cwb-advanced"><summary>高级采集设置 <span>默认适合连续游玩 2–3 小时</span></summary>
      <fieldset disabled={!!busy || liveSessions.length > 0}><div className="cwb-options">
        {([
          ['poll_seconds', '观察间隔（秒）', 1, 10, 1], ['save_interval_seconds', '变化帧至少间隔（秒）', 2, 60, 1],
          ['heartbeat_seconds', '保底保存间隔（秒）', 10, 120, 1], ['max_hours', '最长采集（小时）', .1, 12, .1],
          ['max_storage_mb', '容量上限（MiB）', 128, 16384, 1],
        ] as const).map(([key, label, min, max, step]) => <label key={key}>{label}<input type="number" min={min} max={max} step={step} value={Number.isNaN(options[key]) ? '' : options[key]} onChange={event => setOptions(previous => ({ ...previous, [key]: event.target.valueAsNumber }))} /></label>)}
      </div></fieldset>
      <p className="cwb-hint">观察不等于保存；变化帧按最短间隔保存，保底间隔用于留存静止页面。设置仅用于新会话。</p>
      {validation && <p className="error-notice" role="alert">{validation}</p>}
    </details>
    {liveSessions.map(session => <div className={`cwb-live ${session.status === 'reconnecting' ? 'cwb-attention' : ''}`} key={session.id}>
      <div><strong>{statusNames[session.status]}</strong><p>{session.device_id} · 开始于 {time(session.started_at)}</p><p>已观测 {session.observed_frames.toLocaleString()} 帧 · 已保存 {session.saved_frames.toLocaleString()} 张 · 预算用量 {bytes(session.stored_bytes)}</p><p>{session.message}</p>{session.error && <p>{session.error}</p>}</div>
      <button type="button" className="cwb-stop" disabled={!!busy || session.status === 'stopping'} onClick={() => void control('stop', session)}>{busy === session.id ? '正在请求停止…' : session.status === 'stopping' ? '正在停止，等待落盘…' : '停止采集'}</button>
    </div>)}
    <div aria-live="polite">{notice && <p className="cwb-hint">{notice}</p>}</div>
    {actionError && <p className="error-notice" role="alert">{actionError}</p>}
    <details className="cwb-advanced"><summary>页面校准（可选）</summary>
      <p className="cwb-hint">初次使用时，可在 BP、对阵、结算、战绩、战斗页面各保存一次当前画面模板，提高页面候选归组效果。以后正常游玩即可，无需每局操作；模板不会确认名士身份或胜负。</p>
      <div className="cwb-controls"><label>模拟器当前显示的页面<select value={profilePage} disabled={profileBusy} onChange={event => setProfilePage(event.target.value as Exclude<PageType, 'unknown'>)}>{(['bp', 'versus', 'result', 'history', 'battle'] as const).map(page => <option key={page} value={page}>{pageNames[page]}</option>)}</select></label>
        <button type="button" disabled={!selectedDevice || !discovery?.available || profileBusy} onClick={() => void calibrate()}>{profileBusy ? '正在保存模板…' : '保存当前页面模板'}</button></div>
      {profileMessage && <p className="cwb-hint" role="status">{profileMessage}</p>}{profileError && <p className="error-notice" role="alert">{profileError}</p>}
    </details>
    <div className="cwb-history-heading"><h3>采集会话</h3><button type="button" className="button-quiet" onClick={() => setRevision(value => value + 1)}>刷新会话</button></div>
    {listError && <p className="error-notice" role="alert">{listError} 会话列表未能更新；保留上次记录，可继续尝试停止已知的活动会话。</p>}
    {!listReady && <p className="cwb-hint" role="status">正在读取采集会话…</p>}
    {listReady && !listError && !sessions.length && <div className="empty-state"><strong>还没有采集会话</strong><p>发现模拟器并开始后，截图和候选对局会保存在这里。</p></div>}
    {!!knownSessions.length && <label className="cwb-session-picker">选择当前或历史会话<select value={selectedId} onChange={event => chooseSession(event.target.value)}><option value="">请选择会话</option>{knownSessions.map(session => <option key={session.id} value={session.id}>{time(session.started_at)} / {session.device_id} / {statusNames[session.status]} / {session.id}</option>)}</select></label>}
    {detailLoading && <p className="cwb-hint" role="status">正在读取所选会话…</p>}
    {detailError && <p className="error-notice" role="alert">{detailError} 所选会话数据未能更新，下面可能是上次读取的内容。</p>}
    {current && <div className="cwb-detail">
      <div className="cwb-detail-heading"><div><h3>{statusNames[current.session.status]}</h3><p>设备 {current.session.device_id} · {time(current.session.started_at)}{current.session.ended_at && ` 至 ${time(current.session.ended_at)}`}</p></div><a href={`${sessionPath(current.session.id)}/manifest`} download>下载完整会话 JSON</a></div>
      <p className="cwb-hint">{current.session.message}</p>
      {current.session.error && <p className="error-notice" role="alert">{current.session.error}</p>}
      {current.session.status === 'reconnecting' && <p className="cwb-warning" role="status">设备连接已中断，采集器正在等待重连；这段时间可能缺图。请检查 MuMu 和 ADB，或点击上方“停止采集”。</p>}
      {['interrupted', 'failed', 'limit_reached'].includes(current.session.status) && <p className="cwb-warning">采集已结束，请结合服务提示检查设备、时长或容量。需要继续时，重新发现设备并手动开始新会话。</p>}
      <dl className="cwb-metrics">
        <div><dt>已观测</dt><dd>{current.session.observed_frames.toLocaleString()}<small>帧</small></dd></div>
        <div><dt>已保存</dt><dd>{current.session.saved_frames.toLocaleString()}<small>张</small></dd></div>
        <div><dt>截图预算用量</dt><dd>{bytes(current.session.stored_bytes)}</dd><small>上限 {current.session.options.max_storage_mb ?? '—'} MiB</small></div>
      </dl>
      <div className="cwb-timestamps"><span>最近观测：{time(current.session.last_observed_at)}</span><span>最近保存：{time(current.session.last_saved_at)}</span></div>
      <p className="cwb-directory">{current.session.source_kind === 'collector' ? <>远端原图保存于 <code>runtime-data/evidence/</code>，归组记录在主库，可下载完整会话 JSON。</> : <>保存目录：<code>runtime-data/capture/sessions/{current.session.id}/</code></>}</p>
      <div className="cwb-groups-heading"><h3>候选对局组 <small>{current.groups.length} 组</small></h3><span className="tag amber">身份、选人顺序与胜负待确认</span></div>
      <p className="cwb-hint">按页面变化归组，可能拆局或合局。页面详情仅显示最近 200 张截图，组信息为全部；更早截图的记录请下载完整会话 JSON。</p>
      {!current.groups.length && <div className="empty-state"><strong>尚无候选对局组</strong><p>等待采集到可归组页面；也可展开“页面校准”保存模板，提高归组效果。</p></div>}
      <div className="cwb-groups">{current.groups.map((group, index) => {
        const frames = current.frames.filter(frame => frame.group_id === group.id);
        const missing: PageType[] = (['bp', 'versus'] as const).filter(page => !group.pages.includes(page));
        if (!group.pages.includes('result') && !group.pages.includes('history')) missing.push('result');
        return <article className="cwb-group" key={group.id}>
          <div className="cwb-group-heading"><div><h4>候选对局 {index + 1}</h4><p>{time(group.started_at)}{group.ended_at ? ` 至 ${time(group.ended_at)}` : ' 起'} · {group.frame_count} 张</p></div><span className="tag amber">{group.coverage === 'partial' ? '素材不完整 · 待核对' : '候选页面集 · 待核对'}</span></div>
          <p className="cwb-hint">{group.reason}</p>
          <div className="cwb-page-tags">{group.pages.map(page => <span key={page}>{pageNames[page as PageType] ?? page}</span>)}</div>
          {missing.length > 0 && <p className="cwb-warning">尚未记录 {missing.map(page => pageNames[page]).join('、')} 页；可能未经过该页面、未识别或采集缺页，请对照原图核对。</p>}
          {!missing.length && <p className="cwb-hint">已记录 BP、对阵、结算、战绩候选页面，仍需核对是否属于同一局。</p>}
          {frames.length < group.frame_count && <p className="cwb-hint">本组共 {group.frame_count} 张，最近 200 张范围内可预览 {frames.length} 张；完整记录见会话 JSON。</p>}
          <div className="cwb-frames">{frames.map(frame => <CaptureImage key={frame.id} sessionId={current.session.id} frame={frame} />)}</div>
        </article>;
      })}</div>
      {current.frames.some(frame => !current.groups.some(group => group.id === frame.group_id)) && <details className="cwb-advanced"><summary>未归组截图</summary><div className="cwb-frames">{current.frames.filter(frame => !current.groups.some(group => group.id === frame.group_id)).map(frame => <CaptureImage key={frame.id} sessionId={current.session.id} frame={frame} />)}</div></details>}
    </div>}
  </section>;
}
