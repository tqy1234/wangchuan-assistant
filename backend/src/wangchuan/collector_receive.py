"""Durable collector reception. Does not start or own a local CaptureService."""
from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import stat
import struct
import tempfile
import threading
import time
import zipfile
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from PIL import Image
from pydantic import ValidationError
from sqlalchemy import delete, func, or_, select, update

from .annotation_types import WorkflowProblem
from .capture_models import CaptureFrame, CaptureGroup, CaptureSession
from .capture_pages import PageProfiles, decode_png
from .collector_models import CollectorDevice, CollectorFrame, CollectorPairing, CollectorSession
from .collector_protocol import (BundleManifest, FinishRequest, FrameMetadata, MAX_BUNDLE_BYTES,
                                 MAX_IMAGE_BYTES, MAX_MANIFEST_BYTES, MAX_UPLOAD_BYTES,
                                 MAX_ZIP_ENTRIES, PairRequest)
from .models import Evidence, now


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _validate(model, value):
    try:
        return model.model_validate(value)
    except (ValueError, TypeError, ValidationError) as exc:
        raise WorkflowProblem('采集协议字段无效', 422) from exc


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


# Pairing codes are 6 digits (~20 bits). Short validity plus per-source throttling keeps
# online guessing infeasible on the LAN; the long-lived device token is what is being protected.
PAIRING_MINUTES = 5
PAIRING_MAX_FAILURES = 5
PAIRING_BLOCK_SECONDS = 15 * 60
MAX_PENDING_PAIRINGS = 10
MAX_PAIRING_SOURCES = 1024


def _local_id(kind, *parts):
    return str(uuid5(NAMESPACE_URL, 'wangchuan/collector/' + kind + '/' + '/'.join(parts)))


def _uuid(value):
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise WorkflowProblem('采集器 UUID 无效') from exc


