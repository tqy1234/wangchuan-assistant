# 忘川个人 BP 助手

个人向、新区五选五工具。Mac 运行主站、数据库、图库、判卷与分析；Windows 运行独立 MuMu 采集器。截图先保存在 Windows，网络恢复后补传，也可导出离线包导入 Mac。页面和对局组为候选，人物、完整 BP、对手与胜负仍须复核；OCR、完整战报与实时建议尚未完成。

## Mac 主站

遇到8765／8766占用或重复启动时，在项目目录双击 restart-mac-service.command。它在Mac本机检查监听PID、程序和工作目录，复用已经健康的本项目服务，或正常退出确认属于本项目的旧服务，再用现有环境启动0.0.0.0:8766接收入口。未知程序占用会停止并显示诊断，不强制结束。两个HTTP入口都通过就绪检查后打开主站，并打印Windows可用的实际IP地址。诊断同时输出到运行窗口和 runtime-data/diagnostics/ 的最新日志，目录会在运行时自动重建，旧日志可清理；正常运行时保持新终端窗口打开，Ctrl+C停止本次启动的服务。启动预检会在环境准备／数据库初始化前报告端口或监听IP问题。

复用 start.py 管理的现有环境，不另建 Conda／venv。首次运行 python3 start.py；已有依赖和网页构建时使用：

```bash
python3 start.py --no-install --no-build --receiver-host 你的Mac局域网IP
```

主站网页始终打开 http://127.0.0.1:8765 。Windows 接收入口为 http://你的Mac局域网IP:8766，只提供配对、原图接收与会话确认，不提供主站会话令牌。若两台机器不在同一网络，可使用私有组网地址。接收入口的普通 HTTP 只用于可信局域网／私有组网；不直接发布到公网。Mac 防火墙需允许该接收端口。省略 --receiver-host 时不监听远端，但仍可离线导入。

首次获取 GitHub 源码后，Mac 需要 Python 3.11—3.13（建议3.12）和 Node.js 22／24 LTS 构建网页。后续更新前端需去掉 --no-build。Windows 双击 start-windows.cmd 时，若系统没有 Node.js 22／24，会自动下载官方 Node.js 22 到项目 .node 再构建网页；采集器入口不需要 Node。数据默认 runtime-data/，可用 WANGCHUAN_DATA_DIR 覆盖。启动会增量迁移到0005；不要跨系统复制 .venv／node_modules，不共享运行中的 SQLite。

## Windows 采集器

发布到 GitHub 后，main 分支更新会运行 Build Windows collector，完成后在 Actions 的 Artifacts 下载 WangchuanCollector-windows-x64；版本标签 v* 还会自动生成 Release。解压后双击 WangchuanCollector.exe，EXE 不需要安装 Python／Node。Windows EXE 必须由 Windows 构建环境产出，仓库源码不等于已经构建好的 EXE。

暂时没有 EXE 时，Windows 安装 Python 3.12，获取仓库源码或下载源码 ZIP，解压后双击 start-collector-windows.cmd。它自动准备本机 .venv，只安装 Pillow 和 platformdirs，复用 MuMu 自带 ADB；无需名士图库、完整后端、Node 或 React 构建。找不到 ADB 时可在启动前设置 WANGCHUAN_ADB 为 MuMu 自带 adb.exe 的实际绝对路径。

启动 MuMu 和游戏、开启 ADB。在 Mac 网页“Windows 接入”生成一次性配对码（六位数字，5分钟有效，输错5次该来源被拒绝15分钟）。Windows 采集器填写 Mac 接收地址与配对码，配对后发现／选择模拟器并开始采集。多开时下拉列表用 MuMu 窗口名区分实例，不列出无法对应到窗口的额外端口。Mac 离线不影响本地取图；恢复连接后自动重试。配对凭据只在 Windows 用户数据目录保存，可在 Mac 撤销。不要把凭据发到 GitHub。

默认每2秒观察、变化画面至少间隔6秒保存、静止30秒保底；最长4小时，本地 PNG 累计预算4 GiB，包含以前保留的图片。预算不足时先清理 Mac 已确认截图的本机副本，仍不足才停止；尚未回传的数据不会自动清理，已清理过截图的会话不能再导出 ZIP。想在本机保留全部截图，可在采集器界面取消勾选“空间不足时自动清理 Mac 已确认的截图”，此后达到预算即停止采集；该选择保存在数据目录中，重启后仍然有效。采集器默认数据目录为 %LOCALAPPDATA%\WangchuanCollector。首次先验证5—10分钟截图和传输，再做2—3小时实机长跑。短暂页面可能漏采，尚未承诺自动完整。

