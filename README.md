# 忘川个人 BP 助手

## 在 Windows 录一局连续 BP

完整解压试用包，核对 `build-info.json` 中的 `source_commit` 和 `SHA256SUMS.txt`。本地录制双击 `WangchuanCollector.exe`，普通发布包不带密钥。已配置私有 COS 的专用包请从 `Start-Win-COS.cmd` 启动。启动 MuMu 并开启 ADB。

1. 在“采集 · 连续 BP → 当前游戏角色”点“新增角色”，填正在玩的游戏昵称，区服选填，点“新增并选择”。可从任意角色开始。提示云同步时选“否”即可只存本机。重启后请重新选择角色。
2. 点“发现设备”，选中设备，点“开始采集”并核对游戏昵称。进入选人页点 **开始录制 BP**，进入对决立即点 **结束 BP**。会保存模拟器整屏原图，请避开私人聊天。
3. 换号前先点“结束 BP”和“停止采集”，再在下拉框选另一角色或新增角色，核对后重新开始采集。仅结束 BP 仍会锁定角色。

在“历史与同步”按时间选片段，点“导出 BP 采集包”。先检查 ZIP 内容，再通过私密渠道分享该包和漏采时间。Mac 可在“Windows 接入”点“校验并导入采集包”。归属未知的旧局可核对设备和时间后点“认领旧局”，只改本机归属，可“撤回认领”。

[私有 COS 增量同步](docs/bp-sync.md)按角色授权。升级到角色版后，须逐个角色重新确认。点“开启本角色同步”仅上传授权后录制的连续 BP，并续传同一目标下已授权的片段。认领的旧局、普通报告和其他截图均不上传。

目标间隔 200 毫秒，实际速度取决于 MuMu、ADB 和磁盘。界面显示超过 600 毫秒的间隔次数。连续 BP 的 PNG 独立限额为 4 GiB，云同步成功后仍保留本地文件。下文的普通关键帧策略和报告包另行管理。

## Windows 首次试用 BP 教练

将演示分支的试用包完整解压，核对 `build-info.json` 中的 `source_commit` 和 `SHA256SUMS.txt`，双击 `WangchuanCollector.exe`。源码启动见下方 Windows 采集章节。

先看 10 秒演示。打开“BP 教练 → 10 秒 BP”，保留“手工 BP”里的虚构示例，点“模拟下一手”。应看到刘禹锡、同版战绩和倒计时，计时结束后提示消失。可勾选“置顶提示”。模拟沿用手工输入，无需 MuMu 或密钥，程序不会代选。

1. 打开“BP 教练 → 同版本复盘 → 虚构示例”。无需 MuMu、Mac、截图或密钥。看“本地对照与依据”，双方各至少 4/5 重合的历史应有 2 胜、1 负、1 未知。“我方完全相同”可能与它重叠，不能相加。把“本局结果”改为负，点“修订示例并重算”。本局修订变化，历史计数不变。

2. 试“手工 BP”时先保留示例，点“更新预览”，检查合法选项、同版终局和假设回应。换自己的局面时取消“虚构示例”，选我方左右侧、行动方“我方”、阶段“选人”。只支持金戈我方选人。用顿号分隔名士，填“确认可用”、双方已选及各自不能选的名士，分开列不可用和待核项。回看过去时填带时区的决策时间，如 2026-12-08T11:00+08:00，留空按当前时间。只填当时已知信息，终局相似不能证明手序相同。

3. 用真实记录前到“版本情报”联网“刷新官方公告”，查看官网和 TapTap 官方版块的更新时间。TapTap 只取摘要，程序不识别公告图片中的文字，请点“打开原文”核对。可勾选“自动检查”，仅本次运行有效，平时每 30 分钟检查一次，临近维护每 5 分钟一次。核对区服和玩法（金戈用 target），按北京时间填实际生效时间和游戏内核实依据，再点“确认已实装并保存”及“预览旧局归属”。预告不作为实装依据。超过 60 分钟未有效核实或有待核变更时，当前建议暂停。刷新并核实后重新预览，历史事实仍可查。

