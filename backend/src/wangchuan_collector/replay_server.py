"""Loopback, read-only report view. Random URL capability; no collector control API."""
from __future__ import annotations

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse


class ReplayServer:
    def __init__(self, replay, directory: Path):
        self.replay = replay
        self.directory = Path(directory)
        self.httpd = None
        self.thread = None
        self.token = secrets.token_urlsafe(24)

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
            def log_message(self, *args):
                pass  # URLs carry the local capability, never log them.

            def send(self, status, body=b"", content_type="text/plain"):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.headers.get("Host") != f"127.0.0.1:{self.server.server_address[1]}":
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
                        body = owner.replay.render(session, refresh=True, base=prefix + "media/")
                        self.send(200, body.encode("utf-8"), "text/html; charset=utf-8")
                    elif route == "api/report":
                        report = owner.replay.report(session)
                        self.send(200, json.dumps({"report": report, "media": owner.replay.media_urls(report)},
                                                  ensure_ascii=False).encode("utf-8"), "application/json")
                    elif route.startswith("media/"):
                        relative = Path(route[len("media/"):])
                        root = (owner.directory / "images").resolve()
                        target = (owner.directory / relative).resolve()
                        if (not target.is_relative_to(root) or target.suffix.lower() != ".png"
                                or not target.is_file()):
                            self.send(404)
                            return
                        self.send(200, target.read_bytes(), "image/png")
                    else:
                        self.send(404)
                except (ValueError, KeyError, OSError):
                    self.send(404, "报告暂未就绪，请稍后刷新。".encode("utf-8"), "text/plain; charset=utf-8")

        return Handler
