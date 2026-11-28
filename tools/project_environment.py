"""Native environment inspection and project .venv creation (standard library)."""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import venv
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
