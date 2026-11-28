"""Optional collector-only listener sharing the main process's Database."""
from __future__ import annotations

import threading
import time

import uvicorn

from .collector_api import create_receiver_app


class ReceiverServer:
    def __init__(self, receiver, host: str, port: int):
        if not host or not 1 <= port <= 65535:
            raise ValueError('采集接收监听地址或端口无效')
        self.host, self.port = host, port
        self.server = uvicorn.Server(uvicorn.Config(
            create_receiver_app(receiver), host=host, port=port, workers=1,
            access_log=False, log_level='warning', lifespan='off',
        ))
        self.thread = threading.Thread(target=self._run, name='collector-receiver', daemon=True)
        self.error = None

    def _run(self):
        try:
            self.server.run()
        except (Exception, SystemExit) as exc:
            self.error = type(exc).__name__

    def start(self):
        self.thread.start()
        deadline = time.monotonic() + 5
        while not self.server.started and self.thread.is_alive() and time.monotonic() < deadline:
            self.thread.join(.05)
        if not self.server.started:
            self.close()
            raise RuntimeError('采集接收服务未能启动，请检查监听IP与端口是否可用')

    def close(self):
        self.server.should_exit = True
        if self.thread.is_alive():
            self.thread.join(12)
        if self.thread.is_alive():
            self.server.force_exit = True
            self.thread.join(3)
        if self.thread.is_alive():
            raise RuntimeError('接收服务仍在落盘，请等待退出后再重启')

    def status(self):
        return {'enabled': True, 'host': self.host, 'port': self.port,
                'running': self.server.started and self.thread.is_alive()}
