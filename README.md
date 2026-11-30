# 忘川个人 BP 助手

个人向、新区五选五工具。Mac 运行主站、数据库、图库、判卷与分析；Windows 运行独立 MuMu 采集器。截图先保存在 Windows，网络恢复后补传，也可导出离线包导入 Mac。页面和对局组为候选，人物、完整 BP、对手与胜负仍须复核；OCR、完整战报与实时建议尚未完成。

## Mac 主站

复用 start.py 管理的现有环境，不另建 Conda／venv。首次运行 python3 start.py；已有依赖和网页构建时使用：

```bash
python3 start.py --no-install --no-build --receiver-host 你的Mac局域网IP
```

主站网页始终打开 http://127.0.0.1:8765 。Windows 接收入口为 http://你的Mac局域网IP:8766，只提供配对、原图接收与会话确认，不提供主站会话令牌。若两台机器不在同一网络，可使用私有组网地址。接收入口的普通 HTTP 只用于可信局域网／私有组网；不直接发布到公网。Mac 防火墙需允许该接收端口。省略 --receiver-host 时不监听远端，但仍可离线导入。

首次获取 GitHub 源码后，Mac 需要 Python 3.11—3.13（建议3.12）和 Node.js 22／24 LTS 构建网页。后续更新前端需去掉 --no-build。Windows 双击 start-windows.cmd 时，若系统没有 Node.js 22／24，会自动下载官方 Node.js 22 到项目 .node 再构建网页；采集器入口不需要 Node。数据默认 runtime-data/，可用 WANGCHUAN_DATA_DIR 覆盖。启动会增量迁移到0005；不要跨系统复制 .venv／node_modules，不共享运行中的 SQLite。

## Windows 采集器

发布到 GitHub 后，main 分支更新会运行 Build Windows collector，完成后在 Actions 的 Artifacts 下载 WangchuanCollector-windows-x64；版本标签 v* 还会自动生成 Release。解压后双击 WangchuanCollector.exe，EXE 不需要安装 Python／Node。Windows EXE 必须由 Windows 构建环境产出，仓库源码不等于已经构建好的 EXE。

暂时没有 EXE 时，Windows 安装 Python 3.12，获取仓库源码或下载源码 ZIP，解压后双击 start-collector-windows.cmd。它自动准备本机 .venv，只安装 Pillow 和 platformdirs，复用 MuMu 自带 ADB；无需名士图库、完整后端、Node 或 React 构建。找不到 ADB 时可在启动前设置 WANGCHUAN_ADB 为 MuMu 自带 adb.exe 的实际绝对路径。

启动 MuMu 和游戏、开启 ADB。在 Mac 网页“Windows 接入”生成一次性配对码（10分钟有效）。Windows 采集器填写 Mac 接收地址与配对码，配对后发现／选择模拟器并开始采集。多开时下拉列表用 MuMu 窗口名区分实例，不列出无法对应到窗口的额外端口。Mac 离线不影响本地取图；恢复连接后自动重试。配对凭据只在 Windows 用户数据目录保存，可在 Mac 撤销。不要把凭据发到 GitHub。

默认每2秒观察、变化画面至少间隔6秒保存、静止30秒保底；最长4小时，本地 PNG 累计预算4 GiB，包含以前保留的图片。预算不足时先清理 Mac 已确认截图的本机副本，仍不足才停止；尚未回传的数据不会自动清理，已清理过截图的会话不能再导出 ZIP。想在本机保留全部截图，可在采集器界面取消勾选“空间不足时自动清理 Mac 已确认的截图”，此后达到预算即停止采集；该选择保存在数据目录中，重启后仍然有效。采集器默认数据目录为 %LOCALAPPDATA%\WangchuanCollector。首次先验证5—10分钟截图和传输，再做2—3小时实机长跑。短暂页面可能漏采，尚未承诺自动完整。

战斗动画与大厅闲置占保存量的大头。采集器内置 16:9 固定 UI 参考：BP 分类栏、对决大字和战斗右上按钮使用归一化相关比对，只需 Pillow，不训练模型；大厅与好友页沿用条带模板。识别出的战斗页与大厅／好友闲置压到约每分钟一张，战斗中途短暂的大招特写与飘字遮挡经暂存复核后过滤，对决页每段保留最佳一张辅助 Mac 分局。

BP 期间约每秒观察，常规变化帧照常保存，同时用单个磁盘暂存位保住最新一次识别为 BP 的观察。离开 BP、连续两次未识别、停止或崩溃恢复时转正；它不能保证最后观察已选满十人，也不能补回采样间隙中的画面。非 16:9 画面不使用锚点，可校准战斗／对决／大厅／好友的旧模板；BP 锚点仍需 16:9。页面提示不确定时按原变化帧策略处理。

本轮更新（2026-11-30）Windows 使用 **`feat/anchor-page-hints-pr`** 分支。它包含已合并 PR #7 的采集器和本轮离线判卷修复；采集器无需安装 OpenCV。先正常停止并关闭采集器，再在源码目录执行：

```powershell
git fetch origin
git switch feat/anchor-page-hints-pr
git pull --ff-only origin feat/anchor-page-hints-pr
git branch --show-current
git log -1 --oneline
```

