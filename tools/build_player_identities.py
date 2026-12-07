"""Local player-identity store built only from human-confirmed role names (G26g).

Input is a capture-review export whose matches carry reviewer-confirmed ``players``
(screen side -> name/server). OCR candidates never enter the store. Each distinct
(normalized name, server) gets a random local ``player_key``; names one edit apart
are only suggested for merging. Merge and split are explicit commands with history.

The store lives in ``runtime-data/identities/players-v1.json`` and must not be
committed: role names identify other people.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

STORE_KIND = "player-identities"
DEFAULT_STORE = Path("runtime-data/identities/players-v1.json")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize(text: str | None) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    return "".join(ch for ch in text if not ch.isspace() and ch not in "()（）[]【】、,，.。")


def identity_key(name: str, server: str | None) -> str:
    return normalize(name) + "|" + normalize(server)


def edit_distance_at_most_one(a: str, b: str) -> bool:
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = j = edits = 0
    while i < len(a) and j < len(b):
        if a[i] != b[j]:
            edits += 1
            if edits > 1:
                return False
            if len(a) == len(b):
                i += 1
            j += 1
        else:
            i += 1
            j += 1
    return edits + (len(b) - j) + (len(a) - i) <= 1


def empty_store() -> dict:
    return {"kind": STORE_KIND, "schema_version": 1, "self": [], "players": [], "match_players": {},
            "ingested_exports": [], "merge_suggestions": [], "layout_alerts": [], "history": []}


def load_store(path: Path) -> dict:
    if not path.exists():
        return empty_store()
    store = json.loads(path.read_text(encoding="utf-8"))
    if store.get("kind") != STORE_KIND or store.get("schema_version") != 1:
        raise ValueError("not a player-identity store")
    return store


def save_store(path: Path, store: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def valid_confirmation(p) -> bool:
    return (isinstance(p, dict) and isinstance(p.get("name"), str) and p["name"].strip() and len(p["name"]) <= 40
            and p.get("origin") in ("ocr_confirmed", "manual") and p.get("confirmed_by") == "human_reviewer"
            and isinstance(p.get("confirmed_at"), str))


def confirmed_sightings(export: dict) -> list[dict]:
    """Reviewer-confirmed names with the side they were on; nothing else is trusted."""
    sides = {m["match_id"]: m.get("our_side") for m in export.get("structured_matches", [])}
    out = []
    for entry in export.get("assembled_matches", []):
        players = entry.get("players") or entry.get("review", {}).get("players") or {}
        our_side = sides.get(entry["match_id"])
        for side, p in sorted(players.items()):
            if side not in ("left", "right") or not valid_confirmation(p):
                raise ValueError(f"unconfirmed or malformed player in {entry['match_id']}:{side}")
            role = "unknown" if our_side not in ("left", "right") else "self" if side == our_side else "opponent"
            out.append({"match_id": entry["match_id"], "screen_side": side, "role": role, "name": p["name"].strip(),
                        "server": (p.get("server") or "").strip() or None, "origin": p["origin"],
                        "ocr_text": p.get("ocr_text"), "confirmed_at": p["confirmed_at"],
                        "result_evidence_fingerprint": p.get("result_evidence_fingerprint")})
    return out


def find_player(store: dict, key: str):
    return next((p for p in store["players"] if key in p["identity_keys"]), None)


def ingest(store: dict, export: dict, export_sha256: str) -> dict:
    batch = export["batch_id"]
    previous = [e for e in store["ingested_exports"] if e["batch_id"] == batch]
    if previous and max(e["revision"] for e in previous) > export["revision"]:
        raise ValueError("a newer review of this batch was already ingested")
    sightings = confirmed_sightings(export)
    # Re-ingesting a batch replaces its sightings: the latest human review wins, keys stay stable.
    for p in store["players"]:
        p["sightings"] = [s for s in p["sightings"] if s["batch_id"] != batch]
    created = 0
    for s in sightings:
        key = identity_key(s["name"], s["server"])
        player = find_player(store, key)
        if player is None:
            player = {"player_key": "p_" + secrets.token_hex(6), "display_name": s["name"], "server": s["server"],
                      "identity_keys": [key], "aliases": [], "sightings": [], "created_at": now()}
            store["players"].append(player)
            created += 1
        if s["ocr_text"] and s["ocr_text"] != s["name"] and s["ocr_text"] not in player["aliases"]:
            player["aliases"].append(s["ocr_text"])
        player["sightings"].append({"batch_id": batch, "export_sha256": export_sha256, "revision": export["revision"], **{
            k: s[k] for k in ("match_id", "screen_side", "role", "origin", "confirmed_at", "result_evidence_fingerprint")},
            "identity_key": key, "confirmed_by": "human_reviewer", "source": {"kind": "match_header_confirmation"}})
    refresh_derived(store)
    store["ingested_exports"].append({"batch_id": batch, "revision": export["revision"], "sha256": export_sha256,
                                      "confirmed": len(sightings), "at": now()})
    store["history"].append({"kind": "ingest", "batch_id": batch, "revision": export["revision"],
                             "export_sha256": export_sha256, "confirmed": len(sightings), "created": created, "at": now()})
    return {"confirmed": len(sightings), "created": created, "players": len(store["players"]),
            "self": len(store["self"]), "layout_alerts": len(store["layout_alerts"]),
            "merge_suggestions": len(store["merge_suggestions"])}


def refresh_derived(store: dict) -> None:
    for p in store["players"]:
        times = sorted(s["confirmed_at"] for s in p["sightings"])
        p["first_seen"], p["last_seen"] = (times[0], times[-1]) if times else (None, None)
        p["match_ids"] = sorted({f"{s['batch_id']}/{s['match_id']}" for s in p["sightings"]})
    store["self"] = [p["player_key"] for p in store["players"] if any(s["role"] == "self" for s in p["sightings"])]
    self_keys = set(store["self"])
    # A self role seen on the opponent side means the side assignment is wrong for that match; flag, never fix.
    store["layout_alerts"] = [{"batch_id": s["batch_id"], "match_id": s["match_id"], "player_key": p["player_key"],
                               "screen_side": s["screen_side"], "kind": "self_role_on_opponent_side"}
                              for p in store["players"] if p["player_key"] in self_keys
                              for s in p["sightings"] if s["role"] == "opponent"]
    store["match_players"] = {}
    for p in store["players"]:
        for s in p["sightings"]:
            slot = store["match_players"].setdefault(s["batch_id"], {}).setdefault(s["match_id"], {})
            slot[{"self": "our", "opponent": "opponent"}.get(s["role"], s["screen_side"])] = p["player_key"]
    dismissed = {tuple(sorted(x["player_keys"])) for x in store["merge_suggestions"] if x.get("dismissed")}
    suggestions = [x for x in store["merge_suggestions"] if x.get("dismissed")]
    players = store["players"]
    for i, a in enumerate(players):
        for b in players[i + 1:]:
            pair = tuple(sorted((a["player_key"], b["player_key"])))
            if pair in dismissed:
                continue
            if any(edit_distance_at_most_one(ka.split("|")[0], kb.split("|")[0]) and ka.split("|")[1] == kb.split("|")[1]
                   for ka in a["identity_keys"] for kb in b["identity_keys"]):
                suggestions.append({"player_keys": list(pair), "reason": "name_edit_distance_le_1_same_server"})
    store["merge_suggestions"] = suggestions


def merge(store: dict, keep: str, absorb: str, note: str = "") -> None:
    a = next((p for p in store["players"] if p["player_key"] == keep), None)
    b = next((p for p in store["players"] if p["player_key"] == absorb), None)
    if not a or not b or a is b:
        raise ValueError("merge needs two different existing player keys")
    a["identity_keys"] += [k for k in b["identity_keys"] if k not in a["identity_keys"]]
    a["aliases"] += [x for x in [b["display_name"], *b["aliases"]] if x not in a["aliases"] and x != a["display_name"]]
    a["sightings"] += b["sightings"]
    store["players"].remove(b)
    store["history"].append({"kind": "merge", "keep": keep, "absorbed": absorb, "absorbed_record": b, "note": note, "at": now()})
    refresh_derived(store)


def split(store: dict, player_key: str, identity: str, note: str = "") -> str:
    """Move one (name|server) identity and its sightings out to a new key."""
    a = next((p for p in store["players"] if p["player_key"] == player_key), None)
    if not a or identity not in a["identity_keys"] or len(a["identity_keys"]) < 2:
        raise ValueError("split needs an existing key holding this identity and at least one other")
    name, server = identity.split("|", 1)
    moved = [s for s in a["sightings"] if s.get("identity_key") == identity]
    new = {"player_key": "p_" + secrets.token_hex(6), "display_name": name, "server": server or None,
           "identity_keys": [identity], "aliases": [], "sightings": moved, "created_at": now()}
    a["identity_keys"].remove(identity)
    a["sightings"] = [s for s in a["sightings"] if s not in moved]
    store["players"].append(new)
    store["merge_suggestions"].append({"player_keys": sorted([player_key, new["player_key"]]), "dismissed": True,
                                       "reason": "split_by_reviewer"})
    store["history"].append({"kind": "split", "from": player_key, "new": new["player_key"], "identity": identity,
                             "note": note, "at": now()})
    refresh_derived(store)
    return new["player_key"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("ingest", help="add reviewer-confirmed names from a capture-review export")
    p.add_argument("--export", type=Path, required=True)
    p = sub.add_parser("merge")
    p.add_argument("keep")
    p.add_argument("absorb")
    p.add_argument("--note", default="")
    p = sub.add_parser("split")
    p.add_argument("player_key")
    p.add_argument("identity", help="normalized 'name|server' identity key to move out")
    p.add_argument("--note", default="")
    args = parser.parse_args()
    store = load_store(args.store)
    if args.command == "ingest":
        raw = args.export.read_bytes()
        result = ingest(store, json.loads(raw), hashlib.sha256(raw).hexdigest())
    elif args.command == "merge":
        merge(store, args.keep, args.absorb, args.note)
        result = {"players": len(store["players"])}
    else:
        result = {"new_player_key": split(store, args.player_key, args.identity, args.note)}
    save_store(args.store, store)
    # Counts only: names stay inside the local store.
    print(json.dumps({"store": str(args.store), **result}, ensure_ascii=False))


if __name__ == "__main__":
    main()
