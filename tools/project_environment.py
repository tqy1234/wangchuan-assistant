"""Native environment inspection and project .venv creation (standard library)."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import venv
import zipfile
from datetime import datetime
from pathlib import Path


def inspect_environment(root: Path) -> dict:
    conda = shutil.which("conda")
    candidates = [os.environ.get("CONDA_EXE"), str(Path.home() / "miniconda3/bin/conda"),
                  str(Path.home() / "anaconda3/bin/conda"), str(Path.home() / "miniforge3/bin/conda")]
    if sys.platform == "darwin":
        candidates += ["/opt/anaconda3/bin/conda", "/opt/miniconda3/bin/conda", "/opt/homebrew/bin/conda"]
    if not conda:
        conda = next((candidate for candidate in candidates if candidate and Path(candidate).is_file()), None)
    result = {"os": platform.system(), "architecture": platform.machine(), "python": sys.executable,
              "python_version": platform.python_version(), "conda_executable": conda,
              "active_conda_environment": os.environ.get("CONDA_DEFAULT_ENV"),
              "conda_environments": [], "project_venv_exists": (root / ".venv").exists(),
              "node": shutil.which("node"), "npm": shutil.which("npm")}
    if conda:
        try:
            output = subprocess.run([conda, "env", "list", "--json"], check=True,
                                    capture_output=True, text=True, timeout=15)
            result["conda_environments"] = json.loads(output.stdout).get("envs", [])
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            result["conda_inspection_error"] = str(exc)
    return result


def prepare_venv(root: Path, no_install: bool = False, recreate: bool = False) -> Path:
    if not (3, 11) <= sys.version_info[:2] < (3, 14):
        raise ValueError("请用 Python 3.11—3.13（建议 3.12）运行；可先用 --doctor 查看已有 Conda 环境。")
    folder = root / ".venv"
    if recreate and folder.exists():
        backup = root / (".venv.backup-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
        folder.rename(backup)
        print(f"旧环境已保留为 {backup.name}", flush=True)
    python = folder / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if folder.exists() and not python.exists():
        raise ValueError(".venv 已存在但解释器不可用，请加 --recreate-venv 重建，旧环境会保留。")
    if not folder.exists():
        if no_install:
            raise ValueError("尚无项目 .venv，请先运行 --setup-only。")
        venv.EnvBuilder(with_pip=True).create(folder)
    probe = 'import sys,platform,json;print(json.dumps({"platform":sys.platform,"machine":platform.machine(),"prefix":sys.prefix,"version":list(sys.version_info[:2])}))'
    try:
        output = subprocess.run([str(python), "-I", "-c", probe], check=True, capture_output=True,
                                text=True, timeout=15)
        actual = json.loads(output.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise ValueError("项目 .venv 无法运行，请加 --recreate-venv 在本机重建。") from exc
    if (actual["platform"] != sys.platform or actual["machine"] != platform.machine()
            or Path(actual["prefix"]).resolve() != folder.resolve()
            or not (3, 11) <= tuple(actual["version"]) < (3, 14)):
        raise ValueError("项目 .venv 与当前系统、架构或 Python 版本不匹配，请加 --recreate-venv。")
    if not no_install:
        install = [str(python), "-m", "pip", "install", "--break-system-packages"]
        lock = root / "backend/requirements.lock"
        if lock.exists():
            subprocess.run([*install, "--require-hashes", "-r", str(lock)], cwd=root, check=True)
            subprocess.run([*install, "--no-deps", "-e", str(root / "backend")], cwd=root, check=True)
        else:
            subprocess.run([*install, "-e", f"{root / 'backend'}[dev]"], cwd=root, check=True)
    return python


MINIMUM_NODE = (20, 19)
_NODE_INDEX = "https://nodejs.org/dist/latest-v22.x/"


def node_version(text: str) -> tuple[int, ...]:
    numbers = text.strip().lstrip("v").split(".")
    if len(numbers) < 2 or not all(piece.isdigit() for piece in numbers[:2]):
        raise ValueError(f"无法识别 Node.js 版本：{text.strip()}")
    return tuple(int(piece) for piece in numbers[:2])


def node_archive(listing: str, arch: str) -> tuple[str, str]:
    """Return the sha256 and official zip name for one Windows architecture."""
    chosen = None
    for line in listing.splitlines():
        pieces = line.split()
        if len(pieces) != 2:
            continue
        digest, name = pieces[0], pieces[1].lstrip("*")
        if name.startswith("node-v") and name.endswith(f"-{arch}.zip"):
            if chosen:
                raise ValueError("Node.js 版本清单包含多个安装包，已停止下载。")
            chosen = digest, name
    if not chosen or len(chosen[0]) != 64:
        raise ValueError("Node.js 版本清单里没有可用的 Windows 安装包。")
    return chosen


def _windows_node_arch() -> str:
    machine = platform.machine().lower()
    if machine in {"amd64", "x86_64"}:
        return "win-x64"
    if machine in {"arm64", "aarch64"}:
        return "win-arm64"
    raise ValueError("当前 Windows 架构没有可自动下载的 Node.js 安装包，请安装 Node.js 22 或 24 LTS。")


def _argv(program: Path, *args: str) -> list[str]:
    if os.name == "nt" and program.suffix.lower() in {".cmd", ".bat"}:
        return ["cmd.exe", "/d", "/c", str(program), *args]
    return [str(program), *args]


def _usable_node(node: Path, npm: Path) -> tuple[str, str] | None:
    if not node.is_file() or not npm.is_file():
        return None
    try:
        reported = subprocess.run(_argv(node, "--version"), check=True, capture_output=True,
                                  text=True, timeout=15).stdout
        if node_version(reported) < MINIMUM_NODE:
            return None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return str(node), str(npm)


def _system_node() -> tuple[str, str] | None:
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        return None
    return _usable_node(Path(node), Path(npm))


def _local_node(root: Path) -> tuple[str, str] | None:
    for node in sorted((root / ".node").glob("node-v*-win-*/node.exe")):
        found = _usable_node(node, node.with_name("npm.cmd"))
        if found:
            return found
    return None


def _download(url: str, destination: Path, digest: str) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "wangchuan-start"})
    hasher = hashlib.sha256()
    try:
        with urllib.request.urlopen(request, timeout=180) as response, destination.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                hasher.update(chunk)
                output.write(chunk)
    except (OSError, urllib.error.URLError) as exc:
        destination.unlink(missing_ok=True)
        raise ValueError("下载 Node.js 失败，请检查网络后重试，或自行安装 Node.js 22 或 24 LTS。") from exc
    if hasher.hexdigest() != digest:
        destination.unlink(missing_ok=True)
        raise ValueError("Node.js 安装包校验失败，已删除，请重试。")


def _extract_node(archive: Path, destination: Path) -> None:
    root = destination.resolve()
    with zipfile.ZipFile(archive) as package:
        for info in package.infolist():
            target = (destination / info.filename).resolve()
            if target != root and root not in target.parents:
                raise ValueError("Node.js 安装包路径无效，已停止解压。")
        package.extractall(destination)


def ensure_node(root: Path) -> tuple[str, str]:
    """Use Node.js 22/24 from PATH, or the project's .node copy. Download 22 on Windows if neither exists."""
    found = _system_node() or _local_node(root)
    if found:
        return _activate_node(found)
    if sys.platform != "win32":
        raise ValueError("构建网页需要 Node.js 22/24 LTS；已有打包网页可加 --no-build 启动。")
    folder = root / ".node"
    folder.mkdir(exist_ok=True)
    print("未找到 Node.js 22/24，正在下载官方 Node.js 22 到项目 .node …", flush=True)
    try:
        listing = urllib.request.urlopen(_NODE_INDEX + "SHASUMS256.txt", timeout=30).read().decode("utf-8")
    except (OSError, urllib.error.URLError) as exc:
        raise ValueError("下载 Node.js 版本清单失败，请检查网络后重试，或自行安装 Node.js 22 或 24 LTS。") from exc
    digest, name = node_archive(listing, _windows_node_arch())
    package = folder / name
    try:
        _download(_NODE_INDEX + name, package, digest)
        _extract_node(package, folder)
    finally:
        package.unlink(missing_ok=True)
    found = _local_node(root)
    if not found:
        raise ValueError("Node.js 已下载但无法运行，请删除 .node 后重试。")
    print("Node.js 22 已准备好，下次启动会直接复用。", flush=True)
    return _activate_node(found)


def _activate_node(found: tuple[str, str]) -> tuple[str, str]:
    """Put this Node ahead of PATH so npm package scripts can call `node`."""
    directory = str(Path(found[0]).parent)
    current = os.environ.get("PATH", "")
    if not current.lower().startswith(directory.lower()):
        os.environ["PATH"] = directory + os.pathsep + current
    return found