4. 在“同版本复盘 → 导入与审核”导入 match-records 或报告包中的 report.json，在“字段审核”核对玩法、我方侧和名单。读图提案须先点“填入最新读图提案”，对照原图逐槽纠正，再点“确认并保存字段”。回到“我的案例 → 刷新列表”，逐局确认区服、局界、时间与名士身份。目标局和历史局都要核实。比对只用已审核的规范 ID，或经人审且能在随包名士目录中精确、唯一匹配的姓名。未知、重名或未匹配的槽位不计重合。无匹配时先看排除原因和待核项，版本不同或不明的战绩不会补入。

5. 在“BP 教练”中选用文本模型。三项留空点“离线查看”。若使用兼容 Chat Completions 的文本服务，先决定是否勾选“发送时带上相似局（最多 3 局）”，点“更新预览”并检查“待发送 JSON”。默认不带历史局，文本分析不发原图。填 API 基础地址（如 https://api.example.com/v1，换成服务商地址，本机可用 http://127.0.0.1:8000/v1）、支持 response_format=json_object 的模型 ID 和本次密钥。程序补上 /chat/completions。点“确认发送并分析”可能产生费用，密钥用后清空，不自动重试。点返回的依据编号核对原记录。手工 BP 最多给出 3 个候选，也可能为空。可在“试用记录”追加实际选择、采纳情况和赛果。

### 金戈实战读屏（实验）

实战读屏目前只支持金戈选人，且我方须在左侧。先按上文核实当前版本和历史案例，再准备本机模板。每局开始前核对以下设置。

1. 在“10 秒 BP → 本机校准”选择与实战同分辨率的原始 PNG 或 JPG。须为完整 16∶9 游戏画面，至少 960×540，右下“确定”为橙色，中央有白色倒计时，对方当前槽显示剪影。
2. 填画面实际剩余秒数（1–10）、左右禁用头像的名士全名，确认左图标限制哪一方，右图标作用于另一方。双方各从中线向外只填已锁定的前几手，跳过本手、预选和剪影。确认标注后点“保存本帧校准”。用“换一张”补齐其他秒数、卡面和禁用头像。普通“页面校准”不能替代这一步。
3. 在 MuMu 开启 ADB，去“采集”选择设备并开始采集。回到“10 秒 BP”，核对区服，用顿号分隔填写本局确认可用的名士全名，点“实战读屏”。每局重新开启，补充校准后也要重新开启。点“停止”可单独结束提示。
4. 对照游戏检查已锁定名单、双方禁用和剩余时间。两帧间隔不超过 600 毫秒且局面一致才给提示。游戏倒计时可能向上取整，助手会预扣 1 秒，并采用两帧中较早的截止时间，提示可能提前消失。看不清或缺模板时改用手工模拟。版本待核时暂停推荐。仅按同版终局中净胜场为正的可选项排序，最多三项。“暂无排序”时请自行判断。

短解释默认关闭。需要时在“10 秒 BP”页填 API 地址、模型和本次密钥。有排序时，先检查“待发送 JSON”，再点“确认发送本手”，可能产生费用。模型只为首项选择可核实的短句，不发送截图或历史局。每手最多一次，从游戏开手算起，第 4 秒前须完成核验并上屏，迟到不补发、不改顺序。Windows 实战覆盖率、首屏延迟和公网服务表现均待实测。

### 源码验证

首次运行源码采集器准备好项目虚拟环境后，在仓库根目录用 PowerShell 执行。第一条打开原生窗口，在临时目录验证离线复盘、计时排序和清空。后两条分别运行离线和本机 HTTP 模拟。

```powershell
.\.venv\Scripts\python.exe -I tools\run_collector.py --smoke-bp
Push-Location backend\src
..\..\.venv\Scripts\python.exe -m wangchuan_research.live_benchmark --mode offline --hands 10
..\..\.venv\Scripts\python.exe -m wangchuan_research.live_benchmark --mode mock --hands 10
Pop-Location
```

