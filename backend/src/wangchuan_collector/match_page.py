"""Escaped single-match view, shared with the portable offline report."""
from html import escape
import json
from urllib.parse import urlencode, quote

from wangchuan_replay.reporting import LABELS, WARNINGS, display_time, outcome_label
from .match_sheet import BAN_STATES, frame_times, match_sheets

STYLE = """
*{box-sizing:border-box}body{margin:0 auto;padding:16px;max-width:1100px;font:15px/1.65 "Microsoft YaHei UI",sans-serif;background:#f4f5f1;color:#213d41;overflow-wrap:anywhere}
a,summary{color:#166761;cursor:pointer}nav,.bar{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:12px 0}
nav{flex-wrap:nowrap;overflow:auto;padding:4px}nav a,button,.download{white-space:nowrap;padding:6px 13px;background:white;border:1px solid #c4d5cc;border-radius:8px;text-decoration:none}
button,input,select{font:inherit;color:inherit}button{cursor:pointer}button:hover,.primary,[aria-current]{background:#135856;color:white}
header,section{border-radius:14px;margin-bottom:14px;background:white;border:1px solid #dee6e1;padding:16px}
header{position:sticky;top:0;z-index:2;background:#133e43;color:#f8f6ec;text-align:center;box-shadow:0 5px 20px #18352d17}
.trio{display:grid;grid-template-columns:1fr minmax(86px,21%) 1fr;align-items:center;text-align:center;gap:6px}
header b{display:block;font-size:21px}header small{color:#c5dfd8}header strong{color:#f8d7a0}
h1,h2,h3{margin:0}h1{font:600 25px Georgia,"SimSun",serif}h2{font-size:18px}h3{font-size:15px;margin-top:12px;border-bottom:1px solid #dfebe5;padding-bottom:5px}
small{font-size:13px;color:#526e6b}details{padding:8px 0}summary{font-weight:bold}.row{padding:10px 0;border-bottom:1px dotted #dfe8e3}
.chip{display:inline-block;background:#e8f4ed;color:#215548;padding:4px 10px;border-radius:6px;margin:3px}.away .chip{background:#fbf0e0;color:#79462e}
img{width:200px;max-width:100%;vertical-align:middle}.shots{display:flex;gap:10px;overflow:auto}.shots a{flex:none;width:200px}
input,select{border:1px solid #b9cac4;border-radius:6px;padding:5px;min-width:0;max-width:100%}input{width:130px}
.events{display:grid;grid-template-columns:1fr 1.5fr 1.5fr 1fr 1fr auto;gap:5px;margin:5px 0}.events input{width:100%}
pre{white-space:pre-wrap}output,.warn{color:#995523}button:disabled{opacity:.6}
@media(max-width:660px){body{padding:7px;font-size:14px}header,section{padding:10px}header b{font-size:16px}.events{grid-template-columns:repeat(3,1fr)}}
"""


def label(value):
    return escape(str(value or '待核'))


