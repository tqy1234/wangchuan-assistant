"""Wiki-only SIFT vector retrieval with geometric checks, plus a global-vector baseline."""
from __future__ import annotations

import math
import cv2
import numpy as np
from PIL import Image

from .wiki_vector_index import extract_features

MATCH_CONFIG = {"version": "wiki_sift_match_v1", "shortlist": 24, "nearest_neighbors": 4,
                "ratio": 0.75, "ransac_pixels": 5., "minimum_inliers": 8,
                "minimum_inlier_ratio": 0.35, "minimum_query_coverage": 0.02,
                "thresholds_calibrated": False}


def distinct_characters(candidates: list[dict], count=3) -> list[dict]:
    seen, output = set(), []
    for row in candidates:
        if row["character_id"] not in seen:
            seen.add(row["character_id"])
            output.append(row)
            if len(output) == count:
                break
    return output


class WikiMatcher:
    def __init__(self, index: dict):
        self.index = index
        self.assets = index["metadata"]["assets"]
        if len(index["descriptors"]) < 4:
            raise ValueError("百科图库没有足够局部特征")
        cv2.setRNGSeed(0)
        self.flann = cv2.FlannBasedMatcher(dict(algorithm=1, trees=4), dict(checks=128))
        self.flann.add([index["descriptors"]])
        self.flann.train()

    def global_rank(self, vector) -> tuple[list[dict], np.ndarray]:
        vectors = self.index["global_vectors"]
        scores = .7 * vectors[:, :2048].dot(vector[:2048]) + .3 * vectors[:, 2048:].dot(vector[2048:])
        order = np.argsort(-scores, kind="stable")
        rows = [{**self.asset_fields(int(i)), "score": round(float(scores[i]), 6)} for i in order]
        return distinct_characters(rows), scores

    def asset_fields(self, index: int) -> dict:
        asset = self.assets[index]
        return {key: asset.get(key) for key in ("asset_id", "character_id", "character_name", "skin_name",
                                               "asset_kind", "source_url", "relative_path", "sha256")}

    def pair_geometry(self, query: dict, asset_index: int) -> dict:
        start, end = self.index["offsets"][asset_index:asset_index + 2]
        reference = self.index["descriptors"][start:end]
        if len(reference) < 2 or len(query["descriptors"]) < 4:
            return {"good_matches": 0, "inliers": 0, "inlier_ratio": 0., "query_coverage": 0.,
                    "geometry_supported": False, "geometry_score": 0., "quad": None}
        pairs = cv2.BFMatcher(cv2.NORM_L2).knnMatch(query["descriptors"], reference, k=2)
        good = [pair[0] for pair in pairs if len(pair) == 2 and pair[0].distance < MATCH_CONFIG["ratio"] * pair[1].distance]
        count, ratio, coverage, quad = 0, 0., 0., None
        if len(good) >= 4:
            source_points = np.float32([query["points"][m.queryIdx] for m in good])
            target_points = np.float32([self.index["points"][start + m.trainIdx] for m in good])
            cv2.setRNGSeed(0)
            transform, mask = cv2.findHomography(source_points, target_points, cv2.RANSAC, MATCH_CONFIG["ransac_pixels"])
            if transform is not None and mask is not None and np.isfinite(transform).all():
                selected = mask.ravel().astype(bool)
                count, ratio = int(selected.sum()), float(selected.mean())
                width, height = query["processed_size"]
                if count >= 3:
                    coverage = float(abs(cv2.contourArea(cv2.convexHull(source_points[selected])))) / float(width * height)
                corners = np.float32([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]]).reshape(-1, 1, 2)
                projected = cv2.perspectiveTransform(corners, transform).reshape(-1, 2)
                reference_size = self.assets[asset_index]["processed_size"]
                area = abs(cv2.contourArea(projected))
                if (np.isfinite(projected).all() and cv2.isContourConvex(projected)
                        and 4 < area < reference_size[0] * reference_size[1] * 4):
                    scale = self.assets[asset_index]["scale"]
                    quad = (projected / scale).round(2).tolist()
        supported = (quad is not None and count >= MATCH_CONFIG["minimum_inliers"] and
                     ratio >= MATCH_CONFIG["minimum_inlier_ratio"] and coverage >= MATCH_CONFIG["minimum_query_coverage"])
        score = count * ratio * min(1., coverage / .15) if quad else 0.
        return {"good_matches": len(good), "inliers": count, "inlier_ratio": round(ratio, 6),
                "query_coverage": round(coverage, 6), "geometry_supported": bool(supported),
                "geometry_score": round(score, 6), "quad": quad}

    def match(self, image: Image.Image, *, candidate_count: int = 3) -> dict:
        if not 1 <= candidate_count <= 10:
            raise ValueError("candidate_count must be between 1 and 10")
        query = extract_features(image.convert("RGB"), config=self.index["metadata"]["config"])
        if not len(query["descriptors"]) or not np.linalg.norm(query["global_vector"]):
            return {"candidates": [], "global_candidates": [], "decision": "unknown", "query_keypoints": 0}
        global_candidates, global_scores = self.global_rank(query["global_vector"])
        k = min(MATCH_CONFIG["nearest_neighbors"], len(self.index["descriptors"]))
        neighbors = self.flann.knnMatch(query["descriptors"], k=k)
        votes = np.zeros(len(self.assets), dtype=np.int32)
        raw_votes = np.zeros(len(self.assets), dtype=np.int32)
        for pair in neighbors:
            if not pair:
                continue
            best = pair[0]
            owner = int(self.index["owners"][best.trainIdx])
            raw_votes[owner] += 1
            other = next((m for m in pair[1:] if self.assets[int(self.index["owners"][m.trainIdx])]["character_id"] != self.assets[owner]["character_id"]), None)
            if other is None and len(pair) > 1:
                other = pair[1]
            if other is not None and best.distance < MATCH_CONFIG["ratio"] * other.distance:
                votes[owner] += 1
        shortlist = sorted(range(len(self.assets)), key=lambda i: (-int(votes[i]), -int(raw_votes[i]), -float(global_scores[i])))[:MATCH_CONFIG["shortlist"]]
        candidates = []
        for index in shortlist:
            candidates.append({**self.asset_fields(index), **self.pair_geometry(query, index),
                               "retrieval_votes": int(votes[index]), "global_score": round(float(global_scores[index]), 6)})
        candidates.sort(key=lambda row: (not row["geometry_supported"], -row["geometry_score"],
                                        -row["inliers"], -row["good_matches"], -row["retrieval_votes"], -row["global_score"], row["asset_id"]))
        selected = distinct_characters(candidates, candidate_count)
        supported = bool(selected and selected[0]["geometry_supported"])
        return {"candidates": selected, "global_candidates": global_candidates,
                "decision": "geometry_supported_candidate" if supported else "unknown",
                "proposed_character_id": selected[0]["character_id"] if supported else None,
                "query_keypoints": len(query["descriptors"]), "reference_assets_examined": len(shortlist),
                "assigned_character_id": None, "automatic_confirmation": False}
