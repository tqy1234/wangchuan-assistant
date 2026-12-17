"""Synthetic-only COS rehearsal. No SDK, credentials or network needed by default."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from PIL import Image

from wangchuan.offline_schema import ensure_schema
from . import archive as local


def _sample(root):
    data = root / "synthetic"
    (data / "evidence").mkdir(parents=True)
    picture = data / "evidence/sample.png"
    Image.new("RGB", (2, 2), "blue").save(picture)
    png = picture.read_bytes()
    with closing(sqlite3.connect(data / "assistant.db")) as db:
        ensure_schema(db)
        db.execute("INSERT INTO capture_sessions VALUES ('s','finished','synthetic','t','t','{}')")
        db.execute("INSERT INTO capture_groups VALUES ('g','s',1,'{}')")
        db.execute("INSERT INTO evidence VALUES ('e',?,'evidence/sample.png',2,2,?,'image/png','t')",
                   (sha256(png).hexdigest(), len(png)))
        db.execute("INSERT INTO capture_frames VALUES ('f','s','g','e',1,'t','{}')")
        db.commit()
    return local.archive(local.plan_archive(local.Scope(data)), root / "backup")


def _owner(acl):
    owner = acl["Owner"]["ID"]
    grants = acl["AccessControlList"]["Grant"]
    if (acl["CannedACL"] != "private" or not re.fullmatch(r"qcs::cam::uin/([0-9]+):uin/\1", owner)
            or not isinstance(grants, list) or len(grants) != 1):
        raise ValueError("需要所有者独占的私有 ACL")
    grantee = grants[0]["Grantee"]
    if (grants[0]["Permission"] != "FULL_CONTROL" or grantee["Type"] != "CanonicalUser"
            or grantee["ID"] != owner or set(grantee) - {"ID", "Type", "DisplayName"}):
        raise ValueError("存在额外授权")
    return owner


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("桶策略有重复字段")
    return result


def _identifiers(value, pattern):
    items = value if isinstance(value, list) else [value]
    return bool(items) and all(isinstance(item, str) and (item == "*" or re.fullmatch(pattern, item))
                               for item in items)


def _deny_only(rule):
    # Accept only the policy subset understood by this synthetic rehearsal.
    required = {"Effect", "Principal", "Action", "Resource"}
    if (not isinstance(rule, dict) or not required <= set(rule) <= required | {"Condition", "Sid"}
            or rule["Effect"] != "Deny" or not isinstance(rule.get("Sid", ""), str)
            or ("Condition" in rule and not (isinstance(rule["Condition"], dict) and rule["Condition"]))):
        return False
    principal = rule["Principal"]
    if isinstance(principal, dict) and set(principal) == {"qcs"}:
        principal = principal["qcs"]
    return (_identifiers(principal, r"qcs::cam::uin/[0-9]+:uin/[0-9]+")
            and _identifiers(rule["Action"], r"(?:name/)?cos:[A-Za-z*][A-Za-z0-9*]*")
            and _identifiers(rule["Resource"], r"qcs::cos:[a-z0-9*-]+:(?:uid/[0-9]+)?:[^\s]+"))


class _Cos:
    def __init__(self):
        import qcloud_cos as sdk

        self.bucket = os.environ["COS_BUCKET"]
        region = os.environ["COS_REGION"]
        if (not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,49}-[0-9]{5,15}", self.bucket)
                or not re.fullmatch(r"[a-z]{2}-[a-z0-9-]{2,30}", region)
                or not os.environ["COS_SECRET_ID"].strip() or not os.environ["COS_SECRET_KEY"].strip()):
            raise ValueError("COS 配置无效")
        config = sdk.CosConfig(Region=region, SecretId=os.environ["COS_SECRET_ID"],
                               SecretKey=os.environ["COS_SECRET_KEY"], Token=os.getenv("COS_TOKEN"),
                               Scheme="https", VerifySSL=True, AllowRedirects=False, Timeout=10)
        self.client = sdk.CosS3Client(config)

    def preflight(self):
        from qcloud_cos import CosServiceError

        self.owner = _owner(self.client.get_bucket_acl(Bucket=self.bucket))
        try:
            result = self.client.get_bucket_policy(Bucket=self.bucket)
        except CosServiceError as exc:
            if exc.get_status_code() == 404 and exc.get_error_code() == "NoSuchBucketPolicy":
                return
            raise
        policy = json.loads(result["Policy"], object_pairs_hook=_unique_fields)
        statements = policy["Statement"]
        if (set(policy) - {"Version", "Statement"} or not isinstance(statements, list)
                or not statements):
            raise ValueError("桶策略格式未知")
        if not all(_deny_only(rule) for rule in statements):
            raise ValueError("无法确认桶策略仅含拒绝规则")

    def read(self, key, size, *, missing_ok=False):
        from qcloud_cos import CosServiceError

        target = dict(Bucket=self.bucket, Key="wangchuan/synthetic/v1/" + key)
        try:
            acl = self.client.get_object_acl(**target)
        except CosServiceError as exc:
            if missing_ok and exc.get_status_code() == 404 and exc.get_error_code() == "NoSuchKey":
                return None
            raise
        if _owner(acl) != self.owner:
            raise ValueError("对象所有者与桶不一致")
        response = self.client.get_object(**target)
        with closing(response["Body"].get_raw_stream()) as stream:
            _encrypted(response)
            return stream.read(size + 1)

    def put(self, key, data):
        response = self.client.put_object(Bucket=self.bucket, Key="wangchuan/synthetic/v1/" + key,
                                          Body=data, ACL="private", ServerSideEncryption="AES256")
        _encrypted(response)


def _encrypted(headers):
    if [v for k, v in headers.items() if k.lower() == "x-cos-server-side-encryption"] != ["AES256"]:
        raise ValueError("未确认 SSE-COS")


def _roundtrip(cos, root, result):
    aid = _sample(root)
    local.verify(aid)
    result.update(manifest_sha256=aid.stem, written=0, readback=False, verified_objects=0)
    manifest = json.loads(aid.read_bytes())
    hashes = {row["sha256"] for row in manifest["databases"] + manifest["media"]}
    files = [aid.parent / "objects" / digest for digest in sorted(hashes)] + [aid]
    result["failed"] = ["upload_readback"]
    for path in files:
        key = path.relative_to(aid.parent).as_posix()
        data = path.read_bytes()
        current = cos.read(key, len(data), missing_ok=True)
        if current is None or sha256(current).hexdigest() != path.stem:
            cos.put(key, data)
            result["written"] += 1
            current = cos.read(key, len(data))
            if sha256(current).hexdigest() != path.stem:
                raise ValueError("读回 SHA-256 不符")
        if path != aid:
            result["verified_objects"] += 1
    result.update(uploaded=True, readback=True, encryption="AES256", failed=["restore"])
    cos.preflight()
    download = root / "download"
    (download / "objects").mkdir(parents=True)
    # Only download keys and lengths from our own generated sample.
    for path in reversed(files):
        key = path.relative_to(aid.parent).as_posix()
        (download / key).write_bytes(cos.read(key, path.stat().st_size))
    result.update(local.restore(download / aid.name, root / "restore"), target=cos.bucket)


def main(argv=None):
    parser = argparse.ArgumentParser(description="仅用合成数据演练归档与恢复，默认离线", allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--preflight", dest="mode", action="store_const", const="preflight",
                       help="联网只读检查 COS 桶 ACL 和策略")
    modes.add_argument("--cloud-synthetic", dest="mode", action="store_const", const="cloud-synthetic",
                       help="联网向已有私有桶写入合成对象、下载并恢复，会产生费用")
    mode = parser.parse_args(argv).mode or "offline"
    result = dict(mode=mode, uploaded=False, restored=False, failed=["local"])
    try:
        if mode == "offline":
            with TemporaryDirectory() as scratch:
                root = Path(scratch)
                result.update(local.restore(_sample(root), root / "restore"))
        else:
            # SDK errors and debug logs can contain signed request details.
            logger = logging.getLogger("qcloud_cos")
            logger.propagate = False
            if not logger.handlers:
                logger.addHandler(logging.NullHandler())
            result["failed"] = ["configuration"]
            cos = _Cos()
            result["failed"] = ["bucket_acl_policy"]
            cos.preflight()
            result.update(private=True, target=cos.bucket, failed=[])
            if mode == "cloud-synthetic":
                result["failed"] = ["sample"]
                with TemporaryDirectory() as scratch:
                    _roundtrip(cos, Path(scratch), result)
    except Exception:
        result.update(failed=result["failed"] or ["local"], restored=False)
    print(json.dumps(result))
    return int(bool(result["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
