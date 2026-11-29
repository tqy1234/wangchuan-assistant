import subprocess
import sys
import threading
import time
from io import BytesIO
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest
from PIL import Image

from wangchuan import capture_adb as adb
from wangchuan.capture_adb import AdbProblem, MuMuAdb


SERIAL = "127.0.0.1:16384"
HEADER = b"List of devices attached\n"
ONLINE = HEADER + f"{SERIAL} device product:MuMu model:MuMu_Player_12 transport_id:1\n".encode()


def result(stdout=b"", *, stderr=b"", returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class FakeRunner:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, argv, *, timeout, max_output):
        self.calls.append((argv, timeout, max_output))
        assert timeout > 0
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return result(reply) if isinstance(reply, bytes) else reply


@pytest.fixture
def executable(tmp_path):
    path = tmp_path / "MuMu Player" / "adb.exe"
    path.parent.mkdir()
    path.touch()
    return path


@pytest.fixture
def image_png():
    output = BytesIO()
    Image.new("RGB", (3, 2), (40, 70, 100)).save(output, format="PNG")
    return output.getvalue()


def test_discover_parses_only_local_emulators_and_skips_connect(executable):
    raw = ONLINE + (
        b"emulator-5554 device model:Android_Emulator\n"
        b"localhost:7555 offline\n"
        b"[::1]:16416 unauthorized\n"
        b"127.0.0.2:16512 device\n"
        b"usb-serial device model:Phone\n"
        b"192.168.1.10:5555 device\n"
        b"example.com:5555 device\n"
        b"--help device\n"
        b"127.0.0.1:99999 device\n"
        b"127.0.0.999:5555 device\n"
    )
    runner = FakeRunner(raw)
    report = MuMuAdb(executable, runner).discover()
    assert report["available"] is True
    assert report["executable"] == str(executable)
    assert [item["id"] for item in report["devices"]] == [
        SERIAL, "emulator-5554", "localhost:7555", "[::1]:16416", "127.0.0.2:16512",
    ]
    assert report["devices"][0] == {
        "id": SERIAL, "state": "device", "label": f"MuMu Player 12 ({SERIAL})",
    }
    assert runner.calls == [([str(executable), "devices", "-l"], adb.DEVICES_TIMEOUT, adb.MAX_DEVICES_BYTES)]


def test_duplicate_conflicting_states_are_not_authorized(executable):
    raw = ONLINE + f"{SERIAL} offline\n".encode() + b"emulator-5554 device\n"
    runner = FakeRunner(raw)
    adapter = MuMuAdb(executable, runner)
    assert [device["id"] for device in adapter.discover()["devices"]] == ["emulator-5554"]
    with pytest.raises(AdbProblem, match="在线列表"):
        adapter.screenshot(SERIAL)
    assert len(runner.calls) == 1


def test_connect_attempts_only_fixed_loopback_ports(executable):
    runner = FakeRunner(HEADER, *([b"cannot connect\n"] * len(adb.CONNECT_PORTS)), HEADER)
    report = MuMuAdb(executable, runner).discover()
    assert report["available"] is True
    assert report["devices"] == []
    assert "未发现在线" in report["message"]
    assert [call[0][1:] for call in runner.calls] == [
        ["devices", "-l"],
        *[["connect", f"127.0.0.1:{port}"] for port in (7555, 16384, 16416, 16448, 16480, 16512, 16544, 16576, 16608)],
        ["devices", "-l"],
    ]
    assert all(call[1:] == (adb.CONNECT_TIMEOUT, adb.MAX_DEVICES_BYTES) for call in runner.calls[1:-1])


