"""Lightweight, conservative page hints. No character recognition or weights."""
from __future__ import annotations

import io
import json
import os
import tempfile
from pathlib import Path
from threading import RLock

from PIL import Image, ImageFilter, ImageStat

from .annotation_types import WorkflowProblem
from .config import MAX_FILE_BYTES, MAX_IMAGE_PIXELS, Settings
from .workflow_files import immutable_file

PAGE_TYPES = ('bp', 'versus', 'result', 'history', 'battle')
VERSION = 'page_regions_v1'
REGIONS = {
    'bp': ((0, 0, 1, .12), (0, .9, 1, 1), (.46, .18, .54, .8)),
    'versus': ((0, 0, 1, .13), (.44, .25, .56, .8), (0, .91, 1, 1)),
    'result': ((.12, .02, .88, .27), (0, .88, 1, 1)),
    'history': ((0, 0, 1, .13), (0, .18, .12, .95)),
    'battle': ((0, 0, .22, .15), (.78, 0, 1, .15), (0, .88, 1, 1)),
}


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode='w', encoding='utf-8') as out:
            temporary = Path(out.name)
            json.dump(value, out, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
        temporary.replace(path)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def decode_png(raw: bytes) -> Image.Image:
    if len(raw) > MAX_FILE_BYTES or not raw.startswith(b'\x89PNG\r\n\x1a\n'):
        raise WorkflowProblem('采集截图不是有效 PNG 或超过 20 MiB', 422)
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS or getattr(image, 'is_animated', False):
                raise ValueError('size')
            image.load()
            return image.convert('RGB')
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise WorkflowProblem('采集截图损坏或像素过大', 422) from exc


def signature(image: Image.Image) -> list[int]:
    return list(image.convert('L').resize((64, 36), Image.Resampling.BILINEAR).tobytes())


def difference(left: list[int], right: list[int]) -> float:
    return sum(abs(a - b) for a, b in zip(left, right)) / (255 * len(left))


def features(image: Image.Image, page: str) -> list[int]:
    result = []
    for x1, y1, x2, y2 in REGIONS[page]:
        crop = image.crop((round(x1 * image.width), round(y1 * image.height),
                           round(x2 * image.width), round(y2 * image.height)))
        small = crop.resize((20, 10), Image.Resampling.BILINEAR)
        result.extend(small.tobytes())
        result.extend(small.convert('L').filter(ImageFilter.FIND_EDGES).tobytes())
    return result


class PageProfiles:
    def __init__(self, data_dir: Path):
        self.settings = Settings(data_dir=data_dir)
        self.path = data_dir / 'capture' / 'page-profiles.json'
        self._lock = RLock()
        self.profiles: list[dict] = []
        self.message = '尚无页面模板，原图仍会持续保存；可在网页校准页面以启用候选归组。'
        source = self.path if self.path.exists() else Path(__file__).parent / 'data' / 'capture-page-profiles.json'
        if source.exists():
            try:
                if source.stat().st_size > 2 * 1024 * 1024:
                    raise ValueError('size')
                value = json.loads(source.read_text(encoding='utf-8'))
                if value['version'] != VERSION or not isinstance(value['profiles'], list) or len(value['profiles']) > 20:
                    raise ValueError('version')
                for item in value['profiles']:
                    self._validate(item)
                self.profiles = value['profiles']
                self.message = ''
            except (OSError, ValueError, KeyError, TypeError):
                self.message = '页面模板文件无效，已停用分类；原图仍会保存，请重新校准。'
        self._revision = self._snapshot(self.profiles)

    def _snapshot(self, profiles: list[dict]) -> str:
        raw = json.dumps(profiles, sort_keys=True, separators=(',', ':')).encode()
        _, digest = immutable_file(self.settings, 'assets/capture-profile-configs', raw, '.json')
        return digest

    @staticmethod
    def _validate(item: dict) -> None:
        page = item['page_type']
        if page not in PAGE_TYPES or not .4 < item['aspect'] < 5:
            raise ValueError('profile')
        if not isinstance(item.get('source_sha256'), str) or len(item['source_sha256']) != 64:
            raise ValueError('source')
        values = item['features']
        if len(values) != len(REGIONS[page]) * 800 or not all(type(v) is int and 0 <= v <= 255 for v in values):
            raise ValueError('features')

    def calibrate(self, raw: bytes, page_type: str) -> dict:
        if page_type not in PAGE_TYPES:
            raise WorkflowProblem('页面类型无效')
        image = decode_png(raw)
        values = features(image, page_type)
        texture = ImageStat.Stat(image.convert('L').resize((64, 36))).stddev[0]
        if texture < 8:
            raise WorkflowProblem('画面纹理太少，请在游戏页面稳定显示后重新校准')
        source_path, source_hash = immutable_file(self.settings, 'assets/capture-pages', raw, '.png')
        profile = {'page_type': page_type, 'aspect': image.width / image.height,
                   'features': values, 'source_sha256': source_hash, 'source_relative_path': source_path}
        with self._lock:
            # Keep two examples per page, e.g. victory and defeat. This is configuration, not a match fact.
            others = [p for p in self.profiles if p['page_type'] != page_type]
            same = [p for p in self.profiles if p['page_type'] == page_type and p['source_sha256'] != profile['source_sha256']]
            updated = others + same[-1:] + [profile]
            revision = self._snapshot(updated)
            atomic_json(self.path, {'version': VERSION, 'profiles': updated})
            self.profiles = updated
            self._revision = revision
            self.message = ''
        return {'page_type': page_type, 'message': '页面模板已保存，之后自动使用；页面判断仍为候选。'}

    def classify(self, image: Image.Image) -> dict:
        with self._lock:
            profiles = list(self.profiles)
            revision = self._revision
        scores: dict[str, float] = {}
        cache = {}
        for profile in profiles:
            if abs((image.width / image.height) / profile['aspect'] - 1) > .08:
                continue
            page = profile['page_type']
            if page not in cache:
                cache[page] = features(image, page)
            score = max(0., 1. - 1.8 * difference(cache[page], profile['features']))
            scores[page] = max(score, scores.get(page, 0.))
        ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        if not ranked:
            return {'page_type': 'unknown', 'score': 0., 'profile_revision': revision, 'version': VERSION}
        page, score = ranked[0]
        margin = score - (ranked[1][1] if len(ranked) > 1 else 0.)
        return {'page_type': page if score >= .88 and margin >= .035 else 'unknown',
                'score': round(score, 5), 'profile_revision': revision, 'version': VERSION}
