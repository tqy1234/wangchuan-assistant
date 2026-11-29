# 技术规格：采集器固定 UI 锚点页面提示（anchor_ncc_v1）

关联：Issue #2（关键帧采集）、Issue #6（页面分类与判卷闭环）。基线：`main@e4b16cc`（已含 PR #3／#4／#5）。

## 1. 背景与决策

现行采集器页面提示（`wangchuan_collector/pages.py`）使用固定 HUD 条带的等权 L1 像素／边缘距离，内置 16:9 中位数原型（`defaults.py`）。Issue #6 实测其失效根因：条带背后是半透明场景，场地底色与光效染色拉低得分。

**决策**：不先训练模型，改为取**完全不透明的固定 UI 元素**作为锚点，用**零均值单位方差归一化相关（NCC）**打分，对整体亮度和对比度的线性变化更稳健；局部染色或遮挡仍会影响得分。Mac 端对 4 个会话 147 张原图的初步离线实验（每类 1 张参考、跨会话打分；以下不是最终实现的验证结果）：

| 页面 | 锚点（16:9 相对坐标） | 目标页得分 | 其他页最高 |
| --- | --- | --- | --- |
| bp | 底部分类标签栏 `(0, .660, .359, .722)` | 18/18 ≥ 0.98 | 0.35 |
| versus | 中央"对决"字 `(.457, .389, .547, .618)` | 3/3 = 1.00 | 0.41 |
| battle | 右上圆形按钮组 `(.801, 0, 1, .076)` | 51/52 ≥ 0.64 | 0.18 |

分级原则：L0 锚点 NCC（本规格）→ 仅当某类分不开时 L1 逻辑回归 → 暂不考虑 MLP／ONNX。

## 2. 范围

纳入：
- 采集器新增锚点打分模块，覆盖 `battle`、`versus`、`bp` 三类；`lobby`／`friends` 继续使用现有 L1 原型。
- BP 加入页面提示，并保证离开 BP 时最后一次识别到的 BP 观察转正。它不能补回采样间隙里未观察到的最终态，也不确认十人已选满。
- 离线评估脚本：读取 Mac 端已接收帧与本地标注，输出每类得分分布与回放结果。

不纳入（另立任务）：
- `result`（结算）、`ban`（禁用）、`history` 锚点——缺样本，待补采后追加。
- Mac 端 `capture_pages.py` 改用锚点、按对决页切局的进一步调整。
- 传输协议变更。

## 3. 架构与模块

### 3.1 `wangchuan_collector/anchors.py`（新增，仅依赖 Pillow）

```
ANCHORS_VERSION = "anchor_ncc_v1"
ANCHORS: dict[str, Anchor]        # page -> 相对坐标框、缩小尺寸、是否边缘、阈值
def signature(image, anchor) -> list[float]   # 裁剪→灰度→缩到固定尺寸→(边缘)→z 归一化
def ncc(a, b) -> float                          # 点积 / 长度，范围约 [-1, 1]
def score(image, references) -> dict[str, float]  # 每类取参考中最大值
```

- 坐标为 16:9 相对坐标；宽高比偏离 16:9 超过 8% 时不打分（返回空 → `unknown`），与现行内置原型一致。
- 缩小尺寸固定（例如锚点框缩到宽 ≤ 64 像素、高按比例），与输入分辨率无关。
- 每类阈值（初值，评估脚本校准后固定）：`battle` 0.50、`versus` 0.80、`bp` 0.80；另要求与第二名（其他页面族）的差 ≥ 0.15。
- 纯 Python 点积，单次分类 3 个锚点，目标开销 < 10 ms。

### 3.2 参考数据

- 内置：`anchors_builtin.py` 存每类 1–3 个签名（整数化到 int8 范围，常量元组）。只含固定 UI 区域的灰度数值，不含昵称、聊天区或整图。
- 本机校准：复用现有"页面模板"界面与 `--calibrate`，对 `battle|versus|bp` 额外保存锚点签名到 `page-profiles.json` 的新字段 `anchors`（文件 `version` 保持不变，旧文件无该字段时视为空）。
- 误校准拦截：校准时若其他族锚点得分 ≥ 阈值且高于本类，拒绝保存（沿用 PR #5 的提示方式）。
- 本机锚点仅接受 16:9；非 16:9 的战斗／对决仍可保存旧模板，BP 不提供未验证的旧模板分类。

### 3.3 `Pages.classify` 合成规则

1. 先算锚点得分；某类锚点得分达到阈值且领先 → 直接返回该类。
2. 否则走现有 L1 逻辑（`lobby`／`friends`，以及未被锚点命中的 `battle`／`versus` 作为兼容回退）。
3. 都不满足 → `unknown`。
4. `classify` 返回值不变：`(page, score)`；时间线 `index.jsonl` 新增 `anchor_scores` 字段便于判卷回查。

### 3.4 BP 最终态（`capture.py`）

- `bp` 不加入降频族，BP 期间**常规变化帧保存保持不变**（保留选人过程）。
- 新增"BP 尾帧暂存"：每次识别为 `bp` 的观察都覆盖暂存位（`hold_frame`，类型 `bp_tail`）；若该观察同时按常规策略被保存，则清空暂存位（避免重复）。
- 离开 BP（下一个非 `bp`、非 `unknown` 页面，或连续 2 次 `unknown`，或停止采集）→ 转正暂存帧，排在后续帧之前。若第一次 `unknown` 已需要常规保存，也先转正旧 BP，避免来源时间倒序。
- BP 期间观察间隔使用 `key_observe_seconds`（1 秒）。
- 与现有 `key`（对决页）／`exit`（战斗离场）暂存的互斥：暂存位每会话只有一个；切换类型前先转正已有暂存帧（与现行 `_promote_held` 一致）。

