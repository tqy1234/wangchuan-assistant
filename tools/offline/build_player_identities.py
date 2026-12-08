"""File/CLI adapter for the shared human-confirmed identity domain."""
from __future__ import annotations

import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'backend/src'), str(Path(__file__).resolve().parent)]

import argparse
import hashlib
import json
import os

# Re-export former entry functions for existing scripts/tests during migration.
from wangchuan_replay.identities import (
    STORE_KIND, now, normalize, identity_key, edit_distance_at_most_one,
    empty_store, valid_confirmation, confirmed_sightings, find_player,
    ingest, refresh_derived, merge, split,
)

DEFAULT_STORE = Path('runtime-data/identities/players-v1.json')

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

if __name__ == '__main__':
    main()
