# 系统架构

个人向、新区五选五 BP 助手。现有实现采用Mac主站与Windows轻量采集器。2026-12-03用户将目标交付明确为Windows独立可用的本地复盘工作台：关键帧采集、单局持久化、持续报告、即时复盘及分析导出均在本机完成，Mac用于可选同步、资料汇总和开发，不成为本地报告的前提。当前功能分支已有关键帧与候选复盘客户端，以及独立知识/反馈原型；人物和胜负的自动识别、完整对局确认仍未接通；产品范围与整包验收见tech-spec §8.27。六选五、自动对战、全机制模拟器与未经校准的胜率预测不在当前范围。

## 当前边界

| 能力 | 实现状态 |
| --- | --- |
| 本地服务与网页 | FastAPI／Pydantic、React／TypeScript／Vite；服务可托管已构建网页 |
| 主库与文件 | SQLAlchemy／Alembic 管理的 SQLite；原图、来源原文和裁剪按哈希存文件 |
| 来源库 | 名士目录、来源映射、版本化详情／技能、灵器／九世灵及百科图片 |
| 标注与工作台复核 | JSON＋原图校验、不可变标注版本、裁剪、候选实验、追加复核和导出回导 |
| 网页默认候选模式 | 明确选择一份人工标注作参考，使用 Pillow 灰度／边缘检索；不自动确认 |
| 百科向量实验 | 可选离线 SIFT 索引，参考只来自百科；未切换为网页默认算法 |
| 多页面人工判卷 | 校准配置、冻结预测、离线网页与进度恢复；导出校验、分层分析和素材归档预览已可用 |
| 统一角色素材目录 | [独立设计提案](character-visual-roles.md)，[SQL 草案](schema/visual-materials.proposal.sql) 尚未进入迁移 |
| MuMu 持续采集 | 已实现本机 ADB 发现、后台取图、变化去重、截图预算／时长、断连、停止和候选组目录；待 Windows 实机验收 |
| 页面分类与按局整理 | 轻量页面模板和顺序启发式，仅输出待核对候选；通用分类、完整对局确认尚未完成 |
| 跨机采集与回传 | 独立 Windows 采集器、耐久队列、Mac专用接收、一次性配对／撤销、离线包导入已实现；实机待验收 |
| 离线对局组装／确认 | 功能工作树已有提案、人审、身份库和全量统一记录；未接自动接收流水线 |
| 新会话自动完整记录、战报与实时推荐 | 尚未完成 |

已发布数据库结构以 [迁移目录](../backend/src/wangchuan/migrations/) 为准，当前源码迁移链到 0005（新增采集器、配对与远端观察映射；0004为采集会话、候选组和观察记录）；既有主库下次正常启动时升级，不以测试库已升级代替交付库状态。文档中的未来模块不代表现有接口或表已经实现。

## 模块与依赖

```mermaid
flowchart LR
    UI[本地网页] --> API[本地 API 与应用编排]
    API --> Import[图片与人工标注导入]
    Import --> Files[不可变证据和裁剪文件]
    Import --> DB[(SQLite 主库)]
    API --> Candidate[显式参考的候选计算]
    Candidate --> Files
    Candidate --> DB
    API --> Review[人工复核与版本检查]
    Review --> DB
    Wiki[百科图与来源映射] --> Vector[离线 SIFT 索引]
    Vector --> Frozen[冻结预测批次]
    Frozen --> Grade[离线判卷与进度 JSON]
    Grade --> Analysis[分层分析与归档提案]
```

