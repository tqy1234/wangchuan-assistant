"""Tests for the local player-identity store (G26g). All role names are fictional."""

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))
_sys.path.insert(0, str(_PROJECT / 'tools/offline'))
from pathlib import Path
import sys
import unittest

import build_player_identities as ids


def confirmed(name, server, origin="ocr_confirmed", ocr=None):
    return {"name": name, "server": server, "origin": origin, "ocr_text": ocr if ocr is not None else name,
            "confirmed_by": "human_reviewer", "confirmed_at": "2026-01-01T00:00:00+00:00"}


def export(revision, matches, batch="b1"):
    return {"batch_id": batch, "revision": revision,
            "structured_matches": [{"match_id": mid, "our_side": side} for mid, side, _ in matches],
            "assembled_matches": [{"match_id": mid, "players": players} for mid, _, players in matches]}


class IdentityStoreTest(unittest.TestCase):
    def test_only_confirmed_names_enter_and_keys_stay_stable(self):
        store = ids.empty_store()
        data = export(5, [("m1", "left", {"left": confirmed("Alpha", "North"), "right": confirmed("Beta", "South")}),
                          ("m2", "left", {"left": confirmed("Alpha2", "North"),  # a second own role
                                          "right": confirmed("Ｂｅｔａ", "South", origin="manual", ocr="Bata")}),
                          ("m3", "left", {})])
        result = ids.ingest(store, data, "sha-a")
        self.assertEqual((result["confirmed"], result["players"], result["self"]), (4, 3, 2))
        beta = ids.find_player(store, ids.identity_key("Beta", "South"))
        self.assertEqual(len(beta["sightings"]), 2, "full-width variant normalizes to the same identity")
        self.assertIn("Bata", beta["aliases"], "OCR variant kept as an alias")
        self.assertEqual(store["match_players"]["b1"]["m1"], {"our": store["self"][0], "opponent": beta["player_key"]})
        keys = {p["player_key"] for p in store["players"]}
        ids.ingest(store, export(6, [("m1", "left", {"left": confirmed("Alpha", "North"),
                                                     "right": confirmed("Beta", "South")})]), "sha-b")
        self.assertEqual({p["player_key"] for p in store["players"]}, keys, "re-ingest keeps keys")
        self.assertEqual(len(beta["sightings"]), 1, "latest review of a batch replaces its sightings")
        with self.assertRaises(ValueError):
            ids.ingest(store, export(4, []), "sha-old")
        bad = export(7, [("m1", "left", {"left": {**confirmed("Alpha", "North"), "origin": "automatic"}})])
        with self.assertRaises(ValueError):
            ids.ingest(store, bad, "sha-bad")

    def test_layout_alert_and_merge_suggestion_without_auto_merge(self):
        store = ids.empty_store()
        ids.ingest(store, export(1, [("m1", "left", {"left": confirmed("Alpha", "North"), "right": confirmed("Gamma", "East")}),
                                     ("m2", "right", {"left": confirmed("Alpha", "North"), "right": confirmed("Gamm", "East")})]), "s")
        self.assertEqual([a["match_id"] for a in store["layout_alerts"]], ["m2"], "own role on the opponent side is flagged")
        self.assertEqual(len(store["merge_suggestions"]), 1)
        self.assertEqual(len(store["players"]), 3, "suggestions never merge automatically")
        gamma, gamm = (ids.find_player(store, ids.identity_key(n, "East"))["player_key"] for n in ("Gamma", "Gamm"))
        ids.merge(store, gamma, gamm, "same person")
        merged = ids.find_player(store, ids.identity_key("Gamm", "East"))
        self.assertEqual(merged["player_key"], gamma)
        self.assertEqual(len(store["players"]), 2)
        self.assertEqual(store["merge_suggestions"], [])
        new_key = ids.split(store, gamma, ids.identity_key("Gamm", "East"), "different people")
        self.assertEqual(len(ids.find_player(store, ids.identity_key("Gamm", "East"))["sightings"]), 1)
        self.assertNotEqual(new_key, gamma)
        self.assertTrue(all(s.get("dismissed") for s in store["merge_suggestions"]), "a split pair is not suggested again")
        self.assertEqual([h["kind"] for h in store["history"]], ["ingest", "merge", "split"])

    def test_edit_distance(self):
        self.assertTrue(ids.edit_distance_at_most_one("abc", "abd"))
        self.assertTrue(ids.edit_distance_at_most_one("abc", "ab"))
        self.assertFalse(ids.edit_distance_at_most_one("abc", "xyz"))


if __name__ == "__main__":
    unittest.main()
