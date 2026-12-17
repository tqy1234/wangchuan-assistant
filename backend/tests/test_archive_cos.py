"""Synthetic COS rehearsal, no cloud account or network required."""
from io import BytesIO
import json
import sys
from types import SimpleNamespace

import pytest

from wangchuan_research import archive_cos


def test_default_rehearsal_restores_local_synthetic_data_only(capsys, monkeypatch):
    monkeypatch.setenv("COS_SECRET_KEY", "local-canary")
    assert archive_cos.main([]) == 0
    output = capsys.readouterr()
    assert "local-canary" not in output.out + output.err
    result = json.loads(output.out)
    assert result["mode"] == "offline" and result["uploaded"] is False
    assert result["restored"] and result["verified_objects"] == 2
    assert len(result["manifest_sha256"]) == 64


def test_cos_preflight_requires_private_grants_and_verifiable_policy(capsys, cos):
    assert archive_cos.main(["--preflight"]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["private"] and not receipt["uploaded"] and not receipt["restored"]
    cos.acl["AccessControlList"]["Grant"].append({
        "Grantee": {"Type": "Group", "URI": "http://cam.qcloud.com/groups/global/AllUsers"},
        "Permission": "WRITE",
    })
    assert archive_cos.main(["--preflight"]) == 1
    cos.acl = owner_acl()
    for policy in ({"Policy": '{"Statement":[{"Effect":"Allow","Principal":"*"}]}'},
                   {}, {"Policy": "null"}, {"Policy": '{"Statement":[]}'}, PermissionError("canary")):
        cos.policy = policy
        assert archive_cos.main(["--preflight"]) == 1
    output = capsys.readouterr()
    assert "canary" not in output.out + output.err
    assert not cos.objects


OWNER = "qcs::cam::uin/100000000001:uin/100000000001"


def owner_acl():
    grant = {"Grantee": {"Type": "CanonicalUser", "ID": OWNER}, "Permission": "FULL_CONTROL"}
    return {"CannedACL": "private", "Owner": {"ID": OWNER}, "AccessControlList": {"Grant": [grant]}}


class ServiceError(Exception):
    def get_status_code(self):
        return 404

    def get_error_code(self):
        return self.args[0]


class FakeCOS:
    fault = None

    def get_object_acl(self, *, Bucket, Key):
        if Key not in self.objects:
            raise ServiceError("NoSuchKey")
        if self.fault == "public":
            return dict(owner_acl(), CannedACL="public-read")
        return owner_acl()

    def get_object(self, *, Bucket, Key):
        data = self.objects[Key]
        if self.fault == "corrupt" or (self.fault == "restore" and Key.endswith(".json") and self.manifest_read):
            data = data[:-1] + b"!"
        if Key.endswith(".json"):
            self.manifest_read = True
        response = {"Body": SimpleNamespace(get_raw_stream=lambda: BytesIO(data))}
        if self.fault != "unencrypted":
            response["X-Cos-Server-Side-Encryption"] = "AES256"
        return response

    def put_object(self, *, Bucket, Key, Body, ACL, ServerSideEncryption):
        assert Key.startswith("wangchuan/synthetic/v1/")
        assert ACL == "private" and ServerSideEncryption == "AES256"
        if self.fault == "interrupted" and self.objects:
            raise ConnectionError("canary")
        self.objects[Key] = Body
        return {"x-cos-server-side-encryption": "AES256"}

    def __init__(self):
        self.acl = owner_acl()
        self.policy = {"Policy": json.dumps({"Statement": [
            {"Effect": "Deny", "Principal": "*", "Action": "cos:DeleteObject", "Resource": "*"}
        ]})}
        self.objects = {}
        self.manifest_read = False

    def get_bucket_acl(self, *, Bucket):
        return self.acl

    def get_bucket_policy(self, *, Bucket):
        if isinstance(self.policy, Exception):
            raise self.policy
        return self.policy


@pytest.fixture
def cos(monkeypatch):
    client = FakeCOS()

    def connect(config):
        assert config["Scheme"] == "https" and config["VerifySSL"] is True
        assert config["AllowRedirects"] is False
        return client

    sdk = SimpleNamespace(CosConfig=dict, CosS3Client=connect, CosServiceError=ServiceError)
    monkeypatch.setitem(sys.modules, "qcloud_cos", sdk)
    for key, value in dict(COS_BUCKET="test-1250000000", COS_REGION="ap-beijing",
                           COS_SECRET_ID="canary", COS_SECRET_KEY="canary").items():
        monkeypatch.setenv(key, value)
    return client


def test_cloud_synthetic_resumes_then_restores_without_new_puts(cos, capsys):
    cos.fault = "interrupted"
    assert archive_cos.main(["--cloud-synthetic"]) == 1
    assert len(cos.objects) == 1 and "canary" not in capsys.readouterr().out
    cos.fault = None
    assert archive_cos.main(["--cloud-synthetic"]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["uploaded"] and receipt["restored"] and receipt["verified_objects"] == 2
    assert receipt["written"] == 2 and len(cos.objects) == 3
    assert list(cos.objects)[-1].endswith(receipt["manifest_sha256"] + ".json")
    assert archive_cos.main(["--cloud-synthetic"]) == 0
    assert json.loads(capsys.readouterr().out)["written"] == 0


@pytest.mark.parametrize("fault", ["public", "unencrypted", "corrupt", "restore"])
def test_unsafe_or_damaged_object_never_reports_restore(cos, capsys, fault):
    cos.fault = fault
    assert archive_cos.main(["--cloud-synthetic"]) == 1
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["failed"] and not receipt["restored"]
    assert receipt["uploaded"] == (fault == "restore")
    if fault != "restore":
        assert not any(key.endswith(".json") for key in cos.objects)


@pytest.mark.parametrize("policy", [
    ServiceError("NoSuchBucket"), ServiceError("AccessDenied"),
    {"Policy": '{"Statement":[{"Effect":"Deny","effect":"Allow"}]}'},
    {"Policy": '{"Statement":[{"Effect":"Deny"}]}'},
    {"Policy": '{"Statement":[{"Effect":"Allow","Effect":"Deny",'
               '"Principal":"*","Action":"cos:DeleteObject","Resource":"*"}]}'},
    {"Policy": '{"Statement":[],"Statement":[{"Effect":"Deny",'
               '"Principal":"*","Action":"cos:DeleteObject","Resource":"*"}]}'},
    *[{"Policy": json.dumps({"Statement": [
        {"Effect": "Deny", "Principal": "*", "Action": "cos:DeleteObject", "Resource": "*",
         field: value}]})}
      for field in ("Principal", "Action", "Resource")
      for value in (True, ["*", 7], {"unknown": "*"}, "invalid")],
])
def test_unverified_policy_never_allows_writes(cos, policy):
    cos.policy = policy
    assert archive_cos.main(["--cloud-synthetic"]) == 1
    assert not cos.objects


def test_official_sdk_contract_without_network(monkeypatch, capsys):
    sdk = pytest.importorskip("qcloud_cos")
    objects = {}
    acl = f"""<AccessControlPolicy><Owner><ID>{OWNER}</ID></Owner>
        <AccessControlList><Grant><Grantee xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
        xsi:type="CanonicalUser"><ID>{OWNER}</ID></Grantee><Permission>FULL_CONTROL</Permission>
        </Grant></AccessControlList></AccessControlPolicy>"""

    def respond(self, method, url, headers, params=None, data=None, **kwargs):
        assert url.startswith("https://test-1250000000.cos.ap-beijing.myqcloud.com/")
        if params == {"policy": ""}:
            raise sdk.CosServiceError("GET", {"code": "NoSuchBucketPolicy"}, 404)
        if params == {"acl": ""}:
            if not url.endswith("/") and url not in objects:
                raise sdk.CosServiceError("GET", {"code": "NoSuchKey"}, 404)
            return SimpleNamespace(content=acl.encode(), headers={})
        if method == "PUT":
            assert headers["x-cos-server-side-encryption"] == "AES256"
            assert headers["x-cos-acl"] == "private"
            objects[url] = data
        body = objects[url]
        return SimpleNamespace(raw=BytesIO(body), headers={
            "Content-Length": str(len(body)), "x-cos-server-side-encryption": "AES256"})

    monkeypatch.setattr(sdk.CosS3Client, "send_request", respond)
    for key, value in dict(COS_BUCKET="test-1250000000", COS_REGION="ap-beijing",
                           COS_SECRET_ID="canary", COS_SECRET_KEY="canary").items():
        monkeypatch.setenv(key, value)
    assert archive_cos.main(["--cloud-synthetic"]) == 0
    assert json.loads(capsys.readouterr().out)["restored"] and len(objects) == 3
