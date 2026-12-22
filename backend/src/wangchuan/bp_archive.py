"""Read-only private BP archive. Independent from the ingest watcher and upload receipts."""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time
from tempfile import TemporaryFile

from .capture_pages import decode_png

from wangchuan_collector.bp_cos import PREFIX, MAX_IMAGE
from wangchuan_collector.bp_manifest import MAX_MANIFEST, parse_manifest, redirected

MANIFESTS = PREFIX + 'manifests/'


def _parse(key, raw):
    session = key.rsplit('/', 1)[-1].removesuffix('.json')
    manifest = parse_manifest(raw, session)
    if key != f"{MANIFESTS}{manifest['collector_id']}/{session}.json" or len(raw) > MAX_MANIFEST:
        raise ValueError('清单与来源不符或超过限制')
    return manifest


class Archive:
    def __init__(self, directory, objects, *, capacity=128 * 1024**2, ttl=3600, clock=time.time):
        if capacity < 0 or ttl <= 0:
            raise ValueError('缓存配置无效')
        self.capacity, self.ttl, self.clock = capacity, ttl, clock
        root = Path(directory)
        root.mkdir(mode=0o700, exist_ok=True, parents=True)
        self.path = root / 'bp-archive-v1.sqlite3'
        if redirected(root) or redirected(self.path):
            raise ValueError('归档目录和索引不能为链接')
        self.objects = objects
        self.source = f'{objects.region}/{objects.bucket}/'
        with self._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS clips (
                source TEXT PRIMARY KEY, raw BLOB NOT NULL, digest TEXT NOT NULL, receipt TEXT)''')

            db.execute('''CREATE TABLE IF NOT EXISTS cache (
                source TEXT PRIMARY KEY, created REAL, expires REAL, body BLOB)''')
            self._trim(db)

    def _trim(self, db):
        now = self.clock()
        db.execute('DELETE FROM cache WHERE expires<=? OR created<=? OR created>?',
                   (now, now - self.ttl, now))
        db.execute('''DELETE FROM cache WHERE source IN (
            SELECT source FROM (
                SELECT source, sum(length(body)) OVER (ORDER BY created DESC, rowid DESC) total
                FROM cache
            ) WHERE total>?)''', (self.capacity,))

    @contextmanager
    def _db(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            yield db

    def sync(self):
        keys = []
        for key in self.objects.list_keys(MANIFESTS):
            raw = self.objects.get(key, MAX_MANIFEST)
            _parse(key, raw)
            with self._db() as db:
                db.execute('INSERT OR IGNORE INTO clips VALUES (?, ?, ?, NULL)',
                           (self.source + key, raw, sha256(raw).hexdigest()))
                if db.execute('SELECT raw FROM clips WHERE source=?',
                              (self.source + key,)).fetchone()[0] != raw:
                    raise ValueError('已发布清单发生变化')
            keys.append(key)
        return keys

    def inspect(self, key):
        with self._db() as db:
            row = db.execute('SELECT raw, digest, receipt FROM clips WHERE source=?',
                             (self.source + key,)).fetchone()
        if not row or sha256(row[0]).hexdigest() != row[1]:
            raise ValueError('清单未索引或已损坏')
        manifest = _parse(key, row[0])
        images = [dict(sha256=d, key=f'{PREFIX}images/{d}.png', size=None, status='pending')
                  for d in dict.fromkeys(f['image_sha256'] for f in manifest['frames'])]
        receipt = json.loads(row[2]) if row[2] else None
        if receipt:
            if (receipt['source'] != self.source + key or receipt['manifest_sha256'] != row[1]
                    or receipt['sizes'].keys() != {i['sha256'] for i in images}):
                raise ValueError('回执与清单不匹配')
            for image in images:
                image.update(size=receipt['sizes'][image['sha256']], status='verified')
        return dict(manifest=manifest, manifest_sha256=row[1], images=images,
                    receipt=receipt)

    @staticmethod
    def _check(image, data):
        if (len(data) > MAX_IMAGE or image['size'] not in (None, len(data))
                or sha256(data).hexdigest() != image['sha256']):
            raise ValueError('截图摘要或长度不符')
        decode_png(data).close()
        return data

    def fetch(self, key, sequence):
        record = self.inspect(key)
        frames = record['manifest']['frames']
        if not 1 <= sequence <= len(frames):
            raise ValueError('帧序号超出范围')
        digest = frames[sequence - 1]['image_sha256']
        image = next(i for i in record['images'] if i['sha256'] == digest)
        source = self.source + image['key']
        with self._db() as db:
            self._trim(db)
            row = db.execute('SELECT body FROM cache WHERE source=?', (source,)).fetchone()
        if row and sha256(row[0]).hexdigest() == digest:
            return self._check(image, row[0])
        body = self._check(image, self.objects.get(image['key'], MAX_IMAGE))
        if len(body) <= self.capacity:
            now = self.clock()
            with self._db() as db:
                db.execute('INSERT OR REPLACE INTO cache VALUES (?, ?, ?, ?)',
                           (source, now, now + self.ttl, body))
                self._trim(db)
        return body

    def verify(self, key):
        return self._audit(key, restore=False)

    def restore_check(self, key):
        return self._audit(key, restore=True)

    def _audit(self, key, *, restore):
        record = self.inspect(key)
        previous = record['receipt']
        if restore and not previous:
            raise ValueError('请先完成整局核验')
        source = self.source + key
        with self._db() as db:
            db.execute('UPDATE clips SET receipt=NULL WHERE source=?', (source,))
        raw = self.objects.get(key, MAX_MANIFEST)
        if sha256(raw).hexdigest() != record['manifest_sha256']:
            raise ValueError('已发布清单发生变化')
        sizes = {}
        for image in record['images']:
            data = self.objects.get(image['key'], MAX_IMAGE)
            if restore:
                with TemporaryFile(dir=self.path.parent) as staging:
                    staging.write(data)
                    staging.seek(0)
                    data = staging.read(MAX_IMAGE + 1)
            self._check(image, data)
            sizes[image['sha256']] = len(data)
        receipt = dict(source=source, manifest_sha256=record['manifest_sha256'], sizes=sizes,
                       verified_at=previous['verified_at'] if restore else self.clock(),
                       restored_at=self.clock() if restore else None)
        with self._db() as db:
            db.execute('UPDATE clips SET receipt=? WHERE source=?', (json.dumps(receipt), source))
        return receipt


def main(argv=None, *, objects=None):
    import argparse
    import sys
    from wangchuan_collector.bp_cos import CosObjects

    parser = argparse.ArgumentParser(description='只读 BP 图片归档核验')
    parser.add_argument('--directory', required=True, help='独立的私有索引与缓存目录')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('sync', help='只同步清单')
    for command in ('inspect', 'verify', 'restore-check', 'fetch'):
        sub = commands.add_parser(command)
        sub.add_argument('key', help='sync 返回的完整清单键')
        if command == 'fetch':
            sub.add_argument('sequence', type=int, help='从 1 开始的帧序号，PNG 输出到管道')
    args = parser.parse_args(argv)
    try:
        archive = Archive(args.directory, objects if objects is not None else CosObjects.from_env())
        if args.command == 'sync':
            result = archive.sync()
        elif args.command == 'fetch':
            if sys.stdout.isatty():
                parser.error('请将 PNG 输出通过二进制管道发送到查看器')
            sys.stdout.buffer.write(archive.fetch(args.key, args.sequence))
            return 0
        else:
            action = {'inspect': archive.inspect, 'verify': archive.verify,
                      'restore-check': archive.restore_check}[args.command]
            result = action(args.key)
        print(json.dumps(result))
        return 0
    except Exception:
        print('操作未完成，请检查只读权限、网络、索引、回执和图片完整性。请保留原件。', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
