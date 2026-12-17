"""Session report lifecycle on the collector: rebuild on durable queue changes only."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from wangchuan_replay.reporting import html_report
from .analysis_service import AnalysisService

REFRESH_SECONDS = 2.0


class LocalReplay:
    def __init__(self, store, replay_store, directory: Path):
        self.store, self.replay = store, replay_store
        self.analysis = AnalysisService(replay_store)
        self.directory = Path(directory) / "reports"
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.stop_event = threading.Event()
        self.thread = None
        self.last_error = ""

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self.run, name="collector-replay", daemon=True)
            self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.wake.set()

    def request(self):
        self.wake.set()

    def run(self):
        # Periodic refresh is independent of capture/GUI state, including stopped sessions.
        while not self.stop_event.is_set():
            self._refresh()
            self.wake.wait(REFRESH_SECONDS)
            self.wake.clear()
        # Caller stops this worker only after capture has drained its held frame.
        self._refresh()

    def _refresh(self):
        try:
            self.rebuild()
        except Exception:
            self.last_error = "本地报告刷新失败；采集与截图不受影响，请保留数据目录后重试。"

    def rebuild(self) -> bool:
        with self.lock:
            changed = False
            for session, frames in self.store.replay_snapshots():
                _, updated = self.replay.update(session, frames)
                changed = changed or updated
            self.last_error = ""
            return changed

    def report(self, session_id=None) -> dict:
        """Latest stored projection; rebuilding is the caller's choice (never on UI tick)."""
        if session_id:
            return self.replay.get(session_id)
        reports = self.replay.list_reports()
        if not reports:
            raise ValueError("尚无本地报告")
        return reports[0]

    def media_urls(self, report) -> dict:
        urls = {}
        for record in report["records"]:
            for item in record["evidence"]:
                urls[item["frame_id"]] = item.get("path")
        for item in report.get("history_supplements", []):
            urls[item["frame_id"]] = item.get("path")
        return urls

    def set_outcome(self, action):
        with self.lock:
            # Compare the exact stored report the browser saw. Queue snapshots pin media;
            # only the existing rebuild worker may take those, never a human outcome POST.
            return self.replay.set_outcome(action)

    def render(self, session_id=None, *, refresh=False, base="", interactive_endpoint=None,
               script_nonce=None, thumbnail_base=None) -> str:
        """base is the URL/relative prefix in front of the data directory for images."""
        try:
            report = self.report(session_id)
        except ValueError:
            if session_id:
                raise
            report = {'records': [], 'revision': 0, 'session_state': '尚未采集',
                      'history_supplements': [], 'unassigned_observations': []}
        urls = {}
        root = (self.store.directory / 'images').resolve()
        for frame_id, path in self.media_urls(report).items():
            if path:
                target = (self.store.directory / path).resolve()
                if target.is_relative_to(root) and target.is_file():
                    urls[frame_id] = base + Path(path).as_posix()
        previews = {key: thumbnail_base + Path(path).as_posix()
                    for key, path in self.media_urls(report).items() if key in urls} if thumbnail_base else None
        return html_report(report, urls, refresh=refresh, interactive_endpoint=interactive_endpoint,
                           script_nonce=script_nonce, thumbnail_urls=previews)

    def export_records(self, session_id, destination: Path) -> Path:
        """Export the versioned report sidecar without copying or re-encoding media."""
        from .store import atomic_write
        destination = Path(destination).resolve()
        if destination.suffix.lower() != '.json' or destination.is_relative_to(self.store.directory.resolve()):
            raise ValueError('记录 JSON 请保存到采集数据目录以外')
        self.rebuild()
        report = self.replay.get(session_id)
        body = json.dumps(report, ensure_ascii=False, indent=2).encode('utf-8')
        if len(body) > 32 * 1024 * 1024:
            raise ValueError('记录 JSON 超过单包上限')
        destination.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(destination, body)
        return destination

    def export(self, session_id, destination: Path) -> Path:
        """Portable ZIP snapshot, independent of this machine's source directory."""
        from .replay_export import export_report
        self.rebuild()  # Includes durable queue changes before choosing the report revision.
        return export_report(self.replay.get(session_id), self.store.directory, destination)

    def import_analysis(self, path: Path, *, allow_stale=False) -> dict:
        """Compatibility file adapter; analysis lifecycle belongs to AnalysisService."""
        result = json.loads(Path(path).read_text('utf-8'))
        self.analysis.accept(result, allow_stale=allow_stale)
        return {'stored': True, 'applied_to_records': False}

    def analysis_results(self, session_id, *, knowledge_version='unconfigured', roster_snapshot_id=None):
        return self.analysis.current(session_id, knowledge_version=knowledge_version,
                                     roster_snapshot_id=roster_snapshot_id)