合成测试每十手安排一手证据不足、一手未识别，模拟服务另有一次拒答和一次人为延时。覆盖率和第 4 秒前解释比例以全部手次为分母，P50、P95 只统计到达各阶段的手次。测试模拟了识别与绘制，不能据此判断 Windows 读屏速度或真实模型延迟。

当前为开发预览。对局分段和自动读名仍需人审。干净 Windows、真实模型效果及策略收益尚未验收。详见[随包说明](collector/quickstart.zh-CN.txt)和 [Mac 归档与恢复演练](docs/archive.md)。

## Mac 主站

遇到8765／8766占用或重复启动时，在项目目录双击 restart-mac-service.command。它在Mac本机检查监听PID、程序和工作目录，复用已经健康的本项目服务，或正常退出确认属于本项目的旧服务，再用现有环境启动0.0.0.0:8766接收入口。未知程序占用会停止并显示诊断，不强制结束。两个HTTP入口都通过就绪检查后打开主站，并打印Windows可用的实际IP地址。诊断同时输出到运行窗口和 runtime-data/diagnostics/ 的最新日志，目录会在运行时自动重建，旧日志可清理；正常运行时保持新终端窗口打开，Ctrl+C停止本次启动的服务。启动预检会在环境准备／数据库初始化前报告端口或监听IP问题。

复用 start.py 管理的现有环境，不另建 Conda／venv。首次运行 python3 start.py；已有依赖和网页构建时使用：

```bash
python3 start.py --no-install --no-build --receiver-host 你的Mac局域网IP
```

主站网页始终打开 http://127.0.0.1:8765 。Windows 接收入口为 http://你的Mac局域网IP:8766，只提供配对、原图接收与会话确认，不提供主站会话令牌。若两台机器不在同一网络，可使用私有组网地址。接收入口的普通 HTTP 只用于可信局域网／私有组网；不直接发布到公网。Mac 防火墙需允许该接收端口。省略 --receiver-host 时不监听远端，但仍可离线导入。

首次获取 GitHub 源码后，Mac 需要 Python 3.11—3.13（建议3.12）和 Node.js 22／24 LTS 构建网页。后续更新前端需去掉 --no-build。Windows 双击 start-windows.cmd 时，若系统没有 Node.js 22／24，会自动下载官方 Node.js 22 到项目 .node 再构建网页；采集器入口不需要 Node。数据默认 runtime-data/，可用 WANGCHUAN_DATA_DIR 覆盖。启动会增量迁移到0005；不要跨系统复制 .venv／node_modules，不共享运行中的 SQLite。

## Windows 关键帧采集与本地复盘（开发预览）

新版源码默认启用关键帧模式和本地复盘，不需先配对或保持Mac在线。双击 `start-collector-windows.cmd` 自动复用/准备本机Python环境，只安装Pillow和platformdirs，无需Node、主站数据库或百科全索引。仅采集时需先启动MuMu并开启ADB；找不到ADB时可设置 `WANGCHUAN_ADB` 为MuMu自带adb.exe绝对路径。新默认数据目录为 `%LOCALAPPDATA%\WangchuanWorkbench`；`--legacy`默认使用旧的WangchuanCollector目录。两者分开避免旧EXE清理新版报告来源，不会自动搬迁旧队列或配对配置；可用 `--data-dir`显式选择目录，不要用旧EXE重新接管已生成报告的目录。

新版原生窗口采用八个导航页，包括 BP 教练、采集、本地复盘、知识与分析、反馈实验、回传分析、页面校准、设置与空间。无MuMu时可直接使用知识与历史案例工作区。在采集页发现/选择设备并开始；顶部“停止采集”在各页都可使用。本地复盘页选择会话后“打开所选报告”，用本机浏览器查看；“导出报告包”包含HTML、Markdown、JSON、分析上下文及来源图片。后台约2秒检查持久队列，页面约5秒刷新；这些间隔不是已验证端到端延迟。停止采集会先转正末帧，再完成报告刷新；重启可读取既有报告。网页只监听随机本机端口，没有启动采集/控制ADB的HTTP接口。

