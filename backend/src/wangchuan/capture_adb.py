from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import threading
import time
import warnings
from io import BytesIO
from pathlib import Path
from typing import Protocol

from PIL import Image, UnidentifiedImageError

from .config import MAX_IMAGE_PIXELS


MAX_PNG_BYTES = 20 * 1024 * 1024
MAX_DEVICES_BYTES = 64 * 1024
DEVICES_TIMEOUT = 4.0
CONNECT_TIMEOUT = 1.0
SCREENSHOT_TIMEOUT = 8.0
CONNECT_PORTS = (7555, *(16384 + 32 * index for index in range(8)))
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class AdbProblem(Exception):
    """可恢复的本地 ADB 发现或截图错误。"""


class Runner(Protocol):
    def __call__(
        self, argv: list[str], *, timeout: float, max_output: int,
    ) -> subprocess.CompletedProcess[bytes]: ...


def _popen_options() -> dict:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def _run_bounded(
    argv: list[str], *, timeout: float, max_output: int,
) -> subprocess.CompletedProcess[bytes]:
    """Drain both pipes within byte/deadline limits, including inherited handles.

    Readers own their handles and are daemon threads: cleanup never waits on a
    pipe lock or an uncooperative descendant. No communicate() with an unbounded
    buffer or final unbounded wait is used.
    """
    deadline = time.monotonic() + timeout
    process = subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, shell=False, **_popen_options(),
    )
    buffers = [bytearray(), bytearray()]
    done = [threading.Event(), threading.Event()]
    failed = threading.Event()
    errors: list[AdbProblem] = []

    def drain(index: int, stream, limit: int) -> None:
        try:
            while True:
                chunk = stream.read1(min(65536, limit + 1 - len(buffers[index])))
                if not chunk:
                    break
                buffers[index].extend(chunk)
                if len(buffers[index]) > limit:
                    errors.append(AdbProblem("ADB 输出超过大小上限，请重新连接模拟器"))
                    failed.set()
                    break
        except (OSError, ValueError):
            errors.append(AdbProblem("读取 ADB 输出失败，请重新连接模拟器"))
            failed.set()
        finally:
            stream.close()
            done[index].set()

    try:
        for index, stream, limit in (
            (0, process.stdout, max_output), (1, process.stderr, MAX_DEVICES_BYTES),
        ):
            threading.Thread(target=drain, args=(index, stream, limit), daemon=True).start()
        while True:
            if failed.is_set():
                raise errors[0]
            if process.poll() is not None and all(event.is_set() for event in done):
                return subprocess.CompletedProcess(
                    argv, process.returncode, bytes(buffers[0]), bytes(buffers[1]),
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(argv, timeout)
            failed.wait(min(0.02, remaining))
    finally:
        if process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
        try:
            process.wait(timeout=0.2)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _safe_device_id(value: str) -> bool:
    if not isinstance(value, str):
        return False
    if re.fullmatch(r"emulator-[0-9]{1,5}", value):
        return 0 < int(value[9:]) <= 65535
    match = re.fullmatch(r"(localhost|127(?:\.[0-9]{1,3}){3}|\[::1\]):([0-9]{1,5})", value)
    if not match or not 0 < int(match[2]) <= 65535:
        return False
    if match[1] in ("localhost", "[::1]"):
        return True
    try:
        return ipaddress.ip_address(match[1]).is_loopback
    except ValueError:
        return False


def _device_port(serial: str) -> int | None:
    match = re.fullmatch(r"(?:localhost|127(?:\.[0-9]{1,3}){3}|\[::1\]):([0-9]{1,5})", serial)
    if not match:
        return None
    port = int(match[1])
    return port if 0 < port <= 65535 else None


def _names_from_mumu_info(payload) -> dict[int, str]:
    """Map a running instance's ADB port to its MuMu window name."""
    items = payload.values() if isinstance(payload, dict) else payload
    if not isinstance(items, (list, tuple)) and not isinstance(payload, dict):
        return {}
    names: dict[int, str] = {}
    for item in items:
        if not isinstance(item, dict) or item.get("is_android_started") is False:
            continue
        port = item.get("adb_port")
        if isinstance(port, str) and port.isdigit():
            port = int(port)
        if not isinstance(port, int) or isinstance(port, bool) or not 0 < port <= 65535:
            continue
        raw_name = item.get("name")
        name = ""
        if isinstance(raw_name, str):
            name = "".join(ch for ch in raw_name if ch.isprintable()).strip()[:40]
        names[port] = name or f"MuMu {item.get('index', port)}"
    return names


def _mumu_window_names(executable: Path) -> dict[int, str]:
    """Best-effort. Missing or unreadable manager output leaves the model labels unchanged."""
    candidates = (executable.with_name("MuMuManager.exe"), executable.parent.parent / "nx_main" / "MuMuManager.exe")
    manager = next((path for path in candidates if path.is_file()), None)
    if manager is None:
        return {}
    try:
        result = _run_bounded([str(manager), "info", "-v", "all"], timeout=3, max_output=256 * 1024)
    except (AdbProblem, OSError, subprocess.SubprocessError):
        return {}
    if result.returncode != 0:
        return {}
    try:
        return _names_from_mumu_info(json.loads(result.stdout.decode("utf-8")))
    except (UnicodeError, json.JSONDecodeError, ValueError):
        return {}


def _with_window_names(devices: list[dict[str, str]], names: dict[int, str]) -> list[dict[str, str]]:
    """Keep one entry per running MuMu window. A legacy extra port such as 7555 is not a second window."""
    if not names:
        return devices
    kept = []
    for device in devices:
        port = _device_port(device["id"])
        if port is None:
            kept.append(device)
            continue
        if port not in names:
            continue
        device["label"] = f"{names[port]} ({device['id']})"
        kept.append(device)
    kept.sort(key=lambda device: (_device_port(device["id"]) or 0, device["id"]))
    return kept


def _parse_devices(raw: bytes) -> list[dict[str, str]]:
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if "List of devices attached" not in (line.strip() for line in lines):
        raise AdbProblem("ADB 未返回有效设备列表，请检查 MuMu 是否已启动")
    devices: dict[str, dict[str, str]] = {}
    conflicts: set[str] = set()
    for line in lines:
        fields = line.split()
        if len(fields) < 2 or not _safe_device_id(fields[0]):
            continue
        serial, state = fields[:2]
        model = next((item[6:] for item in fields[2:] if item.startswith("model:")), "")
        label = model.replace("_", " ")[:128] or "MuMu / Android 模拟器"
        device = {"id": serial, "state": state, "label": f"{label} ({serial})"}
        if serial in devices and devices[serial]["state"] != state:
            conflicts.add(serial)
        devices[serial] = device
    return [device for serial, device in devices.items() if serial not in conflicts]


def _mumu_registry_dirs() -> list[Path]:
    try:
        import winreg
    except ImportError:
        return []
    found: list[Path] = []
    hives = (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER)
    subkeys = (
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer",
        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer",
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer-12.0",
        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer-12.0",
    )
    for hive in hives:
        for subkey in subkeys:
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    value, kind = winreg.QueryValueEx(key, "InstallLocation")
            except OSError:
                continue
            if kind == winreg.REG_SZ and isinstance(value, str) and value.strip():
                path = Path(value.strip().strip('"'))
                if path.is_absolute():
                    found.append(path)
    return list(dict.fromkeys(found))[:2]


def _mumu_candidates() -> list[Path]:
    if os.name != "nt":
        return []
    roots = [
        os.environ.get("ProgramW6432"), os.environ.get("ProgramFiles"),
        os.environ.get("ProgramFiles(x86)"), r"C:\Program Files",
        r"C:\Program Files (x86)", r"D:\Program Files", r"D:\Program Files (x86)",
    ]
    relatives = (
        "Netease/MuMuPlayer-12.0/shell/adb.exe",
        "Netease/MuMuPlayer-12.0/adb.exe",
        "Netease/MuMuPlayer/nx_main/adb.exe",
        "Netease/MuMuPlayer/shell/adb.exe",
        "MuMuPlayer-12.0/shell/adb.exe",
        "MuMu Player 12/shell/adb.exe",
        "Netease/MuMu/emulator/nemu/vmonitor/bin/adb.exe",
    )
    # Registry paths identify installed instances and must survive the candidate limit.
    candidates = []
    for install_dir in _mumu_registry_dirs():
        candidates.extend((install_dir / "nx_main/adb.exe", install_dir / "shell/adb.exe"))
    candidates.extend(Path(root) / relative for root in roots if root for relative in relatives)
    candidates.extend((
        Path(r"C:\MuMuPlayer\nx_main\adb.exe"),
        Path(r"D:\MuMuPlayer\nx_main\adb.exe"),
        Path(r"E:\MuMuPlayer\nx_main\adb.exe"),
    ))
    return list(dict.fromkeys(candidates))[:42]


class MuMuAdb:
    """Only local discovery, fixed loopback connects and read-only screenshots.

    runner(argv, *, timeout, max_output) -> CompletedProcess[bytes] is injectable.
    An injected runner must itself honor timeout/output limits; returned bytes are
    checked again here. Explicit paths (constructor, then WANGCHUAN_ADB) must be
    absolute existing files; they need not be executable for fake-runner tests.
    """

    def __init__(self, executable: Path | None = None, runner: Runner | None = None):
        self._explicit = executable
        self._runner = runner if runner is not None else _run_bounded
        self._executable: Path | None = None
        self._online: frozenset[str] = frozenset()
        self._lock = threading.RLock()

    def _resolve_executable(self) -> Path | None:
        explicit = self._explicit
        if explicit is None and "WANGCHUAN_ADB" in os.environ:
            explicit = Path(os.environ["WANGCHUAN_ADB"])
        if explicit is not None:
            explicit = Path(explicit)
            if not explicit.is_absolute() or not explicit.is_file():
                raise AdbProblem("ADB 路径必须是已存在文件的绝对路径，请检查 WANGCHUAN_ADB")
            return explicit
        for candidate in _mumu_candidates():
            if candidate.is_file():
                return candidate
        system_adb = shutil.which("adb")
        return Path(system_adb).absolute() if system_adb else None

    def _command(self, args: list[str], *, timeout: float, max_output: int) -> bytes:
        if self._executable is None:
            raise AdbProblem("未找到 ADB，请先启动 MuMu 或设置 WANGCHUAN_ADB 绝对路径")
        argv = [str(self._executable), *args]
        try:
            result = self._runner(argv, timeout=timeout, max_output=max_output)
            if not isinstance(result.stdout, bytes) or not isinstance(result.stderr, bytes):
                raise AdbProblem("ADB 返回了无效输出，请重新启动 MuMu")
            if len(result.stdout) > max_output or len(result.stderr) > MAX_DEVICES_BYTES:
                raise AdbProblem("ADB 输出超过大小上限，请重新连接模拟器")
            if result.returncode != 0:
                raise AdbProblem("ADB 命令失败或设备已断开，请启动 MuMu 后重新发现设备")
            return result.stdout
        except subprocess.TimeoutExpired as exc:
            raise AdbProblem("ADB 命令超时，请检查 MuMu 后重试") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise AdbProblem("无法运行 ADB，请检查路径、权限及 MuMu 状态") from exc

    def _devices(self) -> list[dict[str, str]]:
        devices = _parse_devices(self._command(
            ["devices", "-l"], timeout=DEVICES_TIMEOUT, max_output=MAX_DEVICES_BYTES,
        ))
        self._online = frozenset(item["id"] for item in devices if item["state"] == "device")
        return devices

    def discover(self) -> dict:
        with self._lock:
            self._online = frozenset()
            self._executable = None
            try:
                self._executable = self._resolve_executable()
                if self._executable is None:
                    raise AdbProblem("未找到 ADB，请启动 MuMu 或设置 WANGCHUAN_ADB 绝对路径")
                devices = self._devices()
                names = _mumu_window_names(self._executable)
                if names:
                    tried = False
                    for port in names:
                        if f"127.0.0.1:{port}" in self._online:
                            continue
                        tried = True
                        try:
                            self._command(
                                ["connect", f"127.0.0.1:{port}"],
                                timeout=CONNECT_TIMEOUT, max_output=MAX_DEVICES_BYTES,
                            )
                        except AdbProblem:
                            continue
                    if tried:
                        devices = self._devices()
                    devices = _with_window_names(devices, names)
                    self._online = frozenset(item["id"] for item in devices if item["state"] == "device")
                elif not self._online:
                    for port in CONNECT_PORTS:
                        try:
                            reply = self._command(
                                ["connect", f"127.0.0.1:{port}"],
                                timeout=CONNECT_TIMEOUT, max_output=MAX_DEVICES_BYTES,
                            )
                        except AdbProblem:
                            continue
                        if reply.lower().startswith((b"connected to ", b"already connected to ")):
                            devices = self._devices()
                            if self._online:
                                break
                    if not self._online:
                        devices = self._devices()
                count = len(self._online)
                message = f"已发现 {count} 台在线模拟器" if count else "未发现在线模拟器，请启动 MuMu 并开启 ADB 后重试"
                return {"available": True, "executable": str(self._executable),
                        "devices": devices, "message": message}
            except (AdbProblem, OSError) as exc:
                self._online = frozenset()
                message = str(exc) if isinstance(exc, AdbProblem) else "读取 ADB 路径失败，请检查文件权限"
                return {"available": False, "executable": str(self._executable) if self._executable else None,
                        "devices": [], "message": message}

    def screenshot(self, device_id: str) -> bytes:
        with self._lock:
            if not _safe_device_id(device_id) or device_id not in self._online:
                raise AdbProblem("设备未在最近发现的在线列表中，请重新发现并选择本机模拟器")
            try:
                self._devices()
                if device_id not in self._online:
                    raise AdbProblem("设备已断开或未授权，请重新发现设备")
                raw = self._command(
                    ["-s", device_id, "exec-out", "screencap", "-p"],
                    timeout=SCREENSHOT_TIMEOUT, max_output=MAX_PNG_BYTES,
                )
                if not raw.startswith(PNG_SIGNATURE):
                    raise AdbProblem("ADB 未返回 PNG 截图，请检查模拟器状态后重试")
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("error", Image.DecompressionBombWarning)
                        with Image.open(BytesIO(raw)) as image:
                            if image.format != "PNG" or image.width * image.height > MAX_IMAGE_PIXELS:
                                raise AdbProblem("ADB 截图格式或像素大小无效")
                            image.verify()
                except (OSError, ValueError, SyntaxError, UnidentifiedImageError,
                        Image.DecompressionBombWarning, Image.DecompressionBombError) as exc:
                    raise AdbProblem("ADB 返回的 PNG 截图损坏或过大，请重试") from exc
                return raw
            except AdbProblem:
                self._online = self._online - {device_id}
                raise
