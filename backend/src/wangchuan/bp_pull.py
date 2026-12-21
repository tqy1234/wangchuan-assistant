"""Pull immutable BP manifests into the running local Wangchuan service."""
from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import tempfile
import time
import zipfile
from http.client import HTTPConnection
from pathlib import Path
from uuid import UUID

from .capture_pages import decode_png
from .config import Settings
from .collector_protocol import BundleManifest, MAX_BUNDLE_BYTES, MAX_IMAGE_BYTES, MAX_MANIFEST_BYTES

PREFIX = 'bp-sync/v1/'
MANIFESTS = PREFIX + 'manifests/'


def _publish(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(data)
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _image(cache, objects, digest, remaining):
    name = f'images/{digest}.png'
    path = cache / name
    limit = min(MAX_IMAGE_BYTES, remaining)
    if path.is_file() and not path.is_symlink() and path.stat().st_size <= limit:
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() == digest:
            return data
    data = objects.get(PREFIX + name, limit)
    if len(data) > limit or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('图片大小或 SHA-256 不符')
    decode_png(data).close()
    _publish(path, data)
    return data


def _pull(cache, objects, receiver, key, analysis_workspace=None):
    collector, session = key.removeprefix(MANIFESTS).removesuffix('.json').split('/')
    if key != f'{MANIFESTS}{UUID(collector)}/{UUID(session)}.json':
        raise ValueError('清单路径无效')
    identity = f'{objects.region}/{objects.bucket}/{key}'.encode()
    receipt = cache / 'receipts' / hashlib.sha256(identity).hexdigest()
    frame_index = receipt.with_suffix('.frames')
    if not receipt.is_symlink() and receipt.is_file() and receipt.stat().st_size <= 2048:
        previous = receipt.read_bytes()
        if previous == identity:  # Legacy receipts did not include a queue record.
            return 'skipped'
        try:
            saved = json.loads(previous)
        except (ValueError, RecursionError):
            saved = None
        if (isinstance(saved, dict) and saved.get('source') == identity.decode()
                and saved.get('session_id') == session and saved.get('collector_id') == collector):
            if not saved.get('queued') and analysis_workspace is not None:
                frames = None
                if (not frame_index.is_symlink() and frame_index.is_file()
                        and frame_index.stat().st_size <= MAX_MANIFEST_BYTES):
                    raw = frame_index.read_bytes()
                    if hashlib.sha256(raw).hexdigest() != saved['manifest_sha256']:
                        raise ValueError('待审核清单摘要冲突')
                    frames = json.loads(raw)['frames']
                analysis_workspace.register_bp_clip(
                    session, frame_count=saved['frame_count'], collector_id=collector,
                    role_id=saved['role_id'], manifest_sha256=saved['manifest_sha256'],
                    frames=frames, received=True)
                saved['queued'] = True
                _publish(receipt, json.dumps(saved).encode())
            return 'skipped'
    raw = objects.get(key, MAX_MANIFEST_BYTES)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError('清单过大')
    manifest = BundleManifest.model_validate_json(raw)
    if (manifest.collector_id != collector or manifest.session_id != session
            or not manifest.frames or any(frame.page_hint != 'bp' for frame in manifest.frames)):
        raise ValueError('清单身份或 BP 帧无效')
    with tempfile.TemporaryDirectory(dir=cache) as staging:
        path = Path(staging) / 'clip.zip'
        with zipfile.ZipFile(path, 'w') as bundle:
            bundle.writestr('manifest.json', raw)
            remaining = MAX_BUNDLE_BYTES - len(raw)
            for digest in dict.fromkeys(frame.image_sha256 for frame in manifest.frames):
                name = f'images/{digest}.png'
                image = _image(cache, objects, digest, remaining)
                remaining -= len(image)
                bundle.writestr(name, image)
        ack = receiver.import_bundle(path)
        if (ack.get('stored') is not True or ack.get('collector_id') != collector
                or ack.get('session_id') != session or ack.get('role_id') != manifest.role_id
                or any(type(ack.get(field)) is not int or ack[field] != manifest.expected_frames
                       for field in ('expected_frames', 'imported_frames'))):
            raise ValueError('未收到导入确认')
    entry = dict(session_id=session, frame_count=manifest.expected_frames,
                 manifest_sha256=hashlib.sha256(raw).hexdigest(),
                 collector_id=collector, role_id=manifest.role_id)
    if analysis_workspace is not None:
        analysis_workspace.register_bp_clip(**entry, frames=json.loads(raw)['frames'], received=True)
    else:
        _publish(frame_index, raw)
    _publish(receipt, json.dumps(dict(entry, source=identity.decode(), queued=analysis_workspace is not None)).encode())
    return 'imported'


def pull_once(cache_directory, objects, receiver, analysis_workspace=None):
    """Process all published clips, isolating failures to their own manifests."""
    cache = Path(cache_directory)
    for directory in (cache, cache / 'receipts', cache / 'images'):
        if directory.is_symlink():
            raise ValueError('缓存目录不能是符号链接')
        directory.mkdir(parents=True, exist_ok=True)
    counts = dict(imported=0, skipped=0, failed=0)
    for key in objects.list_keys(MANIFESTS):
        try:
            outcome = _pull(cache, objects, receiver, key, analysis_workspace)
        except Exception:
            outcome = 'failed'
        counts[outcome] += 1
    return counts


class LocalReceiver:
    """Keep SQLite ownership in the running service. No proxy or redirect handling."""

    @staticmethod
    def _request(method, url, body=None, headers=None):
        connection = HTTPConnection('127.0.0.1', 8765, timeout=900)
        try:
            connection.request(method, url, body=body, headers=headers or {})
            response = connection.getresponse()
            raw = response.read(8193)
            if response.status != 200 or len(raw) > 8192:
                raise ValueError('本机服务未确认请求')
            return json.loads(raw)
        finally:
            connection.close()

    def import_bundle(self, path):
        token = self._request('GET', '/api/session')['token']
        boundary = secrets.token_hex(32)
        start = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="clip.zip"\r\n'
                 'Content-Type: application/zip\r\n\r\n').encode()
        end = f'\r\n--{boundary}--\r\n'.encode()

        def chunks():
            yield start
            with path.open('rb') as source:
                while chunk := source.read(1024 * 1024):
                    yield chunk
            yield end

        return self._request('POST', '/api/collectors/import', chunks(), {
            'Content-Length': str(len(start) + path.stat().st_size + len(end)),
            'Content-Type': f'multipart/form-data; boundary={boundary}',
            'X-Session-Token': token,
        })