本地复盘报告支持页面候选分段、关键图浏览、证据/缺项检查、人工胜负和报告导出；中文OCR、玩家/名士自动提取、自动胜负和可靠退出局拆分尚未接通。在线报告每张候选局卡可点“胜／负／仍未知”，以你操控的一方为准。保存后只改该候选局结果，标明人工来源；未点击仍未知，“仍未知”可清除原补录。缺少结果截图的提示会保留，补录不代表阵容或边界已确认。来源变化会提示重新核对，旧页冲突需刷新后再保存。页面提示不是事实确认，BP变化候选不等于锁定事件。

人工输入追加保存在replay.sqlite3的事件表，重建、关闭重开和报告ZIP均保留。报告库自动从schema 1升级到2；更新前先正常关闭旧程序并保留数据备份，升级后不要用旧EXE接管同一报告库。导出的离线HTML只读，需要改结果时回到工作台打开在线本地报告；PNG-only采集包和自动图片回传尚不携带人工结果，带回Mac分析请导出报告包。

在线卡片使用640×360以内的JPEG派生预览，点图仍打开原始PNG；原图和上传SHA不变。reports/previews为可重建缓存，JPEG合计预算64MiB、同时只解码一张原图；它不等于整个进程内存上限，也不降低PNG回传体积。

需要Mac同步时，在Mac网页“Windows接入”生成六位配对码（5分钟有效，同来源输错5次暂拒15分钟），再在采集器填写接收地址和配对码。未配对也能开始本地采集与复盘。多开时设备列表用MuMu窗口名区分；配对凭据只保存在本机数据目录，可在Mac撤销。

默认保存策略：BP保留最新末帧，并按局部变化限量留候选（至少间隔10秒，每段最多6张）；对决/结果/历史各保留识别段内最高页面分候选，未保证它最清晰；战斗连续确认后每段首张，不再每分钟累计。范围外/unknown不存正式PNG，低清诊断每30秒最多一张、总预算64MiB。正常局3–5张是核心目标，额外BP候选与页面反复切换可能增图，当前尚未按完整局验证数量。history目前每段只留一张，尚不能保证滚动历史列表全覆盖。

BP/对决/战斗有内置16:9锚点；结果和历史页没有内置可靠模板，需在“页面校准”里用实际画面或PNG校准。未识别的潜在结果只留诊断，因此首次实测须核对结算覆盖，不能把有界留图误认为零漏采。非16:9要逐类校准。页面得分不是正确概率。

采集队列仍为 `queue.sqlite3`；可重建的候选局/报告另存在 `replay.sqlite3`。新增的是Windows候选记录，不是Mac已确认Match入库。报告引用会话持久固定本地图片，不因Mac ACK而自动删除。正式 PNG 达到预算的 80% 时提醒，达到 4 GiB 时关键帧模式停止，需手动归档或换数据目录，不覆盖旧报告来源。旧版本已清理的图片不能恢复，报告会标出缺失。未来统一client库迁移尚未执行。

Mac同步保持可选：在Mac网页生成有效配对码，再在采集器填写接收地址/配对码。仅使用可信局域网或私有组网，配对凭据不进入报告/离线包。普通采集包ZIP兼容Mac v1导入；报告证据ZIP是独立格式，不能冒充采集包导入。报告包只包含这次选定会话及其来源，不含队列数据库、配置凭据或全部诊断。