def _fsync_directory(path):
    if os.name == 'nt':
        return  # Windows does not support opening directories through os.open.
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class CollectorReceiver:
    def __init__(self, db, settings):
        self.db, self.settings = db, settings
        self.root = settings.data_dir.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        for directory in ('evidence', 'staging', 'capture', 'assets/capture-profile-configs'):
            self.safe_directory(directory)
        profile_path = (self.root / 'capture/page-profiles.json').resolve()
        if not profile_path.is_relative_to(self.root):
            raise WorkflowProblem('页面模板路径越出数据目录', 409)
        self.profiles = PageProfiles(settings.data_dir)
        self._pairing_lock = threading.Lock()
        self._pairing_failures: dict[str, tuple[int, float]] = {}

    def safe_directory(self, relative: str) -> Path:
        """Only internally generated paths enter here; reject escaping symlinks too."""
        target = self.root / relative
        current = self.root
        for part in Path(relative).parts:
            current = current / part
            if not current.resolve().is_relative_to(self.root):
                raise WorkflowProblem('采集存储路径越出数据目录', 409)
            if not current.exists():
                current.mkdir(exist_ok=True)
                _fsync_directory(current.parent)
        if not target.resolve().is_relative_to(self.root):
            raise WorkflowProblem('采集存储路径越出数据目录', 409)
        return target

    def _store_png(self, raw, digest):
        directory = self.safe_directory('evidence/' + digest[:2])
        target = directory / (digest + '.png')
        if not target.resolve().is_relative_to(self.root):
            raise WorkflowProblem('证据路径越出数据目录', 409)
        if target.exists():
            if target.stat().st_size != len(raw) or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                raise WorkflowProblem('已有不可变证据文件损坏', 409)
            if os.name != 'nt':
                with target.open('rb') as source:
                    os.fsync(source.fileno())
            _fsync_directory(directory)
        else:
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=directory, delete=False) as output:
                    temporary = Path(output.name)
                    output.write(raw)
                    output.flush()
                    os.fsync(output.fileno())
                temporary.replace(target)
                _fsync_directory(directory)
            finally:
                if temporary:
                    temporary.unlink(missing_ok=True)
        return target.relative_to(self.root).as_posix()

    def create_pairing(self, name='采集器') -> dict:
        if not isinstance(name, str) or not name.strip() or len(name) > 100:
            raise WorkflowProblem('采集器名称无效')
        expires = (datetime.now(timezone.utc) + timedelta(minutes=PAIRING_MINUTES)).isoformat()
        with self.db.write() as session:
            session.execute(delete(CollectorPairing).where(CollectorPairing.expires_at <= now()))
            if session.scalar(select(func.count()).select_from(CollectorPairing)) >= MAX_PENDING_PAIRINGS:
                raise WorkflowProblem('未使用的配对码过多，请等现有码过期后再生成', 429)
            for _ in range(20):
                code = f'{secrets.randbelow(1_000_000):06d}'
                if session.get(CollectorPairing, _hash(code)) is None:
                    session.add(CollectorPairing(code_hash=_hash(code), name=name.strip(), expires_at=expires))
                    break
            else:
                raise WorkflowProblem('配对码暂时无法生成，请重试', 503)
        return {'code': code, 'expires_at': expires}

    def list_devices(self) -> list:
        with self.db.read() as session:
            return [self._device(row) for row in session.scalars(select(CollectorDevice).order_by(
                CollectorDevice.created_at.desc()))]

    @staticmethod
    def _device(row):
        return {'collector_id': row.id, 'name': row.name, 'created_at': row.created_at,
                'revoked_at': row.revoked_at, 'status': 'revoked' if row.revoked_at else 'paired'}

    def revoke(self, collector_id) -> dict:
        collector_id = _uuid(collector_id)
        with self.db.write() as session:
            row = session.get(CollectorDevice, collector_id)
            if row is None:
                raise WorkflowProblem('采集器不存在', 404)
            row.revoked_at = row.revoked_at or now()
            return self._device(row)

    def pair(self, code, collector_id, name, *, source=None) -> dict:
        body = _validate(PairRequest, dict(code=code, collector_id=collector_id, name=name))
        # A 6-digit code carries only ~20 bits, so guessing must be rate-limited per source.
        # State is in-process: a restart clears it, which is acceptable for a LAN pairing flow.
        key = source or 'unknown'
        with self._pairing_lock:
            current = time.monotonic()
            self._pairing_failures = {ip: state for ip, state in self._pairing_failures.items()
                                      if state[1] > current}
            failures, _ = self._pairing_failures.get(key, (0, 0.0))
            if failures >= PAIRING_MAX_FAILURES:
                raise WorkflowProblem('配对尝试过于频繁，请稍后再试', 429)
            if key not in self._pairing_failures and len(self._pairing_failures) >= MAX_PAIRING_SOURCES:
                raise WorkflowProblem('配对请求过多，请稍后再试', 429)
            token = secrets.token_urlsafe(32)
            try:
                with self.db.write() as session:
                    pairing = session.get(CollectorPairing, _hash(body.code))
                    if pairing is None or datetime.fromisoformat(pairing.expires_at) <= datetime.now(timezone.utc):
                        raise WorkflowProblem('配对码无效、已使用或已过期', 403)
                    device = session.get(CollectorDevice, body.collector_id)
                    if device is None:
                        device = CollectorDevice(id=body.collector_id, name=body.name,
                                                 token_hash=_hash(token), created_at=now())
                        session.add(device)
                    else:
                        device.name, device.token_hash, device.revoked_at = body.name, _hash(token), None
                    session.delete(pairing)
            except WorkflowProblem as exc:
                if exc.status == 403:
                    self._pairing_failures[key] = (failures + 1, current + PAIRING_BLOCK_SECONDS)
                raise
            self._pairing_failures.pop(key, None)
            return {'collector_id': body.collector_id, 'token': token}

    def _authenticate(self, session, token, collector_id=None):
        if not isinstance(token, str) or not 20 <= len(token) <= 256:
            raise WorkflowProblem('采集器凭据无效或已撤销', 401)
        row = session.scalar(select(CollectorDevice).where(CollectorDevice.token_hash == _hash(token)))
        if row is None or row.revoked_at or (collector_id is not None and row.id != collector_id):
            raise WorkflowProblem('采集器凭据无效或已撤销', 401)
        return row.id

    def _authorize(self, token, collector_id=None):
        with self.db.read() as session:
            return self._authenticate(session, token, collector_id)

    def receive(self, token, metadata, raw) -> dict:
        self._authorize(token)
        metadata = _validate(FrameMetadata, metadata)
        self._authorize(token, metadata.collector_id)
        return self._receive(metadata, raw, token=token, role_id=metadata.role_id)

    def _ensure_session(self, session, collector_id, remote_id, started_at, role_id=None):
        local_id = _local_id('session', collector_id, remote_id)
        mapping = session.get(CollectorSession, local_id)
        row = session.get(CaptureSession, local_id)
        if mapping is None:
            if row is not None:
                raise WorkflowProblem('会话映射冲突', 409)
            data = {'options': {}, 'observed_frames': 0, 'saved_frames': 0, 'stored_bytes': 0,
                    'error': None, 'message': '正在接收远端截图；页面与对局组待核对。',
                    'last_observed_at': None, 'last_saved_at': None, 'gaps': [],
                    'source_kind': 'collector', 'grouping_version': 'collector_sequence_v1',
                    'collector_id': collector_id, 'remote_session_id': remote_id, 'role_id': role_id}
            row = CaptureSession(id=local_id, device_id=collector_id, status='receiving',
                                 started_at=started_at, ended_at=None, data_json=_json(data))
            session.add(row)
            session.flush()
            mapping = CollectorSession(id=local_id, collector_id=collector_id, remote_session_id=remote_id)
            session.add(mapping)
            session.flush()
        elif row is None or (started_at is not None and row.started_at != started_at):
            raise WorkflowProblem('同一远端会话的开始时间冲突', 409)
        if json.loads(row.data_json).get('role_id') != role_id:
            raise WorkflowProblem('同一远端会话的角色冲突', 409)
        return row, mapping

    def _receive(self, metadata, raw, *, token=None, role_id=None):
        if not isinstance(raw, bytes) or len(raw) > MAX_IMAGE_BYTES:
            raise WorkflowProblem('单张 PNG 不可超过 20 MiB', 413)
        digest = hashlib.sha256(raw).hexdigest()
        if digest != metadata.image_sha256:
            raise WorkflowProblem('截图 SHA256 不匹配', 422)
        try:
            with Image.open(io.BytesIO(raw)) as original:
                if original.format != 'PNG':
                    raise ValueError('format')
                original.verify()
        except (OSError, ValueError, SyntaxError, struct.error, Image.DecompressionBombError) as exc:
            raise WorkflowProblem('采集截图不是完整有效的 PNG', 422) from exc
        image = decode_png(raw)
        width, height = image.size
        try:
            hint = self.profiles.classify(image)
        finally:
            image.close()
        # All PNG work and durable filesystem writes precede the short SQLite transaction.
        try:
            relative = self._store_png(raw, digest)
        except OSError as exc:
            raise WorkflowProblem('证据文件未完成耐久写入，请检查磁盘并重试', 507) from exc
        # Ownership is checked on the session. Keep v1 frame retry bytes stable.
        metadata_json = _json(metadata.model_dump(exclude={'role_id'}))
        sid = _local_id('session', metadata.collector_id, metadata.session_id)
        fid = _local_id('frame', sid, metadata.frame_id)
        with self.db.write() as session:
            if token is not None:
                self._authenticate(session, token, metadata.collector_id)
            row, mapping = self._ensure_session(session, metadata.collector_id, metadata.session_id,
                                                metadata.session_started_at, role_id)
            existing = session.scalars(select(CollectorFrame).where(CollectorFrame.session_id == sid,
                or_(CollectorFrame.remote_frame_id == metadata.frame_id,
                    CollectorFrame.sequence == metadata.sequence))).all()
            if existing:
                if len(existing) != 1 or existing[0].metadata_json != metadata_json:
                    raise WorkflowProblem('帧 UUID 或来源序号与已有数据冲突', 409)
                return {'stored': True, 'frame_id': metadata.frame_id, 'image_sha256': digest,
                        **({'role_id': role_id} if role_id else {})}
            if row.status != 'receiving':
                raise WorkflowProblem('会话已接收完成，不能追加帧', 409)
            evidence = session.scalar(select(Evidence).where(Evidence.sha256 == digest))
            if evidence is None:
                evidence = Evidence(sha256=digest, relative_path=relative, width=width, height=height,
                                    byte_size=len(raw), media_type='image/png')
                session.add(evidence)
                session.flush()
            elif ((evidence.width, evidence.height, evidence.byte_size) != (width, height, len(raw))
                  or evidence.relative_path != relative):
                raise WorkflowProblem('已有证据元数据或路径冲突', 409)
            gid = _local_id('group', sid, '1')
            group = session.get(CaptureGroup, gid)
            if group is None:
                group = CaptureGroup(id=gid, session_id=sid, position=1, data_json=_json({
                    'id': gid, 'position': 1, 'status': 'needs_review', 'started_at': metadata.captured_at,
                    'ended_at': None, 'pages': [], 'frame_count': 0, 'coverage': 'partial',
                    'reason': '接收中；完成后按来源序号建议归组，所有人物待核对。'}))
                session.add(group)
                session.flush()
            frame_data = {'id': fid, 'group_id': gid, 'captured_at': metadata.captured_at,
                          'capture_requested_at': None, 'page_type': hint['page_type'],
                          'page_score': hint['score'], 'page_classifier': hint,
                          'page_hint': metadata.page_hint, 'sha256': digest, 'evidence_id': evidence.id,
                          'relative_path': relative, 'width': width, 'height': height,
                          'reason': '远端原图；页面为服务器候选，人物待核对。',
                          'identity_status': 'unreviewed', 'game_time': None,
                          'sequence': metadata.sequence, 'elapsed_ms': metadata.elapsed_ms,
                          'remote_frame_id': metadata.frame_id, 'collector_id': metadata.collector_id}
            frame = CaptureFrame(id=fid, session_id=sid, group_id=gid, evidence_id=evidence.id,
                                 position=metadata.sequence, captured_at=metadata.captured_at,
                                 data_json=_json(frame_data))
            session.add(frame)
            session.flush()
            session.add(CollectorFrame(id=fid, session_id=sid, remote_frame_id=metadata.frame_id,
                                       sequence=metadata.sequence, metadata_json=metadata_json))
            group_data = json.loads(group.data_json)
            group_data['frame_count'] += 1
            group_data['started_at'] = min(group_data['started_at'], metadata.captured_at)
            group.data_json = _json(group_data)
            data = json.loads(row.data_json)
            data['saved_frames'] += 1
            data['observed_frames'] += 1
            data['stored_bytes'] += len(raw)
            data['last_observed_at'] = max(data['last_observed_at'] or metadata.captured_at, metadata.captured_at)
            data['last_saved_at'] = data['last_observed_at']
            row.data_json = _json(data)
        return {'stored': True, 'frame_id': metadata.frame_id, 'image_sha256': digest,
                        **({'role_id': role_id} if role_id else {})}

    def finish(self, token, body) -> dict:
        self._authorize(token)
        body = _validate(FinishRequest, body)
        self._authorize(token, body.collector_id)
        return self._finish(body, token=token, role_id=body.role_id)

    @staticmethod
    def _group_plan(frames):
        """Candidate groups in source sequence order.

        Dense pages keep the local two-BP opening rule. A collector that keeps one key frame
        per phase cannot repeat a page, so a single versus page after a later phase also opens
        a group. Unrecognised frames between that phase and the versus page (result, lobby,
        next BP) go to whichever of the two is nearer in source time. Where the server has no
        page candidate, the collector's page_hint stands in; both remain unconfirmed.
        """
        later = {'battle', 'result', 'history'}
        groups = []  # Each group is a list of (frame, page).
        candidate, count = None, 0
        for frame in frames:
            page = frame['page_type'] if frame['page_type'] != 'unknown' else frame.get('page_hint', 'unknown')
            count = count + 1 if candidate == page else 1
            candidate = page
            pages = {p for _, p in groups[-1]} if groups else set()
            if page == 'versus' and pages & later:
                previous = next(f for f, p in reversed(groups[-1]) if p in later)
                middle = previous.get('elapsed_ms', 0) + frame.get('elapsed_ms', 0)
                lead = []
                while groups[-1][-1][1] not in later and 2 * groups[-1][-1][0].get('elapsed_ms', 0) > middle:
                    lead.insert(0, groups[-1].pop())
                groups.append(lead)
            elif not groups or (count >= 2 and page == 'bp' and pages & (later | {'versus'})):
                groups.append([])
            groups[-1].append((frame, page))
        return [{'frames': [f for f, _ in group], 'pages': list(dict.fromkeys(p for _, p in group))}
                for group in groups]

    def _finish(self, body, *, token=None, started_at=None, role_id=None):
        sid = _local_id('session', body.collector_id, body.session_id)
        # Build grouping from an immutable snapshot without holding the database write lock.
        with self.db.read() as session:
            frames = [json.loads(row.data_json) for row in session.scalars(select(CaptureFrame).where(
                CaptureFrame.session_id == sid).order_by(CaptureFrame.position))]
        plan = self._group_plan(frames)
        group_values, frame_updates = [], []
        latest_capture = max((datetime.fromisoformat(f['captured_at']) for f in frames), default=None)
        ended = datetime.fromisoformat(body.ended_at)
        for position, group_plan in enumerate(plan, 1):
            gid = _local_id('group', sid, str(position))
            pages, members = group_plan['pages'], group_plan['frames']
            group_values.append((gid, position, _json({
                'id': gid, 'position': position, 'status': 'needs_review',
                'started_at': members[0]['captured_at'], 'ended_at': members[-1]['captured_at'],
                'pages': pages, 'frame_count': len(members),
                'coverage': 'candidate_set' if all(p in pages for p in ('bp', 'versus', 'result')) else 'partial',
                'reason': '按来源 sequence、服务器页面候选与采集器页面提示建议归组；可能拆局或合局，人物与胜负均待核对。'})))
            for frame_data in members:
                if frame_data['group_id'] != gid:
                    frame_data['group_id'] = gid
                    frame_updates.append({'id': frame_data['id'], 'group_id': gid, 'data_json': _json(frame_data)})
        with self.db.write() as session:
            if token is not None:
                self._authenticate(session, token, body.collector_id)
            count, minimum, maximum = session.execute(select(func.count(), func.min(CollectorFrame.sequence),
                func.max(CollectorFrame.sequence)).where(CollectorFrame.session_id == sid)).one()
            if (count != body.expected_frames or count != len(frames)
                    or (count and (minimum != 1 or maximum != count))):
                raise WorkflowProblem('帧序号不完整，尚不能结束接收；可重传缺失帧后重试', 409)
            row = session.get(CaptureSession, sid)
            if row is None:
                row, mapping = self._ensure_session(session, body.collector_id, body.session_id,
                                                    started_at or body.ended_at, role_id)
            else:
                mapping = session.get(CollectorSession, sid)
                if started_at is not None and row.started_at != started_at:
                    raise WorkflowProblem('同一远端会话的开始时间冲突', 409)
            if json.loads(row.data_json).get('role_id') != role_id:
                raise WorkflowProblem('同一远端会话的角色冲突', 409)
            if ended < datetime.fromisoformat(row.started_at) or (latest_capture and latest_capture > ended):
                raise WorkflowProblem('结束时间早于已有截图或会话开始时间', 409)
            if row.status == 'received':
                if mapping.expected_frames != body.expected_frames or mapping.finish_ended_at != body.ended_at:
                    raise WorkflowProblem('会话结束信息冲突', 409)
                return {'stored': True, 'session_id': body.session_id, **({'role_id': role_id} if role_id else {})}
            existing_groups = {group.id: group for group in session.scalars(select(CaptureGroup).where(
                CaptureGroup.session_id == sid))}
            for gid, position, group_json in group_values:
                if gid in existing_groups:
                    existing_groups[gid].data_json = group_json
                else:
                    session.add(CaptureGroup(id=gid, session_id=sid, position=position, data_json=group_json))
            session.flush()
            if frame_updates:
                session.execute(update(CaptureFrame), frame_updates)
            row.status, row.ended_at = 'received', body.ended_at
            data = json.loads(row.data_json)
            data.update(message='远端截图接收完成，已按来源序号整理；候选对局与人物待核对。', error=None)
            row.data_json = _json(data)
            mapping.expected_frames, mapping.finish_ended_at = body.expected_frames, body.ended_at
        return {'stored': True, 'session_id': body.session_id, **({'role_id': role_id} if role_id else {})}

    @staticmethod
    def _zip_preflight(path):
        """Bound central-directory allocation before ZipFile loads it into memory."""
        size = path.stat().st_size
        if size > MAX_UPLOAD_BYTES:
            raise WorkflowProblem('离线包超过容量限制', 413)
        with path.open('rb') as source:
            source.seek(max(0, size - 65557))
            tail = source.read(65557)
        offset = tail.rfind(b'PK\x05\x06')
        if offset < 0 or len(tail) - offset < 22:
            raise WorkflowProblem('离线包不是有效 ZIP')
        _, disk, cd_disk, disk_entries, entries, cd_size, _, comment_size = struct.unpack_from('<4s4H2LH', tail, offset)
        if (disk or cd_disk or disk_entries != entries or entries > MAX_ZIP_ENTRIES
                or cd_size > 16 * 1024 * 1024 or len(tail) - offset != 22 + comment_size):
            raise WorkflowProblem('ZIP 条目数量、目录大小或分卷格式不受支持', 413)

    def import_bundle(self, path: Path) -> dict:
        path = Path(path)
        processed = 0
        try:
            self._zip_preflight(path)
            with zipfile.ZipFile(path) as bundle:
                infos = bundle.infolist()
                if len(infos) > MAX_ZIP_ENTRIES or len({i.filename for i in infos}) != len(infos):
                    raise WorkflowProblem('ZIP 条目过多或名称重复', 413)
                total = 0
                names = {}
                for info in infos:
                    mode = info.external_attr >> 16
                    name = info.filename
                    if (info.orig_filename != name or info.flag_bits & 1 or stat.S_ISLNK(mode)
                            or (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR))
                            or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                        raise WorkflowProblem('ZIP 含加密、链接或不支持的条目')
                    if name == 'images/' and info.is_dir() and info.file_size == 0:
                        continue
                    valid_image = (name.startswith('images/') and len(name) == 75
                                   and name.endswith('.png')
                                   and all(c in '0123456789abcdef' for c in name[7:-4]))
                    if name != 'manifest.json' and not valid_image:
                        raise WorkflowProblem('ZIP 含非协议路径或内容')
                    limit = MAX_MANIFEST_BYTES if name == 'manifest.json' else MAX_IMAGE_BYTES
                    if info.file_size > limit:
                        raise WorkflowProblem('ZIP 单个条目超过大小限制', 413)
                    total += info.file_size
                    if total > MAX_BUNDLE_BYTES:
                        raise WorkflowProblem('ZIP 解压总量超过限制', 413)
                    names[name] = info
                if 'manifest.json' not in names:
                    raise WorkflowProblem('ZIP 缺少 manifest.json')
                with bundle.open(names['manifest.json']) as source:
                    raw_manifest = source.read(MAX_MANIFEST_BYTES + 1)
                if len(raw_manifest) > MAX_MANIFEST_BYTES:
                    raise WorkflowProblem('manifest.json 过大', 413)
                manifest = _validate(BundleManifest, json.loads(raw_manifest))
                required = {'images/' + f.image_sha256 + '.png' for f in manifest.frames}
                if set(names) != required | {'manifest.json'}:
                    raise WorkflowProblem('ZIP 图片与 manifest 不一致')
                for metadata in sorted(manifest.frames, key=lambda f: f.sequence):
                    with bundle.open(names['images/' + metadata.image_sha256 + '.png']) as source:
                        raw = source.read(MAX_IMAGE_BYTES + 1)
                    self._receive(metadata, raw, role_id=manifest.role_id)
                    processed += 1
                self._finish(FinishRequest(collector_id=manifest.collector_id, session_id=manifest.session_id,
                    expected_frames=manifest.expected_frames, ended_at=manifest.session_ended_at),
                    started_at=manifest.session_started_at, role_id=manifest.role_id)
                return {'stored': True, 'collector_id': manifest.collector_id, 'session_id': manifest.session_id,
                        'expected_frames': manifest.expected_frames, 'imported_frames': processed,
                        **({'role_id': manifest.role_id} if manifest.role_id else {})}
        except WorkflowProblem as exc:
            raise WorkflowProblem(f'离线包导入未完成（本次已处理 {processed} 帧，已接收部分保留，可重试）：{exc}', exc.status) from exc
        except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, EOFError,
                NotImplementedError, zlib.error, RecursionError, struct.error) as exc:
            raise WorkflowProblem(f'离线包无效或读取失败（本次已处理 {processed} 帧，已接收部分保留，可重试）', 422) from exc
