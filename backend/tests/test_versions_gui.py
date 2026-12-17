from datetime import datetime, timedelta, timezone

import pytest
tk = pytest.importorskip("tkinter")

from wangchuan_research.versions_gui import VersionPanel


def test_review_on_panel_is_persisted_and_notifies_host(tmp_path):
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tk display unavailable")
    root.withdraw()
    changes = []
    panel = VersionPanel(root, tmp_path, lambda: changes.append("refresh"))
    try:
        panel.effective.set((datetime.now(timezone.utc) - timedelta(days=1)).isoformat())
        panel.basis.set("游戏内已核实开放参战")
        panel.save()
        assert changes == ["refresh"]
        assert panel.book.timeline("国服", "target")[0]["basis"] == "游戏内已核实开放参战"
    finally:
        panel.close()
        root.destroy()
