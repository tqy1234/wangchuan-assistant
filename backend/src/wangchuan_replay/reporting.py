"""Offline report rendering; optional live human outcome controls, no inferred wins."""
from datetime import datetime, timedelta, timezone
from html import escape
import json

_BEIJING = timezone(timedelta(hours=8))
LABELS = {'bp': 'BP候选', 'versus': '对决候选', 'battle': '战斗候选', 'result': '结果页候选', 'history': '历史补证'}
WARNINGS = {'bp_not_observed': '未取得BP页', 'result_page_missing': '未取得结果页（缺少结果截图，与人工补录胜负分别记录）',
 'no_battle_evidence_not_proof_of_forfeit': '没有战斗证据，不能据此判断BP退出',
 'versus_after_battle_boundary_uncertain': '战斗后再次出现对决，局边界需核对',
 'some_local_images_released': '部分旧截图已清理，仅剩来源记录'}


def display_time(value):
    """Render timestamp offsets only for display. Keep legacy unzoned labels as-is."""
    if not value:
        return ''
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None:
            return stamp.astimezone(_BEIJING).strftime('%Y-%m-%d %H:%M:%S 北京时间')
    except (ValueError, OverflowError):
        pass
    return value


def outcome_label(record):
    label = {'win': '胜', 'loss': '负'}.get(record['result'].get('value'), '未知')
    if record['result'].get('manual_input'):
        label += '（人工补录）'
    if record.get('human_result_needs_recheck'):
        label += '（来源变化，原人工补录待重新核对）'
    return label


def markdown(report):
    lines = ['# 本地对局报告', '', f"会话：{report['session_id']}；报告修订：{report['revision']}。", '',
             '本报告按采集页面提示组装。局边界为候选；人物、阵容、胜负尚未自动提取，未知不代表失败。', '']
    for i, r in enumerate(report['records'], 1):
        lines += [f'## 候选局 {i}', '', f"记录：{r['record_key']}；修订：{r['revision']}。",
                  f"观察区间：{display_time(r['observed_start'])} 至 {display_time(r['observed_end'])}；序号 {r['first_sequence']}–{r['last_sequence']}。",
                  f'胜负：{outcome_label(r)}。阵容、禁用、手次与玩家身份：待识别或人工补录。',
                  '页面证据：' + '、'.join(LABELS[p] for p, present in r['page_coverage'].items() if present) + '。']
        lines += [WARNINGS.get(w, w) + '。' for w in r['warnings']]
        lines += ['', '来源帧：' + ', '.join(e['frame_id'] for e in r['evidence']), '']
    lines += [f"历史补证：{len(report['history_supplements'])}张，尚未关联具体对局。",
              f"未分配观察：{len(report['unassigned_observations'])}条。"]
    return '\n'.join(lines) + '\n'


