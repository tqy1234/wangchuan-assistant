# 连续 BP 的私有同步

只发一局时，使用“历史与同步 → 导出 BP 采集包”，检查原图后私下传给接收人。Mac 主站的“Windows 接入 → 校验并导入采集包”可直接接收。请保留原 ZIP 内容，修改图片会导致校验失败。含有不想分享的画面时请重录。

## 先确认范围

“开启 BP 云同步”会上传当前 Windows 数据目录下**全部已结束的 BP 片段**，包括历史、重启后恢复的片段和之后结束的新片段。每段含模拟器整屏原始 PNG、采集器和会话标识、时间及顺序，可能含昵称、聊天等信息。Mac 拉取该桶同步前缀内所有设备的已发布片段。仅与受信任的人员共用专用桶。此功能与局域网配对、普通关键帧回传和模型服务各自独立。

## 两端准备

使用上海区域的私有 COS 桶，保持版本控制未启用，禁止公开读写。程序通过 HTTPS 访问，写入时指定私有权限、SSE-COS AES256 服务端加密和禁止覆盖。请由桶管理员核对权限和费用，避免授予删除、改桶配置或全桶读写权限。两端分别使用短期受限身份。

| 端 | 桶权限 | 对象权限，仅限 `bp-sync/v1/` |
| --- | --- | --- |
| Windows | `cos:GetBucketVersioning` | `cos:HeadObject`、`cos:PutObject` |
| Mac | `cos:GetBucket`，列举前缀限 `bp-sync/v1/manifests/` | `cos:GetObject` |

在各自机器用本机凭据管理器向启动进程注入下列环境变量。不要复用浏览器登录态，不要把密钥写进命令历史、永久环境变量、仓库、分发包或反馈。应用不自动续期，临时凭据过期后请更新并重新启动相应进程。

- `COS_BUCKET` 填完整桶名，包含末尾的 APPID，省略 URL 和路径。
- `COS_REGION` 固定填 `ap-shanghai`。
- `COS_SECRET_ID` 和 `COS_SECRET_KEY` 使用该端身份的密钥。
- `COS_SESSION_TOKEN` 使用临时凭据时必填，与同一次签发的密钥配套。

## Windows 发布

首次使用专用包时，先在“连续 BP · 历史片段”点击“登记用户与设备”，填写本机显示名和设备名。再点击“开启 BP 云同步”并确认历史上传范围。登记只保存本机用户和设备标识，不替代 COS 权限，也不会把密钥写进配置。

在已注入上述变量的 PowerShell 窗口，从解压目录运行 `.\WangchuanCollector.exe`。从资源管理器双击启动的程序不会继承该窗口的变量。进入“回传分析 → 连续 BP · 历史片段”，确认上传范围后点“开启 BP 云同步”并确认。录完一段点“结束 BP”，保持应用运行，观察发布状态。发布成功只表示云端已收到，Mac 还需单独拉取。

网络失败会退避重试，也可点“重试同步”。“暂停 BP 云同步”会请求后台任务停止，正在传输的对象可能完成。首次明确同意并成功校验配置后，程序会保存云同步启用状态，之后从 Start-Win-COS.cmd 启动会自动恢复后台同步。停止同步不会删除已上传对象或本地片段。

## Mac 自动入库

在同版本源码根目录先运行 `python3 start.py`，保持本机主站 `http://127.0.0.1:8765` 可用，无需开放公网端口或启动局域网接收入口。在另一个已注入 Mac 端凭据的终端，从同一项目根目录运行以下命令。若主站自定义了 `WANGCHUAN_DATA_DIR`，两边保持一致。

```sh
PYTHONPATH=backend/src .venv/bin/python -m wangchuan.bp_pull --watch
```

保持终端运行，按 Ctrl+C 停止。仅检查并导入一次时将 `--watch` 换为 `--once`。核对导入、跳过、失败计数和主站采集记录。导入的是原图与时间记录。成功导入后，Mac 研究工作台会自动出现对应的待分析片段。局界、版本、阵容、Ban、逐手和胜负仍需人工审核，审核完成前不会进入同版本推荐。

## 中断、容量和费用

- 目标间隔 200 毫秒，慢设备不保证每秒 5 张。间隔超过 600 毫秒可能漏掉操作。实机短测时记录片段时长、帧数、长间隔次数及实际漏掉的手数。
- Windows 默认在 `%LOCALAPPDATA%\WangchuanWorkbench\bp-clips` 保存，PNG 独立预算 4 GiB。导出 ZIP、普通关键帧、Mac 数据及缓存另占空间。容量不足时先核验备份和 Mac 导入结果，退出程序，将已备份的旧片段目录移出后重新打开。
- 同一片段的重复画面保留每次时间记录。同一桶中跨片段按 SHA-256 复用相同 PNG，全部图片确认后才发布清单。断线后以单张图片为单位恢复，未确认的图需重传。对象冲突时拒绝覆盖，请核对桶配置及文件完整性。
- Mac 在数据目录的 `bp-sync` 下缓存已校验图片和导入回执，成功导入后才记回执。请勿单独删除云端共享图片，多份清单可能引用同一张图。云端、本地及备份的保留和清理需各自管理。
- 慢上行会积压。举例，新增 300 MiB 图片以 10 Mbit/s 上传，单算数据传输约需 4 分 12 秒，实际还要加上请求和重试时间。存储、请求和下载流量可能计费。离线测试无法验证真实 COS 权限、联网速度和账单。

## 离线验收

在有 Tk 和采集器依赖的源码环境执行 `python -I tools/run_collector.py --smoke-clips`。冻结包可在 PowerShell 执行以下命令，退出码 0 表示通过。此项用合成画面录制、导出并发布到内存，不访问真实云、个人队列或 MuMu。构建信息中的 `offline_bp_clip_export` 对应此项。

```powershell
(Start-Process .\WangchuanCollector.exe -ArgumentList '--smoke-clips' -Wait -PassThru).ExitCode
```

源码下运行 `python -I tests/collector/test_bp_clips.py`、`python -I tests/collector/test_bp_cloud.py` 和 `python -I tests/collector/test_bp_clips_gui.py`，分别检查录制与恢复、模拟断网及去重、桌面操作。Mac 在已安装后端依赖的环境运行 `python -m pytest backend/tests/test_bp_pull.py -q`，用临时数据库验证导入。