```bash
python start_collector.py                       # 新默认：关键帧＋本地复盘
python start_collector.py --legacy              # 旧变化帧策略，不自动启用报告
python start_collector.py --legacy --replay     # 旧策略也生成候选报告，引用会话保留图片
python start_collector.py --discover
python start_collector.py --calibrate result 结算.png
python start_collector.py --calibrate history 历史.png
python start_collector.py --report 会话UUID 本地复盘.zip
python start_collector.py --export 会话UUID Mac采集包.zip
```

CLI导出/同步前关闭GUI，同一数据目录只允许一个客户端。演示分支为 `codex/versioned-bp-demo`。测试前正常停止并关闭旧采集器。已有源码改动先提交或另存，再在PowerShell的项目目录执行：

```powershell
git status --short
git fetch origin
git switch codex/versioned-bp-demo
git pull --ff-only origin codex/versioned-bp-demo
git log -1 --oneline
.\start-collector-windows.cmd
```

首次切分支时Git会从同名origin分支建立本地跟踪分支；核对提交与演示分支目标提交一致。默认新目录为WangchuanWorkbench，不复制旧数据库或旧配对配置。先保持Mac离线跑5–10分钟短测：发现设备、开始采集、进入BP/对决/战斗、打开本地复盘、停止后检查末帧和报告更新，再关闭重开确认报告仍在。

结算和历史目前没有可靠内置模板。在对应实际画面用“页面校准→结算页/历史页→用当前画面校准”，校准后再停留数秒供采集。导出的报告ZIP解压后，离线打开report.html，检查图片、report.md、report.json、analysis-context.json和manifest.json。未知人物/阵容/胜负是当前限制，不算本轮OCR失败；结果页截图是否保存、候选边界是否串局、未识别页面是否大量产生PNG需要记录反馈。

`Build Windows collector` 支持从演示分支手动触发构建，加入关键帧与本地复盘测试；成功后下载本次run的 `WangchuanCollector-windows-x64` Artifact，解压一次即可双击EXE，无需安装Python/Node。包内含“开始使用.txt”“测试反馈模板.txt”、build-info.json和逐文件SHA256SUMS.txt。GitHub下载Artifact可能需要登录，下载后可将ZIP直接转交测试者，对方不需要配置GitHub或源码环境。核对包内build-info.json的source_commit与本次构建提交一致；源码同步不依赖等到EXE产出。工作流存在或本地测试通过，不等于Windows构建已成功，以Actions实际结果为准。

2026-12-12的bdb668d实测已连续136.6分钟、20个候选局，82图约316.2MiB（42BP、20对决、20战斗）；每局2–5图，20局都缺结果页。Mac实际收到82图且SHA全部通过。关键帧数量已基本达成用户目标，不等于胜负、阵容与完整BP事实齐全。新包可先用这个已保存会话验证人工胜负：找一局已知结果的卡片保存、修正、清除，重启确认，再导出核对人工来源及缺结果图提示。断网恢复、满预算和新增存储策略另作针对性实测，不重复把已完成的关键帧长跑当作未开展。合并仍需明确确认。

知识库与推理开发接口位于 `wangchuan_replay.analysis` 包，分开定义契约、上下文、校验和调用；原有导入名称保留。`LocalReplay.analysis` 是统一服务入口，先准备并登记上下文，再显式调用提供方及保存派生结果。知识只接受已审且版本匹配的事实，绑定报告/知识/卡池版本；新报告使旧结果不再作为当前分析。默认不配置模型，不会在采集或报告刷新时调用模型。

```python
context = replay.analysis.prepare(session_id, knowledge=knowledge_adapter,
                                  knowledge_version="v1", roster_snapshot_id="roster-1")
receipt = replay.analysis.run(context["context_sha256"], model_adapter)
```

这是开发者接口示例，adapter由调用方提供，并在采集线程之外显式运行。`codex/versioned-bp-demo` 在此基础上加入可运行研究工作区，源码测试应切换该分支；PR8的旧试用包不含这次研究功能。结果只保存分析附件，不写回胜负或阵容。已登记知识上下文的外部结果可通过原`import_analysis`文件入口导入，未知请求不会信任文件自行提供的上下文。

