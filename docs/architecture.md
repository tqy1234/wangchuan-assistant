# 系统架构

个人向、新区五选五 BP 助手。采用 Mac 保留主站、开发和演示，Windows＋MuMu 承担独立采集。跨机配对、接收、队列补传与离线导入已实现，真实 Windows MuMu／跨机网络和 Windows EXE 构建仍待验收；原同机服务与采集模式继续兼容。核心链路是证据留存、候选识别、人工确认，再逐步扩展战报、对手记忆和实时建议。六选五、自动对战、全机制模拟器与未经校准的胜率预测不在当前范围。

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
| OCR、对局／结果确认、战报与实时推荐 | 尚未完成 |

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
| grading_regions、grading_batch、tools/grading_* | 本批页面几何、冻结候选、离线人工判卷及统计 |
| [analyze_grading_results.cjs](../tools/analyze_grading_results.cjs) | 复核导出文件，重算指标，输出待确认素材方案，不直接改库 |
| capture_adb、capture_pages、capture、capture_api、CaptureWorkbench | 本机受控取图、页面模板候选、后台采集、持久观察、候选归组与网页控制 |

API／页面适配器调用应用用例，业务状态与文件处理保持分离。可选 OpenCV 代码只在视觉实验入口加载，正常网页服务不因这些实验强制加载大索引或神经网络。

## 并发与运行约束

主服务单进程运行，写操作通过进程内统一入口串行提交短事务；SQLite 启用外键、WAL 和 busy timeout。当前候选计算由请求同步触发，持久记录任务和失败状态，并用超时租约允许中断重试；尚未实现独立后台工作进程。持续采集使用独立线程与可中断等待，不等待识图／OCR；ADB 指令有超时和输出上限。采集器持有数据目录的操作系统锁，防止两个服务同时接管；异常退出后旧会话标为 interrupted，不自动恢复取图。未来重计算应移出请求和采集链路。

文件先校验、临时写入并原子落位，再提交数据库引用。数据库提交失败可能留下未引用文件；清理前必须核对引用，不能删有效证据。在线迁移／备份使用一致性副本及关联文件清单，不能只复制运行中的主 .db 而忽略 WAL。

服务仅监听回环地址，校验 Host、浏览器 Origin 和写请求会话令牌；普通网页不直接执行 ADB。采集接口仅接已发现的本机实例 ID 和受约束选项，不接受任意路径、shell／ADB 命令或游戏点击；ADB 路径由本机发现或启动环境配置。

环境由 [start.py](../start.py) 自动准备并复用。源码迁移携带锁文件与 runtime-data；目标机器重建本机 .venv，不跨系统复制虚拟环境或 node_modules。Windows 上若没有 Node.js 22/24，start.py 会把官方 Node.js 22 解压到项目 .node，不改系统安装。数据路径由 [local_paths.py](../backend/src/wangchuan/local_paths.py) 定义，可通过 WANGCHUAN_DATA_DIR 覆盖。

## Mac 主站与 Windows 采集端

演示、功能开发和分析留在 Mac，Windows 在正常游玩 MuMu 时运行独立采集器；Mac 无需常开才能完成取图。独立入口为 start_collector.py／start-collector-windows.cmd，最小依赖为 Pillow 和 platformdirs。Windows可执行产物通过GitHub Actions构建，源码不携带运行环境或个人数据库。原 Windows 同机ZIP属于旧的过渡分发，不作为跨机入口。

| 位置 | 职责 | 本地数据 |
| --- | --- | --- |
| Mac 主站 | 网页、名士库、素材、判卷、识图／OCR、对局确认与分析 | 唯一业务主库、原图和分析结果 |
| Windows 采集器 | MuMu 本机 ADB、取图、变化去重、时间／序号、本地待传队列；页面分类在Mac完成 | 耐久截图缓存与本地采集索引；不是名士／判卷主库副本 |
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
