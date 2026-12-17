# 数据、证据与判卷契约

本文记录业务含义和不可破坏的约束。已实现字段与 HTTP 细节以模型、迁移和服务的 http://127.0.0.1:8765/docs 为准；不要把设计提案中的实体当作已发布 API。

## 主库、文件与来源

SQLite 是唯一结构化主库，源码项目默认使用 runtime-data/assistant.db。原始字节、裁剪和来源文档保存在文件系统，数据库保存相对路径、SHA-256、尺寸和出处。文件哈希表示内容相同，不等于同一对局；相同文件可有多个导入批次或来源引用。

```text
runtime-data/
  assistant.db
  evidence/                    原图
  annotations/                 原始标注 JSON
  assets/wiki/                 百科图片，按哈希分目录
  assets/bp-crops/              标注与工作台实验裁剪
  assets/sources/               不可变来源原文
  features/wiki_sift_v1/        数字特征 NPZ 与索引元数据
  grading-batches/              冻结预测及其裁剪
  grading-analysis/            从实际判卷重算的分析与归档提案
  reports/human-grading/       可再生成的离线判卷网页
  wiki-vector-reports/         原始预测、评估与开销记录
  capture/page-profiles.json   当前页面模板配置，校准原图在 assets/capture-pages/
  capture/sessions/<id>/       会话清单与 groups/group-0001/ 原图套图
  backups/                     一致性副本
```

samples/ 是原始样本输入目录，放入图片不会自动形成数据库证据或人物事实。文件引用必须解析在数据目录内，不按客户端提交的任意路径读取。文件名、声明 MIME、最高相似分或客户端 checks.ready 都不能代替服务校验。

