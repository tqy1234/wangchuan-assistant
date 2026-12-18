"""Offline tests at the BP object, upload and desktop worker boundaries."""
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))
from wangchuan_collector import bp_cloud


def png(color):
    data = io.BytesIO()
    Image.new("RGB", (32, 18), color).save(data, "PNG")
    return data.getvalue()


def clip(root, *pictures):
    session, device = str(uuid4()), str(uuid4())
    folder = root / session
    (folder / "images").mkdir(parents=True)
    start = "2026-12-18T01:00:00+00:00"
    frames = []
    for seq, picture in enumerate(pictures, 1):
        sha = hashlib.sha256(picture).hexdigest()
        (folder / "images" / (sha + ".png")).write_bytes(picture)
        frames.append(dict(kind="wangchuan-capture-frame", schema_version=1, collector_id=device,
                           session_id=session, frame_id=str(uuid4()), sequence=seq, session_started_at=start,
                           captured_at=start, elapsed_ms=seq, image_sha256=sha, page_hint="bp"))
    manifest = dict(kind="wangchuan-capture-bundle", schema_version=1, collector_id=device,
                    session_id=session, session_started_at=start, session_ended_at=start,
                    frames=frames, expected_frames=len(frames))
    path = folder / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


class MemoryObjects:
    region = "ap-shanghai"

    def __init__(self, bucket="one"):
        self.bucket = bucket
        self.data = {}
        self.requests = []
        self.fail_on = None

    def put_if_absent(self, key, data):
        self.requests.append(key)
        if len(self.requests) == self.fail_on:
            raise ConnectionError("synthetic interruption")
        if key in self.data:
            if self.data[key] != data:
                raise ValueError("conflict")
            return False
        self.data[key] = data
        return True


class UploadTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "bp-clips"
        self.remote = MemoryObjects()

    def test_retry_resumes_per_image_preserves_duplicates_and_separates_buckets(self):
        blue, red = png("blue"), png("red")
        first = clip(self.root, blue, blue, red)
        (self.root / str(uuid4())).mkdir()  # still recording
        self.remote.fail_on = 2
        with self.assertRaises(OSError):
            bp_cloud.upload_once(self.root, self.remote)
        self.assertEqual(list(self.remote.data), ["bp-sync/v1/images/" + hashlib.sha256(blue).hexdigest() + ".png"])
        bp_cloud.upload_once(self.root, self.remote)
        self.assertEqual(self.remote.requests.count(self.remote.requests[0]), 1)
        manifest = json.loads(first.read_bytes())
        key = f"bp-sync/v1/manifests/{manifest['collector_id']}/{first.parent.name}.json"
        self.assertEqual(self.remote.requests[-1], key)
        self.assertEqual(self.remote.data[key], first.read_bytes())
        clip(self.root, red)
        bp_cloud.upload_once(self.root, self.remote)
        bp_cloud.upload_once(self.root, self.remote)
        self.assertEqual(len(self.remote.requests), 5)
        other = MemoryObjects("two")
        bp_cloud.upload_once(self.root, other)
        self.assertEqual(other.data, self.remote.data)

    def test_device_sync_skips_foreign_clips_before_reading_images(self):
        owned = clip(self.root, png("green"))
        device = json.loads(owned.read_bytes())["collector_id"]
        foreign = clip(self.root, png("red"))
        self.assertEqual(bp_cloud.upload_once(self.root, self.remote, collector_id=device), 1)
        self.assertEqual(len(self.remote.data), 2)
        self.assertIn(owned.read_bytes(), self.remote.data.values())
        next((foreign.parent / "images").iterdir()).unlink()
        self.assertEqual(bp_cloud.upload_once(self.root, self.remote, collector_id=device), 0)

    def test_bad_hash_and_wrong_identity_or_scope_never_publish(self):
        path = clip(self.root, png("red"))
        original = json.loads(path.read_bytes())
        for change in ({"page_hint": "result"}, {"session_id": str(uuid4())},
                       {"image_sha256": "../outside"}, {"extra": "private note"}):
            altered = original | {"frames": [original["frames"][0] | change]}
            path.write_text(json.dumps(altered))
            with self.assertRaises(ValueError):
                bp_cloud.upload_once(self.root, self.remote)
        path.write_text(json.dumps(original))
        image = next((path.parent / "images").iterdir())
        image.write_bytes(png("black"))
        with self.assertRaises(ValueError):
            bp_cloud.upload_once(self.root, self.remote)
        self.assertFalse(self.remote.data)


