"""Minimal COS XML client. Uses the fixed Shanghai host and never follows redirects."""
import base64
import hashlib
import hmac
import http.client
import os
import re
import time
from urllib.parse import urlencode, quote
from xml.etree import ElementTree


PREFIX = "bp-sync/v1/"
MAX_IMAGE = 20 * 1024 * 1024
MAX_MANIFEST = 16 * 1024 * 1024
_UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
_KEY = re.compile(PREFIX + rf"(?:images/[a-f0-9]{{64}}\.png|manifests/{_UUID}/{_UUID}\.json)")


def _encode(fields):
    return urlencode(sorted(fields.items()), quote_via=quote)


def _sign(secret_id, secret_key, method, path, params, headers):
    # COS XML v5: the second HMAC uses the first digest's lowercase hex text.
    # https://cloud.tencent.com/document/product/436/7778
    now = int(time.time())
    window = f"{now - 60};{now + 300}"
    signing_key = hmac.new(secret_key.encode(), window.encode(), "sha1").hexdigest()
    request = f"{method.lower()}\n{path}\n{_encode(params)}\n{_encode(headers)}\n"
    message = f"sha1\n{window}\n{hashlib.sha1(request.encode()).hexdigest()}\n"
    signature = hmac.new(signing_key.encode(), message.encode(), "sha1").hexdigest()
    return (f"q-sign-algorithm=sha1&q-ak={secret_id}&q-sign-time={window}&q-key-time={window}"
            f"&q-header-list={';'.join(sorted(headers))}&q-url-param-list={';'.join(sorted(params))}"
            f"&q-signature={signature}")


class CosObjects:
    region = "ap-shanghai"

    @classmethod
    def from_env(cls):
        return cls(*(os.getenv("COS_" + key, "") for key in
                     ("BUCKET", "REGION", "SECRET_ID", "SECRET_KEY", "SESSION_TOKEN")))

    def __init__(self, bucket, region, secret_id, secret_key, token):
        if (region != self.region or not re.fullmatch("[a-z0-9][a-z0-9-]{0,49}-[0-9]{5,15}", bucket)
                or len(bucket) > 63 or not re.fullmatch("[A-Za-z0-9_-]+", secret_id)
                or not re.fullmatch("[!-~]+", secret_key) or not re.fullmatch("[!-~]*", token)):
            raise ValueError("请检查上海私有桶配置和 COS 环境凭据")
        self.bucket = bucket
        self._host = f"{bucket}.cos.{region}.myqcloud.com"
        self._id, self._secret, self._token = secret_id, secret_key, token
        self._verified_until = 0

    def _request(self, method, key="", *, limit=0, params=None, data=None, extra=None, allowed=(200,)):
        if key and not _KEY.fullmatch(key):
            raise ValueError("对象路径无效")
        path, params = "/" + key, params or {}
        headers = {"host": self._host, **(extra or {})}
        if self._token:
            headers["x-cos-security-token"] = self._token
        headers["Authorization"] = _sign(self._id, self._secret, method, path, params, headers)
        client = http.client.HTTPSConnection(self._host, timeout=10)
        try:
            url = path + ("?" + _encode(params) if params else "")
            client.request(method, url, body=data, headers=headers)
            response = client.getresponse()
            if response.status not in allowed:
                raise OSError(f"COS HTTP {response.status}")
            body = response.read(limit + 1) if method == "GET" else b""
            if len(body) > limit:
                raise ValueError("COS 响应超限")
            length = response.headers.get("Content-Length")
            if method == "GET" and length is not None and length != str(len(body)):
                raise ValueError("COS 响应长度不符")
            return response.status, response.headers, body
        except (http.client.HTTPException, TimeoutError, ConnectionError):
            raise OSError("COS 连接失败") from None
        finally:
            client.close()

    def get(self, key, limit):
        if not key or type(limit) is not int or not 0 < limit <= MAX_IMAGE:
            raise ValueError("对象名称或读取上限无效")
        body = self._request("GET", key, limit=limit)[2]
        if key.endswith(".png") and key != f"{PREFIX}images/{hashlib.sha256(body).hexdigest()}.png":
            raise ValueError("COS 截图校验失败")
        return body

    def _bucket_xml(self, params, tag):
        data = self._request("GET", params=params, limit=1024 * 1024)[2]
        if b"<!DOCTYPE" in data or b"<!ENTITY" in data or b"\x00" in data:
            raise ValueError("COS XML 声明无效")
        try:
            root = ElementTree.fromstring(data)
        except ElementTree.ParseError:
            raise ValueError("COS XML 无效") from None
        for node in root.iter():
            node.tag = node.tag.rsplit("}", 1)[-1]
        if root.tag != tag:
            raise ValueError("COS XML 结果类型错误")
        return root

    def list_keys(self, prefix):
        if not re.fullmatch(PREFIX + rf"(?:manifests/(?:{_UUID}/)?|images/)", prefix):
            raise ValueError("同步前缀无效")
        params = {"prefix": prefix, "max-keys": "500"}
        while True:
            root = self._bucket_xml(params, "ListBucketResult")
            for item in root.findall("Contents"):
                key = item.findtext("Key", "")
                if not key.startswith(prefix):
                    raise ValueError("COS 列表超出指定前缀")
                yield key
            more = root.findtext("IsTruncated")
            if more == "false":
                return
            marker = root.findtext("NextMarker", "")
            if more != "true" or not marker.startswith(prefix) or marker <= params.get("marker", ""):
                raise ValueError("COS 分页标记无效")
            params["marker"] = marker

    def _check_bucket(self):
        # COS ignores forbid-overwrite on versioned buckets. Check before writing.
        if time.monotonic() >= self._verified_until:
            root = self._bucket_xml({"versioning": ""}, "VersioningConfiguration")
            if root.findtext("Status") not in (None, "Suspended"):
                raise ValueError("启用版本控制的桶无法保证禁止覆盖")
            self._verified_until = time.monotonic() + 300

    def put_if_absent(self, key, data):
        if not _KEY.fullmatch(key) or not 0 < len(data) <= MAX_IMAGE:
            raise ValueError("对象路径或大小无效")
        sha = hashlib.sha256(data).hexdigest()
        if key.endswith(".png") and key != f"{PREFIX}images/{sha}.png":
            raise ValueError("对象摘要与路径不符")
        self._check_bucket()
        md5 = hashlib.md5(data, usedforsecurity=False)

        def matches(headers):
            if (headers.get("ETag", "").strip('"').lower() != md5.hexdigest()
                    or headers.get("Content-Length") != str(len(data))
                    or headers.get("x-cos-server-side-encryption") != "AES256"):
                raise ValueError("远端对象冲突或加密状态异常，拒绝覆盖")

        status, headers, _ = self._request("HEAD", key, allowed=(200, 404))
        if status == 200:
            matches(headers)
            return False
        extra = {"content-md5": base64.b64encode(md5.digest()).decode(),
                 "x-cos-forbid-overwrite": "true", "x-cos-acl": "private",
                 "x-cos-server-side-encryption": "AES256"}
        status, headers, _ = self._request("PUT", key, data=data, extra=extra, allowed=(200, 409))
        if status == 409:
            matches(self._request("HEAD", key)[1])
            return False
        if (headers.get("ETag", "").strip('"').lower() != md5.hexdigest()
                or headers.get("x-cos-server-side-encryption") != "AES256"):
            raise ValueError("COS 上传校验失败")
        return True