### 无新截图也能试用的知识与反馈原型

启动新版工作台后，进入“知识与分析”。先导入经人工审核的 `match-records` schema 1 JSON；私人记录不随源码或 EXE 分发。导入保留全部未知与原始来源，不修改源文件、不重新确认截图。选择一局，点击“分析所选案例”只在本地检查事实和缺项。在线文本分析请到“BP 教练”核对版本和待发送内容，再点“确认发送并分析”。“模型与版本设置”中的视觉读图需单独发起。

在同页选择来源、填写文章标题和原文链接、粘贴已取得的文字材料，导入后形成待审原文段落，逐条批准或拒绝；默认属于观点，版本未知不会变成机制硬规则。知识快照随已审内容变化，旧分析保留历史但不再显示为当前结果。嘉期如梦已按用户确认绑定UID1742446719；蝴蝶君_/3734仍为待核验候选；小红书登记“忘川金戈／金戈攻略”关键词。默认尚无平台读取适配，点击同步会显示tool_unavailable或待核验状态，不代表自动抓取已接通，不用标题或搜索壳生成知识。取得正文前可继续使用其他模块。

在“反馈实验”对当前分析评价有用／有误／信息不足，程序提出一个数据质量或复盘流程假设。显式评估后可人工激活或回滚；假设版本进入新分析上下文，知识变化会停用不匹配假设。现有战绩没有当时系统建议，流程效果、胜率、因果关系保持未测量，不把7胜4负解释为改进收益。手工 BP 入口在“BP 教练”，试用记录尚不足以验证策略收益。

研究状态独立保存在数据目录的 `research/`，不操作采集队列；任务完成、失败、受阻及重启中断有记录，不会重启后自动补发付费请求。研究ZIP包含可读Markdown、去掉玩家显示字段的事实上下文、当前分析、反馈评分、评估摘要和哈希清单；不含原图、完整数据库、原始备注或密钥。原图未检查可用性，和带图报告包、Mac v1采集包用途不同。

### 新采集记录接入字段复盘（M1首段）

已回传原图时，不必为补胜负再导出图像ZIP。新版源码在 Windows“本地复盘”选择会话 → “导出记录 JSON（无图）”；已有报告ZIP也可解压取 `report.json`。在研究工作台“知识与分析”导入JSON并选局，必要时在“字段审核”选择 Mac 的 `runtime-data`、解压目录或采集器数据目录。没有结果的局可照常导入与审核，记得清楚的结果才补录。

可直接人工核对名单/我方侧/模式/胜负。若有支持图像输入的兼容模型，在“模型与版本设置”显式点击“生成对决读图提案”，只发送经SHA检查的对决十卡拼图，不发送整张原图。提案不会直接确认字段；按上方第 4 步审核后，再到“BP 教练”确认案例。未配置模型时可使用人工审核和离线事实检查。读图提案不判断逐手、Ban 或局界。

### 其他 Windows 测试机的数据怎样带回分析

| 目的 | Windows操作 | 收到文件后 |
| --- | --- | --- |
| 快速看图、人工复盘或后续大模型分析 | 本地复盘选会话，或回传分析→导出报告包 | 把ZIP通过你选择的文件传输方式发回；解压看report.html、JSON和图片。可将必要内容交给分析工具/本会话，但不会自动写入Mac主库或执行模型推理 |
| 继续入库、识图、人工审核与长期积累 | 停止采集，回传分析→选择会话→导出采集包 | Mac主站“Windows接入”→“校验并导入采集包”。校验原图和观察记录并幂等导入，再继续组装/复核；不自动确认完整对局 |
| 同局域网/私有组网时自动回传 | 设置与空间→Mac地址/六位码→配对 | 原图随队列补传到Mac，不同步整个SQLite文件、复盘笔记或大模型分析附件 |