def board(sheet, record, urls, previews):
    unknown = sheet['our_screen_side'] == 'unknown'
    def player(role, title):
        p = sheet[role]
        return f'<div>{title}<b>{label(p["name"])}</b><small>{label(p["server"])}</small></div>'

    def shot(ref):
        key = ref['frame_id']
        title = escape(f"#{ref['sequence']} {LABELS.get(ref['page_hint'], '待核')} · {display_time(ref.get('captured_at'))}")
        if key not in urls:
            return f'<small>{title} · 本地图片缺失</small>'
        return (f'<a target="_blank" rel="noopener" href="{escape(urls[key])}">'
                f'<img loading="lazy" src="{escape(previews.get(key, urls[key]))}" alt="{title}"><br>{title}</a>')

    def cell(names):
        return ''.join(f'<span class="chip">{label(name)}</span>' for name in names) or '—'

    parts = [f'''<header><small>第 {sheet["number"]} 局　·　{label(display_time(sheet["time"]))}　·　玩法 {label(sheet["mode"])}　·　版本 {label(sheet["version"])}</small>
<div class="trio">{player("our", "画面左侧" if unknown else "我方")}
<strong>{escape(outcome_label(record))}<br>{label(sheet["result_source"])}</strong>
{player("opponent", "画面右侧" if unknown else "对方")}</div></header>
<section><small>修订 {sheet["revision"]}　·　{label(sheet["review_status"])}　·　{"我方位置待核" if unknown else "我方在画面" + ("左侧" if sheet["our_screen_side"] == "left" else "右侧")}</small>''']
    previous = ''
    for row in sheet['rows']:
        title = {'ban':'禁用 · 按画面位置', 'pick':'逐轮选人' if row['turn_no'] else '选人观察 · 手次未知',
                 'bench':'下阵', 'lineup':'最终阵容'}[row['phase']]
        if previous != title:
            parts.append(f'<h3>{title}</h3>')
            previous = title
        middle = f'第 {row["turn_no"]} 轮' if row['turn_no'] else row['status']
        middle = escape(middle) + ''.join(
            f'<br>#{escape(str(frame))} · {escape(time)}' for frame, time in frame_times(row))
        details = ''.join(shot(ref) for ref in row.get('evidence', []))
        parts.append(f'''<div class="trio row"><div>{cell(row["our"])}</div><small>{middle}
            <br>{escape(row["reason"])}</small><div class="away">{cell(row["opponent"])}</div></div>''')
        if details:
            parts.append(f'<details><summary>查看本行证据</summary><div class="shots">{details}</div></details>')
    warnings = ' · '.join(WARNINGS.get(w, w) for w in record['warnings'])
    parts.append(f'''<details><summary>本局证据 · {len(record["evidence"])} 帧</summary>
    <p class="warn">{escape(warnings)}</p><div class="shots">{''.join(map(shot, record['evidence']))}</div></details>
    <details><summary>记录与修改历史</summary><pre>{escape(json.dumps(record, ensure_ascii=False, indent=2))}</pre></details></section>''')
    return ''.join(parts)


