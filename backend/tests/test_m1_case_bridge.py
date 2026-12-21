"""Collector report -> pending evidence -> reviewed case -> version-bound analysis."""
from copy import deepcopy
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from PIL import Image
from wangchuan_replay.records import digest
from wangchuan_research.workspace import ResearchWorkspace
from wangchuan_research.vision_provider import validate_slots


def rehash(report):
    report.pop('content_sha256', None)
    report['content_sha256'] = digest(report)
    return report


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        directory = self.root / 'media'
        directory.mkdir()
        buf = io.BytesIO()
        Image.new('RGB',(1600,900),'blue').save(buf,format='PNG')
        self.image = buf.getvalue()
        self.sha = hashlib.sha256(self.image).hexdigest()
        self.png = directory / (self.sha+'.png')
        self.png.write_bytes(self.image)
        self.report = {'kind':'local-session-report','schema_version':1,'session_id':'fixture-remote','revision':1,
                       'records':[{'session_id':'fixture-remote','record_key':'local_fixture','revision':1,
                           'first_sequence':1,'last_sequence':1,'lineup':{'our':[{'name':'not-a-reviewed-field'}]},
                           'result':{},'warnings':['result_page_missing'],'evidence':[
                               {'frame_id':'fixture-1','sequence':1,'sha256':self.sha,'page_hint':'versus','path':'/untrusted.png'}]}]}
        self.path = self.root/'report.json'
        self.workspace = ResearchWorkspace(self.root/'research')
        self.addCleanup(self.workspace.close)
        self.import_report(self.report)
        self.case = self.workspace.cases.list_cases()[0]['case_id']

    def import_report(self, report):
        self.path.write_text(json.dumps(rehash(report),ensure_ascii=False),encoding='utf-8')
        return self.workspace.import_cases(self.path)

    def review(self, changes):
        current = self.workspace.cases.get(self.case)
        return self.workspace.review_case(self.case,expected_revision=current['revision'],changes=changes,reviewer='test')

    def test_legacy_report_preserves_pre_role_record_shape_and_device(self):
        raw = self.workspace.cases.get(self.case)['raw_record']
        self.assertNotIn('collector_id', raw)
        self.assertNotIn('role_id', raw)
        report = deepcopy(self.report)
        report.update(collector_id='local-device', revision=2)
        self.import_report(report)
        self.assertEqual(self.import_report(report)['unchanged'], 1)
        pending, = self.workspace.weekly_report('2026-12-21', None, collector_id='local-device')['undated']
        self.assertEqual(pending['collector_id'], 'local-device')

    def test_versioned_vision_review_and_analysis(self):
        ws = self.workspace
        before = ws.case_detail(self.case)
        self.assertEqual(before['report']['records'][0]['lineup']['our'],[])
        self.assertIsNone(before['case']['result'])
        self.assertEqual(ws.extract_case(self.case)['status'],'needs_model')
        self.assertEqual(ws.source_image_path(self.case),self.png.resolve())
        initial = ws.analyze_case(self.case)
        requests=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_POST(self):
                packet = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append(packet)
                query = json.loads(packet['messages'][1]['content'][0]['text'])
                slots = [{'screen_side':side,'slot_index':i,'name':'测试名士' if i==0 else None}
                         for side in ('left','right') for i in range(5)]
                content = json.dumps({'request_id':query['request_id'],'slots':slots})
                data = json.dumps({'choices':[{'message':{'content':content}}]}).encode()
                self.send_response(200);self.end_headers();self.wfile.write(data)
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                endpoint=f'http://127.0.0.1:{server.server_port}/v1'
                proposal=ws.extract_case(self.case,endpoint=endpoint,model='test')
                self.assertEqual(ws.extract_case(self.case,endpoint=endpoint,model='test'),proposal)
            finally:
                server.shutdown();thread.join()
        self.assertEqual(len(requests),1)
        self.assertNotIn('fixture-remote',json.dumps(requests))
        self.assertIn('data:image/jpeg;base64,',json.dumps(requests))
        self.assertFalse(proposal['applied_to_records'])
        self.assertEqual(proposal['manifest']['cells'][0]['source_sha256'],self.sha)
        self.assertEqual(ws.case_detail(self.case)['analysis'],initial)
        receipt=self.review({'our_screen_side':'left','lineup_left':['更正名士',None,None,None,None]})
        self.assertTrue(receipt['changed'])
        self.assertEqual(self.import_report(self.report)['unchanged'],1)
        detail=ws.case_detail(self.case)
        self.assertIsNone(detail['analysis'])
        self.assertTrue(detail['field_proposal']['stale'])
        self.assertEqual(detail['report']['records'][0]['lineup']['our'][0]['name'],'更正名士')
        self.assertIsNone(detail['report']['records'][0]['lineup']['our'][0]['source'])
        self.assertIsNone(detail['case']['result'])
        self.assertIn('lineup_our',detail['case']['missing'])
        self.assertNotEqual(ws.analyze_case(self.case)['context_sha256'],initial['context_sha256'])
        with self.assertRaisesRegex(ValueError,'revision changed'):
            ws.review_case(self.case,expected_revision=1,changes={'result':'win'},reviewer='test')

    def test_reimport_preserves_unrelated_review_and_exposes_result_conflict(self):
        self.review({'result':'loss','our_screen_side':'left'})
        newer=deepcopy(self.report);newer['revision']=2
        newer['records'][0]['result']={'value':'win','manual_input':True,'origin':'human_reported'}
        self.assertEqual(self.import_report(newer)['updated'],1)
        detail=self.workspace.case_detail(self.case)
        self.assertIsNone(detail['case']['result'])
        self.assertEqual(detail['case']['metadata']['source_conflicts'],['result'])
        self.assertEqual(detail['report']['records'][0]['our_screen_side'],'left')
        self.assertTrue(self.review({'result':'win'})['changed'])
        result=self.workspace.case_detail(self.case)['report']['records'][0]['result']
        self.assertEqual(result['value'],'win');self.assertIsNone(result['source'])
        self.assertEqual(result['origin'],'human_reported')
        self.assertFalse(self.review({'result':'win'})['changed'])
        newer['revision']=3;newer['records']=[]
        with self.assertRaisesRegex(ValueError,'grouping changed'):self.import_report(newer)

    def test_changed_evidence_does_not_restore_old_edits_even_when_it_returns(self):
        self.review({'result':'win'})
        newer=deepcopy(self.report);newer['revision']=2
        newer['records'][0]['evidence'][0]['sha256']='b'*64
        self.import_report(newer)
        self.assertIsNone(self.workspace.cases.get(self.case)['result'])
        newer=deepcopy(self.report);newer['revision']=3
        self.import_report(newer)
        current=self.workspace.cases.get(self.case)
        self.assertIsNone(current['result'])
        self.assertFalse(current['metadata']['field_reviews'][0]['source_current'])

    def test_bad_fingerprint_media_and_provider_output(self):
        self.png.write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError,'fingerprint'):self.workspace.source_image_path(self.case)
        self.png.unlink()
        class Never:
            name='never'
            def extract(self,*args,**kwargs):raise AssertionError('missing image must not be sent')
        self.assertEqual(self.workspace.extract_case(self.case,provider=Never())['status'],'needs_media')
        packet=deepcopy(self.report);packet['revision']=2
        self.path.write_text(json.dumps(packet))
        with self.assertRaisesRegex(ValueError,'fingerprint'):self.workspace.import_cases(self.path)
        bad={'request_id':'r','slots':[{'screen_side':'left','slot_index':0,'name':None}]*10}
        with self.assertRaisesRegex(ValueError,'duplicate'):validate_slots(bad,'r')


if __name__=='__main__':
    unittest.main()