按用途选择一种包即可，不必每次重复导出两份。异地测试可先用文件回传，无需先部署公网存储服务器；报告ZIP不能拿去走采集包导入，采集包也不直接包含可阅读的报告页。请保留完整ZIP和来源哈希，分享前确认玩家信息范围，不发送config.json或配对凭据。received只表示采集素材已收齐，不表示人物/胜负/局边界已确认。两类包都只含正式保存的证据；排查漏采或分类问题时，可另附经筛选的低清诊断，v1采集包不会自动携带它们。

## 七局离线判卷（先审核，再评估名字）

新判卷入口按局展示至多四张完整画面：BP 阵容、对决、战斗，以及结算或共享战绩图。点击主图可查看原 PNG；共享战绩只提供上下文，胜负需要人工核对行号和同局关系。每张卡同时展示原图裁剪与冻结的百科候选，可确认姓名、纠正、标记未知或坏裁剪；也可先隐藏候选独立标注。未确认的名字保持为空，我方侧和真实比赛时长不自动推断。

```bash
python tools/offline/build_match_grading.py --data-dir /path/to/runtime-data --selection /path/to/selection.json
node tools/review/eval_match_grading.cjs /path/to/predictions.json /path/to/exported-review.json
node tests/js/test_match_grading.cjs /path/to/index.html
```

生成命令使用已有的可选 OpenCV／NumPy 实验环境和百科索引；网页审核与指标计算不需要 Python、网络或模型。结果在 `runtime-data/match-grading/<batch>/index.html`，用本机浏览器打开并保留同目录媒体及原数据的相对位置。进度尽量存入浏览器，请定期导出判卷 JSON；恢复时校验预测和来源指纹，较旧进度不能覆盖较新修订。候选先冻结，审核不会将本批裁剪自动加入参考库，也不写主数据库。

选帧在人工划定的本局区间内取对决前最后一张有 BP 提示的帧；无 BP 提示时保留人工 `lineup_sequence`。新选中序号也必须在 `selection.source_frames` 内有人工核对的 `{frame_id, sha256}` 绑定，否则生成报错。选帧依据与完成度 unknown 记录在 `lineup_selection`，不自动声明满槽。规则改变会产生新预测批次，旧判卷文件仍只对应旧批次。

无法判断时可选择“BP 尚未锁定”“BP 卡面不可读”“等待对决页人工核验”或“所需画面未采到”，再点击“无法判断／裁剪有问题”；已判未知卡也可直接修改原因。摘要输出逐槽 `missing_reason`，统计单独计数。旧 JSON 未填写原因时保留为空；确认姓名后清除此缺失原因。结算页不用于补对方姓名，对决候选仍需人工审核。

前五局作为校准集、后两局作为保留集，BP 与对决页分别报单卡首选／Top3、整队全对率和覆盖数。只有人工身份真值才进入准确率分母；未判、未知、坏裁剪分别计数。历史单张完成页的 10/10 不代表新七局准确率。

## GitHub 操作与后续更新

日常 GitHub 操作直接使用本机 GitHub CLI（Mac 可用 `brew install gh` 安装，再运行 `gh auth login` 授权）和 Git。提交前审阅差异，只暂存本次需要发布的源码；发布审计检查的是 Git 索引，需在暂存后、提交前运行。以下为操作示例：

```bash
git diff
git add <本次确认的文件路径>
python3 -I tools/audit_publication.py
# 审计通过后再提交与推送
git commit -m "<说明>"
git push
```

PR 合并前先审查最新提交与 CI，并取得对该 PR 的明确确认；合并时用 `gh pr merge <编号> --merge --match-head-commit <已审查SHA>` 固定已审查的提交。

源码与构建流程进入 Git；samples/、runtime-data/、数据库、缓存、虚拟环境、截图、配对凭据均排除。下载代码不会带来当前个人数据库和百科原图，这些留在 Mac。仓库当前为公开仓库；Actions产物访问以GitHub当时页面要求为准。以后 Mac 提交并推送 main，Windows 下载新产物或 git pull 后重启源码采集器；采集器数据在用户目录，更新源码不会主动清除队列。