def portable_page(report, urls):
    content = ''.join(board(s, r, urls, {}) for s, r in zip(match_sheets(report), report['records']))
    extras = ''.join(f'<a href="{escape(urls[e["frame_id"]])}">历史页 #{e["sequence"]}</a> '
                     for e in report['history_supplements'] if e['frame_id'] in urls)
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>本次对局复盘</title>
<style>{STYLE}header{{position:static}}</style><h1>本次对局复盘 · 只读快照</h1>
<p>会话修订 {report["revision"]} · 未分配观察 {len(report["unassigned_observations"])} 条</p>{content}
<h2>会话补证</h2>{extras}</html>'''


def editor(report, record, prefix, nonce):
    binding = dict(session_id=report['session_id'], record_key=record['record_key'],
        source_fingerprint=record['source_fingerprint'], report_revision=report['revision'],
        report_sha256=report['content_sha256'], record_revision=record['revision'],
        record_sha256=record['content_sha256'])
    fields = record.get('review') or {}
    def inputs(key, title):
        return f'<label>{title} <input id="{key}" maxlength="40"></label>'
    players = ''.join(f'<div class="bar"><b>{title}</b>{inputs(side+"name","昵称")}{inputs(side+"server","区服")}<label>终局阵容 <input id="{side}lineup" placeholder="用顿号分隔"></label></div>'
                      for side, title in [('left', '画面左'), ('right', '画面右')])
    states = ''.join(f'<option value="{k}">{v}</option>' for k,v in BAN_STATES.items())
    frames = ''.join(f'<option value="{e["sequence"]}">#{e["sequence"]}</option>' for e in record['evidence'])
    return f'''<section id="edit" data-binding="{escape(json.dumps(binding))}" data-fields="{escape(json.dumps(fields))}"
    data-endpoint="{escape(prefix)}api/manual-outcome">
    <div class="bar"><b>补录胜负</b><button data-outcome="win">胜</button><button data-outcome="loss">负</button>
    <button data-outcome="unknown">仍未知</button><small>单独保存，仅作用于本局。</small></div>
    <details><summary>核对与补录双方、禁选和阵容</summary>
    <div class="bar"><label>我方位置 <select id="our_screen_side"><option value="unknown">待核</option>
    <option value="left">左侧</option><option value="right">右侧</option></select></label>
    {inputs("mode","玩法")}{inputs("version","版本")}</div>{players}
    <div class="bar"><label>禁用状态 <select id="ban_state">{states}</select></label></div>
    <small>按原画面填写。同帧多人用顿号并列。只有确认选人轮次时才填轮次，未拍到请留空。</small>
    <div id="events"></div><template id="event"><div class="events">
    <select aria-label="阶段"><option value="pick">选人</option><option value="ban">禁用</option><option value="bench">下阵</option></select>
    <input placeholder="画面左"><input placeholder="画面右"><input placeholder="轮次" type="number" min="1" max="48">
    <select aria-label="证据帧"><option value="">无帧号</option>{frames}</select><button>删除</button></div></template>
    <div class="bar"><button id="add">＋ 添加一行</button><button class="primary" id="save">保存核对</button>
    <button id="clear">撤回字段补录</button></div></details><output role="status"></output>
    <button id="retry" hidden>重试保存</button></section><script nonce="{escape(nonce)}">{SCRIPT}</script>'''


def live_page(report, sheet, sheets, prefix, nonce, directory):
    try:
        from .replay_ai import ai_panel
    except ModuleNotFoundError:
        def ai_panel(sheet, nonce):
            return ''
    record = report['records'][sheet['number'] - 1]
    def query(s):
        return urlencode(dict(session=s['session_id'], record_key=s['record_key']))
    links = ''.join(f'<a {"aria-current=page" if s == sheet else ""} href="?{escape(query(s))}">第 {s["number"]} 局 · {label(display_time(s["time"])[11:19])}</a>'
                    for s in reversed(sheets))
    binding = escape(query(sheet) + '&' + urlencode(dict(revision=sheet['revision'], report_revision=report['revision'])))
    urls, previews = {}, {}
    for ref in record['evidence'] + report['history_supplements']:
        if ref.get('path'):
            target = (directory / ref['path']).resolve()
            if target.is_relative_to((directory / 'images').resolve()) and target.is_file():
                path = quote(target.relative_to(directory.resolve()).as_posix())
                urls[ref['frame_id']] = prefix + 'media/' + path
                previews[ref['frame_id']] = prefix + 'preview/' + path
    extras = ''.join(f'<a target="_blank" rel="noopener" href="{escape(urls[e["frame_id"]])}">历史页 #{e["sequence"]}</a> '
                     for e in report['history_supplements'] if e['frame_id'] in urls)
    controls = editor(report, record, prefix, nonce) if record.get('source_fingerprint') else ''
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>本次对局复盘 · 第 {sheet["number"]} 局</title><style>{STYLE}</style>
<div class="bar"><h1>本次对局复盘</h1><a href="?{escape(query(sheet))}">刷新本局</a>
<b>导出 Excel</b><a class="download" href="export.xlsx?{binding}&amp;scope=match">本局</a>
<a class="download" href="export.xlsx?{binding}&amp;scope=session">当前会话</a>
<a href="records.json?{binding}">无图 JSON</a></div><nav>{links}</nav>
{board(sheet, record, urls, previews).replace('</header>', '</header>' + controls, 1)}
{ai_panel(sheet, nonce)}
<details><summary>会话补证 · 未分配观察 {len(report["unassigned_observations"])} 条</summary>{extras or '没有历史页补证'}</details></html>'''


