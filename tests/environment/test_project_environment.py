"""Node selection and the official Windows package check. No network."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))
_sys.path.insert(0, str(_PROJECT / 'tools'))

import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from project_environment import (
    MINIMUM_NODE, _extract_node, _local_node, _system_node, _usable_node, node_archive, node_version,
)


class NodeEnvironmentTests(unittest.TestCase):
    def test_version_and_archive_selection(self):
        self.assertEqual(node_version("v22.14.0\n"), (22, 14))
        self.assertLess((20, 18), MINIMUM_NODE)
        self.assertGreaterEqual((22, 0), MINIMUM_NODE)
        digest, name = node_archive(
            "abc\n" + "a" * 64 + "  node-v22.14.0-win-x64.zip\n" + "b" * 64 + "  node-v22.14.0-win-arm64.zip\n",
            "win-x64")
        self.assertEqual((digest, name), ("a" * 64, "node-v22.14.0-win-x64.zip"))
        with self.assertRaises(ValueError):
            node_archive("a" * 64 + "  node-v22.14.0-win-x64.zip\n" + "b" * 64 + "  node-v22.15.0-win-x64.zip\n",
                         "win-x64")

    def test_system_node_on_path_is_reused(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            if os.name == "nt":
                node, npm, old = folder / "node.cmd", folder / "npm.cmd", folder / "old.cmd"
                node.write_text("@echo off\r\necho v22.14.0\r\n", encoding="ascii")
                npm.write_text("@echo off\r\n", encoding="ascii")
                old.write_text("@echo off\r\necho v18.0.0\r\n", encoding="ascii")
                os.environ["PATHEXT"] = ".COM;.EXE;.BAT;.CMD"
            else:
                node, npm, old = folder / "node", folder / "npm", folder / "old"
                node.write_text("#!/bin/sh\necho v22.14.0\n", encoding="ascii")
                npm.write_text("#!/bin/sh\n", encoding="ascii")
                old.write_text("#!/bin/sh\necho v18.0.0\n", encoding="ascii")
                for script in (node, npm, old):
                    script.chmod(0o755)
            self.assertIsNone(_usable_node(old, npm))
            previous = os.environ.get("PATH")
            os.environ["PATH"] = str(folder) + os.pathsep + (previous or "")
            try:
                found = _system_node()
            finally:
                if previous is None:
                    os.environ.pop("PATH", None)
                else:
                    os.environ["PATH"] = previous
            self.assertEqual(Path(found[0]).resolve(), node.resolve())

    def test_local_archive_stays_inside_the_project(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / "node.zip"
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("../outside.txt", "no")
            with self.assertRaises(ValueError):
                _extract_node(package, root / ".node")
            self.assertFalse((root / "outside.txt").exists())
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("node-v22.14.0-win-x64/node.exe", "")
                archive.writestr("node-v22.14.0-win-x64/npm.cmd", "@echo off\r\n")
            _extract_node(package, root / ".node")
            self.assertTrue((root / ".node/node-v22.14.0-win-x64/npm.cmd").is_file())
            self.assertIsNone(_local_node(root))  # The empty node.exe is not a usable runtime.


if __name__ == "__main__":
    unittest.main(verbosity=2)
