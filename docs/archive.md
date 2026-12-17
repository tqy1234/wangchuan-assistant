# Mac 归档与恢复演练

先结束采集、接收和研究任务，关闭写入这些库的程序。各库分别用 SQLite backup 读取已提交的 WAL，跨库一致性依赖整个操作期间暂停写入。程序拒绝运行中的会话或任务。归档与恢复目录使用专用、私有、空间足够的本地目录。快照和照片在本地为明文。

在仓库根目录用项目 Python 3.11–3.13 执行。将 DATA 指向含 assistant.db 和 evidence 的目录，将 WORK 指向含五个研究库的目录。只归档主库和原图时省略两处 --research 参数。

```sh
export PYTHONPATH=backend/src
DATA=/path/to/runtime-data
WORK=/path/to/research
TARGET=/path/to/private-backup
python -m wangchuan_research.archive plan --data "$DATA" --research "$WORK" --target "$TARGET"
python -m wangchuan_research.archive archive --paused --data "$DATA" --research "$WORK" --target "$TARGET"
# 从成功回执复制 archive_id，另行保管 manifest_sha256
ID="$TARGET/<清单SHA256>.json"
python -m wangchuan_research.archive verify "$ID"
python -m wangchuan_research.archive restore "$ID" /path/to/new-empty-directory
```

- 预览列出数据库、全部 evidence 索引原图、帧映射、未覆盖范围、缺失或损坏的原图、目标可用空间及新增对象字节。另留清单和临时快照空间。缺图时先修复源文件。目标不放在源目录内。
- 研究目录包括 analysis、cases、feedback、jobs、knowledge 和已有的 versions.sqlite3。整库保留修订历史、归属和时间线。核对案例修订与反馈、归属的关联。外部素材、裁图、缓存、Windows 未回传结果及单独报告中的媒体不在范围内。演示资料请与个人研究库分开存放。
- 本地记录、备注、图像仍可能含隐私。只清除副本中的设备授权、配对记录和研究媒体目录提示。恢复后主库在恢复目录，研究库在其 research 子目录。重新配对设备、指定工作台媒体目录并打开目标会话和案例检查。原数据不会自动删除。
- 对象按 SHA-256 去重，清单最后发布。同一目标重跑时只补缺失或损坏对象。成功回执的 verified_objects 表示读回校验数量，只有 restore 成功才有 restored=true。失败返回非零退出码和 failed，磁盘中断留下的部分恢复目录请保留检查，重试另选空目录。清单 SHA 应与独立保存的回执比对。

## 可选私有 S3

默认不联网。测试用内存桶和合成 SQLite，运行 `PYTHONPATH=backend/src python -m pytest -q backend/tests/test_archive.py`。未用云账户实测。真实上传需要另行确认数据范围、桶、账号权限和费用，尤其是读回流量。适配器检查四项 S3 Block Public Access，要求 HTTPS，并对写入指定 SSE-S3。仅使用可信、开启 TLS 证书校验的客户端。桶权限限 GetBucketPublicAccessBlock、前缀 wangchuan/v1/ 的 GetObject 与 PutObject，另需按前缀限制的 ListBucket 以区分不存在和拒绝访问。无需删除权限。

以下 Python 调用仅供获授权后的独立环境使用，boto3 由该环境提供，采集器无需安装。先人工审核整个快照和原图，无法确认内容安全时停止。自动检查能拦截常见凭据字段、绝对路径及二进制数据，不能识别截图或任意文本里的所有隐私。只使用已审核的清单 SHA。

```python
from pathlib import Path
import boto3
from wangchuan_research.archive_s3 import PrivateBucket

bucket = PrivateBucket(boto3.client("s3"), "your-private-bucket")
approved = "<独立核对过的清单SHA256>"
receipt = bucket.upload(Path("/path/to/private-backup") / (approved + ".json"),
                        approved_sha256=approved)
print(receipt)
print(bucket.restore(approved, Path("/path/to/another-empty-directory")))
```

上传每个对象前后会读取远端字节校验 SHA，已有正确对象跳过。断网、权限错误或读回不符会抛出异常，排除故障后使用同一清单重试。远端恢复需要临时空间容纳整份下载。单个对象使用一次 PutObject，超出服务限制时停止。

## 腾讯云 COS 合成演练

在仓库根目录运行以下命令。默认仅在临时目录生成一份合成 SQLite 主库和一张 2×2 PNG，归档并恢复到新目录，退出时清理临时文件。不读取云配置，不接受真实资料路径。离线成功时 `mode=offline` 且 `uploaded=false`。

```sh
export PYTHONPATH=backend/src
python -m wangchuan_research.archive_cos
python -m pytest -q backend/tests/test_archive_cos.py
```

已用模拟客户端和官方 Python SDK 1.9.47 配合模拟响应离线验证。未安装可选 SDK 时跳过 SDK 接口测试。**尚未在真实桶验证权限、费用或恢复**。操作前确认目标、地域和预算，使用专用私有桶。程序不会创建桶、修改桶配置或删除云端对象。重跑会跳过正确的对象，补写缺失或损坏的合成对象。请求、存储和下载可能产生费用。开启版本控制的桶还可能保留旧版本。

获授权后，在独立环境安装 `cos-python-sdk-v5==1.9.47`。用本机密钥管理工具注入环境变量 `COS_BUCKET`（含 APPID 后缀）、`COS_REGION`、`COS_SECRET_ID`、`COS_SECRET_KEY`。使用临时凭证时同时提供 `COS_TOKEN`。不要把密钥写入命令行、仓库或日志。按下列顺序分别运行。

```sh
# 联网只读预检，只检查桶 ACL 和桶策略
python -m wangchuan_research.archive_cos --preflight
# 获准写入合成对象后运行
python -m wangchuan_research.archive_cos --cloud-synthetic
```

- 预检需要 `cos:GetBucketACL` 和 `cos:GetBucketPolicy`。只接受所有者独占的私有 ACL。桶策略仅接受明确的 404 `NoSuchBucketPolicy` 或可解析且只包含拒绝规则的受支持格式。授权不明、公开、策略含允许规则或读取失败时停止。预检无法审计账号全部 CAM 权限，也不能证明对象读写已获授权。参见腾讯云 [访问控制](https://cloud.tencent.com/document/product/436/44355)和[存储桶策略](https://cloud.tencent.com/document/product/436/85935)。
- 完整演练还需仅对 `wangchuan/synthetic/v1/*` 授予 `cos:GetObjectACL`、`cos:GetObject`、`cos:PutObject` 及随写入指定私有 ACL 所需的 `cos:PutObjectACL`。限定前缀供该演练独占。程序只将明确的 404 `NoSuchKey` 视为对象缺失。拒绝访问时先排查权限，勿开放公共访问。
- 使用带证书校验的 HTTPS。每次写入要求私有 ACL 和 SSE-COS AES256，检查写入与读取响应的加密头、对象授权和实际字节 SHA-256。数据库和图像均通过后才提交清单。随后复查桶权限，另行下载清单和对象，核对哈希、数据库完整性及帧映射，并恢复到新空目录。
- 云端回执中 `written` 统计本次确认写入的次数（含清单），`verified_objects` 不含清单。只有 `uploaded=true`、`readback=true`、`restored=true` 且 `failed=[]` 才表示完整通过。失败返回非零退出码，按 `failed` 提示的阶段排查，可能已有部分合成对象写入。真实资料上传仍需另行确认。