核对最后一条输出与本轮交付的提交号一致，再双击 `start-collector-windows.cmd`；不要继续运行此前打开的旧进程或旧 EXE。若用 ZIP 下载源码，选择该分支的源码包。配对及待传队列仍位于 `%LOCALAPPDATA%\WangchuanCollector`，不复制 Mac 的虚拟环境或数据库。重采一局，经过最后一手锁定、对决并停留结算页至少 2 秒再停止；在 Mac 核对 BP 最后一槽是否已锁定。真实 Windows 验收完成前，不将每秒观察等同于十人完整保证。

“页面模板”支持当前画面或 PNG 文件校准，点“清除”恢复内置参考。BP 请选分类栏清楚的画面，战斗页请在右上按钮和底部行动条可见、没有技能特写时校准；对决页可事后从 images/ 选择 PNG。每次观察另存低清图到 timeline/，索引含各类锚点分数，供本机核对，不上传。离线评估用法和当前样本局限见 [锚点规格](docs/tech-spec.md)。

停止会话后可导出离线 ZIP，在 Mac 网页“Windows 接入”选择“校验并导入采集包”。包只含版本化清单和 PNG，不含密钥或数据库；重复回传／导入复用相同观察，文件哈希去重不合并不同对局。导入中途失败保留已接收部分，可重试；中断采集会话导出的包仅表示现存素材，不证明对局完整。采集器关闭前等待取图与传输线程退出。

源码 CLI 也可运行以下入口；同一数据目录一次只允许一个采集器，执行 CLI 同步或导出前先关闭 GUI：

```bash
python start_collector.py --discover
python start_collector.py --sync-once
python start_collector.py --export 会话UUID 输出.zip
python start_collector.py --calibrate battle 截图.png
```

## 七局离线判卷（先审核，再评估名字）

新判卷入口按局展示至多四张完整画面：BP 阵容、对决、战斗，以及结算或共享战绩图。点击主图可查看原 PNG；共享战绩只提供上下文，胜负需要人工核对行号和同局关系。每张卡同时展示原图裁剪与冻结的百科候选，可确认姓名、纠正、标记未知或坏裁剪；也可先隐藏候选独立标注。未确认的名字保持为空，我方侧和真实比赛时长不自动推断。

```bash
python tools/build_match_grading.py --data-dir /path/to/runtime-data --selection /path/to/selection.json
node tools/eval_match_grading.cjs /path/to/predictions.json /path/to/exported-review.json
node tools/test_match_grading.cjs /path/to/index.html
```

生成命令使用已有的可选 OpenCV／NumPy 实验环境和百科索引；网页审核与指标计算不需要 Python、网络或模型。结果在 `runtime-data/match-grading/<batch>/index.html`，用本机浏览器打开并保留同目录媒体及原数据的相对位置。进度尽量存入浏览器，请定期导出判卷 JSON；恢复时校验预测和来源指纹，较旧进度不能覆盖较新修订。候选先冻结，审核不会将本批裁剪自动加入参考库，也不写主数据库。

选帧在人工划定的本局区间内取对决前最后一张有 BP 提示的帧；无 BP 提示时保留人工 `lineup_sequence`。新选中序号也必须在 `selection.source_frames` 内有人工核对的 `{frame_id, sha256}` 绑定，否则生成报错。选帧依据与完成度 unknown 记录在 `lineup_selection`，不自动声明满槽。规则改变会产生新预测批次，旧判卷文件仍只对应旧批次。

无法判断时可选择“BP 尚未锁定”“BP 卡面不可读”“等待对决页人工核验”或“所需画面未采到”，再点击“无法判断／裁剪有问题”；已判未知卡也可直接修改原因。摘要输出逐槽 `missing_reason`，统计单独计数。旧 JSON 未填写原因时保留为空；确认姓名后清除此缺失原因。结算页不用于补对方姓名，对决候选仍需人工审核。

前五局作为校准集、后两局作为保留集，BP 与对决页分别报单卡首选／Top3、整队全对率和覆盖数。只有人工身份真值才进入准确率分母；未判、未知、坏裁剪分别计数。历史单张完成页的 10/10 不代表新七局准确率。

## GitHub 发布与后续更新

在有 GitHub 账号授权的 Mac 上双击 publish-github-macos.command，或运行 python3 tools/publish_github.py。脚本需要 GitHub CLI gh；双击入口在已安装 Homebrew 时可自动安装 gh，然后打开浏览器授权。默认在当前登录账号下创建私有仓库 wangchuan-assistant，审计暂存源码后提交并推送，不覆盖已有异名 origin、不强制推送。明确需要公开时使用 --public。

源码与构建流程进入 Git；samples/、runtime-data/、数据库、缓存、虚拟环境、截图、配对凭据均排除。下载代码不会带来当前个人数据库和百科原图，这些留在 Mac。第一次发布后可在 Windows 登录同一 GitHub 账号下载私有仓库产物。以后 Mac 提交并推送 main，Windows 下载新产物或 git pull 后重启源码采集器；采集器数据在用户目录，更新源码不会主动清除队列。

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