# Static code only: all user-derived text enters through escaped attributes or textContent.
LIVE_SCRIPT = r'''
(() => {
  const root = document.getElementById('live-outcomes');
  const endpoint = root.dataset.endpoint;
  let pending = false, paused = false, retry = null;
  const groups = () => Array.from(document.querySelectorAll('.outcome-controls'));
  function disable(value) {
    groups().forEach(g => g.querySelectorAll('button').forEach(b => b.disabled = value));
  }
  function update(report) {
    // A retry may return a later report; changed source images require a full reload.
    if (groups().length !== report.records.length || groups().some(g => {
      const binding = JSON.parse(g.dataset.binding);
      const r = report.records.find(r => r.record_key === binding.record_key);
      return !r || r.source_fingerprint !== binding.source_fingerprint;
    })) return false;
    document.getElementById('report-revision').textContent = report.revision;
    groups().forEach(g => {
      const binding = JSON.parse(g.dataset.binding);
      const r = report.records.find(r => r.record_key === binding.record_key);
      Object.assign(binding, {report_revision: report.revision, report_sha256: report.content_sha256,
        record_revision: r.revision, record_sha256: r.content_sha256,
        source_fingerprint: r.source_fingerprint});
      g.dataset.binding = JSON.stringify(binding);
      const card = g.closest('article');
      let label = ({win:'胜', loss:'负'})[r.result.value] || '未知';
      if (r.result.manual_input) label += '（人工补录）';
      if (r.human_result_needs_recheck) label += '（来源变化，原人工补录待重新核对）';
      card.querySelector('.outcome-label').textContent = label;
      card.querySelector('.record-revision').textContent = r.revision;
      card.querySelector('pre').textContent = JSON.stringify(r, null, 2);
      card.querySelector('.record-warnings').textContent = r.warnings.map(w => warnings[w] || w).join('；');
    });
    return true;
  }
  const warnings = JSON.parse(root.dataset.warnings);
  async function submit(action, feedback) {
    if (pending) return;
    pending = true; disable(true); feedback.textContent = '正在保存…';
    root.querySelector('.retry').hidden = true;
    try {
      const response = await fetch(endpoint, {method:'POST', credentials:'same-origin',
        headers:{'Content-Type':'application/json'}, body:JSON.stringify(action)});
      if (response.status === 409) {
        paused = true; retry = null;
        feedback.textContent = '报告或来源已变化，请重新加载后核对再补录。';
        root.querySelector('.reload').hidden = false;
        return;
      }
      if (!response.ok) throw new Error('save failed');
      const data = await response.json();
      retry = null;
      if (!update(data.report)) {
        paused = true;
        feedback.textContent = '操作已处理，报告来源已更新，请重新加载核对。';
        root.querySelector('.reload').hidden = false;
        return;
      }
      paused = false;
      root.querySelector('.reload').hidden = true;
      feedback.textContent = data.changed ? '已保存，仅修改本候选局胜负。' : '已是该结果，无需重复保存。';
    } catch (_) {
      paused = true; retry = {action, feedback};
      feedback.textContent = '未确认保存结果，请重试同一操作或重新加载核对。';
      root.querySelector('.retry').hidden = false;
      root.querySelector('.reload').hidden = false;
    } finally {
      pending = false;
      if (!paused) disable(false);
    }
  }
  groups().forEach(g => g.addEventListener('click', event => {
    const button = event.target.closest('button[data-outcome]');
    if (!button || pending || paused) return;
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    const action_id = Array.from(bytes, b => b.toString(16).padStart(2,'0')).join('');
    submit({...JSON.parse(g.dataset.binding), outcome:button.dataset.outcome, action_id},
      g.querySelector('.feedback'));
  }));
  root.querySelector('.retry').addEventListener('click', () => {
    if (retry) submit(retry.action, retry.feedback);
  });
  root.querySelector('.reload').addEventListener('click', () => { if (!pending) location.reload(); });
  // A request in flight or an ambiguous failure owns the page until resolved.
  if (root.dataset.refresh === 'true') setInterval(() => {
    if (!pending && !paused && !retry) location.reload();
  }, 5000);
})();
'''


