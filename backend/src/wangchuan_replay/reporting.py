"""Offline report rendering from projections; no generated tactics or inferred wins."""
from html import escape
import json

LABELS = {'bp': 'BP候选', 'versus': '对决候选', 'battle': '战斗候选', 'result': '结果页候选', 'history': '历史补证'}
WARNINGS = {'bp_not_observed': '未取得BP页', 'result_page_missing': '未取得结果页',
 'no_battle_evidence_not_proof_of_forfeit': '没有战斗证据，不能据此判断BP退出',
 'versus_after_battle_boundary_uncertain': '战斗后再次出现对决，局边界需核对',
 'some_local_images_released': '部分旧截图已清理，仅剩来源记录'}


def markdown(report):
    lines = ['# 本地对局报告', '', f"会话：{report['session_id']}；报告修订：{report['revision']}。", '',
             '本报告按采集页面提示组装。局边界为候选；人物、阵容、胜负尚未自动提取，未知不代表失败。', '']
    for i, r in enumerate(report['records'], 1):
        lines += [f'## 候选局 {i}', '', f"记录：{r['record_key']}；修订：{r['revision']}。",
                  f"观察区间：{r['observed_start']} 至 {r['observed_end']}；序号 {r['first_sequence']}–{r['last_sequence']}。",
                  '胜负：未知。阵容、禁用、手次与玩家身份：待识别或人工补录。',
                  '页面证据：' + '、'.join(LABELS[p] for p, present in r['page_coverage'].items() if present) + '。']
        lines += [WARNINGS.get(w, w) + '。' for w in r['warnings']]
        lines += ['', '来源帧：' + ', '.join(e['frame_id'] for e in r['evidence']), '']
    lines += [f"历史补证：{len(report['history_supplements'])}张，尚未关联具体对局。",
              f"未分配观察：{len(report['unassigned_observations'])}条。"]
    return '\n'.join(lines) + '\n'


def html_report(report, media_urls, *, refresh=False):
    cards = []
    for i, r in enumerate(report['records'], 1):
        images = []
        for e in r['evidence']:
            url = media_urls.get(e['frame_id'])
            label = escape(f"#{e['sequence']} {LABELS.get(e['page_hint'], e['page_hint'])}")
            images.append(f'<a href="{escape(url, quote=True)}" target="_blank" rel="noopener"><img loading="lazy" src="{escape(url, quote=True)}" alt="{label}"><span>{label}</span></a>' if url else f'<div>{label}（本地图片缺失）</div>')
        cards.append(f'''<article><h2>候选局 {i} <small>{'进行中' if r['lifecycle']=='in_progress' else '待核对边界与结局'}</small></h2>
<p>观察序号 {r['first_sequence']}–{r['last_sequence']} · 修订 {r['revision']} · 胜负未知</p>
<p>身份、阵容、禁用和逐手尚未自动提取。页面识别不是事实确认。</p>
<p class="warn">{escape('；'.join(WARNINGS.get(w,w) for w in r['warnings']))}</p>
<div class="images">{''.join(images)}</div><details><summary>记录与来源</summary><pre>{escape(json.dumps(r,ensure_ascii=False,indent=2))}</pre></details></article>''')
    extra = ''.join(f'<a href="{escape(media_urls[e["frame_id"]],quote=True)}" target="_blank" rel="noopener">历史页 #{e["sequence"]}</a> ' for e in report['history_supplements'] if e['frame_id'] in media_urls)
    meta = '<meta http-equiv="refresh" content="5">' if refresh else ''
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">{meta}<title>忘川本地复盘</title>
<style>:root{{color-scheme:light}}body{{font:15px/1.7 "Microsoft YaHei UI",sans-serif;background:#f2f5fa;color:#18273f;margin:25px auto;padding:0 20px;max-width:1200px}}article{{background:white;padding:20px;margin:20px 0;border:1px solid #dce3ed;border-radius:8px}}h1{{margin-bottom:4px}}h2{{font-size:20px}}small{{font-size:13px;font-weight:normal;color:#63738c}}.warn{{color:#986115}}.images{{display:flex;gap:12px;overflow:auto}}.images a{{flex:0 0 225px;color:#344cb4;text-decoration:none}}img{{width:225px;height:126px;object-fit:contain;background:#e8edf6}}span{{display:block}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}}a:focus-visible{{outline:3px solid #344cb4}}</style>
<h1>本次对局复盘</h1><p>候选局 {len(report['records'])} · 报告修订 {report['revision']} · {escape(report['session_state'])}</p>
<p>Mac离线可用。{'每5秒刷新当前报告；停止采集后可导出固定报告。' if refresh else '离线导出快照，不自动更新。'}</p>
<p class="warn">当前版本提供关键帧浏览与候选局报告，尚无中文OCR、完整阵容或自动胜负分析。边界可能串局或漏局，需核对。</p>
{''.join(cards) or '<article>尚未取得可组装的关键页面。请继续采集或校准页面模板。</article>'}
<article><h2>会话补证</h2>{extra or '没有历史页补证'}<p>未分配观察 {len(report['unassigned_observations'])} 条；未将未知页推定为任何对局。</p></article></html>'''