def test_window_names_keep_one_entry_per_running_instance(executable, monkeypatch):
    monkeypatch.setattr(adb, "_mumu_window_names", lambda _executable: {16384: "甲", 16416: "乙"})
    listed = HEADER + (
        b"127.0.0.1:16416 device model:SM_S9280\n"
        b"127.0.0.1:7555 device model:SM_S9280\n"
        b"127.0.0.1:16384 device model:V2344A\n"
    )
    runner = FakeRunner(listed)
    report = MuMuAdb(executable, runner).discover()
    assert [(item["id"], item["label"]) for item in report["devices"]] == [
        ("127.0.0.1:16384", "甲 (127.0.0.1:16384)"),
        ("127.0.0.1:16416", "乙 (127.0.0.1:16416)"),
    ]
    assert report["message"] == "已发现 2 台在线模拟器"
    assert runner.calls == [([str(executable), "devices", "-l"], adb.DEVICES_TIMEOUT, adb.MAX_DEVICES_BYTES)]


def test_running_instances_are_all_connected(executable, monkeypatch):
    monkeypatch.setattr(adb, "_mumu_window_names", lambda _executable: {16384: "甲", 16416: "乙"})
    online = HEADER + b"127.0.0.1:16384 device model:A\n127.0.0.1:16416 device model:B\n"
    runner = FakeRunner(HEADER, b"connected to 127.0.0.1:16384\n", b"connected to 127.0.0.1:16416\n", online)
    report = MuMuAdb(executable, runner).discover()
    assert [item["label"] for item in report["devices"]] == [
        "甲 (127.0.0.1:16384)", "乙 (127.0.0.1:16416)",
    ]
    assert [call[0][1:] for call in runner.calls] == [
        ["devices", "-l"], ["connect", "127.0.0.1:16384"], ["connect", "127.0.0.1:16416"], ["devices", "-l"],
    ]


def test_mumu_info_uses_only_started_instances():
    assert adb._names_from_mumu_info({
        "0": {"index": "0", "name": " 甲\n", "adb_port": 16384, "is_android_started": True},
        "1": {"index": "1", "name": "乙", "adb_port": 16416, "is_android_started": False},
        "2": {"index": "2", "name": "", "adb_port": "16448", "is_android_started": True},
        "3": {"name": "坏端口", "adb_port": True},
    }) == {16384: "甲", 16448: "MuMu 2"}


def test_connect_stops_as_soon_as_online_device_is_found(executable):
    runner = FakeRunner(HEADER, b"connected to 127.0.0.1:7555\n", ONLINE)
    report = MuMuAdb(executable, runner).discover()
    assert report["devices"][0]["id"] == SERIAL
    assert [call[0][1:] for call in runner.calls] == [
        ["devices", "-l"], ["connect", "127.0.0.1:7555"], ["devices", "-l"],
    ]


def test_failed_connects_do_not_prevent_later_discovery(executable):
    runner = FakeRunner(HEADER, subprocess.TimeoutExpired("fake", 1),
                        result(returncode=1), b"already connected to 127.0.0.1:16416\n", ONLINE)
    assert MuMuAdb(executable, runner).discover()["available"] is True
    assert len(runner.calls) == 5


@pytest.mark.parametrize("device_id", [
    "--help", "-s", f"{SERIAL};whoami", f"{SERIAL}\n", "$(whoami)",
    "192.168.0.1:5555", "example.test:7555", "localhost:0", "127.0.0.1:65536",
    "emulator-5554 extra", "emulator-0", "usb-serial", "localhost:7555", "emulator-5554", "", None,
])
def test_screenshot_rejects_injection_and_undiscovered_ids_without_command(executable, device_id):
    runner = FakeRunner(ONLINE)
    adapter = MuMuAdb(executable, runner)
    adapter.discover()
    with pytest.raises(AdbProblem, match="在线列表"):
        adapter.screenshot(device_id)
    assert len(runner.calls) == 1


def test_screenshot_requires_discovery(executable):
    runner = FakeRunner()
    with pytest.raises(AdbProblem, match="在线列表"):
        MuMuAdb(executable, runner).screenshot(SERIAL)
    assert runner.calls == []