| 实现位置 | 职责 |
| --- | --- |
| [app.py](../backend/src/wangchuan/app.py)、[database.py](../backend/src/wangchuan/database.py) | 本地接口、请求边界、迁移、统一写事务入口 |
| catalog*、base_catalog、catalog_download | 来源校验、目录导入、百科详情与图片留存 |
| imports、annotations、annotation_types、workflow_files | 文件校验、证据、版本化人工标签、坐标与身份一致性 |
| recognition*、bp_matcher | 持久任务、有限参考检索、逐槽复核、修订冲突和完整标注导出 |
| wiki_vector_index、wiki_vector_match | 百科身份映射、参数隔离的特征缓存、检索和几何验证 |
| grading_regions、grading_batch、tools/review | 本批页面几何、冻结候选、离线人工判卷及统计 |
| [analyze_grading_results.cjs](../tools/review/analyze_grading_results.cjs) | 复核导出文件，重算指标，输出待确认素材方案，不直接改库 |
| capture_adb、capture_pages、capture、capture_api、CaptureWorkbench | 本机受控取图、页面模板候选、后台采集、持久观察、候选归组与网页控制 |

API／页面适配器调用应用用例，业务状态与文件处理保持分离。可选 OpenCV 代码只在视觉实验入口加载，正常网页服务不因这些实验强制加载大索引或神经网络。

### 对局记录的模块边界（G27，2026-12-03）

当前采用单体内的职责拆分，不先拆服务或全面移动文件。app.py保留生命周期、鉴权和router装配；已有capture、collector、catalog、workflow边界继续复用。需要优先独立的是离线审核到统一事实记录的计算入口，以免未来实时BP和自动接收分别复制完整性规则。

| 模块 | 依赖与职责 |
| --- | --- |
| `wangchuan.match_records` | 纯Python数据计算；输入已由冻结审核规则重算的导出、身份库和证据包；全量组装、逐字段来源、稳定record_key、身份连接、完整性和复核缺项。不加载OCR、SQLAlchemy、Pillow或HTTP |
| `wangchuan.match_record_store` | 本地JSON快照的进程间写锁、原子替换、修订冲突及紧凑的旧版本指纹；不接业务主库 |
| `tools/offline/materialize_match_records.py` | 参数/文件适配：调用可信JS重算、核对冻结提案、验证引用原图SHA、调用纯组装模块，再落快照 |
| `tools/review/verify_capture_review.cjs` | 仅把页面packet当JSON数据读取，执行仓库审核状态引擎重新导出，拒绝缓存与状态不一致；模拟环境不持久化 |
| 图像/OCR提案工具与审核页 | 继续生成候选及接收显式人审；集中待办只导航，既有保存/采用语义与key不变 |

来源原文、候选、人工确认与持久快照逐层分开。materializer不隐式ingest身份、不采用结果、不推断退出局。后续自动接入须提供等价的已验证输入，不能把未经审核的图像候选直接交给事实入口。模块化不增加Windows运行依赖，也未把离线计算接入截图线程。

### Windows运行链路与工具边界（本地复盘预览）

| 包/适配 | 本轮实现 |
| --- | --- |
| `wangchuan_replay.records` / `reporting` | 标准库领域层：从持久页面提示生成候选分段、缺项与来源，渲染HTML/Markdown；不调用OCR、GUI或数据库 |
| `wangchuan_replay.analysis` | 知识检索/推理Provider协议、审核与版本过滤、报告/知识/卡池快照绑定、引用检查；默认无提供方、不联网，分析不改事实 |
| `wangchuan_collector.keyframes` | 复用原Recorder生命周期与Store：正式页面白名单、BP末帧和有限变化、战斗首张、低清诊断上限；新入口默认选择，旧Recorder供--legacy |
| `wangchuan_collector.replay_store` / `local_replay` | 独立replay.sqlite3持久化候选局、报告修订和分析附件；每约2秒从可靠队列投影，停止后末帧刷新；不迁移Mac库或冒充人审Match |
| `replay_server` / `gui_layout` / `replay_gui` / `replay_export` | 随机能力URL的回环只读报告、Tk控件、原子便携证据ZIP；候选分段规则不写在GUI或CLI里 |

