"""Single-process continuous capture; SQLite owns state, folders are exports."""
from __future__ import annotations

import copy
import json
import logging
import os
import shutil
import threading
import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from .annotation_types import WorkflowProblem
from .capture_adb import AdbProblem, MuMuAdb
from .capture_models import CaptureFrame, CaptureGroup, CaptureSession
from .capture_pages import PageProfiles, atomic_json, decode_png, difference, signature
from .config import Settings
from .database import Database
from .models import Evidence, new_id, now
from .workflow_files import checked_path, immutable_file

ACTIVE = ('running', 'reconnecting', 'stopping')


class CaptureOptions(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    poll_seconds: float = Field(default=2, ge=1, le=10)
    save_interval_seconds: float = Field(default=6, ge=2, le=60)
    heartbeat_seconds: float = Field(default=30, ge=10, le=120)
    max_hours: float = Field(default=4, ge=.1, le=12)
    max_storage_mb: int = Field(default=4096, ge=128, le=16384)

    @model_validator(mode='after')
    def intervals(self):
        if self.save_interval_seconds < self.poll_seconds or self.heartbeat_seconds < self.save_interval_seconds:
            raise ValueError('保存间隔须不小于观察间隔，保底间隔须不小于保存间隔')
        return self


def summary(row: CaptureSession) -> dict:
    return {**json.loads(row.data_json), 'id': row.id, 'device_id': row.device_id,
            'status': row.status, 'started_at': row.started_at, 'ended_at': row.ended_at}


class CaptureService:
    def __init__(self, db: Database, settings: Settings, adb=None, *, background=True, profiles=None):
        self.db, self.settings = db, settings
        self.adb = adb or MuMuAdb()
        self.profiles = profiles or PageProfiles(settings.data_dir)
        self.background = background
        self._lock = threading.RLock()
        self._io = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._active: str | None = None
        self._runtime: dict = {}
        self._discovery: dict | None = None
        self._lease = None
        self._acquire_lease()
        try:
            # A crash never silently restarts screenshot collection.
            interrupted = []
            with self.db.write() as session:
                for row in session.scalars(select(CaptureSession).where(CaptureSession.status.in_(ACTIVE))):
                    interrupted.append(row.id)
                    data = json.loads(row.data_json)
                    data['message'] = '上次服务退出时采集中断；原图已保留，请核对缺页后手动开始新会话。'
                    row.status, row.ended_at, row.data_json = 'interrupted', now(), json.dumps(data, ensure_ascii=False)
                    for group in session.scalars(select(CaptureGroup).where(CaptureGroup.session_id == row.id)):
                        value = json.loads(group.data_json)
                        if value['ended_at'] is None:
                            value['ended_at'] = row.ended_at
                            group.data_json = json.dumps(value, ensure_ascii=False)
            for session_id in interrupted:
                try:
                    self.export_manifest(session_id)
                except OSError:
                    logging.getLogger(__name__).warning('Could not export interrupted capture: %s', session_id)
        except Exception:
            self._release_lease()
            raise

    def _acquire_lease(self):
        path = self.settings.data_dir / 'capture' / 'collector.lock'
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open('a+b')
        try:
            handle.seek(0, 2)
            if handle.tell() == 0:
                handle.write(b'0'); handle.flush()
            handle.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise WorkflowProblem('已有服务占用此数据目录的采集器，请只运行一个服务进程', 409) from exc
        self._lease = handle

    def _release_lease(self):
        if self._lease is not None:
            try:
                if os.name == 'nt':
                    import msvcrt
                    self._lease.seek(0)
                    msvcrt.locking(self._lease.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            finally:
                self._lease.close()
                self._lease = None

    def discover(self) -> dict:
        with self._lock:
            if self._active:
                return copy.deepcopy(self._discovery or {'available': False, 'executable': None, 'devices': [],
                                                       'message': '正在采集，请先停止再重新发现设备。'})
        with self._io:
            result = self.adb.discover()
        with self._lock:
            self._discovery = result
        return copy.deepcopy(result)

    def calibrate(self, device_id: str, page_type: str) -> dict:
        if not self._io.acquire(blocking=False):
            raise WorkflowProblem('正在取图，请稍后重新保存页面模板', 409)
        try:
            return self.profiles.calibrate(self.adb.screenshot(device_id), page_type)
        except AdbProblem as exc:
            raise WorkflowProblem(str(exc), 409) from exc
        finally:
            self._io.release()

    def list_sessions(self) -> list[dict]:
        with self.db.read() as session:
            return [summary(row) for row in session.scalars(select(CaptureSession).order_by(
                CaptureSession.started_at.desc()).limit(100))]

    def detail(self, session_id: str, *, all_frames=False) -> dict:
        with self.db.read() as session:
            row = session.get(CaptureSession, session_id)
            if row is None:
                raise WorkflowProblem('采集会话不存在', 404)
            groups = [json.loads(g.data_json) for g in session.scalars(select(CaptureGroup).where(
                CaptureGroup.session_id == session_id).order_by(CaptureGroup.position))]
            query = select(CaptureFrame).where(CaptureFrame.session_id == session_id)
            query = query.order_by(CaptureFrame.position if all_frames else CaptureFrame.position.desc())
            if not all_frames:
                query = query.limit(200)
            frames = [json.loads(f.data_json) for f in session.scalars(query)]
            if not all_frames:
                frames.reverse()
            return {'session': summary(row), 'groups': groups, 'frames': frames}

    def image_path(self, session_id: str, frame_id: str) -> Path:
        with self.db.read() as session:
            frame = session.get(CaptureFrame, frame_id)
            if frame is None or frame.session_id != session_id:
                raise WorkflowProblem('采集截图不存在', 404)
            evidence = session.get(Evidence, frame.evidence_id)
            return checked_path(self.settings, evidence.relative_path, evidence.sha256)

    def start(self, device_id: str, options: CaptureOptions) -> dict:
        with self._lock:
            if self._active or (self._thread and self._thread.is_alive()):
                raise WorkflowProblem('已有活动采集会话，请先停止', 409)
            online = (self._discovery or {}).get('devices', [])
            if not any(d['id'] == device_id and d['state'] == 'device' for d in online):
                raise WorkflowProblem('请先发现并选择在线的本机模拟器', 409)
            data = {'options': options.model_dump(), 'last_observed_at': None, 'last_saved_at': None,
                    'observed_frames': 0, 'saved_frames': 0, 'stored_bytes': 0, 'error': None,
                    'message': '采集已开始。页面和归组仅为候选；关闭网页不会停止采集。',
                    'gaps': [], 'source_kind': 'mumu', 'grouping_version': 'page_sequence_v1'}
            with self.db.write() as session:
                row = CaptureSession(device_id=device_id, data_json=json.dumps(data, ensure_ascii=False))
                session.add(row); session.flush()
                result = summary(row)
            self._active = result['id']
            self._runtime = {'started': time.monotonic(), 'last_save': None, 'signature': None,
                             'last_page': None, 'candidate': None, 'candidate_count': 0,
                             'last_success': None, 'gap_open': False}
            self._stop.clear()
            if self.background:
                self._thread = threading.Thread(target=self._run, args=(result['id'], device_id, options),
                                                name='mumu-capture', daemon=True)
                self._thread.start()
            return result

    def stop(self, session_id: str) -> dict:
        with self._lock:
            with self.db.write() as session:
                row = session.get(CaptureSession, session_id)
                if row is None:
                    raise WorkflowProblem('采集会话不存在', 404)
                if row.status not in ACTIVE:
                    return summary(row)
                row.status = 'stopping'
                data = json.loads(row.data_json)
                data['message'] = '正在停止，等待当前截图返回并完成落盘。'
                row.data_json = json.dumps(data, ensure_ascii=False)
                result = summary(row)
            self._stop.set()
            if not self.background:
                self._finish(session_id, 'stopped', '采集已停止，候选对局组待核对。')
                return self.detail(session_id)['session']
            return result

    def record_frame(self, session_id: str, raw: bytes, *, tick: float | None = None,
                     requested_at: str | None = None) -> dict | None:
        """Persist an observation. Injectable tick permits hours-long synthetic tests."""
        tick = time.monotonic() if tick is None else tick
        image = decode_png(raw)
        visual = signature(image)
        hint = self.profiles.classify(image)
        page = hint['page_type']
        captured_at = now()
        with self._lock:
            if self._active != session_id or self._stop.is_set():
                return None
            runtime = self._runtime
            with self.db.write() as session:
                row = session.get(CaptureSession, session_id)
                data = json.loads(row.data_json)
                options = data['options']
                if tick - runtime['started'] >= options['max_hours'] * 3600:
                    row.status, row.ended_at = 'limit_reached', captured_at
                    data['message'] = '已达到设定采集时长，停止取图。'
                    row.data_json = json.dumps(data, ensure_ascii=False)
                    self._stop.set()
                    return None
                data['observed_frames'] += 1
                data['last_observed_at'] = captured_at
                data['error'] = None
                if runtime['gap_open']:
                    data['gaps'][-1]['ended_at'] = captured_at
                    data['gaps'][-1]['recovered'] = True
                    runtime['gap_open'] = False
                row.status = 'running'
                data['message'] = self.profiles.message or '正在采集；页面与对局组为候选，结束后请核对。'
                if runtime['candidate'] == page:
                    runtime['candidate_count'] += 1
                else:
                    runtime['candidate'], runtime['candidate_count'] = page, 1
                elapsed = round(tick - runtime['last_save'], 6) if runtime['last_save'] is not None else float('inf')
                page_changed = page != runtime['last_page']
                changed = runtime['signature'] is None or difference(visual, runtime['signature']) >= .018
                reason = ('首次观察' if runtime['last_save'] is None else '页面候选变化' if page_changed
                          else '页面边界复核' if page in ('bp', 'versus') and runtime['candidate_count'] == 2
                          else '断连恢复' if runtime.get('split_after_gap')
                          else '保底保存' if elapsed >= options['heartbeat_seconds']
                          else '画面变化' if changed and elapsed >= options['save_interval_seconds'] else None)
                if reason is None:
                    row.data_json = json.dumps(data, ensure_ascii=False)
                    return None
                # Reserve space for both evidence and a fallback group copy before either write.
                if (data['stored_bytes'] + 2 * len(raw) > options['max_storage_mb'] * 1024 * 1024
                        or shutil.disk_usage(self.settings.data_dir).free < 32 * 1024 * 1024 + 2 * len(raw)):
                    row.status, row.ended_at = 'limit_reached', captured_at
                    data['message'] = '截图容量预算或可用磁盘空间已到上限，停止取图；原图已保留。'
                    row.data_json = json.dumps(data, ensure_ascii=False)
                    self._stop.set()
                    return None
                group = session.scalar(select(CaptureGroup).where(CaptureGroup.session_id == session_id)
                                       .order_by(CaptureGroup.position.desc()).limit(1))
                group_data = json.loads(group.data_json) if group else None
                # Never turn time adjacency into a confirmed match. Require a stable next opening.
                new_round = (group_data is not None and runtime['candidate_count'] >= 2
                             and ((page == 'bp' and any(p in group_data['pages'] for p in ('versus', 'battle', 'result', 'history')))
                                  or (page == 'versus' and any(p in group_data['pages'] for p in ('result', 'history')))))
                after_gap = bool(runtime.get('split_after_gap'))
                if group is None or new_round or after_gap:
                    position = group.position + 1 if group else 1
                    if group:
                        group_data['ended_at'] = captured_at
                        group.data_json = json.dumps(group_data, ensure_ascii=False)
                    group = CaptureGroup(session_id=session_id, position=position, data_json='{}')
                    session.add(group); session.flush()
                    group_data = {'id': group.id, 'position': position, 'status': 'needs_review',
                                  'started_at': captured_at, 'ended_at': None, 'pages': [], 'frame_count': 0,
                                  'coverage': 'partial', 'reason': '断连后另建候选组，前后关联待核对。' if after_gap
                                  else '按页面顺序建议归组，可能拆局或合局；不代表完整BP或已确认胜负。'}
                    runtime['split_after_gap'] = False
                relative, digest = immutable_file(self.settings, 'evidence', raw, '.png')
                evidence = session.scalar(select(Evidence).where(Evidence.sha256 == digest))
                if evidence is None:
                    evidence = Evidence(sha256=digest, relative_path=relative, width=image.width, height=image.height,
                                        byte_size=len(raw), media_type='image/png')
                    session.add(evidence); session.flush()
                elif (evidence.width, evidence.height, evidence.byte_size) != (image.width, image.height, len(raw)):
                    raise WorkflowProblem('已有截图证据元数据异常，未覆盖', 409)
                frame = CaptureFrame(session_id=session_id, group_id=group.id, evidence_id=evidence.id,
                                     position=data['saved_frames'] + 1, captured_at=captured_at, data_json='{}')
                session.add(frame); session.flush()
                bundle = Path('capture') / 'sessions' / session_id / 'groups' / f'group-{group.position:04d}'
                target = self.settings.data_dir / bundle / f'{frame.position:06d}-{page}.png'
                target.parent.mkdir(parents=True, exist_ok=True)
                copied = 0
                try:
                    os.link(self.settings.data_dir / relative, target)
                except OSError:
                    # exFAT or a filesystem without hard links: retain an ordinary byte-identical copy.
                    with target.open('xb') as output:
                        output.write(raw); output.flush(); os.fsync(output.fileno())
                    copied = len(raw)
                record = {'id': frame.id, 'captured_at': captured_at, 'capture_requested_at': requested_at,
                          'group_id': group.id, 'page_type': page, 'page_score': hint['score'],
                          'page_classifier': hint, 'sha256': digest, 'evidence_id': evidence.id,
                          'relative_path': relative, 'bundle_relative_path': target.relative_to(self.settings.data_dir).as_posix(),
                          'width': image.width, 'height': image.height, 'reason': reason,
                          'identity_status': 'unreviewed', 'game_time': None}
                frame.data_json = json.dumps(record, ensure_ascii=False)
                group_data['frame_count'] += 1
                if page not in group_data['pages']:
                    group_data['pages'].append(page)
                # History alone does not prove which row belongs to the current round.
                group_data['coverage'] = 'candidate_set' if all(p in group_data['pages'] for p in ('bp', 'versus', 'result')) else 'partial'
                group.data_json = json.dumps(group_data, ensure_ascii=False)
                data['saved_frames'] += 1
                data['stored_bytes'] += len(raw) + copied
                data['last_saved_at'] = captured_at
                row.data_json = json.dumps(data, ensure_ascii=False)
            runtime.update(last_save=tick, signature=visual, last_page=page, last_success=tick)
            return record

    def _gap(self, session_id: str, message: str):
        with self._lock, self.db.write() as session:
            row = session.get(CaptureSession, session_id)
            if row.status == 'stopping':
                return
            data = json.loads(row.data_json)
            row.status = 'reconnecting'
            data.update(error=message, message='设备断连，等待重连；期间未取得的画面无法恢复。')
            if not self._runtime['gap_open']:
                data['gaps'] = data['gaps'][-99:] + [{'started_at': now(), 'ended_at': None, 'recovered': False}]
                self._runtime.update(gap_open=True, split_after_gap=True, candidate=None, candidate_count=0)
            row.data_json = json.dumps(data, ensure_ascii=False)

    def _run(self, session_id: str, device_id: str, options: CaptureOptions):
        failures = 0
        try:
            while not self._stop.is_set():
                if time.monotonic() - self._runtime['started'] >= options.max_hours * 3600:
                    self._finish(session_id, 'limit_reached', '已达到设定采集时长，停止取图。')
                    return
                cycle = time.monotonic()
                try:
                    with self._io:
                        if failures:
                            self._discovery = self.adb.discover()
                            if self._stop.is_set():
                                break
                        requested_at = now()
                        raw = self.adb.screenshot(device_id)
                    if self._stop.is_set():
                        break
                    self.record_frame(session_id, raw, requested_at=requested_at)
                    failures = 0
                except AdbProblem as exc:
                    failures += 1
                    self._gap(session_id, str(exc))
                delay = min(30., 2. ** min(failures, 5)) if failures else max(.05, options.poll_seconds - (time.monotonic() - cycle))
                self._stop.wait(delay)
            current = self.detail(session_id)['session']
            status = current['status'] if current['status'] == 'limit_reached' else 'stopped'
            self._finish(session_id, status, current['message'] if status == 'limit_reached' else '采集已停止，候选对局组待核对。')
        except Exception as exc:
            # Record the failure without losing the prior images or allowing a false running state.
            logging.getLogger(__name__).exception('MuMu capture stopped unexpectedly: %s', session_id)
            self._finish(session_id, 'failed', f'采集异常已停止（{type(exc).__name__}），原图已保留，请检查磁盘与服务日志。')

    def _finish(self, session_id: str, status: str, message: str):
        with self._lock:
            with self.db.write() as session:
                row = session.get(CaptureSession, session_id)
                data = json.loads(row.data_json)
                row.status, row.ended_at = status, row.ended_at or now()
                data['message'] = message
                row.data_json = json.dumps(data, ensure_ascii=False)
                groups = session.scalars(select(CaptureGroup).where(CaptureGroup.session_id == session_id))
                for group in groups:
                    value = json.loads(group.data_json)
                    if value['ended_at'] is None:
                        value['ended_at'] = row.ended_at
                        group.data_json = json.dumps(value, ensure_ascii=False)
            if self._active == session_id:
                self._active = None
            try:
                self.export_manifest(session_id)
            except OSError:
                with self.db.write() as session:
                    row = session.get(CaptureSession, session_id)
                    data = json.loads(row.data_json)
                    data['error'] = '分组清单导出失败，数据库与已保存原图仍在；释放磁盘空间后可重新下载清单。'
                    row.data_json = json.dumps(data, ensure_ascii=False)

    def export_manifest(self, session_id: str) -> dict:
        result = self.detail(session_id, all_frames=True)
        result.update(kind='mumu-capture-session', schema_version=1,
                      exported_at=now(), match_confirmation='unreviewed',
                      path_base='data_dir', images_are_original=True)
        folder = self.settings.data_dir / 'capture' / 'sessions' / result['session']['id']
        atomic_json(folder / 'manifest.json', result)
        by_group: dict[str, list] = {}
        for frame in result['frames']:
            by_group.setdefault(frame['group_id'], []).append(frame)
        for group in result['groups']:
            atomic_json(folder / 'groups' / f"group-{group['position']:04d}" / 'group.json',
                        {'kind': 'capture-group-proposal', 'schema_version': 1, 'group': group,
                         'frames': by_group.get(group['id'], []), 'path_base': 'data_dir'})
        return result

    def close(self):
        with self._lock:
            active = self._active
            if active:
                self.stop(active)
            self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=35)
            if self._thread.is_alive():
                # Do not dispose a database or release a lease still owned by a live writer.
                raise RuntimeError('采集线程未结束，请等待ADB超时，不可同时启动另一个服务')
        self._release_lease()