def test_screenshot_rechecks_online_state_and_uses_fixed_argv(executable, image_png):
    runner = FakeRunner(ONLINE, ONLINE, image_png)
    adapter = MuMuAdb(executable, runner)
    report = adapter.discover()
    report["devices"].append({"id": "localhost:5555", "state": "device", "label": "fake"})
    assert adapter.screenshot(SERIAL) == image_png
    assert runner.calls[1][0] == [str(executable), "devices", "-l"]
    assert runner.calls[2] == (
        [str(executable), "-s", SERIAL, "exec-out", "screencap", "-p"],
        adb.SCREENSHOT_TIMEOUT, 20 * 1024 * 1024,
    )
    with pytest.raises(AdbProblem):
        adapter.screenshot("localhost:5555")
    assert len(runner.calls) == 3


@pytest.mark.parametrize("state", ["offline", "unauthorized", None])
def test_disconnected_device_is_rejected_before_screencap(executable, state):
    current = HEADER if state is None else HEADER + f"{SERIAL} {state}\n".encode()
    runner = FakeRunner(ONLINE, current)
    adapter = MuMuAdb(executable, runner)
    adapter.discover()
    with pytest.raises(AdbProblem, match="断开"):
        adapter.screenshot(SERIAL)
    with pytest.raises(AdbProblem, match="在线列表"):
        adapter.screenshot(SERIAL)
    assert len(runner.calls) == 2


@pytest.mark.parametrize("failure, message", [
    (subprocess.TimeoutExpired("fake", 1), "超时"),
    (FileNotFoundError(), "无法运行"),
    (PermissionError(), "无法运行"),
    (result(returncode=1, stderr=b"device disconnected"), "断开"),
    (b"not png", "PNG"),
    (adb.PNG_SIGNATURE + b"broken", "损坏"),
])
def test_screenshot_failures_are_recoverable(executable, image_png, failure, message):
    runner = FakeRunner(ONLINE, ONLINE, failure, ONLINE, ONLINE, image_png)
    adapter = MuMuAdb(executable, runner)
    adapter.discover()
    with pytest.raises(AdbProblem, match=message):
        adapter.screenshot(SERIAL)
    with pytest.raises(AdbProblem, match="在线列表"):
        adapter.screenshot(SERIAL)
    assert adapter.discover()["available"] is True
    assert adapter.screenshot(SERIAL) == image_png


@pytest.mark.parametrize("failure, message", [
    (subprocess.TimeoutExpired("fake", 1), "超时"),
    (OSError(), "无法运行"),
    (b"invalid listing", "有效设备列表"),
    (b"x" * (64 * 1024 + 1), "上限"),
    (result(ONLINE, stderr=b"x" * (64 * 1024 + 1)), "上限"),
    (result("text instead of bytes"), "无效输出"),
    (result(returncode=1), "断开"),
])
def test_discover_failure_clears_stale_authorization(executable, failure, message):
    runner = FakeRunner(ONLINE, failure)
    adapter = MuMuAdb(executable, runner)
    adapter.discover()
    report = adapter.discover()
    assert report == {"available": False, "executable": str(executable), "devices": [], "message": report["message"]}
    assert message in report["message"]
    with pytest.raises(AdbProblem, match="在线列表"):
        adapter.screenshot(SERIAL)


def test_devices_exact_output_limit_is_accepted(executable):
    raw = ONLINE + b" " * (adb.MAX_DEVICES_BYTES - len(ONLINE))
    assert MuMuAdb(executable, FakeRunner(raw)).discover()["available"] is True


@pytest.mark.parametrize("extra, accepted", [(0, True), (1, False)])
def test_png_output_boundary(executable, image_png, extra, accepted):
    # PNG permits trailing bytes; verify the actual 20 MiB boundary independently of decoding.
    raw = image_png + b"\0" * (adb.MAX_PNG_BYTES + extra - len(image_png))
    runner = FakeRunner(ONLINE, ONLINE, raw)
    adapter = MuMuAdb(executable, runner)
    adapter.discover()
    if accepted:
        assert adapter.screenshot(SERIAL) == raw
    else:
        with pytest.raises(AdbProblem, match="上限"):
            adapter.screenshot(SERIAL)


def test_missing_adb_has_clear_chinese_status(monkeypatch):
    monkeypatch.delenv("WANGCHUAN_ADB", raising=False)
    monkeypatch.setattr(adb, "_mumu_candidates", lambda: [])
    monkeypatch.setattr(adb.shutil, "which", lambda name: None)
    report = MuMuAdb(runner=FakeRunner()).discover()
    assert report["available"] is False and report["executable"] is None
    assert "未找到 ADB" in report["message"]


