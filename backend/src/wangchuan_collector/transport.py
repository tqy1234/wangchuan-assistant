"""Small bounded HTTP client; no redirects, proxies, or backend dependencies."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
import threading
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4


class TransferError(Exception):
    """Safe to display: never carries request URLs, response bodies or credentials."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def normalize_server(server: str) -> str:
    try:
        parts = urlsplit(server.strip())
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment or parts.path not in ("", "/")
                or any(c.isspace() or ord(c) < 32 for c in server)):
            raise ValueError
        if parts.port is not None and not 1 <= parts.port <= 65535:
            raise ValueError
    except ValueError:
        raise TransferError("地址须为 http(s)://局域网主机:端口，不能含路径或凭据") from None
    return server.strip().rstrip("/")


def _private_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    networks = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
                "169.254.0.0/16", "100.64.0.0/10", "::1/128", "fc00::/7", "fe80::/10")
    return any(ip in ipaddress.ip_network(network) for network in networks)


class HttpTransport:
    def __init__(self, server: str, token: str = "", *, timeout: float = 10.0):
        self.server = normalize_server(server)
        self.token = token
        self.timeout = timeout
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def _request(self, route: str, body: bytes, content_type: str, *, authorized=True) -> dict:
        try:
            parts = urlsplit(self.server)
            addresses = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80),
                                           type=socket.SOCK_STREAM)
            if not addresses or any(not _private_address(item[4][0]) for item in addresses):
                raise TransferError("接收地址必须属于可信局域网或私有组网")
            headers = {"Content-Type": content_type, "Accept": "application/json"}
            if authorized:
                if not self.token:
                    raise TransferError("请先配对 Mac 接收端")
                headers["Authorization"] = f"Bearer {self.token}"
            request = Request(self.server + route, data=body, headers=headers, method="POST")
            with self.opener.open(request, timeout=self.timeout) as response:
                if response.status != 200:
                    raise TransferError("接收端未确认请求")
                raw = response.read(65537)
                if len(raw) > 65536:
                    raise TransferError("接收端响应过大")
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise TransferError("接收端响应格式无效")
                return value
        except HTTPError as exc:
            exc.close()
            raise TransferError(f"接收端 HTTP {exc.code}；请求未确认") from None
        except (OSError, URLError, ValueError) as exc:
            raise TransferError("连接失败或响应无效；请检查 Mac 接收端与网络") from None

    def _json(self, route: str, body: dict, *, authorized=True):
        return self._request(route, json.dumps(body).encode("utf-8"), "application/json", authorized=authorized)

    def pair(self, code: str, collector_id: str, name="Windows MuMu") -> str:
        response = self._json("/v1/pair", {"code": code, "collector_id": collector_id, "name": name},
                              authorized=False)
        token = response.get("token")
        if (response.get("collector_id") != collector_id or not isinstance(token, str)
                or not token or len(token) > 4096 or any(ord(c) < 33 or ord(c) > 126 for c in token)):
            raise TransferError("配对响应无效")
        return token

    def frame(self, metadata: dict, path):
        with path.open("rb") as stream:
            raw = stream.read(20 * 1024 * 1024 + 1)
        if len(raw) > 20 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != metadata["image_sha256"]:
            raise TransferError("本地截图大小或校验值异常，请保留数据检查")
        boundary = "wangchuan" + uuid4().hex
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="metadata"\r\n'
                'Content-Type: application/json\r\n\r\n').encode("ascii")
        body += json.dumps(metadata).encode("utf-8")
        body += (f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="frame.png"\r\n'
                 'Content-Type: image/png\r\n\r\n').encode("ascii")
        body += raw + f"\r\n--{boundary}--\r\n".encode("ascii")
        return self._request("/v1/frames", body, f"multipart/form-data; boundary={boundary}")

    def finish(self, body: dict):
        return self._json("/v1/sessions/finish", body)


class SyncWorker:
    """Owns network work; capture never waits for this thread."""
    def __init__(self, store, transport=None):
        self.store = store
        self.transport = transport
        self.last_error = ""
        self.last_success = ""
        self.stop_event = threading.Event()
        self.wake = threading.Event()
        self.thread = None
        self.sync_lock = threading.Lock()

    def configure(self, transport):
        self.transport = transport
        self.wake.set()

    def once(self, *, max_requests=100) -> bool:
        with self.sync_lock:
            transport = self.transport
            if transport is None:
                self.last_error = "尚未配对；截图保存在本机"
                return False
            try:
                for _ in range(max_requests):
                    if self.stop_event.is_set():
                        break
                    pending = self.store.pending_frame()
                    if pending:
                        metadata, path = pending
                        self.store.ack_frame(metadata, transport.frame(metadata, path))
                    else:
                        finish = self.store.pending_finish()
                        if not finish:
                            break
                        self.store.ack_finish(finish, transport.finish(finish))
                self.last_error = ""
                self.last_success = "同步正常"
                return True
            except Exception:
                # Transport exceptions and OS paths may contain credentials or user details.
                self.last_error = "最近同步失败：网络、配对或接收确认异常；待传数据已保留"
                return False

    def start(self):
        self.thread = threading.Thread(target=self._run, name="collector-sync", daemon=True)
        self.thread.start()

    def _run(self):
        delay = 2
        while not self.stop_event.is_set():
            self.wake.clear()
            ok = self.once()
            self.wake.wait(2 if ok else delay)
            delay = 2 if ok else min(delay * 2, 60)

    def stop(self):
        self.stop_event.set()
        self.wake.set()
