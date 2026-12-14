"""XR readiness regressions: visibility, duplicate labels, quantization and texture dimensions."""
from __future__ import annotations

import base64
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent3d import core, glbio, xr


def make_mesh_doc(nodes, *, mesh_count=1, extensions_used=None, accessor=None, image=None):
    """One triangle with bounds [0,1]^3; optionally duplicate mesh references or append an image."""
    blob = struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 1)
    views = [{"buffer": 0, "byteOffset": 0, "byteLength": len(blob)}]
    accessors = [accessor or {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
                              "min": [0, 0, 0], "max": [1, 1, 1]}]
    images = []
    if image is not None:
        pad = b"\x00" * (-len(blob) % 4)
        blob += pad
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(image)})
        images = [{"bufferView": 1, "mimeType": "image/ktx2"}]
        blob += image
    return {
        "asset": {"version": "2.0", "generator": "test_xr"},
        "buffers": [{"byteLength": len(blob)}],
        "bufferViews": views,
        "accessors": accessors,
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]} for _ in range(mesh_count)],
        "nodes": nodes,
        "scenes": [{"nodes": [i for i, node in enumerate(nodes) if not any(i in (n.get("children") or []) for n in nodes if isinstance(n, dict))]}],
        "scene": 0,
        "extensionsUsed": list(extensions_used or []),
        "images": images,
    }, blob


def write_glb(path: Path, doc: dict, blob: bytes | None):
    glbio.write_glb(str(path), doc, blob)
    return str(path)


