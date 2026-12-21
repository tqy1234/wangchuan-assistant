"""Native Tk practice replay using the bundled fictional example."""
from pathlib import Path
import sys
import tkinter as tk
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))

from wangchuan_research.six_practice_gui import open_practice


def widgets(parent):
    for child in parent.winfo_children():
        yield child
        yield from widgets(child)


class PracticeWindowTests(unittest.TestCase):
    def test_steps_from_legal_choices_to_six_comparisons_to_final_review(self):
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.update()
        win = open_practice(root, role_id='synthetic', pool=['李白'])

        def click(label):
            next(w for w in widgets(win) if 'text' in w.keys() and w.cget('text') == label).invoke()
            root.update()

        def displayed():
            return next(w.get('1.0', 'end') for w in widgets(win)
                        if isinstance(w, tk.Text) and w.cget('state') == 'disabled')

        click('载入示例')
        click('回放本手')
        self.assertIn('可选第六位', displayed())
        click('下一秒')
        self.assertIn('六种下阵', displayed())
        for _ in range(3):
            click('下一秒')
        self.assertIn('记录完整', displayed())
        click('清空并恢复池')
        self.assertNotIn('记录完整', displayed())


if __name__ == '__main__':
    unittest.main()
