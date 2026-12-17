"""Public archive operations against disposable SQLite databases and images."""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
import sqlite3

from PIL import Image
import pytest

from wangchuan.offline_schema import ensure_schema
from wangchuan_research import archive as ar
from wangchuan_research.workspace import ResearchWorkspace


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "data"
    (root / "evidence").mkdir(parents=True)
    with closing(sqlite3.connect(root / "assistant.db")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        ensure_schema(db)
        db.execute("INSERT INTO capture_sessions VALUES ('s','finished','fake','t','t','{}')")
        db.execute("INSERT INTO capture_groups VALUES ('g','s',1,'{}')")
        for i, kind in enumerate(("jpeg", "png")):
            buf = BytesIO()
            Image.new("RGB", (2, 2)).save(buf, format=kind)
            data = buf.getvalue()
            name = ("evidence/a.jpg", "evidence/b.png")[i]
            (root / name).write_bytes(data)
            db.execute("INSERT INTO evidence VALUES (?,?,?,2,2,?,?,'t')",
                       (str(i), sha256(data).hexdigest(), name, len(data), "image/" + kind))
        for pos in (1, 2, 3):
            db.execute("INSERT INTO capture_frames VALUES (?,'s','g',?,?,'t','{}')",
                       (str(pos), str(pos % 2), pos))
        db.commit()
        yield root, db


def test_roundtrip_wal_and_research(source, tmp_path):
    root, _ = source
    research = tmp_path / "work"
    with closing(ResearchWorkspace(research)) as ws:
        ws.cases.import_records(dict(kind="match-records", schema_version=1, batch_id="b", revision=2,
                                     records=[dict(batch_id="b", match_id="m", revision=2)]), "a" * 64)
        before = ws.cases.list_cases()
    target = tmp_path / "local"
    plan = ar.plan_archive(ar.Scope(root, research), target)
    assert not target.exists() and plan.new_bytes > 0 and plan.uncovered
    archive_id = ar.archive(plan, target)
    receipt = ar.verify(archive_id)
    assert receipt["verified_objects"] == 8 and receipt["restored"] is False
    assert len(json.loads(archive_id.read_bytes())["frames"]) == 3
    assert ar.plan_archive(ar.Scope(root, research), target).new_bytes == 0
    out = tmp_path / "out"
    assert ar.restore(archive_id, out)["restored"]
    with closing(ResearchWorkspace(out / "research")) as ws:
        assert ws.cases.list_cases() == before
    with closing(sqlite3.connect(out / "assistant.db")) as restored:
        assert restored.execute("SELECT count(*) FROM capture_frames WHERE session_id='s'").fetchone() == (3,)
    for path in (root / "evidence").iterdir():
        assert (out / "evidence" / path.name).read_bytes() == path.read_bytes()


def test_missing_damaged_and_retried_objects(source, tmp_path):
    root, _ = source
    target = tmp_path / "local"
    picture = root / "evidence/a.jpg"
    data = picture.read_bytes()
    picture.unlink()
    plan = ar.plan_archive(ar.Scope(root))
    assert plan.manifest["missing"] == ["evidence/a.jpg"]
    with pytest.raises(ValueError):
        ar.archive(plan, target)
    assert not target.exists()
    picture.write_bytes(data)
    plan = ar.plan_archive(ar.Scope(root))
    aid = ar.archive(plan, target)
    (target / "objects" / sha256(data).hexdigest()).write_bytes(b"x")
    out = tmp_path / "out"
    with pytest.raises(ValueError):
        ar.restore(aid, out)
    assert not out.exists()
    assert ar.plan_archive(ar.Scope(root), target).new_bytes == len(data)
    assert ar.archive(plan, target) == aid
    ar.restore(aid, out)
    with pytest.raises(ValueError):
        ar.restore(aid, out)
    manifest = json.loads(aid.read_bytes())
    manifest["media"][0]["path"] = "../escape.jpg"
    altered = json.dumps(manifest).encode()
    forged = target / (sha256(altered).hexdigest() + ".json")
    forged.write_bytes(altered)
    with pytest.raises(ValueError):
        ar.restore(forged, tmp_path / "other")
    assert not (tmp_path / "escape.jpg").exists()
    aid.write_bytes(b"{}")
    with pytest.raises(ValueError):
        ar.verify(aid)


def test_snapshot_drops_credentials_and_checks_revisions(source, tmp_path):
    root, db = source
    db.execute("INSERT INTO collector_devices VALUES ('d','user','private-secret','t',NULL)")
    db.execute("INSERT INTO collector_pairings VALUES ('private-code','user','t')")
    db.commit()
    work = tmp_path / "work"
    with closing(ResearchWorkspace(work)) as ws:
        ws.cases.import_records(dict(kind="match-records", schema_version=1, batch_id="b", revision=1,
                                     records=[dict(batch_id="b", match_id="m", revision=1)]), "a" * 64)
        case = ws.cases.list_cases()[0]
    scope = ar.Scope(root, work)
    with closing(sqlite3.connect(work / "versions.sqlite3")) as versions:
        versions.executescript("""
            CREATE TABLE battle_versions(version_id TEXT PRIMARY KEY);
            INSERT INTO battle_versions VALUES ('v');
            CREATE TABLE version_assignments(case_id TEXT,case_revision INTEGER,battle_version_id TEXT);
            INSERT INTO version_assignments VALUES ('orphan',1,'v');
        """)
        with pytest.raises(ValueError, match="修订"):
            ar.plan_archive(scope)
        versions.execute("UPDATE version_assignments SET case_id=?", (case["case_id"],))
        versions.commit()
    out = tmp_path / "out"
    ar.restore(ar.archive(ar.plan_archive(scope), tmp_path / "backup"), out)
    assert b"private-" not in (out / "assistant.db").read_bytes()
    assert db.execute("SELECT token_hash FROM collector_devices").fetchone() == ("private-secret",)
    with closing(sqlite3.connect(out / "research/versions.sqlite3")) as restored:
        assert restored.execute("SELECT * FROM version_assignments").fetchone() == (case["case_id"], 1, "v")
    db.execute("UPDATE capture_sessions SET status='running'")
    db.commit()
    with pytest.raises(ValueError, match="运行"):
        ar.plan_archive(scope)


def test_cli_preview_and_failure_receipt(source, tmp_path, capsys):
    root, _ = source
    args = ["--data", str(root), "--target", str(tmp_path / "local")]
    assert ar.main(["plan", *args]) == 0
    assert json.loads(capsys.readouterr().out)["new_bytes"] > 0
    assert ar.main(["archive", "--paused", *args]) == 0
    result = json.loads(capsys.readouterr().out)
    assert ar.main(["restore", result["archive_id"], str(root)]) == 1
    failure = json.loads(capsys.readouterr().out)
    assert failure["failed"] and not failure["restored"]


class OfflineS3:
    class meta:
        endpoint_url = "https://s3.example.invalid"

    class exceptions:
        class NoSuchKey(Exception):
            pass

    def __init__(self):
        self.public = False
        self.objects = {}
        self.interrupt = True

    def get_public_access_block(self, *, Bucket):
        return {"PublicAccessBlockConfiguration": dict.fromkeys((
            "BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets"), not self.public)}

    def get_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise self.exceptions.NoSuchKey()
        return {"Body": BytesIO(self.objects[Key])}

    def put_object(self, *, Bucket, Key, Body, ServerSideEncryption):
        assert ServerSideEncryption == "AES256"
        if self.interrupt and self.objects:
            raise ConnectionError()
        self.objects[Key] = Body.read()


def test_private_transport_offline_retries_and_rejects_sensitive_data(source, tmp_path):
    from wangchuan_research.archive_s3 import PrivateBucket
    root, db = source
    client = OfflineS3()
    bucket = PrivateBucket(client, "test-private")
    aid = ar.archive(ar.plan_archive(ar.Scope(root)), tmp_path / "local")
    client.public = True
    with pytest.raises(ValueError):
        bucket.upload(aid, approved_sha256=aid.stem)
    assert not client.objects
    client.public = False
    with pytest.raises(ConnectionError):
        bucket.upload(aid, approved_sha256=aid.stem)
    assert len(client.objects) == 1 and not any(k.endswith(".json") for k in client.objects)
    client.interrupt = False
    result = bucket.upload(aid, approved_sha256=aid.stem)
    assert result["uploaded_objects"] == 2 and not result["restored"]
    assert bucket.restore(aid.stem, tmp_path / "out")["restored"]
    assert (tmp_path / "out/evidence/a.jpg").read_bytes() == (root / "evidence/a.jpg").read_bytes()
    db.execute("UPDATE capture_sessions SET data_json=?", ('{"api_key":"secret"}',))
    db.commit()
    bad = ar.archive(ar.plan_archive(ar.Scope(root)), tmp_path / "local")
    with pytest.raises(ValueError, match="敏感"):
        bucket.upload(bad, approved_sha256=bad.stem)
    assert len(client.objects) == 4


@pytest.mark.parametrize('state', ['reconnecting', 'stopping'])
def test_unsettled_sessions_are_not_archivable(source, state):
    root, db = source
    db.execute('UPDATE capture_sessions SET status=?', (state,))
    db.commit()
    with pytest.raises(ValueError, match='运行'):
        ar.plan_archive(ar.Scope(root))


def test_budget_and_annotation_route_are_safe_but_secrets_and_paths_are_not(source, tmp_path):
    from wangchuan_research.archive_s3 import PrivateBucket
    root, db = source
    client = OfflineS3()
    client.interrupt = False
    bucket = PrivateBucket(client, "test-private")
    route = "/api/annotations/abc-123/slots/slot_1/crop"

    def upload(data):
        db.execute('UPDATE capture_sessions SET data_json=?', (json.dumps(data),))
        db.commit()
        aid = ar.archive(ar.plan_archive(ar.Scope(root)), tmp_path / "local")
        return bucket.upload(aid, approved_sha256=aid.stem)

    assert upload(dict(max_output_tokens=1800, reference_crop_url=route))['uploaded']
    for data in (dict(access_token='x'), dict(max_output_tokens='secret'), dict(other=route),
                 dict(reference_crop_url=route.replace('abc-123', '..')),
                 dict(reference_crop_url='/Users/me/data'), dict(reference_crop_url=route + '?token=x')):
        with pytest.raises(ValueError, match='敏感'):
            upload(data)