原生界面拆为gui_layout（五页布局/字体/样式）、gui（后台任务与事件分发）、replay_gui（会话表及报告选择）。五页为采集、本地复盘、回传分析、页面校准、设置与空间；顶部统一停止，长页面滚动，不再把所有控件堆在单页。报告包和采集包按钮分别说明用途，前者不能自动导入Mac主库。窗口/UI只提交动作及显示后台摘要。队列和报告库分别有锁，报告只在输入或规则版本变化时增加修订，重复刷新幂等。新默认目录是WangchuanWorkbench，旧--legacy仍用WangchuanCollector，防旧EXE忽略新增保留标记后清理报告图片；不自动搬迁或清理旧数据。显式选择旧数据目录后，报告使用queue.sqlite3中的持久会话保留标记，Mac ACK不解除该保留。report_revisions记录来源指纹，analysis_results按上下文哈希保存，当前报告不返回旧修订分析。

`tools`保留四类实际入口：启动环境/发布审计，百科与页面离线评估，区域/逐局/采集判卷及格式兼容，数据导入/导出和可复用测试。旧首次发布包装器、旧同机采集别名和旧BP实验包装器本轮删除，并同步README、审计白名单和启动器测试。v3/v4/v5审核脚本仍串联承担迁移和人工来源语义，三套判卷生成器对应不同输入格式，暂不为文件数少而删除。新的Windows运行时不导入tools，不依赖Swift/Node/百科SIFT才能浏览报告；旧离线视觉工具暂不整体搬进运行包。

当前自动报告仅有页面级候选和图片复盘，人物、最终阵容、Ban/手次、胜负仍未知；战后对决和BP重启可能存在边界歧义。该限制在UI和导出中呈现，不以通过合成图测试代替真实Windows识别与完整性验收。

### 智能分析与离线身份的下一层边界

`wangchuan_replay.analysis`保持原导入API，内部拆为contracts（Provider/知识事实）、context（可外发的深拷贝投影与版本化知识筛选）、validation（结构/来源引用）、runner（显式调用）。`wangchuan_collector.analysis_service`负责准备/登记/调用/导入和当前结果查询，数据库操作统一走ReplayStore方法，LocalReplay不再直接拼分析SQL。登记上下文固化报告/知识/卡池和事实引用，模型运行不持有SQLite锁；运行期间报告变化只生成过期附件，不覆盖记录。

replay.sqlite3增量扩展analysis_contexts及analysis_outputs，原analysis_results保留当前结果兼容索引。新上下文不得引用未存的报告版本；默认旧文件导入仍可用，带知识结果必须对应已登记请求。历史输出按结果哈希幂等保留，查询当前结果同时匹配报告/知识/卡池版本；无需每次重新检索知识，更不会因读报告而触发模型。

`wangchuan_replay.identities`承载人工确认、身份规范化、建议/合并/拆分规则，tools/offline/build_player_identities只保留CLI与文件I/O，并重导出旧函数。G27匹配改用同一规范化函数；身份重复导入不增加历史，同修订不同原文拒绝。materializer实现指纹同时计入新共享模块，旧人审原文/冻结指纹不改写。暂不搬迁依赖NumPy/OpenCV的实验与视觉构建器到Windows运行包。

### 知识、案例与反馈原型（2026-12-08）

`wangchuan_research`独立于采集队列。knowledge负责来源文档、待审摘录、审核历史、内容幂等快照和最多8条检索；sources只通过显式注入的SourceAdapter读取，一次最多32篇，不内置平台HTTP/下载绕行。嘉期UID1742446719已按用户确认登记，蝴蝶君_/3734为禁用候选，小红书为关键词入口；没有适配时保留tool_unavailable。当前原文段落提取是规则提案，不是已完成视频理解。

cases导入全量match-records，区分来源修订和事实修订，保留未知、人工胜负及来源；仅声明导入者提供的已审字段，不重跑原图判卷。ReplayStore.put_case_report只接受case:命名空间的人审报告，以独立analysis.sqlite3桥接既有AnalysisService，避免被帧候选组装覆盖。研究报告不核验或打包原图，也不把来源顺序候选声明为采集逐手。