@pytest.mark.parametrize("path", ["relative/adb.exe", "/missing/adb.exe", "", "--help"])
def test_invalid_environment_override_does_not_fall_back(monkeypatch, path):
    monkeypatch.setenv("WANGCHUAN_ADB", path)
    monkeypatch.setattr(adb.shutil, "which", lambda name: pytest.fail("must not fall back"))
    report = MuMuAdb(runner=FakeRunner()).discover()
    assert report["available"] is False
    assert "绝对路径" in report["message"]


def test_constructor_override_then_environment_then_mumu_then_path(monkeypatch, executable, tmp_path):
    other = tmp_path / "other-adb.exe"
    other.touch()
    monkeypatch.setenv("WANGCHUAN_ADB", str(other))
    monkeypatch.setattr(adb, "_mumu_candidates", lambda: [executable])
    monkeypatch.setattr(adb.shutil, "which", lambda name: pytest.fail("MuMu preferred"))
    assert MuMuAdb(executable, FakeRunner(ONLINE)).discover()["executable"] == str(executable)
    assert MuMuAdb(runner=FakeRunner(ONLINE)).discover()["executable"] == str(other)
    monkeypatch.delenv("WANGCHUAN_ADB")
    assert MuMuAdb(runner=FakeRunner(ONLINE)).discover()["executable"] == str(executable)
    monkeypatch.setattr(adb, "_mumu_candidates", lambda: [])
    monkeypatch.setattr(adb.shutil, "which", lambda name: str(other))
    assert MuMuAdb(runner=FakeRunner(ONLINE)).discover()["executable"] == str(other)


def test_windows_known_mumu_path_is_checked_without_scanning(monkeypatch, tmp_path):
    monkeypatch.setattr(adb, "os", SimpleNamespace(name="nt", environ={"ProgramFiles": str(tmp_path)}))
    monkeypatch.setattr(adb, "_mumu_registry_dirs", lambda: [])
    executable = tmp_path / "Netease/MuMuPlayer-12.0/shell/adb.exe"
    executable.parent.mkdir(parents=True)
    executable.touch()
    monkeypatch.setattr(adb.shutil, "which", lambda name: pytest.fail("bundled ADB preferred"))
    monkeypatch.setattr(Path, "rglob", lambda *args: pytest.fail("must not scan disks"))
    candidates = adb._mumu_candidates()
    assert candidates[0] == executable
    assert len(candidates) <= 42
    assert MuMuAdb(runner=FakeRunner(ONLINE)).discover()["executable"] == str(executable)


def test_windows_mumu_nx_registry_path_is_checked(monkeypatch, tmp_path):
    install_dir = tmp_path / "MuMuPlayer"
    executable = install_dir / "nx_main/adb.exe"
    executable.parent.mkdir(parents=True)
    executable.touch()
    monkeypatch.setattr(adb, "os", SimpleNamespace(name="nt", environ={}))
    monkeypatch.setattr(adb, "_mumu_registry_dirs", lambda: [install_dir])
    candidates = [path for path in adb._mumu_candidates() if path == executable]
    assert candidates == [executable]


@pytest.mark.parametrize("environment", [
    {},
    {"ProgramW6432": r"C:\Program Files", "ProgramFiles": r"C:\Program Files",
     "ProgramFiles(x86)": r"C:\Program Files (x86)"},
    {"ProgramW6432": r"D:\Apps", "ProgramFiles": r"D:\Apps",
     "ProgramFiles(x86)": r"D:\Apps (x86)"},
])
def test_registry_candidates_survive_limit_with_nondefault_roots(monkeypatch, environment):
    installs = [PureWindowsPath(r"F:\Emulators\MuMuPlayer"), PureWindowsPath(r"G:\MuMu Nx")]
    monkeypatch.setattr(adb, "os", SimpleNamespace(name="nt", environ=environment))
    monkeypatch.setattr(adb, "Path", PureWindowsPath)
    monkeypatch.setattr(adb, "_mumu_registry_dirs", lambda: installs)
    candidates = adb._mumu_candidates()
    expected = [directory / relative for directory in installs
                for relative in ("nx_main/adb.exe", "shell/adb.exe")]
    assert candidates[:4] == expected
    assert all(candidates.count(candidate) == 1 for candidate in expected)
    assert len(candidates) <= 42
    assert PureWindowsPath(r"C:\Program Files\Netease\MuMuPlayer-12.0\shell\adb.exe") in candidates


