"""Read the exported workbook using only the collector's standard library."""
from io import BytesIO
from pathlib import Path
import sys
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend/src"))
from wangchuan_collector.replay_xlsx import export_xlsx  # noqa: E402


def match(**changes):
    return {
        "number": 7, "time": "2026-12-22 19:05", "mode": "金戈", "version": "V6",
        "result": "win", "result_source": "人工补录", "review_status": "待核",
        "our_screen_side": "right", "record_key": "private-record",
        "our": {"name": "云舟", "server": "长安", "lineup": []},
        "opponent": {"name": "归鸿", "server": "洛阳", "lineup": []},
        "rows": [], **changes,
    }


def read_rows(sheet):
    return [["".join(cell.itertext()) for cell in row] for row in sheet.find("{*}sheetData")]


class ReplayXlsxTest(unittest.TestCase):
    def test_session_overview_keeps_match_numbers_and_players_when_sides_switch(self):
        second = match(number=8, our_screen_side="left", result="unknown", result_source="")
        with ZipFile(BytesIO(export_xlsx([match(), second]))) as book:
            sheets = ET.fromstring(book.read("xl/workbook.xml")).find("{*}sheets")
            self.assertEqual([s.get("name") for s in sheets], ["对阵总览", "逐轮明细"])
            header, first, last = read_rows(ET.fromstring(book.read("xl/worksheets/sheet1.xml")))
            self.assertEqual(header, ["局号", "时间", "我方", "对方", "模式", "版本", "赛果", "审核状态"])
            self.assertEqual(first, ["7", "2026-12-22 19:05", "云舟\n长安", "归鸿\n洛阳",
                                     "金戈", "V6", "胜（人工补录）", "待核"])
            self.assertEqual(last[0], "8")
            self.assertEqual(last[2:4], first[2:4])
            self.assertEqual(last[6], "未知")

    def test_detail_keeps_simultaneous_names_evidence_and_unordered_observations(self):
        pick = {"phase": "pick", "turn_no": 2, "our": ["李白", "杜甫"], "opponent": ["苏轼"],
                "frame": 0, "time": "19:06:01", "status": "已核", "reason": ""}
        seen = {**pick, "turn_no": None, "our": [], "frame": 12, "time": "19:06:42",
                "status": "待核", "reason": "仅知可见时间"}
        end = {**pick, "phase": "lineup", "turn_no": None, "frame": None}
        data = export_xlsx([match(rows=[pick, seen]), match(number=9, rows=[end])])
        with ZipFile(BytesIO(data)) as book:
            header, first, observation, last = read_rows(ET.fromstring(book.read("xl/worksheets/sheet2.xml")))
            self.assertEqual(header, ["局号", "我方", "阶段", "轮次", "对方", "帧号", "证据时间", "状态", "待核原因"])
            self.assertEqual(first, ["7", "李白、杜甫", "选人", "2", "苏轼", "0", "19:06:01", "已核", ""])
            self.assertEqual(observation, ["7", "", "选人", "", "苏轼", "12", "19:06:42", "待核", "仅知可见时间"])
            self.assertEqual(last[:6], ["9", "李白、杜甫", "最终阵容", "", "苏轼", ""])

    def test_unknown_sides_and_untrusted_names_are_preserved_as_text(self):
        ban = {"phase": "ban", "turn_no": None, "our": ["+李白"], "opponent": ["@苏轼"],
               "frame": None, "time": "", "status": "待核", "reason": "=1+2<&>\x00"}
        game = match(our_screen_side="unknown", rows=[ban], version="-1+1",
                     our={"name": "=SUM(1,2)", "server": "长安", "lineup": []})
        with ZipFile(BytesIO(export_xlsx([game]))) as book:
            overview, detail = [ET.fromstring(book.read(f"xl/worksheets/sheet{i}.xml")) for i in (1, 2)]
            for sheet in (overview, detail):
                self.assertIsNone(sheet.find(".//{*}f"))
                for cell in sheet.findall(".//{*}c"):
                    if cell.find("{*}is") is not None:
                        self.assertEqual(cell.get("t"), "inlineStr")
            self.assertEqual(read_rows(overview)[1][2:4], ["左侧 · =SUM(1,2)\n长安", "右侧 · 归鸿\n洛阳"])
            self.assertEqual(read_rows(overview)[1][5], "-1+1")
            self.assertEqual(read_rows(detail)[1][1:5], ["左侧 · +李白", "禁用", "", "右侧 · @苏轼"])
            self.assertEqual(read_rows(detail)[1][-1], "=1+2<&>")

    def test_both_sheets_freeze_header_and_number_and_filter_all_rows(self):
        bench = {"phase": "bench", "turn_no": None, "our": ["杜甫"], "opponent": [],
                 "frame": 123, "time": "19:06:12", "status": "待核", "reason": "未见对方下阵"}
        with ZipFile(BytesIO(export_xlsx([match(rows=[bench]), match(number=8)]))) as book:
            for i, area in enumerate(("A1:H3", "A1:I2"), 1):
                sheet = ET.fromstring(book.read(f"xl/worksheets/sheet{i}.xml"))
                self.assertEqual(sheet.find("{*}autoFilter").get("ref"), area)
                pane = sheet.find(".//{*}pane")
                self.assertEqual((pane.get("state"), pane.get("topLeftCell")), ("frozen", "B2"))
                self.assertIsNotNone(sheet.find("{*}cols"))
                self.assertGreater(float(sheet.find("{*}sheetData")[1].get("ht")), 30)
            self.assertEqual(read_rows(sheet)[1][2], "下阵")
