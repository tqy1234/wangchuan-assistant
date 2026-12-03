import { useEffect, useRef, useState } from 'react';
import { errorMessage, request, write } from './api';
import './collector-connections.css';

type Device = { collector_id: string; name: string; status: string; created_at: string; revoked_at: string | null };
type Listener = { enabled: boolean; running: boolean; host: string | null; port: number };
type Pairing = { code: string; expires_at: string };

export default function CollectorConnections() {
  const [devices, setDevices] = useState<Device[]>([]), [listener, setListener] = useState<Listener | null>(null);
  const [pairing, setPairing] = useState<Pairing | null>(null), [name, setName] = useState('Windows MuMu');
  const [file, setFile] = useState<File | null>(null), [busy, setBusy] = useState('');
  const [error, setError] = useState(''), [readError, setReadError] = useState(''), [notice, setNotice] = useState('');
  const [revision, setRevision] = useState(0);
  const lock = useRef(false), mounted = useRef(false);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    const controller = new AbortController(); let timer: number | undefined;
    async function refresh() {
      try {
        const [status, result] = await Promise.all([
          request<Listener>('/api/collectors/status', { signal: controller.signal }),
          request<{ items: Device[] }>('/api/collectors', { signal: controller.signal }),
        ]);
        if (!controller.signal.aborted) { setListener(status); setDevices(result.items); setReadError(''); }
      } catch (cause) { if (!controller.signal.aborted) setReadError(errorMessage(cause)); }
      finally { if (!controller.signal.aborted) timer = window.setTimeout(() => void refresh(), 5000); }
    }
    void refresh();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [revision]);

  async function act(kind: string, operation: () => Promise<void>) {
    if (lock.current) return;
    lock.current = true; setBusy(kind); setError(''); setNotice('');
    try { await operation(); }
    catch (cause) { if (mounted.current) setError(errorMessage(cause)); }
    finally { lock.current = false; if (mounted.current) { setBusy(''); setRevision(value => value + 1); } }
  }
  async function createPairing() {
    await act('pair', async () => {
      const result = await write<Pairing>('/api/collectors/pairings', JSON.stringify({ name }), { 'Content-Type': 'application/json' });
      if (mounted.current) setPairing(result);
    });
  }
  async function importBundle() {
    if (!file) return;
    if (!file.size || file.size > 8 * 1024 ** 3) { setError('请选择不超过 8 GiB 的离线 ZIP。'); return; }
    const data = new FormData(); data.append('file', file);
    await act('import', async () => {
      const result = await write<Record<string, unknown>>('/api/collectors/import', data);
      if (mounted.current) {
        setNotice(`离线包已接收。${typeof result.received_frames === 'number' ? `已处理 ${result.received_frames} 张。` : ''}请在下方采集会话中查看；归组仍待核对。`);
        setFile(null);
      }
    });
  }
  return <section className="panel collector-connections" id="collectors" aria-labelledby="collectors-title">
    <header className="section-heading"><div><h2 id="collectors-title">Windows 采集器接入</h2><p>Mac 保存主库与分析结果，Windows 留图并在连接恢复后补传。</p></div><span className="tag">Mac 主站</span></header>
    {readError && <p className="error-notice" role="alert">{readError}</p>}
    <p className="collector-listener" role="status">{!listener ? '正在检查接收服务…' : listener.running
      ? `接收入口已运行：${listener.host}:${listener.port}。在 Windows 填写可达的 Mac 局域网或私有组网地址。`
      : '接收入口未启用，仍可导入离线包。在线同步需用 --receiver-host 启动 Mac 服务。'}</p>
    <div className="collector-methods">
      <div className="collector-method"><h3>配对后自动回传</h3>
        <label>采集器名称<input maxLength={100} value={name} onChange={event => setName(event.target.value)} /></label>
        <button type="button" disabled={!!busy || !name.trim() || !listener?.running} onClick={() => void createPairing()}>{busy === 'pair' ? '正在生成…' : '生成一次性配对码'}</button>
        {pairing && <div className="collector-pairing"><label>在 Windows 采集器中输入的六位配对码<input readOnly inputMode="numeric" maxLength={6} value={pairing.code} onFocus={event => event.target.select()} /></label><p>有效至 {new Date(pairing.expires_at).toLocaleTimeString('zh-CN')}（5 分钟内），使用一次后失效。输错 5 次会被暂时拒绝。只交给你自己的采集器。</p><button type="button" onClick={() => setPairing(null)}>隐藏配对码</button></div>}
        <p className="field-hint">Windows 端不需要完整主站或百科图库。主站网页继续只在本机打开。</p>
      </div>
      <div className="collector-method"><h3>导入离线采集包</h3>
        <p>在 Windows 采集器中导出已停止的会话，将 ZIP 拷回这里；重复导入会复用已有记录。</p>
        <label>选择采集器导出的 ZIP<input type="file" accept=".zip,application/zip" disabled={!!busy} onChange={event => setFile(event.target.files?.[0] ?? null)} /></label>
        <button type="button" disabled={!!busy || !file} onClick={() => void importBundle()}>{busy === 'import' ? '正在校验并接收，请保持页面打开…' : '校验并导入采集包'}</button>
        <p className="field-hint">导入错误会保留已接收部分，可用同一包重试。不会覆盖已有数据库。</p>
      </div>
    </div>
    {error && <p className="error-notice" role="alert">{error}</p>}{notice && <p className="success-notice" role="status">{notice}</p>}
    <h3>已配对设备</h3>
    {!devices.length && <p className="field-hint">还没有配对设备。先在 Windows 启动采集器，再生成配对码。</p>}
    {devices.map(device => <div className="collector-device" key={device.collector_id}><div><strong>{device.name}</strong><p>{device.status === 'revoked' ? '已撤销，旧凭据无法上传' : '已配对，可接收此设备上传'} · {new Date(device.created_at).toLocaleString('zh-CN')}</p></div>
      <button type="button" disabled={!!busy || device.status === 'revoked'} onClick={() => void act(device.collector_id, async () => {
        await write(`/api/collectors/${encodeURIComponent(device.collector_id)}/revoke`);
        if (mounted.current) setNotice('设备凭据已撤销；该设备的本地截图仍保留。');
      })}>撤销接入</button></div>)}
  </section>;
}