def main(argv=None):
    parser = argparse.ArgumentParser(description='拉取私有 COS 中的 BP 片段，导入本机已启动的忘川服务')
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--once', action='store_true', help='检查一次，失败返回非零状态')
    modes.add_argument('--watch', action='store_true', help='每 30 秒检查一次，失败退避，Ctrl+C 退出')
    args = parser.parse_args(argv)
    from wangchuan_collector.bp_cloud import CosObjects

    delay = 30
    analysis_workspace = None
    try:
        try:
            from wangchuan_research.workspace import ResearchWorkspace
            analysis_workspace = ResearchWorkspace(Settings().data_dir / 'research')
        except Exception:
            analysis_workspace = None
        while True:
            try:
                result = pull_once(Settings().data_dir / 'bp-sync', CosObjects.from_env(), LocalReceiver(),
                                   analysis_workspace)
                failed = bool(result['failed'])
                print('BP 片段：导入 {imported}，跳过 {skipped}，失败 {failed}。'.format(**result), flush=True)
                if failed:
                    print('请检查片段完整性、读取权限、磁盘空间和本机忘川服务。', flush=True)
            except Exception:
                # Network errors may include signed URLs. Never echo them.
                failed = True
                print('BP 拉取失败，请检查 COS 配置、网络、读取权限和缓存目录。', flush=True)
            if args.once:
                return int(failed)
            delay = min(delay * 2, 300) if failed else 30
            time.sleep(delay)
    except KeyboardInterrupt:
        return 0
    finally:
        if analysis_workspace is not None:
            analysis_workspace.close()


if __name__ == '__main__':
    raise SystemExit(main())
