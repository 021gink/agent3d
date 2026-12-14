"""Regressions for byte-verified, rollback-safe release bundles."""
from __future__ import annotations

import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent3d import glbio, ship
from agent3d.core import ToolError


def make_triangle(path: Path, *, traits: bool = False) -> None:
    doc = {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": 36}],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 36}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
                       "min": [0.0, 0.0, 0.0], "max": [0.1, 0.1, 0.0]}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
        "nodes": [{"mesh": 0, **({"extras": {"xr": {"grab": True}}} if traits else {})}],
        "scenes": [{"nodes": [0]}], "scene": 0,
    }
    blob = struct.pack("<9f", 0, 0, 0, 0.1, 0, 0, 0, 0.1, 0)
    glbio.write_glb(str(path), doc, blob)


def bundle(files, target: Path):
    return ship.ship_bundle([str(p) for p in files], str(target), None, "web", False, False)


class ShippingRegressions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name: str, content: bytes) -> Path:
        path = self.root / name
        path.write_bytes(content)
        return path

    def snapshot(self, folder: Path):
        return {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}

    def test_duplicate_inputs_and_duplicate_manifest_entries_are_rejected(self):
        src = self.write("part.bin", b"part")
        target = self.root / "release"
        with self.assertRaises(ToolError):
            bundle([src, src], target)
        self.assertFalse(target.exists())
        upper_dir, lower_dir = self.root / "upper", self.root / "lower"
        upper_dir.mkdir(); lower_dir.mkdir()
        upper = upper_dir / "Part.bin"; lower = lower_dir / "part.bin"
        upper.write_bytes(b"upper"); lower.write_bytes(b"lower")
        with self.assertRaises(ToolError):
            bundle([upper, lower], target)
        self.assertFalse(target.exists())

        bundle([src], target)
        manifest_path = target / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["files"].append(dict(manifest["files"][0]))
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaises(ToolError):
            ship.ship_verify(str(target), True)

    def test_existing_unregistered_files_block_replacement_without_mutation(self):
        old = self.write("old.bin", b"known good")
        new = self.write("new.bin", b"replacement")
        target = self.root / "release"
        bundle([old], target)
        (target / "orphan.bin").write_bytes(b"unregistered")
        before = self.snapshot(target)
        with self.assertRaises(ToolError):
            bundle([new], target)
        self.assertEqual(self.snapshot(target), before)

    def test_require_traits_is_enforced_by_check_and_bundle(self):
        plain = self.root / "plain.glb"
        tagged = self.root / "tagged.glb"
        make_triangle(plain)
        make_triangle(tagged, traits=True)

        plain_result = ship.ship_check(str(plain), "web", False, False)
        strict_result = ship.ship_check(str(plain), "web", True, False)
        self.assertFalse(strict_result["stats"]["passed"])
        self.assertIn("xr_traits", strict_result["stats"]["checks"])
        self.assertTrue(plain_result["stats"]["passed"])
        tagged_result = ship.ship_check(str(tagged), "web", True, False)
        self.assertTrue(tagged_result["stats"]["checks"]["xr_traits"])

        target = self.root / "strict-release"
        with self.assertRaises(ToolError):
            ship.ship_bundle([str(plain)], str(target), None, "web", False, True)
        self.assertFalse(target.exists())

    def test_actual_staged_bytes_are_compared_to_source_hash(self):
        source = self.write("payload.bin", b"expected bytes")
        target = self.root / "release"
        real_copy = ship.shutil.copyfile

        def corrupt_copy(src, dst, *args, **kwargs):
            real_copy(src, dst, *args, **kwargs)
            Path(dst).write_bytes(Path(dst).read_bytes()[:-1])
            return dst

        with patch("agent3d.ship.shutil.copyfile", side_effect=corrupt_copy):
            with self.assertRaises(ToolError):
                bundle([source], target)
        self.assertFalse(target.exists())
        self.assertFalse(list(self.root.glob(".release.stage-*")))

    def test_copy_failure_preserves_previous_bundle_byte_for_byte(self):
        old = self.write("old.bin", b"old release")
        first = self.write("first.bin", b"first new file")
        second = self.write("second.bin", b"second new file")
        target = self.root / "release"
        bundle([old], target)
        before = self.snapshot(target)
        real_copy = ship.shutil.copyfile
        calls = 0

        def fail_second(src, dst, *args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("injected copy failure")
            return real_copy(src, dst, *args, **kwargs)

        with patch("agent3d.ship.shutil.copyfile", side_effect=fail_second):
            with self.assertRaises(ToolError):
                bundle([first, second], target)
        self.assertEqual(self.snapshot(target), before)
        self.assertTrue(ship.ship_verify(str(target), True)["stats"]["ok"])
        self.assertFalse(list(self.root.glob(".release.stage-*")))

    def test_commit_failure_rolls_back_previous_bundle(self):
        old = self.write("old.bin", b"previous package")
        new = self.write("new.bin", b"new package")
        target = self.root / "release"
        bundle([old], target)
        before = self.snapshot(target)
        real_replace = ship.os.replace

        def fail_publish(src, dst):
            src_path = Path(src)
            if Path(dst) == target and src_path.name.startswith(".release.stage-"):
                raise OSError("injected directory publish failure")
            return real_replace(src, dst)

        with patch("agent3d.ship.os.replace", side_effect=fail_publish):
            with self.assertRaises(ToolError):
                bundle([new], target)
        self.assertEqual(self.snapshot(target), before)
        self.assertTrue(ship.ship_verify(str(target), True)["stats"]["ok"])
        self.assertFalse(list(self.root.glob(".release.stage-*")))
        self.assertFalse(list(self.root.glob(".release.backup-*")))

    def test_repository_sample_release_still_verifies(self):
        result = ship.ship_verify(str(ROOT / "sample-release"), True)
        self.assertTrue(result["stats"]["ok"], result)
        self.assertEqual(result["stats"]["files"], 2)


if __name__ == "__main__":
    unittest.main()