来源保留本地稳定名士 ID 与站点 ID／URL 的映射，站点 ID 不冒充官方游戏 ID。当前已审计来源是 [忘川百科](https://wcbk.top/) 的公开索引、详情、图片清单、九世灵与灵器数据；来源可读不表示账号 API、数值正确、全游戏完整或版本适用。原始出处保存在 catalog_sources，具体固定快照与哈希由 [catalog_snapshots.py](../backend/src/wangchuan/catalog_snapshots.py) 管理。

技能等级／星级、单位、条件、发布时间和抓取时间分别保留；未知不补造。建议配装和战术观点不直接成为机制事实。个人实际配置需要单独采集并保存历史快照，识别人物不能自动填星级、敏捷或对手卡池。拥有某卡也不等于玩家愿意上场。

## 已实现的记录层

| 记录 | 权威用途 |
| --- | --- |
| characters、character_source_mappings、catalog_sources | 身份与来源映射 |
| character_details、character_skills、catalog_items、visual_assets | 版本化百科原文及来源图片；不自动成为已审核规则 |
| evidence、import_batches、import_items | 原图与导入关系；去重不增加独立样本 |
| annotations、annotation_slots | 不可变标注版本、逐槽身份、原图坐标、备注与裁剪 |
| jobs、recognition_runs | 候选实验输入、状态、失败原因和原始候选 |
| recognition_reviews | 追加人工结论；与原始预测分开，不覆盖旧版本 |
| capture_sessions、capture_groups、capture_frames | 0004：采集生命周期、待核对组和每次保存观察；复用 evidence，不自动成为 Match 或人物标签 |

确认同一素材归属与启用识别参考是不同操作。[统一视觉素材目录](character-visual-roles.md) 仍是提案，当前不能把新判卷或未经确认候选直接写成已启用素材。

## 持续采集与候选套图

采集 session 是一次开始到停止的取图任务，不能当成一局。每条 capture_frame 记录原始 PNG 的 evidence_id／哈希、主机收到截图的 captured_at、发起请求的 capture_requested_at、页面候选／模板版本、归组建议和保存原因；game_time 为空。重复文件复用 evidence，但保底观察仍有独立 frame ID，不增加独立对局或独立识别样本数。

会话状态为 running、reconnecting、stopping、stopped、interrupted、failed 或 limit_reached。停止请求返回 stopping 不表示线程已停；界面需等终态。服务重启不自动继续采集，上次活动任务标 interrupted。ADB 失败记录缺失时间段，恢复后另起候选组；时间邻近不能弥补断连期间丢失的画面。

page_type 为 bp／versus／result／history／battle／unknown。页面分数是静态区域模板相似性，不是正确概率；BP 页不代表十人已锁定，更不证明完整逐手 BP。按页面顺序建议新组，所有组 status=needs_review；BP＋对阵＋结算只可标 candidate_set，仍不确认同局、身份或胜负。history 可能显示多局，因此不替代本局结果确认。边界附近画面可能在前一组，核对时应结合整段时间线。

SQLite 是采集状态主库。停止时导出 manifest.json 及各组 group.json，网页清单下载包含全量记录，详情仅含最近 200 张。组目录 PNG 优先以硬链接复用 evidence，在不支持的文件系统上复制同一原始字节；不可修改任一原图副本，哈希异常会拒绝读取。单独分享某组时保留该组 PNG 和 group.json；恢复整个工作区应携带数据库、evidence 和 capture 目录。清单中的路径以数据根目录为基准，组内 PNG 可按 bundle_relative_path 的文件名定位。

stored_bytes 是保守的截图预算用量，按保存记录累计原图字节及必要的组内复制字节；重复引用仍计入，不等同操作系统实占空间。达到预算／时长或预留磁盘空间不足时停止，不清理旧证据。观察间隔、保存间隔、页面变化留图、保底记录与识图调用次数分别衡量；模板无法分类时仍保存变化图，短于观察间隔的页面可能漏采。

已实现接口为 POST /api/capture/discover、POST /api/capture/profiles、GET／POST /api/capture/sessions、GET /api/capture/sessions/{id}、POST .../{id}/stop、GET .../{id}/frames/{frame_id}/image 和 GET .../{id}/manifest。写请求复用本地会话令牌与来源检查；无任意 shell、文件路径、远程主机或游戏操作接口。

## 独立采集器同步（0005）

Windows采集器使用独立 queue.sqlite3 和 images/，不是Mac业务库副本。collector_id 首次创建后持久化；每个会话、保存观察使用独立UUID和递增sequence。原始PNG先落盘，再以SQLite事务加入待传队列；接收确认前不自动删图。客户端配置文件含可撤销设备凭据，只在本机用户数据目录，不进入ZIP、日志或Git。

采集器新增 `anchor_ncc_v1`：BP 分类栏、对决大字、战斗右上按钮的量化灰度锚点先做归一化相关，未命中时回退原条带模板。NCC 分数范围为 -1..1，不是概率；锚点仅用于 16:9，相对宽高比容差 8%。`page-profiles.json` 仍是 `collector_pages_v1`，新增 `anchors_version` 和 `anchors` 数组，每项包含 `page_type` 和 -127..127 整数 `signature`，每类至多保存两张校准参考；旧文件缺该字段时按空数组加载。文件损坏时停用所有页面提示，继续普通变化帧保存。时间线索引新增 `anchor_scores` 映射，上传 v1 元数据不增加字段，BP 使用已有的 `page_hint=bp`。

BP 过程不降频：常规变化帧正常入队，最新未入队 BP 观察替换会话唯一的 `held` 暂存位。常规策略选中当前 BP 时直接转正该暂存观察，避免同一次观察重复保存。其他已知页、连续两次 unknown、停止或崩溃恢复触发转正；若第一次 unknown 已需常规入队，先转正旧 BP 以维持来源顺序。它与对决最佳帧、战斗离场候选互斥复用同一暂存位，切换类型前转正旧候选。BP 提示只确认页面候选，最后一次 BP 观察不等于十人选满或锁定。

大厅／好友、未命中锚点的战斗／对决继续使用本机校准条带模板与内置 16:9 原型（固定 UI 条带，不含整图）。本机已校准项优先于内置原型；校准时若画面明显匹配其他场景族则拒绝写入以防错绑。战斗页与大厅／好友同族闲置确认后均降到约每分钟一张，上传协议中的 page_hint 对本地大厅／好友帧仍填 unknown 以保持v1兼容。处于已确认战斗期时，首次达到变化阈值的 unknown 帧先写入暂存位 held：若在连续3次非战斗观察前重新识别到战斗页，判定为技能特写或飘字遮挡并调用 drop_held 丢弃；若连续达到3次非战斗、切到其他已知页面或停止采集，则转正入队以保住短暂结算画面。对决页每段只保留相似度最高的一张：先写入暂存位 held（已落盘、未入队、未分配sequence），页面结束、会话停止或崩溃恢复时转正并取得下一个sequence，因此sequence仍连续且与拍摄顺序一致。本地PNG预算不足时，按从旧到新释放Mac已确认帧的本机副本（frames.released=1），未确认帧不删；含已释放帧的会话不能再导出ZIP。该释放默认开启，可在采集器界面关闭（queue.sqlite3 的 settings 表，键 release_acked，缺省视为开启）；关闭后不释放任何帧，预算不足即停止采集，切换对正在进行的采集立即生效。正在导出ZIP的会话在导出结束前不参与释放，此时若无其他可释放的帧则停止采集而不破坏导出。释放先提交released=1再删除文件；启动恢复时对已确认帧对账：标记已释放而文件仍在的补删，文件已不在而未标记的补记released=1，未确认帧即使缺图也保持待传、不记为已释放。timeline/<会话>/ 保存每次观察的320×180 JPEG与index.jsonl（页面提示、分数、变化量、处理结果），独立预算默认512MiB，超出时删除最旧的其他会话；它只供本机核对与调参，不入队、不上传、不进入ZIP。

Mac新增 collector_devices、collector_pairings、collector_sessions、collector_frames，复用 evidence、capture_sessions／groups／frames。配对码是保留前导零的六位数字字符串，5分钟有效且仅用一次；同一来源失败5次后暂拒15分钟；长期凭据只存哈希。网络接收app与本机网页分开，POST /v1/pair 使用一次性code，POST /v1/frames和/v1/sessions/finish 使用设备Bearer凭据。本机/api/collectors管理配对、撤销、接收状态和离线导入，写操作沿用本地会话保护。

帧metadata严格包含 kind=wangchuan-capture-frame、schema_version=1、collector_id、session_id、frame_id、sequence、session_started_at、captured_at、elapsed_ms、image_sha256、page_hint。UUID、带时区时间、序号、PNG格式／像素／20MiB及实际SHA服务端重查；page_hint为采集器本机模板的提示（可为unknown／bp／versus／battle／result／history，不保证每类均已标定），不确认页面或人物。观察幂等键为采集器＋会话＋帧UUID，来源序号另有唯一约束；相同键改变元数据返回409。只有原图与元数据耐久保存后才返回stored=true、frame_id和image_sha256，客户端三项均匹配才确认。

finish须确认1..N帧无缺项及结束时间有效；Mac按来源sequence整理候选组，状态为receiving／received，与本机采集ACTIVE分开。归组时服务器页面候选为unknown的帧改用page_hint；除连续两张BP的开局规则外，战斗／结算／战绩之后出现的单张对决页也开启新组，两者之间未识别的帧按elapsed_ms就近归入前后组。各组仍为needs_review，结算页或下一局BP可能被分到相邻组。received只表示声明的素材已收齐，不表示对局完整或结果已确认。Windows异常中断会话不自动发送finish；可导出现存素材。网络到达时间不能替代原始拍摄顺序。

离线ZIP为 manifest.json（kind=wangchuan-capture-bundle、schema_version=1、采集器／会话／起止时间、expected_frames、frames）与 images/<sha256>.png。无数据库、凭据或任意路径。导入逐张校验／提交，异常保留已接收部分，可重试；同网络回传共享幂等键。上限20000帧、单图20MiB、manifest16MiB、解压总量8GiB；拒绝重复路径、链接、加密及额外内容。实现定义见 [collector_protocol.py](../backend/src/wangchuan/collector_protocol.py)。

## BP 图像与时间语义

坐标基于原图，原点左上，整数 xyxy，右下边界不包含。保留原图尺寸与版本；不能直接使用聊天缩放预览坐标。页面类型、每侧屏幕槽位、我方侧、名士 ID 与各自第几选分别保存。

当前已确认五选五 BP 完成页：屏幕左侧从左到右对应第 5→1 选，右侧对应第 1→5 选。屏幕左侧不恒等于我方。规则只用于适用玩法／页面，不能套到对决卡面、战绩头像或战斗站位；全局交替步骤和当时公开信息仍需独立证据。

阵容、各自顺序、Ban、全局步骤、可见时序五个维度各标 complete／partial／unknown。完整阵容与各自顺序不等于 full_bp。历史战斗回放不含 BP，不能补造逐手时间线；行动条顺序也不能反推精确敏捷。

实际对局时间、拍摄时间、采集／导入时间分开。相对时间、转发后的文件时间不充当精确开局时间。对手同名、同头像或同阵容可能出现多次，跨页面关联优先用可见对局 ID，再结合时间、区服和阵容；含糊时保留候选，不按文件排列强行合并。

## 人工标注与工作台复核

标注导入必须核对原图哈希／尺寸／大小、十槽唯一性、坐标、ID／姓名、选序与侧别映射。draft 不能冒充已确认；未知身份留空并说明原因。source_only／source_mapped、候选与 human_confirmed 的状态不能混用。

同一标注原文重复提交返回原记录；同图修改标注生成新修订，复用证据。人物图像外观按注记保留，不从“照影”自动补具体主题名称。candidate_character_id 和人工确认的 character_id 分开，旧预测不被人工修改覆盖。

工作台按 expected_revision 检查并发修改，冲突返回 409；追加复核后再次修改需要重新检查裁剪。十槽全部复核后才可导出标准标注，新归档默认不启用生产模板。当前有效接口覆盖图片／目录、annotations、recognition/runs、逐槽 reviews 和 annotation 导出；尚无完整 Match、结果关联或实时推荐接口。

## 离线判卷格式与统计

离线网页与工作台是两条不同存储路径。网页仅在本页内存保存判卷，用户必须导出进度 JSON；重新打开后导入同批文件续判，不会自动写库。判卷页面位于 [运行产物目录](../runtime-data/reports/human-grading/grading.html)，由 [生成器](../tools/offline/build_grading_page.py) 生成。

判卷文件 kind=wiki-vector-grading、schema_version=1，包含 batch_id、prediction_fingerprint、source_fingerprints、judgments、drafts、history 和 revision。导入必须与冻结批次及原图指纹匹配；统计由逐题记录重算，不信任导出文件中的可编辑汇总。

| 人工结果 | 计分与素材处理 |
| --- | --- |
| correct | 人明确接受第一候选；需裁剪可判，可作为身份归档提案 |
| wrong | 首候选错误；有正确 ID 才能算 Top3 真值覆盖和提出角色归属 |
| unknown | 人无法确定，保留原因，不当作机器正确或错误 |
| bad_crop | 定位或可见性问题，保留原因，不归档成角色素材 |

首候选一致率分母只有 correct＋wrong；Top3 分母只有其中明确给出正确 ID 的记录；unknown 与 bad_crop 单列。几何通过、未判、重复题目均不能自动算对。修改已判内容后重新待判，保留历史；过期、异批或矛盾导入应拒绝并保留当前进度。

分析分别报告页面、区域类型、清晰度及 cohort。cohort 区分新上传、旧未标注、旧标注回归与近重复；这些只是探索性分组，不是已确认对局 ID。人数、素材数、区域数与独立对局数分别统计。

当前源码是格式的可执行定义：[标注校验](../backend/src/wangchuan/annotation_types.py)、[判卷引擎](../tools/review/grading_state.js)、[分析工具](../tools/review/analyze_grading_results.cjs)。参考启用与入库演进见 [视觉素材设计](character-visual-roles.md)。

## Windows候选局人工结果（2026-12-13）

持久报告JSON仍为local-session-report/schema 1，replay.sqlite3的内部schema升级为2并追加human_result_events、human_result_actions。重建投影不能覆盖人工事件；更新结果推进相应record/report修订及内容SHA。人工来源字段为result.value=win/loss/null、status=human_reported（有胜负）或unknown、origin=human_reported、manual_input=true、source=null。未点击保留原unknown且没有人工记录；点击仍未知会留下清除动作。人报结果与结果截图可用性独立，page_coverage.result及result_page_missing不会被补录伪造或清除。

source_fingerprint绑定session_id、record_key、分组规则及有序来源帧ID/序号/SHA/采集时间/页面提示；不绑定本地文件路径、释放状态或会话终态。相关证据改变或候选消失会追加invalidated事件并要求重核；来源后来恢复也不自动复用旧人工输入。无关下一局或停止采集不撤销已填结果。记录actor为local_browser_user或source_rebuild，不把它当已核实的玩家身份。

POST /<random-capability>/api/manual-outcome只接受严格JSON对象：session_id、record_key、source_fingerprint、report_revision、report_sha256、record_revision、record_sha256、outcome、action_id。outcome仅win/loss/unknown，action_id为32位十六进制；请求最多4096字节、读取超时3秒，精确Host与同源Origin检查。动作ID重复且请求相同则返回当前报告且不追加历史；冲突/过期返回409，页面必须刷新。此接口不访问取图控制、不调用模型，不接受自由SQL/文件路径。导出HTML没有写接口或能力令牌；report.json/analysis-context.json保留人工结果且旧分析版本失效。

当前PNG-only采集v1与自动回传不携带上述人工事件。Windows本地复盘新增“导出记录JSON（无图）”，输出与报告ZIP里的report.json同一格式；两者均可由研究工作台导入，不是Mac v1原图采集包。导入核对report SHA，按稳定远端会话与candidate键幂等回收，collector_id可选（兼容旧报告且拒绝已知身份被替换或移除），保留frame ID/SHA，不采信外部路径、图可用状态或自动阵容。人报来源明确且没有失效标记的胜负按来源声明导入，不认为已被图证确认。旧修订、同修订分叉、含已收录候选突然消失的重分组报告拒绝，等待显式归并功能。未来结构化记录同步须另定版本，以collector_id/remote_session_id/remote_frame_id映射跨机ID，修订、来源指纹及幂等回执独立于图片上传。不得把整个SQLite作为网络同步单元。

## 媒体派生预览

在线报告的图片链接指向原PNG，img预览使用640×360以内JPEG。JPEG在reports/previews中按本地来源stat与预览版本生成可重建键，缓存JPEG预算64MiB、解码串行；预览缓存键不是证据SHA，推理/审核引用仍以原图或明确的裁剪SHA为准。淘汰不触碰images、待传数据或报告保留标记。报告ZIP仍打包原PNG，不把派生JPEG替换成v1证据。正式PNG预算、诊断预算、缩略缓存、DB/WAL和导出空间分别计数，不能把任一预算当成整个进程内存或总磁盘上限。

### M1首段：已实现的图像提案与本地审核（2026-12-16）

在研究页选案例、配置素材根（Mac runtime-data、解压报告的media父目录或采集器数据目录）。只从当前案例绑定的对决帧解析单张PNG，逐SHA核对，媒体当前未就绪不冒充已验证。显式点击读图并配置支持图像的兼容模型，才发送单张十卡拼图；只裁两侧卡面，不发送完整原图、原路径或结果。模型返回两侧物理槽位及可见名/null，保留原图SHA、像素框、缩放版式、拼图SHA和模型请求上下文；这是尚未审核的提案，不代表确认事实。未配置模型/缺图明确降级；人审仍可手工输入。

研究库按独立来源基线和本地人审事件推导当前案例。保存人工字段须匹配当前本地修订；同来源的无关更新保留本地审核，双方对同字段冲突则退到待复核，来源帧指纹变化不重新套旧审核。物理槽名可空，本地手填没有经过确认的规范ID或帧证明就保持空ID/空证明；模型提案另有区域出处，不能代替人工确认。修订推进现有报告/分析版本，旧分析不作当前结果。只覆盖对决名单、我方侧、模式与胜负；不补Ban、锁定手数、对手身份或边界。无云接口、自动同步或归档删除行为。

## 下一阶段：结构化记录与BP决策契约（设计，按上节核对局部实现）

本节不扩展现有v1帧接口、local-session-report/schema 1或当前只接受post_match_review的分析校验器。对象职责和M1—M3验收以architecture“历史驱动BP智能体”为准，以下规定新契约必须满足的可执行检查。

结构化记录包须有独立kind/schema、来源collector_id/remote_session_id/record_key、单调修订、内容指纹、字段来源与素材SHA清单。重复同修订同内容幂等，同修订分叉和旧修订拒绝；缺图可登记为缺失后补，不造可用证据。导入的人报结果保留来源声明，与本机审核和图证状态分开。SHA只证明内容一致性，不证明来源身份或游戏事实正确；不因为外部JSON自称confirmed就确认全部字段。

FactProposal要求逐字段原值、规范ID候选或null、来源frame/crop SHA、原始像素坐标/尺寸及缩放映射、observed_at、提取器/提示词/模型声明版本、候选/未知/冲突状态。没有采到事件时只记首次观察时间和不确定区间，不写精确锁定时刻。MatchSnapshot将终态、逐手事件、身份/侧别、模式、结果、缺项分别冻结；用户改一个字段生成修订，不覆盖原图和旧提案。

DraftObservation由服务端/受控用例生成，包含match_id、perspective、mode/rules_profile_version、当前phase/actor、visibility_cutoff与可见事件、roster_snapshot_id及完整性标记、knowledge_snapshot、policy_version、legal_action_ids、executable_action_ids和未知项。规则合法集合与己方已确认可执行子集分开；可用性未确认的合法角色只能作为条件备选，不能混进确定可执行推荐。针对bp_advice另建purpose专属白名单；model不得改写合法集合或自报规则已通过。只确认常用池时，未列角色属于可用性未知，不当成已确认未拥有；对手隐藏卡池不虚构。

visibility_input_sha只对允许的可见输入、相应配置/知识/策略版本与合法动作清单计算。目标局未来结果、终态、赛后摘要及同局派生检索材料不得进入输入、工具返回或缓存键；完整report修订另放本地lineage。回归需证明：仅改变这些未来字段，BP输入清单及visibility_input_sha不变；改变当时可见字段则生成新快照。测试检验输入隔离，不要求随机性模型两次自然语言输出逐字一致。

AdviceOutput必须绑定DraftObservation SHA和版本，返回合法action_id的少量有序候选、依据引用、明确条件/假设/未知与建议有效期。未在已知规则中验证的动作不标为可执行；偏好排序不是胜率。缺关键阶段/侧别时返回needs_input或静态比较，超时/失败明确，不将旧局面输出当当前结果。格式/引用检查通过不等于战术正确。

AdviceEpisode分别保存输入冻结指纹、request/run/模型/提示词版本、输出摘要和引用、生成/到达/展示时间、实际行动来源、是否明确采纳/原因，以及后来追加的结果和评价。相同选择不等于采纳，未展示不等于已生效；后补结果不改输入。无历史建议、未观测替代行动结果时对应字段为missing/unmeasured，LLM情境分析标为simulation/hypothesis，不写真实对局标签。

CandidatePolicy与KnowledgeClaim分开：保留变更diff、适用条件、支持/反例、源快照与模型版本、冻结评估输入及状态draft/evaluating/rejected/approved/active。无来源的新想法只能进入待验证草案；模型自评或多Agent一致不能将其升级为事实/已测收益。当前仅有流程模板，游戏策略草案接口是后续实现，不通过改旧JSON标签伪装完成。

模型工具按上下文ID授权，只开放受限证据读取/裁剪、已审知识检索、合法动作枚举及草案提交；禁止任意文件/SQL/凭据读取、原始战绩写入、策略自行激活或游戏控制。任务并发、图像/输出大小、时限、费用和轮数由程序控制，调用不持SQLite锁；请求成功幂等，重启不自动重发付费任务。
