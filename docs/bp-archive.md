# C5 · 私有 BP 图片只读核验

适用于已安装本项目后端的 Windows 或 Mac。独立运行，不接管 Mac 拉取服务，不随采集器启动，不触发上传、删除或权限修改。以现有上传器封存的一份 BP 片段清单为单位。离线未上传的原件继续留在原目录。

## 使用

使用独立、可信、仅本人可读写的本地目录，每个身份一个目录，同一目录串行操作。仅在已有上海私有桶只读身份的进程运行。沿用 COS_BUCKET、COS_REGION（ap-shanghai）、COS_SECRET_ID、COS_SECRET_KEY 和可选 COS_SESSION_TOKEN。只需列出授权范围内的清单并读取清单和对应图片。上传身份缺少读权限时停止，不要扩大上传身份权限。不要通过命令行传密钥。没有合适授权时只跑合成测试。

以下示例中的 KEY 表示 sync 输出的一条完整清单键，包含采集器和会话 UUID。目录应在项目和原件目录之外。

```sh
python -m wangchuan.bp_archive --directory ~/bp-index sync
python -m wangchuan.bp_archive --directory ~/bp-index inspect KEY
python -m wangchuan.bp_archive --directory ~/bp-index fetch KEY 1 | ffplay -autoexit -i -
python -m wangchuan.bp_archive --directory ~/bp-index verify KEY
python -m wangchuan.bp_archive --directory ~/bp-index restore-check KEY
```

- sync 只读取清单，校验身份、帧数和顺序。同键内容变化时停止，保留旧索引。远端清单消失不会移除历史索引。
- inspect 读取本地清单、帧记录、图片引用和上一次核验回执。v1 清单未提供图片长度，整段核验前 size 为空、状态为 pending。
- fetch 按从 1 开始的帧号取图并验证摘要和 PNG 解码。示例需要支持二进制管道的 shell 及可选 ffplay。Python 接口 Archive.fetch 返回 PNG 字节。缓存按 SHA 去重，默认有效 1 小时，按写入先后淘汰，图片总量上限 128 MiB。每次打开索引或访问缓存清理过期行，SQLite 可复用空页，数据库文件大小还包括索引和空页。
- verify 绕过缓存重新下载清单和每张不同的图片。全部通过 SHA-256、大小限制和解码检查才写入本机回执。记录来源、清单摘要、每图字节数及核验时间（Unix 秒）。
- restore-check 需要已有回执，再次独立读回整段，逐图写入临时文件并重读，核对摘要、字节数和解码。全部成功才记录恢复时间。两次操作均产生下载流量，各约为该片段去重后图片总大小加清单大小。任一步核验中断或失败后保留全部原件，排查网络、权限、对象缺失及摘要冲突，再从 verify 重试。

## 回执边界

本地回执只表明可信核验进程在指定时间读到了内容。没有跨设备签名，不证明当前云端仍可用，也不授权释放原件。恢复检查覆盖图片读回，不覆盖云端误删后的灾备恢复。后续如需跨端使用，应由独立只读核验方签名，采集端使用预置公钥校验来源、清单与本地摘要、完整图表和时效，并验证独立备份可恢复。另行评估误删、访问隔离、下载与备份费用，检查本地共享引用并取得明确授权。本工具没有原件释放功能。

在仓库根目录执行离线合成测试 `python -m pytest backend/tests/test_bp_archive.py`。无需实际 COS 账号。
