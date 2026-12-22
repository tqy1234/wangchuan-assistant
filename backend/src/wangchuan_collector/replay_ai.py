"""Local single-match review. Only the confirmed, catalog-filtered preview can leave the app."""
from __future__ import annotations

from html import escape
import json
import secrets
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from wangchuan_research.providers import CompatibleModelProvider

from wangchuan_replay.human_results import StaleOutcome
from wangchuan_replay.records import digest
from wangchuan_research.coach import character_ids

_PHASES = {'pick': '选人', 'bench': '下阵'}
_RESULT = {'loss': '我方负', 'win': '我方胜'}
_SIDES = {'our': '我方', 'opponent': '对方'}
_BINDING = ('session_id', 'record_key', 'revision', 'report_revision', 'evidence_sha256')


def _review(sheet):
    facts, gaps, options = [], [], []

    def add(value, names=None, kind=None):
        fact_id = f'F{len(facts) + 1}'
        facts.append(dict(fact_id=fact_id, value=value, names=names or []))
        if kind:
            options.append(dict(kind=kind, fact_ids=[fact_id]))

    if sheet['result'] in _RESULT:
        add('记录赛果为' + _RESULT[sheet['result']])
    else:
        gaps.append('胜负待补')
    known_side = sheet['our_screen_side'] in ('left', 'right')
    if not known_side:
        gaps.append('我方侧待核，暂不区分双方阵容')
    else:
        catalog = character_ids()
        for side, label in _SIDES.items():
            names = [name for name in sheet[side]['lineup'] if name in catalog]
            if names:
                add(label + '终局记录有' + '、'.join(names), names, '核对终局')
            if len(set(names)) < 5:
                gaps.append(label + '终局阵容待补')
        if len(options) == 2:
            options.append(dict(kind='双方阵容对照', fact_ids=[o['fact_ids'][0] for o in options]))
        # Ban columns describe screen position, not necessarily the banning player.
        for row in sheet['rows']:
            if row['phase'] not in _PHASES:
                continue
            turn = row['turn_no']
            when = f'第 {turn} 手' if type(turn) is int and turn > 0 else '画面可见，手序待核'
            for side, label in _SIDES.items():
                names = [name for name in row[side] if name in catalog]
                if names:
                    kind = '核对下阵' if row['phase'] == 'bench' else '复查选人轮次' if turn else '补全手序'
                    add(f"{label}{_PHASES[row['phase']]}（{when}）" + '、'.join(names), names, kind)
    if not known_side or not any(r['phase'] == 'pick' and r['turn_no'] for r in sheet['rows']):
        gaps.append('手序待核，不能从终局倒推先后')
    gaps.extend(['禁用归属需按原图核对', '版本待核，无同版可比记录，无法判断历史强度'])
    return facts, gaps, options


_lock = Lock()
_provider = None
_pending = {}


def configure_model(endpoint: str, model: str, api_key: str, *, timeout=30):
    """Native UI only. Replacing the in-memory provider revokes previous consent."""
    global _provider
    provider = None
    if endpoint or model or api_key:
        if api_key and (api_key in endpoint or api_key in model):
            raise ValueError('密钥只能填写在密钥栏')
        provider = CompatibleModelProvider(endpoint, model, api_key, timeout=timeout)
    with _lock:
        _provider = provider
        _pending.clear()


def _context(sheet):
    facts, gaps, options = _review(sheet)
    context = dict(schema_version=2, purpose='match_review', record_key='current',
                   facts=facts, limitations=gaps, comparisons=[],
                   review_options=options,
                   task='按复盘价值排序，优先选择最值得核对的具体选人轮次或双方差异。'
                        '仅从 review_options 原样选取最多三项，不返回自由文本。')
    context['context_sha256'] = digest(context)
    return context


# Only locally generated facts and instructions are displayed. The model ranks applicable checks.
_CHECKS = {
    '双方阵容对照': '若能回看战斗，比较我方{0}和对方{1}在关键回合的实际行动，记录哪一侧的计划未能执行。'
                 '再用练习局只调整一个位置，看相同问题是否重复出现。',
    '核对终局': '若有终局截图，先核对{0}是否都在场，再与选人截图逐个比对，标出中途换下的位置。',
    '复查选人轮次': '若有该轮前后的截图，记录选出{0}时对方已展示的名士。比较当时还有哪些可选位置，避免用终局信息倒推。',
    '补全手序': '若能找到连续截图，先定位{0}首次出现的画面，再核对锁定标记。没有标记时保留手序未知。',
    '核对下阵': '若有下阵前后截图，核对{0}是否被替换，记录替换后实际出战的名士。',
}