### 3.5 上传元数据

`page_hint` 可取 `bp`／`versus`／`battle`（均在现有 `WIRE_HINTS` 中），v1 协议不变。Mac 端 `_group_plan` 已按 `page_hint` 补位，无需改动。

## 4. 离线评估（`tools/eval_page_anchors.py`）

- 输入：`--data-dir`（Mac 端 `runtime-data`）、`--labels`（本地 JSONL：`session_id`、`sequence`、`label`）。标注文件放在 `runtime-data/annotations/page-labels/`，不进仓库。
- 输出：每类目标／非目标得分的 min／p10／中位数／最大值，按会话留一（用其他会话的参考打当前会话）的混淆表，以及把锚点结果代入 `Recorder` 回放后的保存帧数。
- 只读，不写数据库。

## 5. 安全边界

- 任何不确定结果返回 `unknown`，走常规变化帧与 30 秒保底，不因锚点结果丢图。
- 降频只作用于已有的 `battle`／`idle` 族；锚点只改变"认出来"的方式，不新增降频页面。
- 采集器仍不引入主站模块（`test_09` 约束不变），不新增第三方依赖。

## 6. 验收标准

1. `tools/test_collector.py`、`backend/tests`、`tools/audit_publication.py` 全部通过；新增测试覆盖：锚点打分、宽高比回退、误校准拦截、BP 尾帧转正顺序、停止时转正、崩溃恢复。
2. 评估脚本在现有 4 个会话上按会话留一：清晰 `bp`／`versus` 零误判且召回 100%；有 HUD 的 `battle` 召回目标 ≥ 95%、非战斗误判目标为 0。无 HUD 的开战／转场另列，允许保守返回 unknown；报告全阶段与 HUD 子集两种口径，不把目标当实测。
3. 回放 4 个会话：非战斗关键页（BP、对决）无丢失；每场 BP 的最后一帧被保存。
4. 局限需在 PR 中写明：4 场、同设备同分辨率、无结算样本；真实 Windows 实机复测另行进行。
5. 本地标签记录原图哈希、视觉子类及助手判读来源，不冒充用户确认。147 张已筛选原图只能验证离散回放；Windows 连续时间线尚未同步，不能据此承诺真实最终态覆盖。

## 7. 本次离线验证（2026-11-29）

147 张原图均与数据库及标签哈希一致，助手视觉标签未经过用户确认。分类口径为 BP 23 张、清晰对决 4 张、战斗阶段 78 张、其他 42 张；战斗包含 4 张无 HUD 过渡。第 4 批开头有 PVE 结果画面，归入其他，不是本次 PVP 的胜负证据；被人物动画遮挡的对决续帧也归入其他。

按会话留一：每次只从另外三个会话为每类选一个平均相关性最高的实际样本（medoid），不从被测会话选参考。BP 23/23、清晰对决 4/4；战斗全阶段 73/78，有 HUD 子集 73/74（98.65%）。其余 42 张全为 unknown，三类之间未出现误判。5 张漏识别包含 4 张无 HUD 过渡和 1 张有 HUD 战斗帧，均保守返回 unknown。固定 ROI 与阈值此前已在这些样本上探索过，因此该结果不是独立测试集泛化成绩。

内置参考用全部会话各选一个 medoid，取自第 3 批 BP 第 7 帧、对决第 14 帧及第 4 批战斗第 38 帧。签名大小分别为 64×8、28×41、63×13，总计 2,479 个 int8 值；不会带入玩家昵称、聊天或整图。量化过程为 z 归一化后乘 32，四舍五入并截断到 -127..127，NCC 时重新去均值和归一化。

离散回放分别使用留一参考和实际内置参考，两种模式均保留全部 23 张 BP、4 张清晰对决以及 4 段 BP 最后一次观察。四批输出帧数依次为 19、13、19、24；全部保持连续上传序号。它仅说明已收到的离散帧可保留，不证明 Windows 连续观察下的最终态捕获率。

在当前 Mac 上预解码 RGB 后分类 147 帧，单帧耗时中位数 0.78 ms、p95 3.74 ms、最大 4.52 ms；不含 ADB、PNG 解码与磁盘 I/O，不代表 Windows 实机耗时。后端 110 项、采集器 20 项、新增锚点与 BP 尾帧 13 项、环境 3 项测试通过；Windows 启动脚本 4 项在 Mac 跳过，待 Windows CI／实机运行。

本地标签：`runtime-data/annotations/page-labels/2026-11-29-four-sessions.jsonl`；完整 JSON 报告：`runtime-data/capture-analysis/2026-11-29-anchors/evaluation.json`，均在原主仓库本地数据目录，不进入 Git。

```bash
python tools/eval_page_anchors.py --data-dir /path/to/runtime-data --labels /path/to/page-labels.jsonl --replay
python tools/eval_page_anchors.py --data-dir /path/to/runtime-data --labels /path/to/page-labels.jsonl --emit-builtins
python -I tools/test_page_anchors.py
```

`--emit-builtins` 只将可重现的 Python 参考常量输出到标准输出，不改数据库或代码。评估与回放只读主数据，临时上传队列在系统临时目录结束后清理。新测试同时纳入 Linux／Windows CI 与 Windows 打包前检查。
