"""Synthetic public report workflows. Never read the user's capture directory."""
from io import BytesIO
import json
from xml.etree import ElementTree as ET
from zipfile import ZipFile
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from test_manual_outcomes import OutcomeFixture, ReplayServer, ReplayStore
from test_replay_xlsx import read_rows
from wangchuan_replay.human_results import StaleOutcome


def review(record, report_revision):
    return dict(session_id=record['session_id'], record_key=record['record_key'],
                revision=record['revision'], report_revision=report_revision,
                record_sha256=record['content_sha256'], evidence_sha256=record['source_fingerprint'],
                fields=dict(our_screen_side='right', mode='金戈馆', version='测试版',
                            left=dict(name='对手', server='二区', lineup=['杜甫']),
                            right=dict(name='试用者', server='一区', lineup=['李白']),
                            ban_state='visible',
                            events=[dict(phase='ban', left=['王昭君'], right=[], frame=1, turn_no=None),
                                    dict(phase='pick', left=[], right=['李白', '刘邦'], frame=1, turn_no=None)]))


class MatchSheetTest(OutcomeFixture):
    def first_review(self):
        report = self.report()
        return review(report['records'][0], report['revision'])

    def test_stale_editor_rejected_after_candidate_disappears_and_returns(self):
        old = self.first_review()
        self.queue.frames[0]['page_hint'] = 'unknown'
        self.local.rebuild()
        self.queue.frames[0]['page_hint'] = 'bp'
        self.local.rebuild()
        current = self.first_review()
        self.assertEqual(old['revision'], current['revision'])
        self.assertNotEqual(old['report_revision'], current['report_revision'])
        for request in (old, current | dict(record_sha256='0' * 64)):
            with self.assertRaises(StaleOutcome):
                self.repository.set_review(request)
        self.assertEqual(self.repository.set_review(current), 2)

    def test_null_screen_side_preserves_screen_labels(self):
        from wangchuan_collector.match_page import portable_page
        from wangchuan_collector.match_sheet import match_sheets
        report = self.report()
        report['records'][0]['our_screen_side'] = None
        self.assertEqual(match_sheets(report)[0]['our_screen_side'], 'unknown')
        html = portable_page(report, {}).split('</header>', 1)[0]
        self.assertIn('画面左侧', html)
        self.assertIn('画面右侧', html)

    def test_one_turn_keeps_all_distinct_frames_after_unreferenced_pick(self):
        request = self.first_review()
        events = request['fields']['events']
        events[1].update(turn_no=1, frame=None)
        for frame, name in [(1, '杜甫'), (2, '苏轼'), (2, '秦观')]:
            events.append(dict(phase='pick', turn_no=1, left=[name], right=[], frame=frame))
        self.repository.set_review(request)
        server = ReplayServer(self.local, self.root)
        self.addCleanup(server.stop)
        query = '?' + urlencode(dict(session=request['session_id'], record_key=request['record_key']))
        html = urlopen(server.url() + query).read().decode()
        middle = html.split('第 1 轮', 1)[1].split('</small>', 1)[0]
        with self.subTest('web'):
            self.assertEqual(middle.count('#1'), 1)
            self.assertEqual(middle.count('#2'), 1)
            self.assertIn('08:00:01', middle)
            self.assertIn('08:00:02', middle)
        with ZipFile(BytesIO(urlopen(server.url('export.xlsx') + query).read())) as book:
            _, ban, pick, lineup = read_rows(ET.fromstring(book.read('xl/worksheets/sheet2.xml')))
            self.assertEqual(pick[1:6], ['李白、刘邦', '选人', '1', '杜甫、苏轼、秦观', '1\n2'])
            self.assertEqual(pick[6].splitlines(), [
                '2026-12-01 08:00:01 北京时间', '2026-12-01 08:00:02 北京时间'])

    def test_beijing_day_rollover_in_report_and_workbook_preserves_json(self):
        stamp = '2026-12-01T16:05:01.283125+00:00'
        self.queue.frames[0]['captured_at'] = stamp
        self.local.rebuild()
        request = self.first_review()
        self.repository.set_review(request)
        server = ReplayServer(self.local, self.root)
        self.addCleanup(server.stop)
        query = '?' + urlencode(dict(session=request['session_id'], record_key=request['record_key']))
        raw = json.load(urlopen(server.url('records.json') + query))['records'][0]
        self.assertEqual((raw['observed_start'], raw['evidence'][0]['captured_at']), (stamp, stamp))
        expected = '2026-12-02 00:05:01 北京时间'
        html = urlopen(server.url() + query).read().decode()
        self.assertIn('第 1 局 · 00:05:01', html)
        self.assertIn(expected, html.split('</header>')[0])
        self.assertIn(expected, html.split('本局证据')[1].split('</details>')[0])
        with ZipFile(BytesIO(urlopen(server.url('export.xlsx') + query).read())) as book:
            overview, detail = [read_rows(ET.fromstring(book.read(f'xl/worksheets/sheet{i}.xml')))
                                for i in (1, 2)]
            self.assertEqual(overview[1][1], expected)
            self.assertEqual(detail[1][6], expected)

    def test_portable_report_shows_beijing_interval_without_altering_raw_times(self):
        session = self.queue.session['id']
        path = self.local.export(session, self.root / '复盘.zip')
        with ZipFile(path) as bundle:
            self.assertIn('2026-12-01 08:00:01 北京时间', bundle.read('report.html').decode())
            self.assertIn('2026-12-01 08:00:01 北京时间 至 2026-12-01 08:00:03 北京时间',
                          bundle.read('report.md').decode())
            first = json.loads(bundle.read('report.json'))['records'][0]
            self.assertEqual(first['observed_start'], '2026-12-01T00:00:01Z')

    def test_review_survives_restart_and_regroup_requires_recheck(self):
        from wangchuan_collector.match_sheet import match_sheets
        request = self.first_review()
        self.repository.set_review(request)
        self.repository.close()
        self.repository = ReplayStore(self.path)
        self.local.replay = self.repository
        self.queue.add('history')
        self.local.rebuild()
        first, second = match_sheets(self.report())
        self.assertEqual(first['our']['name'], '试用者')
        self.assertEqual(first['opponent']['lineup'], ['杜甫'])
        ban, pick, final = first['rows']
        self.assertIsNone(ban['action_by'])
        self.assertEqual(ban['opponent'], ['王昭君'])
        self.assertIsNone(pick['turn_no'])
        self.assertEqual(pick['our'], ['李白', '刘邦'])
        self.assertEqual(final['phase'], 'lineup')
        self.assertFalse(second['our']['name'])
        with self.assertRaises(StaleOutcome):
            self.repository.set_review(request)
        self.queue.frames[1]['page_hint'] = 'unknown'
        self.local.rebuild()
        newer, _ = match_sheets(self.report())
        self.assertFalse(newer['our']['name'])
        self.assertIn('重新核对', newer['review_status'])

    def test_default_latest_switch_edit_export_and_stale_link(self):
        server = ReplayServer(self.local, self.root)
        self.addCleanup(server.stop)
        base = server.url()
        self.assertEqual(json.load(urlopen(base + 'api/match'))['number'], 2)
        action = self.first_review()
        url = base + '?' + urlencode(dict(session=action['session_id'], record_key=action['record_key']))
        self.assertIn('导出 Excel', urlopen(url).read().decode())
        request = Request(base + 'api/review', json.dumps(action).encode(), headers={
            'Content-Type': 'application/json', 'Origin': base.split('/' + server.token)[0]})
        self.assertEqual(json.load(urlopen(request))['revision'], 2)
        self.assertIn('试用者', urlopen(url).read().decode())
        with self.assertRaises(HTTPError) as stale:
            urlopen(url + '&revision=1')
        self.assertEqual(stale.exception.code, 409)
        with self.assertRaises(HTTPError) as conflict:
            urlopen(request)
        self.assertEqual(conflict.exception.code, 409)
        path = self.local.export(action['session_id'], self.root / '复盘.zip')
        with ZipFile(path) as bundle:
            html = bundle.read('report.html').decode()
            self.assertIn('最终阵容', html)
            self.assertIn('试用者', html)
            self.assertNotIn('<script', html)
