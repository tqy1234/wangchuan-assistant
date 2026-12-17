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
