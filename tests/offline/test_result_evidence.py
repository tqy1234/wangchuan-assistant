"""Tests for the offline result-evidence tool (G26). All player names are fictional."""

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))
_sys.path.insert(0, str(_PROJECT / 'tools/offline'))
from argparse import Namespace
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

import build_result_evidence as rev

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def portrait(*names):
    return {"candidates": [{"name": n} for n in names]}


def row(result, name, server, minutes=None, hours=None, top=("A", "B", "C", "D", "E")):
    text = f"{minutes}分钟前" if minutes is not None else f"{hours}小时前"
    return {"result": result, "opponent_name": name, "opponent_server": server, "time_text": text,
            "interval": rev.relative_interval(text, T0), "portraits": [portrait(n) for n in top],
            "bbox_px": [0, 0, 1, 1]}


def match(mid, ended_min_ago, opponent, lineup=("A", "B", "C", "D", "E")):
    end = T0.timestamp() - ended_min_ago * 60
    return {"match_id": mid, "ended_at": datetime.fromtimestamp(end, timezone.utc).isoformat(),
            "opponent_name": opponent, "opponent_lineup": list(lineup)}


class PureFunctionTest(unittest.TestCase):
    def test_relative_time_becomes_interval_at_display_granularity(self):
        minute = rev.relative_interval("16分钟前", T0)
        self.assertEqual(minute["unit"], "分钟")
        self.assertEqual(datetime.fromisoformat(minute["latest"]), T0.replace(hour=11, minute=44))
        self.assertEqual(datetime.fromisoformat(minute["earliest"]), T0.replace(hour=11, minute=43))
        hour = rev.relative_interval("18小小时前", T0)  # OCR duplicates a glyph
        self.assertEqual((hour["unit"], hour["amount"]), ("小时", 18))
        self.assertIsNone(rev.relative_interval("回放", T0))

    def test_player_text_split_and_header_assembly(self):
        self.assertEqual(rev.split_player("Alpha（North）"), ("Alpha", "North"))
        size = (2560, 1440)
        lines = [
            {"text": "回合1/20", "box": [190, 20, 150, 40]},
            {"text": "（North）", "box": [606, 10, 156, 44]},
            {"text": "Alpha", "box": [792, 6, 212, 48]},
            {"text": "TagLine", "box": [863, 66, 167, 48]},     # second line: ladder tag
            {"text": "战", "box": [1216, 22, 137, 133]},          # large centre glyph
            {"text": "Beta", "box": [1614, 6, 89, 45]},
            {"text": "South）", "box": [1815, 6, 141, 45]},        # OCR dropped the opening bracket
        ]
        out = rev.header_players(lines, size)
        self.assertEqual((out["left"]["name"], out["left"]["server"]), ("Alpha", "North"))
        self.assertEqual((out["right"]["name"], out["right"]["server"]), ("Beta", "South"))
        bp = rev.header_players([{"text": "North", "box": [573, 43, 130, 41]},
                                 {"text": "Alpha", "box": [770, 36, 230, 52]}], size)
        self.assertEqual((bp["left"]["name"], bp["left"]["server"]), ("Alpha", "North"))
        self.assertNotIn("right", bp)

    def test_glyph_saturation_separates_orange_win_from_grey_loss(self):
        image = Image.new("RGB", (200, 100), (240, 236, 230))
        draw = ImageDraw.Draw(image)
        draw.rectangle((10, 10, 90, 90), fill=(240, 120, 60))
        draw.rectangle((110, 10, 190, 90), fill=(150, 150, 160))
        self.assertGreater(rev.glyph_saturation(image, (0, 0, 100, 100)), rev.GLYPH_WIN)
        self.assertLess(rev.glyph_saturation(image, (100, 0, 200, 100)), rev.GLYPH_LOSS)

    def test_versus_two_rows_scale_and_exclude_cards_and_title(self):
        lines = [
            {"text": "Alpha", "box": [910, 820, 230, 50], "confidence": .9},
            {"text": "North", "box": [960, 890, 140, 48], "confidence": .8},
            {"text": "Beta", "box": [1390, 820, 280, 50]},
            {"text": "South", "box": [1460, 890, 140, 48]},
            {"text": "对决", "box": [1190, 580, 160, 240]},
            {"text": "名士", "box": [1750, 860, 35, 40]},
        ]
        for scale in (1, .5, 1.5):
            scaled = [{**l, "box": [round(v * scale) for v in l["box"]]} for l in lines]
            out = rev.versus_players(scaled, (int(2560 * scale), int(1440 * scale)))
            self.assertEqual((out["left"]["name"], out["left"]["server"]), ("Alpha", "North"))
            self.assertEqual((out["right"]["name"], out["right"]["server"]), ("Beta", "South"))
            self.assertEqual(len(out["right"]["ocr_lines"]), 2)
        self.assertEqual(rev.versus_players([lines[1]], (2560, 1440)), {}, "server alone is not a name")
        self.assertIsNone(rev.versus_players([lines[0]], (2560, 1440))["left"]["server"])

    def test_scan_keeps_versus_readings_even_after_headers_read_both_names(self):
        frames = [{"frame_id": page, "sha256": f"sha-{page}", "session_id": "s", "sequence": i}
                  for i, page in enumerate(("battle", "bp", "versus"), 1)]
        frames.append({**frames[2], "frame_id": "outside", "sequence": 4})
        labels = {("s", f["sequence"]): f["frame_id"] if f["frame_id"] != "outside" else "versus" for f in frames}
        top = [{"text": "Alpha(North)", "box": [800, 10, 250, 40], "confidence": .9},
               {"text": "Beta(South)", "box": [1500, 10, 250, 40], "confidence": .8}]
        centre = [{"text": "Alpha", "box": [910, 820, 230, 50], "confidence": .9},
                  {"text": "North", "box": [960, 890, 140, 48], "confidence": .9},
                  {"text": "Beta2", "box": [1390, 820, 280, 50], "confidence": .9},
                  {"text": "South", "box": [1460, 890, 140, 48], "confidence": .9}]
        def fake_ocr(_bin, path, boxes):
            return [{"lines": centre if path.name == "versus" else top}]
        opened = []
        def open_frame(frame):
            opened.append(frame["frame_id"])
            return Path(frame["frame_id"]), Image.new("RGB", (2560, 1440))
        with patch.object(rev, "run_ocr", side_effect=fake_ocr):
            out = rev.scan_match_players({"session_id": "s", "first_sequence": 1, "last_sequence": 3, "our_side": "left"},
                                         frames, labels, open_frame, Path("ocr"), 6)
        self.assertEqual(opened, ["battle", "bp", "versus"])
        self.assertEqual((out["left"]["votes"], out["left"]["frames"]), (3, 3))
        right = out["right"]
        self.assertEqual(right["frames"], 2, "opponent-like text in BP is not an opponent name")
        variants = {v["name"]: v for v in [right, *right["alternatives"]]}
        self.assertEqual(set(variants), {"Beta", "Beta2"})
        source = variants["Beta2"]["sources"][0]
        self.assertEqual((source["frame_id"], source["sha256"], source["sequence"]), ("versus", "sha-versus", 3))
        self.assertEqual(source["bbox_px"], list(rev.ROI["versus_right_player"]))
        self.assertEqual((source["ocr_text"], source["confidence"]), ("Beta2\nSouth", .9))
        self.assertEqual(len(rev.aggregate_player_candidates([source, source])["sources"]), 1,
                         "the same frame does not gain extra votes")

    def test_history_row_parsing_uses_time_labels_and_portrait_matcher(self):
        image = Image.new("RGB", (2560, 1440), (240, 236, 230))
        draw = ImageDraw.Draw(image)
        tops = [340, 508]
        draw.rectangle((350, tops[0] + 19 - 130, 520, tops[0] + 19 - 25), fill=(240, 120, 60))   # win glyph
        draw.rectangle((350, tops[1] + 19 - 130, 520, tops[1] + 19 - 25), fill=(150, 150, 160))  # loss glyph
        lines = [{"text": "2分钟前", "box": [330, tops[0], 150, 40]},
                 {"text": "Gamma（East）", "box": [700, tops[0] - 115, 300, 45]},
                 {"text": "梯队标签名", "box": [720, tops[0] - 60, 200, 45]},
                 {"text": "9小时前", "box": [330, tops[1], 150, 40]},
                 {"text": "Delta（West）", "box": [700, tops[1] - 115, 300, 45]},
                 {"text": "80", "box": [720, tops[1] - 60, 30, 20]},
                 {"text": "1分钟前", "box": [330, 120, 150, 40]}]  # clipped row at the top is dropped

        class FakeMatcher:
            def match(self, crop, candidate_count=3):
                return {"decision": "candidate", "candidates": [{"character_id": "x", "name": "A"}]}

        rows = rev.parse_history_rows(image, lines, FakeMatcher())
        self.assertEqual([r["result"] for r in rows], ["win", "loss"])
        self.assertEqual([(r["opponent_name"], r["opponent_server"]) for r in rows], [("Gamma", "East"), ("Delta", "West")])
        self.assertEqual(rows[0]["ladder_text"], "梯队标签名")
        self.assertIsNone(rows[1]["ladder_text"])
        self.assertEqual(len(rows[0]["portraits"]), 5)
        self.assertEqual(rows[0]["portraits"][0]["candidates"][0]["name"], "A")