workspace统一案例/知识/分析/反馈及独立持久任务。GUI的后台job执行所有工作区I/O，采集和报告刷新不调用模型；模型期间不持SQLite锁。providers提供明确的离线事实检查，以及单次、超时30秒、最大1800输出token的Chat Completions兼容适配。远程HTTPS、本机HTTP显式配置，拒绝自动重定向和超大响应，错误不写响应正文/密钥，不自动重试；当前密钥只在内存使用。任务重启标为interrupted，不自动重发付费请求；同请求成功结果幂等复用。没有真实Key时只验证本机模拟服务，不声称远程模型质量通过。

feedback只提出一轮数据质量/复盘流程假设，冻结案例和知识输入，缺少分组或历史系统建议时对应指标保持unmeasured；评估后需单独激活，支持回滚。流程版本进入上下文哈希，知识变化后旧假设不生效，引用和版本校验仍不证明战术判断正确。个人卡池、实时BP、自动规则冲突检测及真正的平台订阅仍为后续范围。

原生窗口新增知识与分析、反馈实验，旧五页保留，legacy不构造研究库。研究ZIP仅包含去掉玩家显示字段的上下文、当前分析、评分、流程/评估摘要及哈希，不带原始对局、备注、图片或完整数据库，也不用于Mac v1采集包导入。研究SQLite与来源文字需要另行归档，不在4GiB正式PNG预算内。

### 工具、测试与资源的目录边界

`tools`根目录只保留5个薄入口：启动采集器、准备环境、基础库、Mac恢复、发布审计。批处理命令在`tools/offline`，实验驱动在`tools/experiments`，HTML模板与判卷状态/迁移JS在`tools/review`。测试全部移到`tests`的collector/environment/catalog/offline/js分组，`backend/tests`继续由pytest发现；JS公共夹具在`tests/js/helpers`，导入夹具不再执行另一套测试。每个移动后的Python入口自带项目根路径，不依赖调用时的工作目录。

`wangchuan_offline.page_models`承载特征、训练、推理和评估数学内核，生成器与实验驱动共同调用，正式流水线不再导入实验CLI。该包显式依赖NumPy，采集运行时不导入；采集器CLI回归同时断言未加载numpy/cv2。测试仍覆盖版本迁移和旧导出兼容，但r968/711等一次性固定批次断言已移除，真实数据校验走显式verify入口。导入HTML仅作数据，测试只执行仓库内脚本。

目录移动不改变旧冻结包、人审原文或其哈希算法；之后新建冻结产物的源指纹会包含移动后的路径与共享内核，因此与旧目录下生成的指纹不同，需要单独命名的输出目录，不覆盖旧结果。Windows EXE入口仍是tools/run_collector.py。

## 并发与运行约束

主服务单进程运行，写操作通过进程内统一入口串行提交短事务；SQLite 启用外键、WAL 和 busy timeout。当前候选计算由请求同步触发，持久记录任务和失败状态，并用超时租约允许中断重试；尚未实现独立后台工作进程。持续采集使用独立线程与可中断等待，不等待识图／OCR；ADB 指令有超时和输出上限。采集器持有数据目录的操作系统锁，防止两个服务同时接管；异常退出后旧会话标为 interrupted，不自动恢复取图。未来重计算应移出请求和采集链路。

文件先校验、临时写入并原子落位，再提交数据库引用。数据库提交失败可能留下未引用文件；清理前必须核对引用，不能删有效证据。在线迁移／备份使用一致性副本及关联文件清单，不能只复制运行中的主 .db 而忽略 WAL。

服务仅监听回环地址，校验 Host、浏览器 Origin 和写请求会话令牌；普通网页不直接执行 ADB。采集接口仅接已发现的本机实例 ID 和受约束选项，不接受任意路径、shell／ADB 命令或游戏点击；ADB 路径由本机发现或启动环境配置。