战斗动画与大厅闲置占保存量的大头。采集器内置 16:9 固定 UI 参考：BP 分类栏、对决大字和战斗右上按钮使用归一化相关比对，只需 Pillow，不训练模型；大厅与好友页沿用条带模板。识别出的战斗页与大厅／好友闲置压到约每分钟一张，战斗中途短暂的大招特写与飘字遮挡经暂存复核后过滤，对决页每段保留最佳一张辅助 Mac 分局。

BP 期间约每秒观察，常规变化帧照常保存，同时用单个磁盘暂存位保住最新一次识别为 BP 的观察。离开 BP、连续两次未识别、停止或崩溃恢复时转正；它不能保证最后观察已选满十人，也不能补回采样间隙中的画面。非 16:9 画面不使用锚点，可校准战斗／对决／大厅／好友的旧模板；BP 锚点仍需 16:9。页面提示不确定时按原变化帧策略处理。

“页面模板”支持当前画面或 PNG 文件校准，点“清除”恢复内置参考。BP 请选分类栏清楚的画面，战斗页请在右上按钮和底部行动条可见、没有技能特写时校准；对决页可事后从 images/ 选择 PNG。每次观察另存低清图到 timeline/，索引含各类锚点分数，供本机核对，不上传。离线评估用法和当前样本局限见 [锚点规格](docs/tech-spec.md)。

停止会话后可导出离线 ZIP，在 Mac 网页“Windows 接入”选择“校验并导入采集包”。包只含版本化清单和 PNG，不含密钥或数据库；重复回传／导入复用相同观察，文件哈希去重不合并不同对局。导入中途失败保留已接收部分，可重试；中断采集会话导出的包仅表示现存素材，不证明对局完整。采集器关闭前等待取图与传输线程退出。

源码 CLI 也可运行以下入口；同一数据目录一次只允许一个采集器，执行 CLI 同步或导出前先关闭 GUI：

```bash
python start_collector.py --discover
python start_collector.py --sync-once
python start_collector.py --export 会话UUID 输出.zip
python start_collector.py --calibrate battle 截图.png
```

## GitHub 操作与后续更新

仓库为 https://github.com/tqy1234/wangchuan-assistant ，日常 GitHub 操作直接用本机 GitHub CLI（brew install gh，gh auth login 一次即可），不再使用项目内的发布脚本。推送源码前先运行发布审计，再正常提交与推送：

```bash
git add -A && python3 -I tools/audit_publication.py && git commit -m "<说明>" && git push
```

合并 PR 前先审查并确认最新 head 与 CI，合并时固定提交：gh pr merge <编号> --merge --match-head-commit <已审查SHA>。评论 Issue 用 gh issue comment <编号> --body-file <正文文件>。以上均为示例，合并仍须经明确确认。

源码与构建流程进入 Git；samples/、runtime-data/、数据库、缓存、虚拟环境、截图、配对凭据均排除。下载代码不会带来当前个人数据库和百科原图，这些留在 Mac。以后 Mac 提交并推送 main，Windows 下载新产物或 git pull 后重启源码采集器；采集器数据在用户目录，更新源码不会主动清除队列。

## 架构与数据规范

| 文档 | 内容 |
| --- | --- |
| [系统架构](docs/architecture.md) | 模块、运行约束、Mac主站与Windows采集端 |
| [数据契约](docs/data-contracts.md) | 原图、采集、同步协议、标注与判卷 |
| [角色视觉素材设计](docs/character-visual-roles.md) | 用途／外观、归档／冲突／启用；仍为提案 |
| [识别与评估经验](docs/recognition-lessons.md) | 方法、开销、隔离和工程经验 |
| [视觉素材SQL提案](docs/schema/visual-materials.proposal.sql) | 内存约束测试，不是已发布迁移 |

samples/ 是输入留存，runtime-data/ 保存业务数据。现有离线判卷页可在本机 runtime-data/reports/human-grading/grading.html 打开，刷新前需导出进度。百科 SIFT 仍为离线实验，依赖 tools/wiki-vector-requirements.txt；正常主站与采集器不加载这些可选依赖。

## 验证

```bash
.venv/bin/python -m pytest backend/tests -q
.venv/bin/python -I tools/test_collector.py
python3 -I tools/test_base_database.py
python3 -I tools/test_visual_material_schema.py
node tools/test_grading_state.cjs
node tools/test_analyze_grading_results.cjs
node tools/test_grading_ui.cjs
```

python3 start.py --check 运行基础服务和网页构建检查。Windows 可在本机运行 python -I tools/test_collector.py。测试使用临时数据／模拟ADB；localhost 传输测试不代替真实 Windows MuMu、跨机网络及2—3小时长跑验收。网页初始布局预览不等于完整浏览器交互测试。
