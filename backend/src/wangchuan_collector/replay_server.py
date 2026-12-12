"""Loopback report view and bounded human outcome input; no collector control API."""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from wangchuan_replay.human_results import StaleOutcome, validate_action

MAX_OUTCOME_BODY = 4096
REQUEST_TIMEOUT = 3.0


class ReplayServer:
    def __init__(self, replay, directory: Path):
        self.replay = replay
        self.directory = Path(directory)
        self.httpd = None
        self.thread = None
        self.token = secrets.token_urlsafe(24)
        self.previews = None
        self.preview_lock = threading.Lock()

    def start(self) -> int:
        if self.httpd is None:
            self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
            self.thread = threading.Thread(target=self.httpd.serve_forever,
                                           name="collector-replay-http", daemon=True)
            self.thread.start()
        return self.httpd.server_address[1]

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            if self.thread:
                self.thread.join()
            self.httpd = None

    def url(self, path="/") -> str:
        return f"http://127.0.0.1:{self.start()}/{self.token}/{path.lstrip('/')}"

    def _handler(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                self.connection.settimeout(REQUEST_TIMEOUT)

            def allowed_host(self):
                return self.headers.get_all('Host') == [f'127.0.0.1:{self.server.server_address[1]}']

            def log_message(self, *args):
                pass  # URLs carry the local capability, never log them.

            def send(self, status, body=b"", content_type="text/plain", *, nonce=None):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                script_policy = f"'nonce-{nonce}'" if nonce else "'none'"
                self.send_header("Content-Security-Policy", "default-src 'none'; img-src 'self'; "
                    f"script-src {script_policy}; connect-src 'self'; style-src 'unsafe-inline'; "
                    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if not self.allowed_host():
                    self.send(403)
                    return
                parsed = urlparse(self.path)
                prefix = f"/{owner.token}/"
                if not parsed.path.startswith(prefix):
                    self.send(404)
                    return
                route = unquote(parsed.path[len(prefix):])
                query = parse_qs(parsed.query)
                session = (query.get("session") or [None])[0]
                try:
                    if route == "":
                        nonce = secrets.token_urlsafe(24)
                        body = owner.replay.render(session, refresh=True, base=prefix + "media/",
                            interactive_endpoint=prefix + 'api/manual-outcome', script_nonce=nonce,
                            thumbnail_base=prefix + 'preview/')
                        self.send(200, body.encode("utf-8"), "text/html; charset=utf-8", nonce=nonce)
                    elif route == "api/report":
                        report = owner.replay.report(session)
                        self.send(200, json.dumps({"report": report, "media": owner.replay.media_urls(report)},
                                                  ensure_ascii=False).encode("utf-8"), "application/json")
                    elif route.startswith(('media/', 'preview/')):
                        preview = route.startswith('preview/')
                        relative = Path(route.split('/', 1)[1])
                        root = (owner.directory / "images").resolve()
                        target = (owner.directory / relative).resolve()
                        if (not target.is_relative_to(root) or target.suffix.lower() != ".png"
                                or not target.is_file()):
                            self.send(404)
                            return
                        if preview:
                            with owner.preview_lock:
                                if owner.previews is None:
                                    from .media_previews import MediaPreviews
                                    owner.previews = MediaPreviews(owner.directory / 'reports' / 'previews')
                            self.send(200, owner.previews.get(target), 'image/jpeg')
                        else:
                            self.send(200, target.read_bytes(), "image/png")
                    else:
                        self.send(404)
                except (ValueError, KeyError, OSError):
                    self.send(404, "报告暂未就绪，请稍后刷新。".encode("utf-8"), "text/plain; charset=utf-8")

            def do_POST(self):
                # Exact Host + mandatory exact Origin also cover browsers without Fetch Metadata.
                if not self.allowed_host():
                    self.send(403)
                    return
                parsed = urlparse(self.path)
                if parsed.path != f'/{owner.token}/api/manual-outcome' or parsed.query:
                    self.send(404)
                    return
                origin = f'http://127.0.0.1:{self.server.server_address[1]}'
                if (self.headers.get_all('Origin') != [origin]
                        or self.headers.get('Sec-Fetch-Site', 'same-origin') != 'same-origin'):
                    self.send(403)
                    return
                types = self.headers.get_all('Content-Type') or []
                if (len(types) != 1 or self.headers.get_content_type() != 'application/json'
                        or self.headers.get_content_charset('utf-8').lower() != 'utf-8'):
                    self.send(415)
                    return
                lengths = self.headers.get_all('Content-Length') or []
                if self.headers.get('Transfer-Encoding') or len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
                    self.send(400)
                    return
                if len(lengths[0]) > 8 or int(lengths[0]) > MAX_OUTCOME_BODY:
                    self.send(413)
                    return
                length = int(lengths[0])
                try:
                    raw = self.rfile.read(length)
                    if len(raw) != length:
                        self.send(400)
                        return
                    action = json.loads(raw.decode('utf-8'))
                    validate_action(action)
                    report, changed = owner.replay.set_outcome(action)
                    self.send(200, json.dumps({'report': report, 'changed': changed},
                        ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')
                except TimeoutError:
                    self.send(408)
                except StaleOutcome:
                    self.send(409, b'{"error":"stale_report_reload_required"}', 'application/json')
                except (ValueError, UnicodeError, RecursionError):
                    self.send(400, b'{"error":"invalid_outcome_request"}', 'application/json')
                except (OSError, sqlite3.Error):
                    self.send(503, b'{"error":"outcome_storage_unavailable"}', 'application/json')

        return Handler