环境由 [start.py](../start.py) 自动准备并复用。源码迁移携带锁文件与 runtime-data；目标机器重建本机 .venv，不跨系统复制虚拟环境或 node_modules。Windows 上若没有 Node.js 22/24，start.py 会把官方 Node.js 22 解压到项目 .node，不改系统安装。数据路径由 [local_paths.py](../backend/src/wangchuan/local_paths.py) 定义，可通过 WANGCHUAN_DATA_DIR 覆盖。

## 现有 Mac 主站与 Windows 采集端（兼容路径）

本节描述已实现的轻量采集路径。新Windows工作台将在本机持有自己采集对局的业务记录、修订和媒体；Mac保留自己的汇总库，通过版本化记录/证据协议导入，不共享或同步SQLite文件。当前Mac主库并未拥有正式Match表，不能因新设计而宣称数据已迁移。旧采集器的Mac ACK回收策略不能直接套用到本地复盘：传输确认不等于允许删除本机报告仍引用的证据。

演示、功能开发和分析留在 Mac，Windows 在正常游玩 MuMu 时运行独立采集器；Mac 无需常开才能完成取图。独立入口为 start_collector.py／start-collector-windows.cmd，最小依赖为 Pillow 和 platformdirs。Windows可执行产物通过GitHub Actions构建，源码不携带运行环境或个人数据库。原 Windows 同机ZIP属于旧的过渡分发，不作为跨机入口。

| 位置 | 职责 | 本地数据 |
| --- | --- | --- |
| Mac 主站 | 网页、名士库、素材、判卷、识图／OCR、人审事实与分析 | Mac业务主库、原图和人审结果 |
| Windows 客户端 | MuMu本机ADB、页面提示、关键帧和本地候选报告、可选回传 | 自己的队列/报告库与媒体；不是Mac数据库副本，尚非完整自动事实库 |
| 可选网络层 | 局域网直连；异地时可增加私有组网 | 只传已保存的截图与版本化清单，独立于取图循环 |

```mermaid
flowchart LR
    MuMu[Windows MuMu] --> Collector[本机采集器]
    Collector --> Spool[本地耐久缓存与待传队列]
    Spool -->|在线补传| Receive[Mac 专用接收入口]
    Spool -->|离线数据包| Import[Mac 数据包导入]
    Receive --> Validate[校验与幂等接收]
    Import --> Validate
    Validate --> Store[Mac 原图与主库]
    Store --> Analyze[识图 分组复核 分析 演示]
```

自包含数据包导出／导入和局域网自动上传复用接收契约，均已实现。包只含 manifest.json 与 images/<sha256>.png，不合并 Windows 数据库。Mac通过 --receiver-host 另启8766接收端口，主站8765保持回环；网页管理一次性配对码、设备撤销和离线包导入。接收线程与主站共享同一 Database 写锁。远端会话 receiving／received 不属于本机采集ACTIVE，避免停止本机采集时误操作远端任务。

每台采集器有稳定 collector_id，会话和观察分别使用独立 ID；图片 SHA-256 用于文件去重，collector_id＋session_id＋frame_id 用于观察幂等。同图出现在另一局仍保留来源。记录主机时间、会话内单调时间偏移与递增序号，按来源序号处理补传，不以到达 Mac 的时间重排对局；实际游戏时间未知则留空。采集分组仅作提示，Mac 可在完整时间线到齐后重算并复核。

Windows 先落盘再入上传队列。Mac 仅在原图与元数据耐久保存、哈希／格式／尺寸／版本校验成功后确认接收；断网、休眠和 Mac 服务重启不阻塞 Windows 取图。网络恢复后重试未确认观察，重复请求不增业务记录。缓存达到预算时先按从旧到新释放 Mac 已确认帧的本机副本，仍不足才明确停止；不删除尚未确认的数据。该释放默认开启，用户可在采集器界面关闭，关闭后达到预算即停止。

