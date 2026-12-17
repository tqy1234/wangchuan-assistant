"""Optional S3 transport. No credentials, network access or SDK at import time."""
from contextlib import closing
import hashlib
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory

from . import archive as local


_BLOCK = ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")
_PRIVATE = re.compile(
    r"api[_ -]?key|access[_ -]?key|secret|password|token|authorization|bearer |private[_ -]?key|"
    r"file://|(?:^|[\s\"'=])(?:/[\w.]|[a-z]:[\\/]|\\\\|~/)|sk-[a-z0-9_-]{10,}", re.I)


_BUDGET = re.compile(r'"max_output_tokens"\s*:\s*[0-9]+(?=\s*[,}])')
_CROP = re.compile(r'("reference_crop_url"\s*:\s*")/(?=api/annotations/[A-Za-z0-9_-]+/slots/[A-Za-z0-9_-]+/crop")')


def _sensitive(value):
    # Remove only the known numeric budget field and the leading slash of a local
    # application route. IDs and all other values still undergo credential checks.
    return _PRIVATE.search(_CROP.sub(r'\1', _BUDGET.sub('', value)))


def _preflight(archive_id, manifest):
    # Account pairing tables were emptied during snapshot. Fail closed for blobs,
    # unexpected credentials and machine-local references in populated rows.
    for item in manifest["databases"]:
        with local._open(archive_id.parent / "objects" / item["sha256"], frozen=True) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                if not re.fullmatch("[a-zA-Z0-9_]+", name):
                    raise ValueError("未知表名，拒绝上传")
                rows = db.execute(f'SELECT * FROM "{name}"')
                columns = " ".join(col[0] for col in rows.description)
                for row in rows:
                    if _PRIVATE.search(columns) or any(isinstance(value, bytes) or
                            isinstance(value, str) and _sensitive(value) for value in row):
                        raise ValueError("数据库含敏感字段、路径或不可审核内容，拒绝上传")
    if _PRIVATE.search(archive_id.read_text(encoding="utf-8")):
        raise ValueError("清单含敏感信息，拒绝上传")


class PrivateBucket:
    """Inject a trusted, TLS-verifying S3 client. No implicit uploads."""

    def __init__(self, client, bucket):
        if not client.meta.endpoint_url.startswith("https://") or not re.fullmatch("[a-z0-9.-]{3,63}", bucket):
            raise ValueError("需要 HTTPS 私有桶")
        self.client = client
        self.bucket = bucket

    def _private(self):
        settings = self.client.get_public_access_block(Bucket=self.bucket)["PublicAccessBlockConfiguration"]
        if not all(settings.get(k) is True for k in _BLOCK):
            raise ValueError("需启用全部公共访问阻止设置")

    def _get(self, key):
        return closing(self.client.get_object(Bucket=self.bucket, Key="wangchuan/v1/" + key)["Body"])

    def _matches(self, key, sha):
        try:
            with self._get(key) as body:
                digest = hashlib.sha256()
                while chunk := body.read(1024 * 1024):
                    digest.update(chunk)
                return digest.hexdigest() == sha
        except self.client.exceptions.NoSuchKey:
            return False

    def _send(self, path, key, sha):
        if self._matches(key, sha):
            return False
        with path.open("rb") as stream:
            self.client.put_object(Bucket=self.bucket, Key="wangchuan/v1/" + key,
                                   Body=stream, ServerSideEncryption="AES256")
        if not self._matches(key, sha):
            raise ValueError("远端对象读回校验失败")
        return True

    def upload(self, archive_id: Path, *, approved_sha256: str):
        if archive_id.stem != approved_sha256:
            raise ValueError("未授权该清单")
        receipt = local.verify(archive_id)
        manifest = local._read(archive_id)
        _preflight(archive_id, manifest)
        self._private()
        count = 0
        for sha in dict.fromkeys(i["sha256"] for i in manifest["databases"] + manifest["media"]):
            key = "objects/" + sha
            count += self._send(archive_id.parent / key, key, sha)
        self._send(archive_id, archive_id.name, approved_sha256)
        return dict(receipt, target=self.bucket, uploaded_objects=count, uploaded=True,
                    verified_at=local.datetime.now(local.timezone.utc).isoformat())

    def restore(self, manifest_sha256: str, empty_dir: Path):
        if not re.fullmatch("[a-f0-9]{64}", manifest_sha256):
            raise ValueError("清单 SHA 无效")
        self._private()
        with TemporaryDirectory() as tmp:
            archive_id = Path(tmp) / (manifest_sha256 + ".json")
            with self._get(archive_id.name) as body, archive_id.open("xb") as out:
                shutil.copyfileobj(body, out)
            manifest = local._read(archive_id)
            (Path(tmp) / "objects").mkdir()
            for sha in dict.fromkeys(i["sha256"] for i in manifest["databases"] + manifest["media"]):
                key = "objects/" + sha
                with self._get(key) as body, (Path(tmp) / key).open("xb") as out:
                    shutil.copyfileobj(body, out)
            return dict(local.restore(archive_id, empty_dir), target=self.bucket)