ENV = {"COS_BUCKET": "sample-1234567890", "COS_REGION": "ap-shanghai",
       "COS_SECRET_ID": "SYNTHETIC", "COS_SECRET_KEY": "example-key", "COS_SESSION_TOKEN": "example-token"}
IMAGE = "bp-sync/v1/images/" + hashlib.sha256(b"abc").hexdigest() + ".png"


class Response(io.BytesIO):
    def __init__(self, status, body=b"", **headers):
        super().__init__(body)
        self.status = status
        self.headers = headers


class ObjectTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, ENV, clear=True)
        env.start()
        self.addCleanup(env.stop)
        network = patch.object(http.client, "HTTPSConnection")
        self.connection = network.start()
        self.addCleanup(network.stop)
        self.api = self.connection.return_value
        self.remote = bp_cloud.CosObjects.from_env()

    def test_restricted_environment_signed_download_limits_and_no_redirects(self):
        self.api.getresponse.side_effect = [
            Response(200, b"abc"), Response(200, b"abcd"), Response(302, b"example-key")]
        self.assertEqual(self.remote.get(IMAGE, 3), b"abc")
        self.assertEqual(self.connection.call_args.args[0], "sample-1234567890.cos.ap-shanghai.myqcloud.com")
        headers = self.api.request.call_args.kwargs["headers"]
        self.assertEqual(headers["x-cos-security-token"], "example-token")
        self.assertIn("q-sign-algorithm=sha1&q-ak=SYNTHETIC", headers["Authorization"])
        with self.assertRaises(ValueError):
            self.remote.get(IMAGE, 3)
        with self.assertRaises(OSError) as caught:
            self.remote.get(IMAGE, 4)
        self.assertNotIn("example-key", str(caught.exception))
        for key in ("other/key", "bp-sync/v1/../private", IMAGE + "?acl"):
            with self.assertRaises(ValueError):
                self.remote.get(key, 3)
        self.assertEqual(self.api.request.call_count, 3)
        for name, bad in (("COS_REGION", "ap-beijing"), ("COS_BUCKET", "fake.test/secret"),
                          ("COS_SECRET_ID", ""), ("COS_SESSION_TOKEN", "x\ny")):
            with patch.dict(os.environ, {name: bad}), self.assertRaises(ValueError):
                bp_cloud.CosObjects.from_env()

    def test_reject_unexpected_object_bytes_and_incomplete_responses(self):
        self.api.getresponse.side_effect = [Response(200, b"bad"), Response(200, b"abc", **{"Content-Length": "4"})]
        with self.assertRaises(ValueError):
            self.remote.get(IMAGE, 3)
        with self.assertRaises(ValueError):
            self.remote.get(IMAGE, 4)

    def test_create_only_encrypted_put_and_reuse_after_race(self):
        etag = '"900150983cd24fb0d6963f7d28e17f72"'
        present = {"ETag": etag, "Content-Length": "3", "x-cos-server-side-encryption": "AES256"}
        self.api.getresponse.side_effect = [
            Response(200, b"<VersioningConfiguration/>"),
            Response(404), Response(200, **present),
            Response(200, **present),
            Response(404), Response(409), Response(200, **present),
            Response(200, ETag='"other"'), Response(403)]
        self.assertTrue(self.remote.put_if_absent(IMAGE, b"abc"))
        headers = self.api.request.call_args.kwargs["headers"]
        self.assertEqual(headers["content-md5"], "kAFQmDzST7DWlj99KOF/cg==")
        self.assertEqual(headers["x-cos-forbid-overwrite"], "true")
        self.assertEqual(headers["x-cos-server-side-encryption"], "AES256")
        self.assertEqual(headers["x-cos-acl"], "private")
        self.assertFalse(self.remote.put_if_absent(IMAGE, b"abc"))
        self.assertFalse(self.remote.put_if_absent(IMAGE, b"abc"))
        with self.assertRaises(ValueError):
            self.remote.put_if_absent(IMAGE, b"abc")
        with self.assertRaises(OSError):
            self.remote.put_if_absent(IMAGE, b"abc")
        self.assertEqual([c.args[0] for c in self.api.request.call_args_list],
                         ["GET", "HEAD", "PUT", "HEAD", "HEAD", "PUT", "HEAD", "HEAD", "HEAD"])

    def test_versioned_bucket_blocked_and_paginated_manifest_listing(self):
        prefix = "bp-sync/v1/manifests/"
        first, second = prefix + "a", prefix + "b"
        self.api.getresponse.side_effect = [
            Response(200, b"<VersioningConfiguration><Status>Enabled</Status></VersioningConfiguration>"),
            Response(200, (f'<ListBucketResult xmlns="urn:cos"><Contents><Key>{first}</Key></Contents>'
                           f'<IsTruncated>true</IsTruncated><NextMarker>{first}</NextMarker></ListBucketResult>').encode()),
            Response(200, (f'<ListBucketResult><Contents><Key>{second}</Key></Contents>'
                           '<IsTruncated>false</IsTruncated></ListBucketResult>').encode())]
        with self.assertRaises(ValueError):
            self.remote.put_if_absent(IMAGE, b"abc")
        with self.assertRaises(ValueError):
            list(self.remote.list_keys("other/"))
        self.assertEqual(list(self.remote.list_keys(prefix)), [first, second])
        self.assertIn("marker=bp-sync%2Fv1%2Fmanifests%2Fa", self.api.request.call_args.args[1])
        self.assertIn("q-url-param-list=marker;max-keys;prefix", self.api.request.call_args.kwargs["headers"]["Authorization"])