## 架构与数据规范

| 文档 | 内容 |
| --- | --- |
| [系统架构](docs/architecture.md) | 模块、运行约束、Mac主站与Windows采集端 |
| [数据契约](docs/data-contracts.md) | 原图、采集、同步协议、标注与判卷 |
| [角色视觉素材设计](docs/character-visual-roles.md) | 用途／外观、归档／冲突／启用；仍为提案 |
| [识别与评估经验](docs/recognition-lessons.md) | 方法、开销、隔离和工程经验 |
| [待学习：BP决策与游戏智能体](docs/待学习资料-BP决策与游戏智能体.md) | 独立保留的参考书架、论文重点与两周四次学习计划 |
| [视觉素材SQL提案](docs/schema/visual-materials.proposal.sql) | 内存约束测试，不是已发布迁移 |

samples/ 是输入留存，runtime-data/ 保存业务数据。现有离线判卷页可在本机 runtime-data/reports/human-grading/grading.html 打开，刷新前需导出进度。百科 SIFT 仍为离线实验，依赖 tools/experiments/wiki-vector-requirements.txt；正常主站与采集器不加载这些可选依赖。

## 工具和测试目录

| 位置 | 用途与依赖 |
| --- | --- |
| `tools/` 根目录5个入口 | 启动/打包采集器、准备环境、基础库、Mac恢复和发布审计；已有启动器路径保留 |
| `tools/offline/` | 数据回收、候选/记录构建、人审页面和materialize等批处理命令；不是Windows采集运行时 |
| `tools/experiments/` | 页面/百科视觉实验和锚点评估；可选NumPy/OpenCV依赖留在实验环境 |
| `tools/review/` | HTML模板、判卷状态/迁移JS、评估与校验CLI |
| `backend/src/wangchuan_offline/` | 可复用的离线模型数学内核，生成器和实验驱动共同调用；基础包导入不加载NumPy |
| `tests/collector/` | 采集队列、关键帧、本地复盘、原生窗口与页面锚点回归 |
| `tests/environment/` / `tests/catalog/` | 环境/CMD启动器、基础库和素材契约 |
| `tests/offline/` / `tests/js/` | 离线视觉/构建与判卷回归；JS夹具在helpers，测试不再导入另一个测试来执行 |
| `backend/tests/` | 后端API/业务及分析生命周期测试，仍由pytest发现 |

旧`tools/test_*`路径已移除，命令和CI改用上述目录；测试不在日常客户端执行，也不随EXE试用包分发。旧判卷格式回归保留，但r968/711真值数等一次性固定批次烟测已从v2/v3测试移除。真实capture-review请用`node tools/review/verify_capture_review.cjs PAGE EXPORT`校验；导入HTML只作为数据，测试执行仓库中的状态脚本。

这轮整理在独立重构分支，PR8的Windows试用版仍为bdb668d，未在远端更改。新建实验/冻结批次时，脚本和共享内核都纳入源指纹；既有冻结包继续只读，不覆盖旧结果或更改其哈希算法。

## 验证

```bash
.venv/bin/python -m pytest backend/tests -q
.venv/bin/python -I tests/collector/test_collector.py
.venv/bin/python -I tests/collector/test_keyframe_recorder.py
.venv/bin/python -I tests/collector/test_local_replay.py
python3 -I tests/catalog/test_base_database.py
python3 -I tests/catalog/test_visual_material_schema.py
node tests/js/test_grading_state.cjs
node tests/js/test_analyze_grading_results.cjs
node tests/js/test_grading_ui.cjs
```

python3 start.py --check 运行基础服务和网页构建检查。Windows 可在本机运行 python -I tests/collector/test_collector.py。测试使用临时数据／模拟ADB；localhost 传输测试不代替真实 Windows MuMu、跨机网络及2—3小时长跑验收。网页初始布局预览不等于完整浏览器交互测试。
