"""Local Tk smoke tests with synthetic clips and reports."""
import json
from pathlib import Path
import sys
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))

from wangchuan_research.workspace import ResearchWorkspace
from wangchuan_research.mac_inbox import MacInbox


class InboxTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ws = ResearchWorkspace(Path(folder.name) / 'research')
        self.addCleanup(self.ws.close)
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        for key, device, role in [('one', 'd', 'A'), ('two', 'x', 'A'), ('old', 'd', None)]:
            self.ws.register_bp_clip(key, collector_id=device, role_id=role, frame_count=1,
                                     frames=[dict(sequence=1, image_sha256='a' * 64)], received=True)
        self.ui = MacInbox(self.root, self.ws)
        self.root.update()

    def select(self, session):
        tree = self.ui.tree
        item = next(item for group in tree.get_children() for item in tree.get_children(group)
                    if tree.item(item, 'text') == session)
        tree.selection_set(item)
        self.root.update()
        return tree.parent(item)

    def test_alias_is_local_to_one_device_and_unknown_cannot_bind(self):
        self.assertEqual(len(self.ui.tree.get_children()), 3)
        self.select('one')
        with patch('tkinter.simpledialog.askstring', return_value='演示角色'):
            self.ui.alias.invoke()
        self.ui.refresh()
        self.assertIn('演示角色', self.ui.tree.item(self.select('one'), 'text'))
        self.assertNotIn('演示角色', self.ui.tree.item(self.select('two'), 'text'))
        self.select('old')
        self.assertTrue(self.ui.bind_button.instate(['disabled']))
        self.assertTrue(self.ui.alias.instate(['disabled']))


    def test_weekly_selects_the_current_device_even_when_role_id_repeats(self):
        from wangchuan_research.weekly_gui import open_weekly
        self.select('two')
        win = open_weekly(self.root, workspace=self.ws)
        self.root.update()
        self.assertIn('设备 x · 角色 A', win.title())

    def test_import_review_and_explicit_binding(self):
        report = self.ws.directory / 'test.json'
        records = [dict(match_id=key, batch_id='b', session_id=key, collector_id=device,
                        role_id=role, revision=1, fields={}, source_frames=[dict(
                            frame_id='f', sequence=1, page_hint='bp', sha256=sha * 64,
                            captured_at='2026-12-21T12:00:00+08:00')])
                   for key, device, role, sha in [('local', 'd', 'A', 'a'), ('other', 'x', 'A', 'a'),
                                                  ('second', 'd', 'B', 'a'), ('wrong', 'd', 'A', 'b')]]
        report.write_text(json.dumps(dict(kind='match-records', schema_version=1, batch_id='b',
                                          revision=1, records=records)))
        with patch('tkinter.filedialog.askopenfilename', return_value=str(report)):
            self.ui.import_button.invoke()
        self.select('one')
        self.assertEqual(len(self.ui.choice['values']), 2)
        self.assertTrue(self.ui.bind_button.instate(['disabled']))
        for index, label in enumerate(self.ui.choice['values']):
            self.ui.choice.current(index)
            self.ui.choice.event_generate('<<ComboboxSelected>>')
            self.root.update()
            self.assertEqual(self.ui.bind_button.instate(['disabled']), 'wrong' in label)
        self.ui.choice.current(0)
        self.ui.choice.event_generate('<<ComboboxSelected>>')
        self.root.update()
        self.assertIn('local', self.ui.choice.get())
        self.ui.review_button.invoke()
        self.root.update()
        window = next(w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel))
        self.assertIn('字段审核', window.title())
        window.destroy()
        with patch('tkinter.messagebox.askyesno', side_effect=[False, True]):
            self.ui.bind_button.invoke()
            self.assertFalse(any(e.get('bindings') for e in self.ws.list_bp_analysis_entries()))
            self.ui.bind_button.invoke()
        linked = [e for e in self.ws.list_bp_analysis_entries() if e.get('bindings')]
        self.assertEqual([e['session_id'] for e in linked], ['one'])
        self.assertEqual(linked[0]['status'], 'needs_review')
        self.root.update()
        self.assertIn('已绑定', self.ui.message.get())
        self.assertIn('待核对', self.ui.message.get())

if __name__ == '__main__':
    unittest.main()
