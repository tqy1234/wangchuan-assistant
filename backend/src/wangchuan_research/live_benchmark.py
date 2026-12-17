"""Synthetic engine benchmark. No screenshots, workspace, Tk drawing or personal records."""
import argparse
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from math import ceil
import os
from threading import Thread
from time import monotonic

from .coach import Coach
from .live import LiveEngine


@contextmanager
def _loopback(scenario):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            context = json.loads(body['messages'][1]['content'])
            choice = dict(name=context['legal'][0], reason='已列入可选', risk='手序未知',
                          conditions=['局面不变'], fact_ids=['F1'], comparison_ids=[])
            response = dict(context_sha256=context['context_sha256'], claims=[],
                            candidates=[] if scenario['index'] == 6 else [choice])
            if scenario['index'] == 7:
                scenario['offset'] += 4  # Inject a late response without sleeping.
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(dict(choices=[dict(message=dict(content=json.dumps(response)))])).encode())

    with HTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(.01,))
        thread.start()
        try:
            yield dict(endpoint=f'http://127.0.0.1:{server.server_port}', model='synthetic')
        finally:
            server.shutdown()
            thread.join()


def _distribution(values):
    samples = sorted(v for v in values if v is not None)
    return dict(n=len(samples), **{f'p{p}': samples[ceil(len(samples) * p / 100) - 1] if samples else None
                                  for p in (50, 95)})


def summarize(rows):
    """Nearest-rank latency for reached stages, coverage over all observed hands."""
    total = len(rows)
    shown = sum(r['local'] == 'ranked' and r['local_ms'] is not None for r in rows)
    explained = sum(r['remote'] == 'shown' for r in rows)
    latency = {k: _distribution(r[k] for r in rows) for k in
               ('recognized_ms', 'local_ms', 'response_ms', 'validated_ms', 'explanation_ms')}
    latency['recognition_to_local_ms'] = _distribution(
        r['local_ms'] - r['recognized_ms'] for r in rows if r['local_ms'] is not None)
    return dict(hands=total, local=dict(Counter(r['local'] for r in rows)),
                remote=dict(Counter(r['remote'] for r in rows)), latency=latency,
                coverage=shown / total if total else None, explained_by_4s=explained / total if total else None)


def benchmark(mode, hands, *, allow_real=False):
    from contextlib import nullcontext

    if mode not in ('offline', 'mock', 'real') or not 1 <= hands <= 1000:
        raise ValueError('请选择有效模式及 1 至 1000 手')
    scenario = dict(offset=0)
    service = nullcontext(None)
    if mode == 'mock':
        service = _loopback(scenario)
    elif mode == 'real':
        args = {field: os.environ.get('WC_LIVE_' + field.upper()) for field in ('endpoint', 'model', 'api_key')}
        if not allow_real or not all(args.values()):
            raise ValueError('真实服务需 --allow-real 及 WC_LIVE_ENDPOINT、WC_LIVE_MODEL、WC_LIVE_API_KEY')
        service = nullcontext(args)

    engine = LiveEngine(Coach(None), clock=lambda: monotonic() + scenario['offset'])
    fields = dict(demo=True, actor='our', stage='pick', side='left',
                  pool=['勾践', '刘禹锡', '王羲之'], our=['李白', '杜甫', '王昭君', '武则天'],
                  opponent=['苏轼', '李清照', '嬴政', '韩非'])
    with service as config:
        for i in range(hands):
            index = scenario['index'] = i % 10
            hand_id = f'synthetic-{i}'
            if index == 9:
                engine.miss(hand_id)
                continue
            board = fields | dict(banned_our=['刘禹锡']) if index == 8 else fields
            token = engine.observe(hand_id, 10, board)
            view = engine.view(token)
            if not view or not engine.displayed(token):
                continue
            if config and view['candidates'] and engine.explain(token, consent=True, **config):
                updated = engine.view(token)
                if updated and updated['explanation']:
                    engine.displayed(token, explanation=True)
    rows = engine.metrics()
    return dict(mode=mode, scope='合成局面，模拟识别及绘制。每十手注入一手缺证、一手未识别。'
                + ('模拟 HTTP 另注入一手拒答和一手时钟延迟 4 秒。' if mode == 'mock' else ''),
                **summarize(rows), records=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=['offline', 'mock', 'real'], default='offline')
    parser.add_argument('--hands', type=int, default=10)
    parser.add_argument('--allow-real', action='store_true', help='授权最多每手一次真实模型调用，可能产生费用')
    args = parser.parse_args()
    try:
        result = benchmark(args.mode, args.hands, allow_real=args.allow_real)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