主服务的回环监听、Host／Origin 检查与本机会话令牌继续只用于同机网页。独立接收app仅开放/v1/pair、/v1/frames、/v1/sessions/finish，没有主站/api/session。配对码为六位数字，5分钟有效且只用一次；同一来源失败5次后暂拒15分钟，长期设备凭据仅存哈希且可撤销；Windows不复用浏览器会话令牌。客户端只连接局域网／私有组网地址，HTTP用于可信私网，TLS保持默认验证，不跟随重定向。ADB只在Windows本机运行。

Windows EXE构建流程为 .github/workflows/windows-collector.yml，main更新或手动触发产生Artifact，v*标签产生Release；尚未在本会话实际运行GitHub构建，不把工作流存在当作EXE已产出。源码启动自动复用本机.venv；打包后携带运行时，无需用户安装Python／Node。日常在Mac开发，Windows实测；需Windows本地开发时同步源码和锁文件，不复制Mac环境。GitHub只发布源码和构建配置，原图、个人数据库、队列凭据与缓存均排除。

个人采集阶段不需要常驻云服务器。若只是两台机器不在同一网络，可先用私有组网；若 Mac 离线时仍要求随时上传或需要多人共享，再考虑云接收／对象存储中转。云端网页仍无法直接读取 Windows 本机 MuMu，Windows 采集器依然必需。SQLite 不放在共享盘上供两台机器共同写入，不用网盘同步运行中的主库代替接收协议。

## 后续采集与推荐的设计边界

目标是关键截图优先：BP 完成图、结算／战绩行，加按需身份与 Ban 图；开场行动条可选。采集以变化帧＋保底记录为基础。Windows 采集器使用 Pillow 固定 UI 锚点 NCC 提示 BP／对决／战斗，未命中时回退旧条带模板，大厅／好友仍用旧模板；内置参考仅适用 16:9，并支持本机覆盖校准，不增加模型推理依赖。战斗页与大厅／好友闲置降到约每分钟一张，战斗中途短暂的技能特写与飘字遮挡经暂存确认后丢弃，对决页每段保留最佳一张并作为 Mac 归组的锚点。

BP 继续保存常规变化帧，另以会话唯一磁盘暂存位覆盖最新 BP 观察；切至其他已知页、连续两次 unknown 或停止／崩溃恢复时转正，先于后续帧取得连续上传序号。BP 期间约每秒观察。该机制保住的是最后一次识别到的 BP，不确认十人完成；结算页仍缺本局样本，短暂页面仍可能漏采或被分到相邻组。每次观察另存本机低清时间线和锚点分数，用于核对被略过的画面；阶段调参仍需连续观察和关联结算证据。Mac 页面分类未切换到 NCC。手机导入与 MuMu 截图复用 evidence 内容寻址文件；采集观察、候选组与正式对局分开。短录屏可用于校准和疑难补证，日常不要求持续录像。

页面观察、图片保存、OCR 和云模型调用分别控制。阶段变化先保存少量候选原图，无法判断时提示并允许补拍；稳定预选不等于已锁定。识别失败、取图失败和对局关联不确定分别表达，没有捕获的画面不能假定有视频可恢复。

推荐应以当时可见局面、个人可上场配置快照、已审核机制／规则及有限对手观察为输入。本地排序保证核心功能不依赖云端长推理，云端仅作可选异步整理。输出条件、风险与证据；“学习”首先是积累可检索经验，不默认训练模型权重。

当前优先验证 Windows MuMu 采集的真实耗时、2—3 小时稳定性及候选归组质量，形成多局连续证据；初次按 5—10 分钟小段校准，不能把模拟时间线当作实机长跑。随后并行推进 [角色视觉素材归档与查询](character-visual-roles.md) 与百科候选适配：素材新增／复用／冲突先预览，幂等提交且默认不加入参考；不得盲目用覆盖不足的同域图库替代百科。再扩展 OCR、对局／结果确认、战报及实时规则。实时端到端 p95≤2 秒是设计目标，离线单图耗时不能证明它已达成。

持久化和统计口径见 [数据契约](data-contracts.md)，已经验证的经验见 [识别与评估经验](recognition-lessons.md)。