@pytest.mark.parametrize("pixel_limit", [2, 5])
def test_screenshot_rejects_excessive_pixel_dimensions(monkeypatch, executable, image_png, pixel_limit):
    monkeypatch.setattr(adb, "MAX_IMAGE_PIXELS", pixel_limit)
    runner = FakeRunner(ONLINE, ONLINE, image_png)
    adapter = MuMuAdb(executable, runner)
    adapter.discover()
    with pytest.raises(AdbProblem, match="像素大小"):
        adapter.screenshot(SERIAL)


def test_constructor_rejects_relative_path(monkeypatch):
    monkeypatch.setenv("WANGCHUAN_ADB", "/another/adb.exe")
    assert "绝对路径" in MuMuAdb(Path("adb.exe"), FakeRunner()).discover()["message"]


def test_windows_console_options(monkeypatch):
    monkeypatch.setattr(adb.os, "name", "nt")
    monkeypatch.setattr(adb.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    assert adb._popen_options() == {"creationflags": 0x08000000}


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_default_runner_enforces_output_limits_while_reading(stream):
    code = f"import sys; sys.{stream}.buffer.write(b'x' * 1000000); sys.{stream}.flush()"
    with pytest.raises(AdbProblem, match="上限"):
        adb._run_bounded([sys.executable, "-I", "-c", code], timeout=2, max_output=512)


def test_default_runner_exact_limit_and_no_shell(monkeypatch):
    original = adb.subprocess.Popen
    observed = []

    def popen(argv, **options):
        observed.append(options)
        return original(argv, **options)

    monkeypatch.setattr(adb.subprocess, "Popen", popen)
    response = adb._run_bounded(
        [sys.executable, "-I", "-c", "import sys; sys.stdout.buffer.write(b'x' * 512)"],
        timeout=2, max_output=512,
    )
    assert response.stdout == b"x" * 512 and response.returncode == 0
    assert observed[0]["shell"] is False
    assert observed[0]["stdin"] == subprocess.DEVNULL


def test_default_runner_timeout_kills_child_with_bounded_cleanup(monkeypatch):
    original = adb.subprocess.Popen
    children = []

    def popen(argv, **options):
        child = original(argv, **options)
        children.append(child)
        return child

    monkeypatch.setattr(adb.subprocess, "Popen", popen)
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        adb._run_bounded([sys.executable, "-I", "-c", "import time; time.sleep(30)"],
                         timeout=0.1, max_output=512)
    assert time.monotonic() - started < 1.5
    assert children[0].poll() is not None


def test_inherited_pipe_and_unresponsive_wait_never_block_cleanup(monkeypatch):
    release = threading.Event()
    closed = [threading.Event(), threading.Event()]

    class BlockedPipe:
        def __init__(self, index):
            self.index = index

        def read1(self, size):
            release.wait(2)
            return b""

        def close(self):
            closed[self.index].set()

    class ExitedProcess:
        stdout, stderr = BlockedPipe(0), BlockedPipe(1)
        returncode = 0

        def poll(self):
            return 0

        def wait(self, timeout):
            assert timeout <= 0.2
            raise subprocess.TimeoutExpired("fake", timeout)

    monkeypatch.setattr(adb.subprocess, "Popen", lambda *args, **kwargs: ExitedProcess())
    started = time.monotonic()
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            adb._run_bounded(["fake-adb"], timeout=0.05, max_output=512)
        assert time.monotonic() - started < 0.5
    finally:
        release.set()
        assert all(event.wait(1) for event in closed)
