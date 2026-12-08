"""Anchor-feature and acceptance-rule checks for the offline page-classifier experiment.

No private data and no production code paths: everything here runs on synthetic frames.
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))

from pathlib import Path
import sys
import tempfile
import unittest


import numpy as np
from PIL import Image, ImageDraw

from wangchuan_offline.page_models import anchor_vector, compare_feature_sets, evaluate, freeze
from wangchuan_collector.anchors import ANCHORS, signature


def frame(width=320, height=180, seed=0):
    image = Image.new("RGB", (width, height), (24, 24, 24))
    draw = ImageDraw.Draw(image)
    for step in range(12):
        left = (step * 37 + seed * 11) % (width - 40)
        top = (step * 23 + seed * 7) % (height - 30)
        draw.rectangle((left, top, left + 30, top + 18), fill=(200 - step * 9, 40 + step * 12, 90))
    return image


def signatures(image):
    return {page: signature(image, anchor) for page, anchor in ANCHORS.items()}


class AnchorVectorTest(unittest.TestCase):
    def test_matching_reference_scores_near_one_and_absent_classes_stay_sentinel(self):
        image = frame()
        sig = dict(signatures(image))
        # A flat anchor strip has zero variance and scores 0; use a real signature shape instead.
        sig["bp"] = tuple((index * 7) % 61 - 30 for index in range(64))
        refs = [{"page_type": "bp", "signature": sig["bp"]}]
        vector = anchor_vector(sig, image.width / image.height, refs)
        self.assertEqual(vector.shape, (len(ANCHORS) + 2,))
        self.assertAlmostEqual(float(vector[0]), 1.0, places=4)
        self.assertEqual(float(vector[1]), -1.0)
        self.assertEqual(float(vector[2]), -1.0)
        self.assertAlmostEqual(float(vector[3]), 1.0, places=4)
        self.assertEqual(float(vector[4]), 0.0)

    def test_non_sixteen_by_nine_frame_gets_only_sentinels(self):
        image = frame(width=200, height=180)
        sig = signatures(image)
        vector = anchor_vector(sig, image.width / image.height, [{"page_type": "bp", "signature": sig["bp"]}])
        self.assertEqual(vector.tolist(), [-1.0] * (len(ANCHORS) + 1) + [0.0])

    def test_vector_is_deterministic_and_does_not_mutate_inputs(self):
        image = frame(seed=3)
        sig = signatures(image)
        refs = [{"page_type": "bp", "signature": sig["bp"]},
                {"page_type": "battle", "signature": sig["battle"]}]
        first = anchor_vector(sig, image.width / image.height, refs)
        second = anchor_vector(sig, image.width / image.height, refs)
        np.testing.assert_array_equal(first, second)
        self.assertEqual(len(refs), 2)
        self.assertEqual(set(sig), set(ANCHORS))


class FreezeTest(unittest.TestCase):
    def test_frozen_inputs_are_idempotent_and_refuse_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest.json"
            freeze(path, {"config": 1})
            freeze(path, {"config": 1})
            with self.assertRaises(ValueError):
                freeze(path, {"config": 2})


class AcceptanceRuleTest(unittest.TestCase):
    @staticmethod
    def metrics(correct, wrong_other_accept, target_rejected):
        truth = ["bp"] * 6 + ["versus"] * 4 + ["battle"] * 4 + ["other"] * 6
        pred = list(truth)
        for index in [0] * (6 - correct):
            pred[index] = "unknown"
        for index in [i for i, v in enumerate(truth) if v == "other"][:wrong_other_accept]:
            pred[index] = "bp"
        for index in [i for i, v in enumerate(truth) if v in ("bp", "versus", "battle")][:target_rejected]:
            pred[index] = "unknown"
        return evaluate(truth, pred)

    def test_v2_wins_only_when_all_three_conditions_hold(self):
        baseline = self.metrics(correct=10, wrong_other_accept=2, target_rejected=1)
        better = self.metrics(correct=11, wrong_other_accept=1, target_rejected=0)
        worse = self.metrics(correct=11, wrong_other_accept=3, target_rejected=0)
        result = compare_feature_sets({"mlp_fixed_08": baseline, "v2_mlp_fixed_08": better})
        self.assertEqual(result["verdict"], "candidate")
        self.assertTrue(result["pairs"]["mlp_fixed_08"]["candidate_not_worse"])
        result = compare_feature_sets({"mlp_fixed_08": baseline, "v2_mlp_fixed_08": worse})
        self.assertEqual(result["verdict"], "no_gain")

    def test_missing_pairs_are_unmeasured_not_passed(self):
        result = compare_feature_sets({"mlp_fixed_08": self.metrics(10, 1, 1)})
        self.assertEqual(result["verdict"], "unmeasured")
        self.assertEqual(result["pairs"], {})
        self.assertIn("result", result["result_status"])


if __name__ == "__main__":
    unittest.main()