def _analysis(context, result):
    facts = {f['fact_id']: f for f in context['facts']}
    evidence, improvements, chosen = {}, [], []
    reject = dict(notice='模型答复缺少有效依据或超出本局范围，已保留本地事实。')
    if (set(result) != {'context_sha256', 'claims'} or result['context_sha256'] != context['context_sha256']
            or not 1 <= len(result['claims']) <= 3):
        return reject
    for claim in result['claims']:
        if claim not in context['review_options'] or claim in chosen:
            return reject
        chosen.append(claim)
        ids = claim['fact_ids']
        evidence.update({i: facts[i]['value'] for i in ids})
        names = ['、'.join(facts[i]['names']) for i in ids]
        improvements.append('、'.join(ids) + '　' + _CHECKS[claim['kind']].format(*names))
    return dict(evidence=[k + '　' + v for k, v in evidence.items()], improvements=improvements,
                unknown=context['limitations'])


def ai_request(action: dict, get_sheet) -> dict:
    """Validate both sides of the model call without holding a replay or settings lock."""
    sending = action.get('op') == 'send'
    fields = {*_BINDING, 'op'}
    if sending:
        fields.update(('preview_id', 'consent'))
        if action.get('consent') is not True or not isinstance(action.get('preview_id'), str):
            raise ValueError('confirmation required')
    if set(action) != fields or action['op'] not in ('preview', 'send'):
        raise ValueError('invalid review request')

    def current():
        sheet = get_sheet()
        if any(action[k] != sheet[k] for k in _BINDING):
            raise StaleOutcome()
        return _context(sheet)

    context = current()
    fingerprint = digest([[action[k] for k in _BINDING], context['context_sha256']])
    with _lock:
        provider = _provider
        if not sending:
            notice = '在采集器的「本次 AI 设置」配置文本模型后重新预览。'
            if not any(f['names'] for f in context['facts']):
                notice = '请先核对我方所在侧并补录名录内的名士。'
            elif provider:
                token = secrets.token_urlsafe(24)
                if len(_pending) >= 64:
                    _pending.pop(next(iter(_pending)))
                _pending[token] = (fingerprint, monotonic() + 300)
                return dict(ready=True, context=context, preview_id=token,
                            notice=f'接收方 {urlsplit(provider.endpoint).hostname} · {provider.model}，可能产生费用。')
            return dict(ready=False, notice=notice, context=context)
        expected, expires = _pending.pop(action['preview_id'], (None, 0))
        if not provider or fingerprint != expected or monotonic() > expires:
            raise StaleOutcome()

    try:
        result = provider.analyze(context, [], request_id=context['context_sha256'])
    except (ValueError, RuntimeError, OSError):
        return dict(notice='模型请求失败或超时，已保留本地事实。请检查设置后重新预览。')
    if context != current() or provider is not _provider:
        raise StaleOutcome()
    return _analysis(context, result)


def ai_panel(sheet: dict, nonce: str) -> str:
    facts, gaps, _ = _review(sheet)
    summary = '。'.join(escape(f['value']) for f in facts) or '暂无可核实的记录'
    binding = escape(json.dumps({k: sheet[k] for k in _BINDING}))
    return f'''<section id="ai-review" data-match="{binding}">
<h3>本局事实</h3><p>{summary}。</p>
<p><b>待补与限制</b>　{'。'.join(gaps)}。</p>
<button type="button" id="ai-preview">AI 辅助分析</button>　先在本机预览，确认后才发送。
<div id="ai-content" hidden>
<p role="status" id="ai-notice"></p>
<div id="ai-data" hidden><b>脱敏预览</b>　仅发送下方数据和固定的复盘指令。
<pre style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:18rem;overflow:auto"></pre></div>
<div id="ai-result"></div>
<button type="button" id="ai-send" class="primary" hidden>确认发送</button>
<button type="button" id="ai-close">关闭分析</button>
</div></section><script nonce="{escape(nonce)}">{_SCRIPT}</script>'''


