# TODO：采集器固定 UI 锚点页面提示

规格见 [tech-spec.md](tech-spec.md)。评审分支：`feat/anchor-page-hints-pr`（实现来源 `feat/anchor-page-hints`，基于 `main@e4b16cc`）。

## P0 — 先做，可独立验证

- [x] T1 本地页面标注：为 Mac 端 4 个会话 147 帧生成标注 JSONL（`runtime-data/annotations/page-labels/`，不入库），类别：`bp`／`versus`／`battle`／`other`。
- [x] T2 离线评估脚本 `tools/eval_page_anchors.py`：锚点签名、NCC 打分、按会话留一统计；用 T1 标注校准各类阈值与领先幅度。
- [x] T3 `wangchuan_collector/anchors.py` + `anchors_builtin.py`：锚点定义、签名、打分；内置参考由 T2 的脚本生成。
- [x] T4 `Pages.classify` 合成规则：锚点优先，L1 回退；时间线记录 `anchor_scores`。
- [x] T5 测试：锚点打分、宽高比回退、旧 `page-profiles.json` 兼容、`test_09` 依赖约束。

## P1 — BP 最后观察帧

- [x] T6 `capture.py` BP 尾帧暂存（`bp_tail`）：覆盖、与常规保存去重、离开 BP／停止时转正、BP 期间 1 秒观察。
- [x] T7 测试：转正顺序、停止转正、崩溃恢复、与对决页／战斗离场暂存互斥。
- [x] T8 本机校准扩展到 `bp` 与锚点签名，含误校准拦截。

## P2 — 收尾

- [x] T9 回放 4 个会话，记录保存帧数与关键页覆盖；更新 `docs/architecture.md`、`docs/data-contracts.md`、README 相关段落。
- [x] T10a 全量测试 + 发布审计。
- [ ] T10b 推送并提交 PR（Refs #2 #6）。本机 GitHub 账号有仓库写权限，但 PR 工具推送失败，直接 Git 查询也出现 RPC 连接超时；尚未创建 PR，需连接恢复后继续。

T1–T9 和 T10a 已完成；实现提交为 `124407d`，评审分支为 `feat/anchor-page-hints-pr`。T10b 等待 GitHub Git 传输连接恢复。原主仓库的未提交修改保持原样，原图和本地标签不加入源码提交。

## 待补数据（不阻塞本分支）

- [ ] D1 补采 8–12 局正式金戈演武，每局采到结算页再停 → 追加 `result`／`ban`／`history` 锚点。
- [ ] D2 Windows `timeline/` 拷到 Mac，在 2 秒连续数据上复核阈值。
