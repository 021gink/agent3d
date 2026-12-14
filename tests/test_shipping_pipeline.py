"""End-to-end pipeline regressions for the shipping tools."""
from __future__ import annotations

from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent3d import glbio
from agent3d.core import run
from agent3d import ship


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


class ShippingPipelineRegressions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.work = self.root / "work"
        self.work.mkdir()

    def test_bundle_then_verify_pipeline(self):
        source = self.root / "payload.bin"
        source.write_bytes(b"pipeline package bytes")
        result = run("pipe.run", workdir=str(self.work), steps=[
            {"id": "package", "tool": "ship.bundle", "args": {"files": [str(source)], "out_dir": "release"}},
            {"id": "verify", "tool": "ship.verify", "args": {"bundle": "release"}},
        ])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["stats"]["ok_steps"], 2)
        self.assertTrue((self.work / "release/payload.bin").is_file())
        self.assertTrue((self.work / "release/manifest.json").is_file())
        self.assertTrue(ship.ship_verify(str(self.work / "release"), True)["stats"]["ok"])

    def test_pipeline_accepts_and_enforces_require_traits(self):
        source = self.root / "plain.glb"
        make_triangle(source)
        result = run("pipe.run", workdir=str(self.work), steps=[
            {"id": "package", "tool": "ship.bundle", "args": {
                "files": [str(source)], "out_dir": "release", "require_traits": True}},
        ])
        self.assertFalse(result["ok"], result)
        self.assertIn("xr traits", result["error"]["message"])
        self.assertFalse(any((self.work / "release").iterdir()) if (self.work / "release").is_dir() else False)

    def test_pipeline_rejects_duplicate_bundle_paths(self):
        source = self.root / "payload.bin"
        source.write_bytes(b"single source")
        result = run("pipe.run", workdir=str(self.work), steps=[
            {"id": "package", "tool": "ship.bundle", "args": {
                "files": [str(source), str(source)], "out_dir": "release"}},
        ])
        self.assertFalse(result["ok"], result)
        self.assertFalse(any((self.work / "release").iterdir()) if (self.work / "release").is_dir() else False)

    def test_pipeline_refuses_to_replace_bundle_with_unregistered_file(self):
        old = self.root / "old.bin"
        new = self.root / "new.bin"
        old.write_bytes(b"known good")
        new.write_bytes(b"attempted update")
        target = self.work / "release"
        ship.ship_bundle([str(old)], str(target), None, "web", False, False)
        (target / "unknown.cache").write_bytes(b"not in manifest")
        before = {p.name: p.read_bytes() for p in target.iterdir()}

        result = run("pipe.run", workdir=str(self.work), steps=[
            {"id": "package", "tool": "ship.bundle", "args": {"files": [str(new)], "out_dir": "release"}},
        ])
        self.assertFalse(result["ok"], result)
        after = {p.name: p.read_bytes() for p in target.iterdir()}
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