_SCRIPT = """
(() => {
  const el = id => document.getElementById('ai-' + id);
  const match = JSON.parse(el('review').dataset.match);
  let serial = 0, invalidated = false;
  function clear() {
    serial++;
    el('content').hidden = el('data').hidden = el('send').hidden = true;
    el('result').replaceChildren();
    el('send').onclick = null;
    el('preview').disabled = invalidated;
  }
  function show(title, lines) {
    const heading = document.createElement('h4');
    heading.textContent = title;
    el('result').append(heading);
    for (const text of lines) {
      const p = document.createElement('p');
      p.textContent = text;
      el('result').append(p);
    }
  }
  async function request(action) {
    if (invalidated) return;
    clear();
    const id = serial;
    el('preview').disabled = true;
    el('content').hidden = false;
    el('notice').textContent = action.op === 'send' ? '正在分析…' : '正在准备预览…';
    try {
      const response = await fetch('api/ai', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({...match, ...action})});
      if (response.status === 409) {
        if (id === serial) el('notice').textContent = '记录或设置已变化，或预览已过期。请刷新本局后重新预览。';
        return;
      }
      if (!response.ok) throw Error();
      const data = await response.json();
      if (id !== serial) return;
      el('notice').textContent = data.notice || '模型已选出复盘重点。下列核对步骤由本机根据引用的事实生成。';
      if (data.context) {
        el('data').hidden = false;
        el('data').querySelector('pre').textContent = JSON.stringify(data.context, null, 2);
        if (data.ready) {
          el('send').hidden = false;
          el('send').onclick = () => request({op:'send', preview_id:data.preview_id, consent:true});
        }
      } else if (data.evidence) {
        show('依据', data.evidence.length ? data.evidence : ['暂无可引用的本局依据。']);
        show('可能的改进', data.improvements.length ? data.improvements : ['当前证据不足。']);
        show('无法判断', data.unknown);
      }
    } catch {
      if (id === serial) el('notice').textContent = '未能取得分析结果，仍可查看本局事实。';
    } finally {
      if (id === serial) el('preview').disabled = false;
    }
  }
  el('preview').onclick = () => request({op:'preview'});
  el('close').onclick = clear;
  window.addEventListener('pagehide', clear);
  document.getElementById('edit')?.addEventListener('review-invalidated', event => {
    invalidated = true;
    clear();
    el('content').hidden = false;
    el('notice').textContent = event.detail;
  });
})();
"""


def configure_dialog(parent):
    """Gather credentials in the native process, without exposing them to the HTTP API."""
    import tkinter as tk
    from tkinter import ttk

    window = tk.Toplevel(parent)
    window.title('本次 AI 设置')
    window.transient(parent)
    window.columnconfigure(1, weight=1)
    current = _provider
    entries = []
    for i, label in enumerate(('接口地址', '模型名称', '本次密钥')):
        ttk.Label(window, text=label).grid(row=i, column=0, padx=12, pady=6, sticky='w')
        entry = ttk.Entry(window, width=44, show='*' if i == 2 else '', exportselection=False)
        entry.grid(row=i, column=1, columnspan=2, padx=12, pady=6, sticky='ew')
        entries.append(entry)
    endpoint, model, key = entries
    if current:
        endpoint.insert(0, current.endpoint)
        model.insert(0, current.model)
    status = tk.StringVar(window, value=('当前已启用，更改时请重新输入密钥。' if current else '') +
                          '支持 Chat Completions。远程需 HTTPS 和密钥，本机可用 HTTP。'
                          '退出程序即清除。请到本局报告预览并确认发送。')
    ttk.Label(window, textvariable=status, wraplength=390).grid(
        row=3, column=0, columnspan=3, padx=12, pady=6, sticky='w')

    def apply(clear=False):
        try:
            if clear:
                configure_model('', '', '')
            else:
                if not endpoint.get().strip() or not model.get().strip():
                    raise ValueError()
                configure_model(endpoint.get().strip(), model.get().strip(), key.get().strip())
        except ValueError:
            status.set('请核对接口地址、模型名和密钥。远程接口需要 HTTPS 和密钥，地址不能包含凭据或查询参数。')
            return
        key.delete(0, 'end')
        window.destroy()

    ttk.Button(window, text='清除设置', command=lambda: apply(True)).grid(row=4, column=0, padx=12, pady=12)
    ttk.Button(window, text='取消', command=window.destroy).grid(row=4, column=1, sticky='e')
    ttk.Button(window, text='本次启用', command=apply).grid(row=4, column=2, padx=12)
    window.grab_set()
    endpoint.focus_set()
