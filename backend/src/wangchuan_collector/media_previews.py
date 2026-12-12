"""Disposable bounded report previews; immutable original PNGs remain untouched."""
from __future__ import annotations

import hashlib
import io
from pathlib import Path
import threading

from PIL import Image
from .store import atomic_write

PREVIEW_BYTES = 64 * 1024 * 1024
MAX_PIXELS = 16 * 1024 * 1024


class MediaPreviews:
    def __init__(self, directory, *, max_bytes=PREVIEW_BYTES):
        if type(max_bytes) is not int or max_bytes < 1:
            raise ValueError('positive preview budget required')
        self.directory = Path(directory)
        self.max_bytes = max_bytes
        self.ready = False
        self.lock = threading.Lock()  # Only one full-resolution decode at a time.

    def get(self, original):
        original = Path(original)
        if not self.lock.acquire(timeout=2):
            raise OSError('preview worker busy')
        try:
            stat = original.stat()
            # Captured source paths are immutable; stat changes invalidate disposable previews.
            key = hashlib.sha256(repr(('preview-v1', str(original.resolve()), stat.st_size,
                                      stat.st_mtime_ns)).encode()).hexdigest()
            self.directory.mkdir(parents=True, exist_ok=True)
            if not self.ready:
                for partial in self.directory.glob('.writing-*'):
                    partial.unlink(missing_ok=True)
                self.ready = True
            target = self.directory / (key + '.jpg')
            if target.is_file():
                return target.read_bytes()
            with Image.open(original) as image:
                if image.format != 'PNG' or image.width * image.height > MAX_PIXELS:
                    raise ValueError('unsupported preview source')
                image.thumbnail((640, 360), Image.Resampling.LANCZOS)
                with io.BytesIO() as buffer:
                    image.convert('RGB').save(buffer, format='JPEG', quality=75, optimize=True)
                    data = buffer.getvalue()
            # This directory holds derived files only, never queue evidence.
            entries = sorted(self.directory.glob('*.jpg'), key=lambda p: p.stat().st_mtime_ns)
            size = sum(p.stat().st_size for p in entries)
            for path in entries:
                if size + len(data) <= self.max_bytes:
                    break
                count = path.stat().st_size
                path.unlink()
                size -= count
            if len(data) <= self.max_bytes:
                atomic_write(target, data)
            return data
        finally:
            self.lock.release()
