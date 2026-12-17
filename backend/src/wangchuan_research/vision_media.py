"""Read one registered PNG and build a bounded, nickname-free card contact sheet."""
from pathlib import Path
import hashlib
import io
import re
from PIL import Image, ImageDraw

LAYOUT_VERSION = 'versus-card-text-16x9-v1'
MAX_SOURCE_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 16 * 1024 * 1024
POSITIONS = [(30,358),(193,232),(356,138),(520,85),(688,50),
             (763,640),(929,606),(1096,544),(1260,449),(1426,320)]


def resolve_image(root, session_id, frame):
    root = Path(root).expanduser().resolve()
    sha, fid = frame.get('sha256'), frame.get('frame_id')
    if not isinstance(sha, str) or not re.fullmatch('[a-f0-9]{64}', sha):
        raise ValueError('invalid source SHA')
    candidates = [root / 'evidence' / sha[:2] / (sha+'.png'),
                  root / 'media' / (sha+'.png'), root / 'images' / (sha+'.png')]
    if all(isinstance(x, str) and re.fullmatch('[A-Za-z0-9_-]{1,160}', x) for x in (session_id, fid)):
        candidates.append(root / 'images' / session_id / (fid+'.png'))
    for path in candidates:
        target = path.resolve()
        if not target.is_relative_to(root) or not target.is_file():
            continue
        with target.open('rb') as stream:
            data = stream.read(MAX_SOURCE_BYTES + 1)
        if len(data) > MAX_SOURCE_BYTES:
            raise ValueError('source PNG exceeds budget')
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError('source PNG fingerprint mismatch')
        return target, data
    raise FileNotFoundError('registered source PNG not found in selected media root')


def card_sheet(root, session_id, frame):
    path, data = resolve_image(root, session_id, frame)
    with Image.open(io.BytesIO(data)) as image:
        w, h = image.size
        if image.format != 'PNG' or w*h > MAX_PIXELS:
            raise ValueError('unsupported PNG dimensions')
        if w < 600 or h < 300 or abs((w/h)/(16/9)-1) > .03:
            raise ValueError('versus text layout requires calibrated 16:9 source')
        sheet = Image.new('RGB', (1000, 656), 'white')
        draw = ImageDraw.Draw(sheet)
        cells = []
        for index, (x, y) in enumerate(POSITIONS):
            box = [round(x*w/1600), round(y*h/900),
                   min(w,round((x+155)*w/1600)), min(h,round((y+235)*h/900))]
            side, slot = ('left' if index<5 else 'right'), index%5
            crop = image.crop(tuple(box)).convert('RGB')
            crop.thumbnail((200,300), Image.Resampling.LANCZOS)
            column, row = slot*200, (0 if side=='left' else 328)
            sheet.paste(crop, (column,row+28))
            draw.text((column+8,row+6), f'{side} slot {slot}', fill='black')
            cells.append({'screen_side':side,'slot_index':slot,'bbox_px':box,
                          'source_frame_id':frame['frame_id'],'source_sha256':frame['sha256']})
        output = io.BytesIO()
        sheet.save(output,format='JPEG',quality=90,optimize=True)
        jpeg = output.getvalue()
    if len(jpeg) > 2*1024*1024:
        raise ValueError('vision image exceeds request budget')
    return {'layout_version':LAYOUT_VERSION, 'frame_id':frame['frame_id'],
            'sha256':frame['sha256'],'width':w,'height':h,'cells':cells,
            'contact_sheet_sha256':hashlib.sha256(jpeg).hexdigest()}, jpeg, path