class XRRegressions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_duplicate_names_are_all_targeted_and_stats_remain_distinguishable(self):
        nodes = [{"name": "handle", "mesh": 0}, {"name": "handle", "mesh": 0}]
        doc, blob = make_mesh_doc(nodes)
        source, out = self.root / "in.glb", self.root / "out.glb"
        write_glb(source, doc, blob)
        result = core.call("xr.traits", input=str(source), out=str(out), traits={"handle": {"grab": True}})
        self.assertEqual(set(result["stats"]["nodes_updated"]), {"handle#0", "handle#1"})
        self.assertIn("matched nodes [0, 1]", result["warnings"][0])
        self.assertEqual(result["stats"]["xr_traits"], {"handle#0": ["grab"], "handle#1": ["grab"]})
        self.assertEqual(xr.resolve_nodes(doc, "handle"), [0, 1])
        self.assertEqual(xr.resolve_nodes(doc, "#1"), [1])

        colliding, colliding_blob = make_mesh_doc([
            {"name": "part", "mesh": 0}, {"name": "part", "mesh": 0}, {"name": "part#0", "mesh": 0},
        ])
        labels = glbio.node_labels(colliding)
        self.assertEqual(len(set(labels.values())), 3)
        colliding_src, colliding_out = self.root / "colliding.glb", self.root / "colliding-out.glb"
        write_glb(colliding_src, colliding, colliding_blob)
        collision_result = core.call("xr.traits", input=str(colliding_src), out=str(colliding_out),
                                     traits={"*": {"grab": True}})
        self.assertEqual(len(collision_result["stats"]["nodes_updated"]), 3)
        self.assertEqual(len(collision_result["stats"]["xr_traits"]), 3)

    def test_hidden_parent_excludes_entire_subtree_unless_requested(self):
        nodes = [
            {"name": "hidden-root", "visible": True, "children": [1],
             "extensions": {"KHR_node_visibility": {"visible": False}}},
            {"name": "child", "mesh": 0},
            {"name": "visible", "mesh": 0},
        ]
        doc, blob = make_mesh_doc(nodes, extensions_used=["KHR_node_visibility"])
        doc["scenes"][0]["nodes"] = [0, 2]
        self.assertEqual(glbio.visible_node_indices(doc), {2})
        self.assertEqual(xr.resolve_nodes(doc, "*"), [2])
        visible = glbio.summary(doc, blob)
        all_nodes = glbio.summary(doc, blob, include_hidden=True)
        self.assertEqual((visible["mesh_nodes"], visible["triangles"]), (1, 1))
        self.assertEqual((all_nodes["mesh_nodes"], all_nodes["triangles"]), (2, 2))

    def test_hidden_only_geometry_does_not_pass_readiness_by_default(self):
        nodes = [{"name": "hidden", "mesh": 0, "visible": False}]
        doc, blob = make_mesh_doc(nodes)
        limits = xr.preset_limits("mobile-ar", None, None, None, None)
        default = xr.readiness(doc, blob, limits)
        explicit = xr.readiness(doc, blob, limits, include_hidden=True)
        self.assertFalse(default["checks"].get("geometry", True))
        self.assertTrue(any("no renderable triangles" in item for item in default["errors"]))
        self.assertTrue(explicit["checks"]["geometry"])
        self.assertEqual(explicit["summary"]["triangles"], 1)

        source = self.root / "hidden.glb"
        write_glb(source, doc, blob)
        check_default = core.call("xr.check", input=str(source))
        check_explicit = core.call("xr.check", input=str(source), include_hidden=True)
        self.assertFalse(check_default["stats"]["checks"]["geometry"])
        self.assertTrue(check_explicit["stats"]["checks"]["geometry"])

    def test_non_object_extras_and_non_object_extras_xr_are_reported_not_crashed(self):
        limits = xr.preset_limits("mobile-ar", None, None, None, None)
        cyclic = {"asset": {"version": "2.0"}, "nodes": [{"children": [0]}],
                  "scenes": [{"nodes": [0]}], "scene": 0}
        cycle_report = xr.readiness(cyclic, None, limits)
        self.assertFalse(cycle_report["passed"])
        self.assertTrue(any("cycle" in error for error in cycle_report["errors"]))
        for extras in (["legacy", 1], {"xr": "not-an-object"}):
            doc, blob = make_mesh_doc([{"name": "node", "mesh": 0, "extras": extras}])
            errors = glbio.problems(doc, blob)
            self.assertTrue(any("extras" in e for e in errors), errors)
            ready = xr.readiness(doc, blob, limits)
            self.assertFalse(ready["passed"])
            src, out = self.root / "invalid.glb", self.root / "should-not-exist.glb"
            write_glb(src, doc, blob)
            result = core.run("xr.traits", input=str(src), out=str(out), traits={"#0": {"grab": True}})
            self.assertFalse(result["ok"])
            self.assertFalse(out.exists())

    def test_normalized_quantized_position_bounds_are_dequantized_before_node_transform(self):
        # Three SHORT VEC3 vertices, each padded to 4-byte element alignment.
        blob = b"".join(struct.pack("<hhhH", *v, 0) for v in [(-32767, 0, 0), (32767, 0, 0), (0, 32767, 32767)])
        accessor = {"bufferView": 0, "componentType": 5122, "normalized": True, "count": 3, "type": "VEC3",
                    "min": [-32767, 0, 0], "max": [32767, 32767, 32767]}
        doc = {
            "asset": {"version": "2.0"}, "extensionsUsed": ["KHR_mesh_quantization"],
            "extensionsRequired": ["KHR_mesh_quantization"],
            "buffers": [{"byteLength": len(blob)}],
            "bufferViews": [{"buffer": 0, "byteLength": len(blob), "byteStride": 8}],
            "accessors": [accessor], "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
            "nodes": [{"mesh": 0, "translation": [2, 0, 0], "scale": [2, 1, 1]}],
            "scenes": [{"nodes": [0]}], "scene": 0,
        }
        self.assertEqual(glbio.problems(doc, blob), [])
        bounds = glbio.node_bounds(doc, blob)[0]
        np.testing.assert_allclose(bounds[0], [0, 0, 0])
        np.testing.assert_allclose(bounds[1], [4, 1, 1])

    def test_quantized_position_requires_extension_and_valid_accessor_contract(self):
        blob = b"\x00" * 24
        accessor = {"bufferView": 0, "componentType": 5122, "normalized": False, "count": 3, "type": "VEC3",
                    "min": [-1, -1, -1], "max": [1, 1, 1]}
        doc = {
            "asset": {"version": "2.0"}, "buffers": [{"byteLength": 24}],
            "bufferViews": [{"buffer": 0, "byteLength": 24, "byteStride": 8}], "accessors": [accessor],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}], "nodes": [{"mesh": 0}],
            "scenes": [{"nodes": [0]}], "scene": 0,
        }
        problems = glbio.problems(doc, blob)
        self.assertTrue(any("KHR_mesh_quantization is not required" in e for e in problems), problems)
        doc["extensionsUsed"] = ["KHR_mesh_quantization"]
        doc["extensionsRequired"] = ["KHR_mesh_quantization"]
        doc["accessors"][0].pop("max")
        problems = glbio.problems(doc, blob)
        self.assertTrue(any("requires min and max" in e for e in problems), problems)

    def test_ktx2_dimensions_are_measured_from_embedded_header(self):
        header = bytearray(80)
        header[:12] = glbio.KTX2_IDENTIFIER
        struct.pack_into("<II", header, 20, 4096, 2048)
        doc, blob = make_mesh_doc([{"name": "textured", "mesh": 0}], image=bytes(header))
        self.assertEqual(glbio.image_sizes(doc, blob), [(4096, 2048)])
        limits = xr.preset_limits("mobile-ar", None, None, None, None)
        result = xr.readiness(doc, blob, limits)
        self.assertEqual(result["summary"]["max_texture_px"], 4096)
        self.assertFalse(result["checks"]["textures"])

        data_uri_doc = {"images": [{"uri": "data:image/ktx2;base64," + base64.b64encode(header).decode()}]}
        self.assertEqual(glbio.image_sizes(data_uri_doc, None), [(4096, 2048)])
        invalid = bytearray(header)
        struct.pack_into("<I", invalid, 20, 0)
        self.assertEqual(glbio._ktx2_dimensions(bytes(invalid)), None)
        bad_doc, bad_blob = make_mesh_doc([{"name": "bad-texture", "mesh": 0}], image=bytes(invalid))
        self.assertTrue(any("invalid or incomplete KTX2 header" in e for e in glbio.problems(bad_doc, bad_blob)))

    def test_summary_reuses_world_matrices_and_shared_mesh_bounds(self):
        blob = struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 1)
        doc = {
            "asset": {"version": "2.0"}, "buffers": [{"byteLength": len(blob)}],
            "bufferViews": [{"buffer": 0, "byteLength": len(blob)}],
            "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3"}],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
            "nodes": [{"mesh": 0}, {"mesh": 0, "translation": [10, 0, 0]}],
            "scenes": [{"nodes": [0, 1]}], "scene": 0,
        }
        original_world = glbio.world_matrices
        original_read = glbio.read_accessor
        with patch.object(glbio, "world_matrices", wraps=original_world) as world_mock, \
             patch.object(glbio, "read_accessor", wraps=original_read) as read_mock:
            summary = glbio.summary(doc, blob)
        self.assertEqual(world_mock.call_count, 1)
        self.assertEqual(read_mock.call_count, 1)
        self.assertEqual(summary["mesh_nodes"], 2)
        self.assertEqual(summary["triangles"], 2)
        np.testing.assert_allclose(summary["bbox_min"], [0, 0, 0])
        np.testing.assert_allclose(summary["bbox_max"], [11, 1, 1])

    def test_512_affine_aabb_transforms_match_eight_corner_reference(self):
        rng = np.random.default_rng(20261214)
        max_error = 0.0
        for _ in range(512):
            matrix = np.eye(4)
            matrix[:3, :3] = rng.uniform(-0.5, 0.5, size=(3, 3))
            matrix[:3, 3] = rng.uniform(-0.5, 0.5, size=3)
            lo = rng.uniform(-0.5, 0.0, size=3)
            hi = rng.uniform(0.0, 0.5, size=3)
            actual = glbio._transform_bounds(lo, hi, matrix)
            corners = np.array([[x, y, z, 1.0] for x in (lo[0], hi[0])
                                for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
            transformed = (matrix @ corners.T).T[:, :3]
            expected = (transformed.min(axis=0), transformed.max(axis=0))
            max_error = max(max_error, float(np.max(np.abs(actual[0] - expected[0]))),
                            float(np.max(np.abs(actual[1] - expected[1]))))
        self.assertLessEqual(max_error, 4.45e-16, f"maximum corner-method deviation: {max_error:.3g}")


if __name__ == "__main__":
    unittest.main()