def html_report(report, media_urls, *, refresh=False, interactive_endpoint=None, script_nonce=None, thumbnail_urls=None):
    # Portable exports use the default: no live endpoint, capability or script.
    live = bool(interactive_endpoint and script_nonce)
    cards = []
    for i, r in enumerate(report['records'], 1):
        images = []
        for e in r['evidence']:
            url = media_urls.get(e['frame_id'])
            label = escape(f"#{e['sequence']} {LABELS.get(e['page_hint'], e['page_hint'])}")
            preview = (thumbnail_urls or {}).get(e['frame_id'], url)
            images.append(f'<a href="{escape(url, quote=True)}" target="_blank" rel="noopener"><img loading="lazy" src="{escape(preview, quote=True)}" alt="{label}"><span>{label}</span></a>' if url else f'<div>{label}（本地图片缺失）</div>')
        controls = ''
        if live and r.get('source_fingerprint'):
            binding = {'session_id': report['session_id'], 'record_key': r['record_key'],
                'source_fingerprint': r['source_fingerprint'], 'report_revision': report['revision'],
                'report_sha256': report['content_sha256'], 'record_revision': r['revision'],
                'record_sha256': r['content_sha256']}
            controls = (f'<div class="outcome-controls" data-binding="{escape(json.dumps(binding), quote=True)}">'
                '<p>仅补录本候选局胜负；不会确认局边界或阵容，也不会补出结果截图。</p>'
                '<button type="button" data-outcome="win">胜</button> '
                '<button type="button" data-outcome="loss">负</button> '
                '<button type="button" data-outcome="unknown">仍未知</button>'
                '<span class="feedback" role="status" aria-live="polite"></span></div>')
        cards.append(f'''<article><h2>候选局 {i} <small>{'进行中' if r['lifecycle']=='in_progress' else '待核对边界与结局'}</small></h2>
<p>观察序号 {r['first_sequence']}–{r['last_sequence']} · 修订 <b class="record-revision">{r['revision']}</b> · 胜负<span class="outcome-label">{escape(outcome_label(r))}</span></p>
{controls}<p>身份、阵容、禁用和逐手尚未自动提取。页面识别不是事实确认。</p>
<p class="warn record-warnings">{escape('；'.join(WARNINGS.get(w,w) for w in r['warnings']))}</p>
<div class="images">{''.join(images)}</div><details><summary>记录与来源</summary><pre>{escape(json.dumps(r,ensure_ascii=False,indent=2))}</pre></details></article>''')
    extra = ''.join(f'<a href="{escape(media_urls[e["frame_id"]],quote=True)}" target="_blank" rel="noopener">历史页 #{e["sequence"]}</a> ' for e in report['history_supplements'] if e['frame_id'] in media_urls)
    meta = '<meta http-equiv="refresh" content="5">' if refresh and not live else ''
    script = ''
    if live:
        script = (f'<div id="live-outcomes" data-endpoint="{escape(interactive_endpoint, quote=True)}" '
            f'data-refresh="{str(bool(refresh)).lower()}" data-warnings="{escape(json.dumps(WARNINGS), quote=True)}">'
            '<button type="button" class="retry" hidden>重试保存</button> '
            '<button type="button" class="reload" hidden>重新加载报告</button></div>'
            f'<script nonce="{escape(script_nonce, quote=True)}">{LIVE_SCRIPT}</script>')
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">{meta}<title>忘川本地复盘</title>
<style>:root{{color-scheme:light}}body{{font:15px/1.7 "Microsoft YaHei UI",sans-serif;background:#f2f5fa;color:#18273f;margin:25px auto;padding:0 20px;max-width:1200px}}article{{background:white;padding:20px;margin:20px 0;border:1px solid #dce3ed;border-radius:8px}}h1{{margin-bottom:4px}}h2{{font-size:20px}}small{{font-size:13px;font-weight:normal;color:#63738c}}.warn{{color:#986115}}.images{{display:flex;gap:12px;overflow:auto}}.images a{{flex:0 0 225px;color:#344cb4;text-decoration:none}}img{{width:225px;height:126px;object-fit:contain;background:#e8edf6}}span{{display:block}}.outcome-label{{display:inline}}button{{font:inherit;padding:6px 18px;cursor:pointer}}button:disabled{{cursor:wait;opacity:.6}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}}a:focus-visible,button:focus-visible{{outline:3px solid #344cb4}}</style>
<h1>本次对局复盘</h1><p>候选局 {len(report['records'])} · 报告修订 <b id="report-revision">{report['revision']}</b> · {escape(report['session_state'])}</p>
<p>本地离线可用。{'每5秒刷新当前报告；保存中暂停刷新。停止采集后可导出固定报告。' if refresh else '离线导出快照，不自动更新。'}</p>
<p class="warn">当前版本提供关键帧浏览与候选局报告，尚无中文OCR、完整阵容或自动胜负分析。边界可能串局或漏局，需核对。{'预览使用派生缩略图，点图查看原始PNG；原图不被替换。' if thumbnail_urls else ''}</p>
{''.join(cards) or '<article>尚未取得可组装的关键页面。请继续采集或校准页面模板。</article>'}
<article><h2>会话补证</h2>{extra or '没有历史页补证'}<p>未分配观察 {len(report['unassigned_observations'])} 条；未将未知页推定为任何对局。</p></article>{script}</html>'''
