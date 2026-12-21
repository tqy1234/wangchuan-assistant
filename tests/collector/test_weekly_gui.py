"""Synthetic desktop weekly-report smoke test."""
from pathlib import Path
import sys
import tempfile
import tkinter as tk
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))


class WeeklyWindowTest(unittest.TestCase):
    def test_role_and_unknown_scopes_can_be_inspected(self):
        from wangchuan_collector.store import Store
        from wangchuan_research.workspace import ResearchWorkspace
        from wangchuan_research.weekly_gui import open_weekly
        root = tk.Tk()
        self.addCleanup(root.destroy)
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder))
            ws = ResearchWorkspace(Path(folder) / 'research')
            try:
                role = store.register_role('测试')
                store.select_role(role['role_id'])
                win = open_weekly(root, store, workspace=ws)
                root.update()
                self.assertIn('测试', win.title())
                self.assertIn('候选局 0', win.body.get('1.0', 'end'))
                win.destroy()
            finally:
                ws.close()
                store.close()


if __name__ == '__main__':
    unittest.main()