SCRIPT = r"""
(() => {
  const el = id => document.getElementById(id);
  const root = el('edit'), fields = JSON.parse(root.dataset.fields), bind = JSON.parse(root.dataset.binding);
  const status = root.querySelector('output');
  const names = input => input.value.split(/[、,，]/).map(s => s.trim()).filter(Boolean);
  const sides = ['left', 'right'], keys = ['mode', 'version', 'our_screen_side', 'ban_state'];
  const buttons = root.querySelectorAll('[data-outcome]');
  let pending=false, paused=false, retry=null, dirty=false;

  function invalidateAnalysis(message) {
    root.dispatchEvent(new CustomEvent('review-invalidated', {detail:message}));
  }
  function mark() {
    invalidateAnalysis('请先保存核对，再重新预览。');
    dirty=true;
    buttons.forEach(b=>b.disabled=true);
    status.textContent='请先保存字段，再补录胜负。';
  }
  function add(row={}) {
    const node = el('event').content.firstElementChild.cloneNode(true);
    const [phase,left,right,turn,frame,remove] = node.children;
    phase.value=row.phase||'pick';
    left.value=(row.left||[]).join('、'); right.value=(row.right||[]).join('、');
    turn.value=row.turn_no||''; frame.value=row.frame||'';
    phase.onchange=()=>{ if(phase.value==='ban') el('ban_state').value='visible'; };
    remove.onclick=()=>{node.remove();mark();};
    el('events').append(node);
  }
  keys.forEach(k=>{if(fields[k]) el(k).value=fields[k];});
  sides.forEach(s=>{
    const p=fields[s]||{};
    el(s+'name').value=p.name||''; el(s+'server').value=p.server||'';
    el(s+'lineup').value=(p.lineup||[]).join('、');
  });
  (fields.events||[]).forEach(add);
  root.addEventListener('input',mark);
  el('add').onclick=()=>{add();mark();};
  window.addEventListener('beforeunload',e=>{if(dirty||pending){e.preventDefault();e.returnValue='';}});
  const target='?'+new URLSearchParams({session:bind.session_id,record_key:bind.record_key});
  async function submit(url,body) {
    if(pending)return;
    invalidateAnalysis('正在保存，请等页面刷新后重新预览。');
    pending=true;paused=true;retry=null;el('retry').hidden=true;
    root.querySelectorAll('button,input,select').forEach(b=>b.disabled=true);
    status.textContent='正在保存…';
    try {
      const response=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
      if (response.status === 409) {
        status.textContent='记录已更新，请复制尚未保存的内容，再刷新本局核对。';return;
      }
      if(response.status===400){
        status.textContent='请检查禁用状态与行是否一致，每行每侧最多 6 人，轮次仅用于选人。';
        root.querySelectorAll('button,input,select').forEach(b=>b.disabled=false);
        buttons.forEach(b=>b.disabled=dirty);return;
      }
      if(!response.ok)throw Error();
      dirty=false; pending=false;location.replace(target);
    } catch {
      status.textContent='未确认保存结果，请重试或刷新本局核对。';
      retry=()=>submit(url,body);el('retry').hidden=false;el('retry').disabled=false;
    } finally {pending=false;}
  }
  el('retry').onclick=()=>retry?.();
  buttons.forEach(b=>b.onclick=()=>submit(root.dataset.endpoint,{...bind,outcome:b.dataset.outcome,
    action_id:Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('')}));
  function save(fields){
    submit('api/review',{session_id:bind.session_id,record_key:bind.record_key,revision:bind.record_revision,
          report_revision:bind.report_revision,record_sha256:bind.record_sha256,
          evidence_sha256:bind.source_fingerprint,fields});
  }
  el('clear').onclick=()=>{if(confirm('撤回双方、版本、禁选和阵容补录？保留历史和胜负。'))save(null);};
  el('save').onclick=()=>{
    const next=Object.fromEntries(keys.map(k=>[k,el(k).value.trim()]));
    sides.forEach(s=>next[s]={name:el(s+'name').value.trim(),server:el(s+'server').value.trim(),lineup:names(el(s+'lineup'))});
    next.events=Array.from(el('events').children,node=>{
      const [phase,left,right,turn,frame]=node.children;
      return {phase:phase.value,left:names(left),right:names(right),turn_no:Number(turn.value)||null,frame:Number(frame.value)||null};
    });
    save(next);
  };
  document.querySelector('[aria-current]')?.scrollIntoView({block:'nearest',inline:'nearest'});
  setInterval(async()=>{
    if (dirty) return;
    if (!pending && !paused && !retry) {
      try {
        const r=await fetch('api/match'+target+'&report_revision='+bind.report_revision);
        if(r.status===409 && !pending && !dirty) {
          invalidateAnalysis('记录已更新，请刷新本局后再分析。');
          if (!document.querySelector('details[open]')) location.reload();
          else status.textContent='记录已更新，请刷新本局后核对。';
        }
      } catch {}
    }
  },5000);
})();
"""
