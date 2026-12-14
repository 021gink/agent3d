"""Regression tests for chunk-safe, lossless and structurally checked GLB access."""
from __future__ import annotations

import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent3d import core, glbio


CUSTOM_CHUNK = 0x12345678


def pack_glb(doc: dict, blob: bytes | None = None, extras=()) -> bytes:
    raw_json = json.dumps(doc, separators=(",", ":"), allow_nan=False).encode("utf-8")
    raw_json += b" " * (-len(raw_json) % 4)
    chunks = [(glbio.CHUNK_JSON, raw_json)]
    if blob is not None:
        blob = blob + b"\x00" * (-len(blob) % 4)
        chunks.append((glbio.CHUNK_BIN, blob))
    chunks.extend(extras)
    body = b"".join(struct.pack("<II", len(data), kind) + data for kind, data in chunks)
    return glbio.MAGIC + struct.pack("<II", 2, 12 + len(body)) + body


class GLBIO(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_container_lengths_and_unknown_chunks_survive_in_place_annotation(self):
        path = self.root / "annotate.glb"
        payload = b"bin!"
        custom = b"keep-unknown-chunk!!" + b" " * (-(len(b"keep-unknown-chunk!!")) % 4)
        doc = {
            "asset": {"version": "2.0", "generator": "test"},
            "buffers": [{"byteLength": len(payload)}],
            "scene": 0,
            "scenes": [{"nodes": [0]}],
            "nodes": [{"name": "Anchor"}],
        }
        path.write_bytes(pack_glb(doc, payload, [(CUSTOM_CHUNK, custom)]))
        before = glbio.read_glb_container(path)
        before_bin = next(c.data for c in before.chunks if c.chunk_type == glbio.CHUNK_BIN)
        before_unknown = next(c.data for c in before.chunks if c.chunk_type == CUSTOM_CHUNK)

        result = core.call("xr.traits", input=path, out=path, traits={"#0": {"grab": True}})
        self.assertTrue(result["ok"])
        after = glbio.read_glb_container(path)
        self.assertEqual(next(c.data for c in after.chunks if c.chunk_type == glbio.CHUNK_BIN), before_bin)
        self.assertEqual(next(c.data for c in after.chunks if c.chunk_type == CUSTOM_CHUNK), before_unknown)
        self.assertEqual([c.chunk_type for c in after.chunks], [c.chunk_type for c in before.chunks])
        self.assertEqual(after.doc["nodes"][0]["extras"]["xr"], {"grab": True})

        malformed = self.root / "trailing.glb"
        malformed.write_bytes(path.read_bytes() + b"junk")
        with self.assertRaises(core.ToolError) as caught:
            glbio.read_glb(str(malformed))
        self.assertEqual(caught.exception.code, "INPUT_INVALID")
        self.assertIn("trailing bytes", str(caught.exception))

        truncated = self.root / "truncated.glb"
        raw = bytearray(path.read_bytes())
        struct.pack_into("<I", raw, 12, len(raw))  # First JSON chunk now claims the entire file.
        truncated.write_bytes(raw)
        with self.assertRaises(core.ToolError):
            glbio.read_glb(str(truncated))

    def test_node_cycles_and_transform_numeric_bounds_are_rejected(self):
        cyclic = {
            "asset": {"version": "2.0"},
            "nodes": [{"children": [1]}, {"children": [0]}],
        }
        errors = glbio.problems(cyclic, None)
        self.assertTrue(any("cycle" in e for e in errors), errors)
        with self.assertRaises(core.ToolError):
            glbio.world_matrices(cyclic)

        detached_cycle = {
            "asset": {"version": "2.0"},
            "scene": 0,
            "scenes": [{"nodes": [0]}],
            "nodes": [{"name": "Visible"}, {"children": [2]}, {"children": [1]}],
        }
        self.assertTrue(any("cycle" in e for e in glbio.problems(detached_cycle, None)))

        too_large = {
            "asset": {"version": "2.0"},
            "nodes": [{"translation": [1e40, 0, 0]}],
        }
        self.assertTrue(any("float32" in e for e in glbio.problems(too_large, None)))
        non_affine = {
            "asset": {"version": "2.0"},
            "nodes": [{"matrix": [1, 0, 0, 1, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]}],
        }
        self.assertTrue(any("affine" in e for e in glbio.problems(non_affine, None)))

    def test_sparse_accessor_indices_and_ranges_are_validated(self):
        values = struct.pack("<6f", 1, 2, 3, 4, 5, 6)
        blob = bytes((0, 2, 0, 0)) + values
        doc = {
            "asset": {"version": "2.0"},
            "buffers": [{"byteLength": len(blob)}],
            "bufferViews": [
                {"buffer": 0, "byteOffset": 0, "byteLength": 2},
                {"buffer": 0, "byteOffset": 4, "byteLength": len(values)},
            ],
            "accessors": [{
                "componentType": 5126, "type": "VEC3", "count": 3,
                "sparse": {
                    "count": 2,
                    "indices": {"bufferView": 0, "componentType": 5121},
                    "values": {"bufferView": 1},
                },
            }],
        }
        self.assertEqual(glbio.problems(doc, blob), [])
        unordered = bytes((2, 1, 0, 0)) + values
        errors = glbio.problems(doc, unordered)
        self.assertTrue(any("strictly increasing" in e for e in errors), errors)
        out_of_range = bytes((0, 3, 0, 0)) + values
        errors = glbio.problems(doc, out_of_range)
        self.assertTrue(any(">= accessor count" in e for e in errors), errors)

    def test_skin_and_animation_references_are_checked(self):
        packed = struct.pack("<2f", 0, 1) + struct.pack("<6f", 0, 0, 0, 1, 2, 3) + struct.pack("<16f", *np.eye(4).T.reshape(-1))
        valid = {
            "asset": {"version": "2.0"},
            "buffers": [{"byteLength": len(packed)}],
            "bufferViews": [
                {"buffer": 0, "byteOffset": 0, "byteLength": 8},
                {"buffer": 0, "byteOffset": 8, "byteLength": 24},
                {"buffer": 0, "byteOffset": 32, "byteLength": 64},
            ],
            "accessors": [
                {"bufferView": 0, "componentType": 5126, "count": 2, "type": "SCALAR"},
                {"bufferView": 1, "componentType": 5126, "count": 2, "type": "VEC3"},
                {"bufferView": 2, "componentType": 5126, "count": 1, "type": "MAT4"},
            ],
            "nodes": [{"name": "joint"}, {"name": "animated"}],
            "skins": [{"joints": [0], "skeleton": 0, "inverseBindMatrices": 2}],
            "animations": [{
                "samplers": [{"input": 0, "output": 1, "interpolation": "LINEAR"}],
                "channels": [{"sampler": 0, "target": {"node": 1, "path": "translation"}}],
            }],
        }
        self.assertEqual(glbio.problems(valid, packed), [])

        doc = {
            "asset": {"version": "2.0"},
            "nodes": [{}],
            "accessors": [{"componentType": 5126, "type": "VEC3", "count": 1}],
            "skins": [{"joints": [2], "skeleton": 4, "inverseBindMatrices": 0}],
            "animations": [{
                "samplers": [{"input": 0, "output": 8, "interpolation": "CIRCULAR"}],
                "channels": [{"sampler": 3, "target": {"node": 9, "path": "translation"}}],
            }],
        }
        errors = glbio.problems(doc, None)
        for expected in ("skins[0].joints[0]", "skins[0].skeleton", "inverseBindMatrices",
                         "animations[0].samplers[0].output", "interpolation", "channels[0].sampler",
                         "channels[0].target.node"):
            self.assertTrue(any(expected in e for e in errors), (expected, errors))

    def test_interleaved_float_accessor_is_zero_copy_and_matrix_limits_are_checked(self):
        rows = [(1.0, 2.0, 3.0, 99.0), (4.0, 5.0, 6.0, 99.0), (7.0, 8.0, 9.0, 99.0)]
        blob = b"".join(struct.pack("<4f", *row) for row in rows)
        doc = {
            "asset": {"version": "2.0"},
            "buffers": [{"byteLength": len(blob)}],
            "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(blob), "byteStride": 16}],
            "accessors": [{"bufferView": 0, "byteOffset": 0, "componentType": 5126, "count": 3, "type": "VEC3"}],
        }
        view = glbio.read_accessor(doc, blob, 0)
        self.assertIsNotNone(view)
        np.testing.assert_array_equal(view, [[1, 2, 3], [4, 5, 6], [7, 8, 9]])
        self.assertFalse(view.flags.owndata)
        self.assertFalse(view.flags.writeable)

        huge_matrix = {
            "asset": {"version": "2.0"},
            "nodes": [{"matrix": [1e40, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]}],
        }
        self.assertTrue(any("float32" in e for e in glbio.problems(huge_matrix, None)))

        malformed = {
            "asset": {"version": "2.0"},
            "bufferViews": [{"buffer": 0, "byteLength": 16, "byteStride": "not-an-integer"}],
            "accessors": [{"bufferView": 0, "componentType": [], "type": "VEC3", "count": 1}],
        }
        errors = glbio.problems(malformed, None)
        self.assertTrue(errors, "malformed nested JSON should produce a structural diagnostic")


if __name__ == "__main__":
    unittest.main()