class AlignmentTest(unittest.TestCase):
    def test_monotonic_alignment_skips_forfeit_rows_and_unrecorded_matches(self):
        rows = [row("win", "Omega", "N", minutes=0, top=("P", "Q", "R", "S", "T")),   # BP forfeit: no match
                row("loss", "Gamma", "E", minutes=3),
                row("win", "Delta", "W", minutes=20, top=("F", "G", "H", "I", "J"))]
        matches = [match("m3", 3, "Gamma"), match("m2", 10, "Sigma", ("K", "L", "M", "N", "O")),  # not in history
                   match("m1", 20, "Delta", ("F", "G", "H", "I", "J"))]
        pairs = rev.align_rows(rows, matches)
        self.assertEqual([(i, matches[j]["match_id"]) for i, j, _ in pairs], [(1, "m3"), (2, "m1")])
        self.assertTrue(all(d["name"] and d["time"] and not d["ambiguous"] for _, _, d in pairs))

    def test_hour_rows_need_name_and_lineup_and_close_rivals_are_ambiguous(self):
        only_lineup = rev.align_rows([row("win", None, None, hours=5)], [match("m1", 300, "Gamma")])
        self.assertEqual(only_lineup, [])
        twins = rev.align_rows([row("win", "Gamma", "E", hours=5)],
                               [match("m2", 310, "Gamma"), match("m1", 330, "Gamma")])
        self.assertEqual(len(twins), 1)
        self.assertTrue(twins[0][2]["ambiguous"])

    def test_same_row_in_several_snapshots_is_merged(self):
        a = row("win", "Gamma", "E", hours=18)
        b = row("win", "Gamma", "E", hours=19, top=("A", "B", "C", "X", "Y"))
        c = row("loss", "Gamma", "E", hours=18)
        groups = rev.group_history_rows([{"rows": [a, c]}, {"rows": [b]}])
        self.assertEqual(len(groups), 2)
        self.assertEqual(a["row_group_id"], b["row_group_id"])
        self.assertNotEqual(a["row_group_id"], c["row_group_id"])


