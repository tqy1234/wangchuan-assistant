from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .local_paths import default_data_dir


PROJECT_ROOT = Path(__file__).resolve().parents[3]
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_REQUEST_BYTES = 100 * 1024 * 1024
MAX_FILES = 20
MAX_IMAGE_PIXELS = 40_000_000



@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=default_data_dir)
    receiver_host: str | None = field(default_factory=lambda: os.environ.get('WANGCHUAN_RECEIVER_HOST') or None)
    receiver_port: int = field(default_factory=lambda: int(os.environ.get('WANGCHUAN_RECEIVER_PORT', '8766')))
    catalog_bundle: Path = field(
        default_factory=lambda: Path(__file__).parent / "data" / "catalog.json"
    )
    frontend_dist: Path = field(default_factory=lambda: PROJECT_ROOT / "frontend" / "dist")
    allowed_origins: tuple[str, ...] = (
        "http://127.0.0.1:8765", "http://localhost:8765",
        "http://127.0.0.1:5173", "http://localhost:5173",
    )

    @property
    def database_path(self) -> Path:
        return self.data_dir / "assistant.db"

    def prepare_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        for name in ("evidence", "staging", "assets", "models", "backups"):
            (self.data_dir / name).mkdir(exist_ok=True)