class RecoveryTests(unittest.TestCase):
    def test_corrupt_clip_does_not_block_healthy_clip(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            a, b = clip(root, png("red")), clip(root, png("green"))
            first, second = [folder for folder in root.iterdir() if folder.is_dir()]
            next((first / "images").iterdir()).write_bytes(b"bad")
            remote = MemoryObjects()
            with self.assertRaises(ValueError):
                bp_cloud.upload_once(root, remote)
            self.assertIn((second / "manifest.json").read_bytes(), remote.data.values())
            self.assertTrue(a.exists() and b.exists())

class WorkerTests(unittest.TestCase):
    def test_missing_credentials_are_visible_and_restart_waits_for_inflight_image(self):
        import threading
        import time

        with TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            root = Path(directory)
            path = clip(root, png("blue"), png("green"))
            sync = bp_cloud.CloudSync(root)
            self.addCleanup(sync.stop)
            sync.start()
            deadline = time.monotonic() + 2
            while "凭据" not in sync.status() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertIn("凭据", sync.status())
            sync.stop()
            entered, release, finished = threading.Event(), threading.Event(), threading.Event()

            class Paused(MemoryObjects):
                def put_if_absent(self, key, data):
                    entered.set()
                    release.wait(2)
                    result = super().put_if_absent(key, data)
                    if key.endswith(".json"):
                        finished.set()
                    return result

            remote = Paused()
            with patch.object(bp_cloud.CosObjects, "from_env", return_value=remote):
                sync.start()
                self.assertTrue(entered.wait(2))
                sync.stop()
                self.assertTrue(sync.is_alive())
                release.set()
                sync.join(2)
                self.assertFalse(sync.is_alive())
                self.assertEqual(len(remote.data), 1)
                self.assertIn("停止", sync.status())
                sync.start()
                self.assertTrue(finished.wait(2))
                sync.stop()
                sync.join(2)
                self.assertIn(path.read_bytes(), remote.data.values())
                self.assertEqual(len(remote.requests), 3)

if __name__ == "__main__":
    unittest.main()