def settlement_image(win: bool, seed: int) -> Image.Image:
    rng = np.random.default_rng(seed)
    base = rng.integers(60, 90, (1440, 2560, 3), dtype=np.uint8)
    side = (200, 80, 60) if win else (120, 120, 125)
    base[200:1150, :450] = side
    base[200:1150, -450:] = side
    image = Image.fromarray(base)
    draw = ImageDraw.Draw(image)
    for k in range(4):  # corner buttons
        draw.rectangle((20 + 70 * k, 1320, 70 + 70 * k, 1420), fill=(230, 210, 160))
    if win:
        for k in range(6):
            draw.rectangle((920 + 120 * k, 100, 980 + 120 * k, 220), fill=(250, 220, 120))
    else:
        for k in range(3):
            draw.ellipse((950 + 220 * k, 90, 1100 + 220 * k, 230), fill=(200, 200, 210))
    return image


class ScanEndToEndTest(unittest.TestCase):
    def test_scan_detects_settlements_and_freezes_output_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "runtime-data"
            proposal = data / "capture-proposals" / "batch"
            (data / "evidence").mkdir(parents=True)
            proposal.mkdir(parents=True)
            images = {1: Image.new("RGB", (2560, 1440), (30, 40, 50)), 2: settlement_image(True, 1),
                      3: settlement_image(True, 2), 4: settlement_image(False, 3), 5: settlement_image(False, 4)}
            images[5] = Image.fromarray(np.asarray(images[5]).copy())
            ImageDraw.Draw(images[5]).rectangle((880, 70, 1680, 250), fill=(70, 70, 75))  # loss without banner
            frames = []
            for seq, image in images.items():
                rel = f"evidence/{seq}.png"
                image.save(data / rel)
                frames.append({"frame_id": f"f{seq}", "session_id": "s1", "sequence": seq, "relative_path": rel,
                               "sha256": rev.sha256_file(data / rel), "captured_at": f"2026-01-01T12:0{seq}:00+00:00"})
            (proposal / "manifest.json").write_text(json.dumps({"fingerprint": "mfp", "frames": frames}), encoding="utf-8")
            human = {"lineup_left": [], "lineup_right": [], "result": {"value": None}}
            export = {"manifest_fingerprint": "mfp", "batch_id": "batch", "revision": 7,
                      "frame_reviews": [{"session_id": "s1", "sequence": s, "human": {"page_type": "result"}} for s in images],
                      "structured_matches": [{"match_id": "m1", "our_side": "left"}, {"match_id": "m2", "our_side": "left"}],
                      "assembled_matches": [
                          {"match_id": "m1", "proposal": {"session_id": "s1", "first_sequence": 1, "last_sequence": 3}, "human_record": {**human, "result": {"value": "win"}}},
                          {"match_id": "m2", "proposal": {"session_id": "s1", "first_sequence": 4, "last_sequence": 5}, "human_record": human}]}
            export_path = Path(tmp) / "export.json"
            export_path.write_text(json.dumps(export), encoding="utf-8")
            by_seq = {f["sequence"]: f["sha256"] for f in frames}
            refs = {"settlement_corner": [by_seq[2], by_seq[4]], "banner_win": [by_seq[2]],
                    "banner_loss": [by_seq[4]], "history_header": [by_seq[1]]}
            refs_path = Path(tmp) / "refs.json"
            refs_path.write_text(json.dumps(refs), encoding="utf-8")
            args = Namespace(proposal_dir=proposal, export=export_path, references=refs_path, out_dir=None,
                             index=None, ocr_bin=None, header_frames=2)
            report = rev.cmd_scan(args)
            levels = {s["sequence"]: (s["result"], s["level"]) for s in report["settlements"]}
            self.assertEqual(levels[3], ("win", "settlement_banner"))
            self.assertEqual(levels[2], ("win", "settlement_banner_reference"))
            self.assertEqual(levels[4], ("loss", "settlement_banner_reference"))
            self.assertEqual(levels[5], ("loss", "settlement_tone"))
            self.assertNotIn(1, levels)
            status = {p["match_id"]: p["status"] for p in report["proposals"]}
            self.assertEqual(status, {"m1": "agrees_with_human", "m2": "proposal_for_unknown"})
            self.assertFalse(report["automatic_confirmation"])

            inputs = rev.scan_inputs(args, json.loads((proposal / "manifest.json").read_text()))
            out = rev.write_frozen(args, report, inputs)
            self.assertEqual(out, proposal / "result-evidence" / inputs["fingerprint"][:12])
            self.assertTrue((out / "crops" / f"{by_seq[3][:12]}-banner.png").exists())
            self.assertEqual(rev.write_frozen(args, report, inputs), out)  # identical inputs: no rewrite
            stored = json.loads((out / "result-evidence.json").read_text())
            stored["inputs"]["fingerprint"] = "other"
            (out / "result-evidence.json").write_text(json.dumps(stored))
            with self.assertRaises(FileExistsError):
                rev.write_frozen(args, report, inputs)

    def test_scan_rejects_export_from_another_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            proposal = Path(tmp) / "runtime-data" / "capture-proposals" / "batch"
            proposal.mkdir(parents=True)
            (proposal / "manifest.json").write_text(json.dumps({"fingerprint": "a", "frames": []}))
            export = Path(tmp) / "e.json"
            export.write_text(json.dumps({"manifest_fingerprint": "b"}))
            refs = Path(tmp) / "r.json"
            refs.write_text("{}")
            with self.assertRaises(ValueError):
                rev.cmd_scan(Namespace(proposal_dir=proposal, export=export, references=refs, out_dir=None,
                                       index=None, ocr_bin=None, header_frames=1))


if __name__ == "__main__":
    unittest.main()
