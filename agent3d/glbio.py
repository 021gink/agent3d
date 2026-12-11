"""Lossless GLB container access.

trimesh re-encodes geometry and drops what it does not model (skins, animations, extensions, extras). Tools that only
annotate or measure an asset (xr.traits, qa.spatial, render.sheet scaling, ship.bundle) therefore patch the JSON chunk
directly and leave the binary payload byte-identical.
"""
from __future__ import annotations

import base64
import copy
import io
import json
import os
import struct

import numpy as np

from .core import ToolError, write_atomic

MAGIC = b"glTF"
CHUNK_JSON, CHUNK_BIN = 0x4E4F534A, 0x004E4942
COMPONENT_BYTES = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
NUM_COMPONENTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
TRIANGLE_MODES = {4: lambda n: n // 3, 5: lambda n: max(n - 2, 0), 6: lambda n: max(n - 2, 0)}


def read_glb(path: str) -> tuple[dict, bytes | None]:
    """-> (JSON document, BIN chunk or None). Raises INPUT_INVALID on a malformed container."""
    with open(path, "rb") as f:
        data = f.read()

    def bad(msg: str) -> ToolError:
        return ToolError("INPUT_INVALID", f"{os.path.basename(path)}: {msg}", hint="needs a binary glTF 2.0 file; post.convert to .glb first")

    if len(data) < 20 or data[:4] != MAGIC:
        raise bad("missing glTF magic")
    version, length = struct.unpack_from("<II", data, 4)
    if version != 2:
        raise bad(f"GLB container version {version}, expected 2")
    if length > len(data):
        raise bad(f"header declares {length} bytes but the file has {len(data)} (truncated)")
    off, doc, blob = 12, None, None
    while off + 8 <= length:
        clen, ctype = struct.unpack_from("<II", data, off)
        off += 8
        if off + clen > length:
            raise bad("chunk overruns the file")
        if ctype == CHUNK_JSON and doc is None:
            try:
                doc = json.loads(data[off:off + clen].rstrip(b"\x00 ").decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as e:
                raise bad(f"JSON chunk does not parse ({e})")
        elif ctype == CHUNK_BIN and blob is None:
            blob = data[off:off + clen]
        off += clen
    if not isinstance(doc, dict):
        raise bad("no JSON chunk")
    return doc, blob


def write_glb(path: str, doc: dict, blob: bytes | None) -> None:
    try:
        j = json.dumps(doc, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except ValueError as e:  # NaN / Infinity are not JSON; a runtime would reject the whole file
        raise ToolError("INPUT_INVALID", f"glTF JSON contains a non-finite number ({e})")
    j += b" " * (-len(j) % 4)
    parts = [struct.pack("<II", len(j), CHUNK_JSON), j]
    if blob is not None:
        b = blob + b"\x00" * (-len(blob) % 4)
        parts += [struct.pack("<II", len(b), CHUNK_BIN), b]
    body = b"".join(parts)
    write_atomic(path, MAGIC + struct.pack("<II", 2, 12 + len(body)) + body)


def node_name(doc: dict, i: int) -> str:
    return (doc["nodes"][i].get("name") or f"node_{i}")


def _local_matrix(node: dict) -> np.ndarray:
    if "matrix" in node:
        return np.asarray(node["matrix"], dtype=np.float64).reshape(4, 4).T  # glTF stores column-major
    x, y, z, w = node.get("rotation", (0.0, 0.0, 0.0, 1.0))
    r = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                  [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                  [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]], dtype=np.float64)
    m = np.eye(4)
    m[:3, :3] = r * np.asarray(node.get("scale", (1.0, 1.0, 1.0)), dtype=np.float64)  # R @ diag(s)
    m[:3, 3] = node.get("translation", (0.0, 0.0, 0.0))
    return m


def scene_roots(doc: dict) -> list[int]:
    nodes, scenes = doc.get("nodes") or [], doc.get("scenes") or []
    si = doc.get("scene", 0)
    if scenes and isinstance(si, int) and 0 <= si < len(scenes):
        return [i for i in scenes[si].get("nodes") or [] if isinstance(i, int) and 0 <= i < len(nodes)]
    children = {c for n in nodes for c in n.get("children") or []}
    return [i for i in range(len(nodes)) if i not in children]


def world_matrices(doc: dict) -> dict[int, np.ndarray]:
    """node index -> world matrix, for every node reachable from the default scene."""
    nodes = doc.get("nodes") or []
    out: dict[int, np.ndarray] = {}
    stack = [(i, np.eye(4)) for i in scene_roots(doc)]
    while stack:
        i, parent = stack.pop()
        if i in out or not (isinstance(i, int) and 0 <= i < len(nodes)):  # a cycle or a shared child is invalid glTF: first wins
            continue
        out[i] = parent @ _local_matrix(nodes[i])
        stack += [(c, out[i]) for c in nodes[i].get("children") or []]
    return out


def read_accessor(doc: dict, blob: bytes | None, index: int) -> np.ndarray | None:
    """Decode a float32 accessor from the GLB buffer; None when it is sparse, external or not float."""
    try:
        acc = doc["accessors"][index]
        if acc.get("componentType") != 5126 or "sparse" in acc or "bufferView" not in acc or blob is None:
            return None
        bv = doc["bufferViews"][acc["bufferView"]]
        if bv.get("buffer", 0) != 0 or "uri" in doc["buffers"][0]:
            return None
        n, count = NUM_COMPONENTS[acc["type"]], acc["count"]
        start = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
        stride = bv.get("byteStride") or 4 * n
        if stride == 4 * n:
            return np.frombuffer(blob, dtype="<f4", count=count * n, offset=start).reshape(count, n)
        raw = np.frombuffer(blob, dtype=np.uint8, count=stride * (count - 1) + 4 * n, offset=start)
        idx = np.arange(count)[:, None] * stride + np.arange(4 * n)[None, :]
        return raw[idx].copy().view("<f4").reshape(count, n)
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def node_bounds(doc: dict, blob: bytes | None = None) -> dict[int, tuple[np.ndarray, np.ndarray]]:
    """node index -> world-space AABB (min, max) of the node's own mesh. Rotated nodes get the AABB of the rotated box."""
    nodes, meshes, accessors = doc.get("nodes") or [], doc.get("meshes") or [], doc.get("accessors") or []
    out = {}
    for i, world in world_matrices(doc).items():
        mi = nodes[i].get("mesh")
        if not (isinstance(mi, int) and 0 <= mi < len(meshes)):
            continue
        lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
        for prim in meshes[mi].get("primitives") or []:
            ai = (prim.get("attributes") or {}).get("POSITION")
            if not (isinstance(ai, int) and 0 <= ai < len(accessors)):
                continue
            acc = accessors[ai]
            if len(acc.get("min") or []) == 3 and len(acc.get("max") or []) == 3:  # required by the spec for POSITION
                a, b = np.asarray(acc["min"], dtype=np.float64), np.asarray(acc["max"], dtype=np.float64)
            else:
                pts = read_accessor(doc, blob, ai)
                if pts is None or not len(pts):
                    continue
                a, b = pts.min(0).astype(np.float64), pts.max(0).astype(np.float64)
            corners = np.array([[x, y, z, 1.0] for x in (a[0], b[0]) for y in (a[1], b[1]) for z in (a[2], b[2])])
            w = (world @ corners.T).T[:, :3]
            lo, hi = np.minimum(lo, w.min(0)), np.maximum(hi, w.max(0))
        if np.all(np.isfinite(lo)) and np.all(np.isfinite(hi)):
            out[i] = (lo, hi)
    return out


def scene_bounds(doc: dict, blob: bytes | None = None) -> tuple[np.ndarray, np.ndarray] | None:
    b = list(node_bounds(doc, blob).values())
    if not b:
        return None
    return np.min([x[0] for x in b], axis=0), np.max([x[1] for x in b], axis=0)


def image_sizes(doc: dict, blob: bytes | None) -> list[tuple[int, int] | None]:
    """Pixel size of every embedded image; None for external or undecodable ones (KTX2 / Basis)."""
    from PIL import Image

    views, out = doc.get("bufferViews") or [], []
    for img in doc.get("images") or []:
        raw = None
        try:
            if "bufferView" in img and blob is not None:
                bv = views[img["bufferView"]]
                raw = blob[bv.get("byteOffset", 0):bv.get("byteOffset", 0) + bv["byteLength"]]
            elif str(img.get("uri", "")).startswith("data:"):
                raw = base64.b64decode(img["uri"].split(",", 1)[1])
            with Image.open(io.BytesIO(raw)) as im:
                out.append((int(im.size[0]), int(im.size[1])))
        except Exception:
            out.append(None)
    return out


def summary(doc: dict, blob: bytes | None = None) -> dict:
    """What a runtime will load, read from the JSON chunk without decoding geometry. Counts are per scene instance."""
    nodes, meshes, accessors = doc.get("nodes") or [], doc.get("meshes") or [], doc.get("accessors") or []

    def count(ai):
        return int(accessors[ai].get("count", 0)) if isinstance(ai, int) and 0 <= ai < len(accessors) else 0

    tris = verts = prims = no_uv = no_normals = non_tri = mesh_nodes = 0
    for i in world_matrices(doc):
        mi = nodes[i].get("mesh")
        if not (isinstance(mi, int) and 0 <= mi < len(meshes)):
            continue
        mesh_nodes += 1
        for prim in meshes[mi].get("primitives") or []:
            attrs = prim.get("attributes") or {}
            n_pos = count(attrs.get("POSITION"))
            prims += 1
            verts += n_pos
            mode = prim.get("mode", 4)
            if mode in TRIANGLE_MODES:
                tris += TRIANGLE_MODES[mode](count(prim["indices"]) if "indices" in prim else n_pos)
            else:
                non_tri += 1
            no_uv += "TEXCOORD_0" not in attrs
            no_normals += "NORMAL" not in attrs
    sizes = image_sizes(doc, blob)
    known = [s for s in sizes if s]
    b = scene_bounds(doc, blob)
    xr = {node_name(doc, i): sorted(n["extras"]["xr"]) for i, n in enumerate(nodes)
          if isinstance((n.get("extras") or {}).get("xr"), dict) and n["extras"]["xr"]}
    return {
        "generator": (doc.get("asset") or {}).get("generator"),
        "nodes": len(nodes), "mesh_nodes": mesh_nodes, "meshes": len(meshes), "primitives": prims,
        "triangles": int(tris), "vertices": int(verts), "non_triangle_primitives": non_tri,
        "primitives_without_uv": int(no_uv), "primitives_without_normals": int(no_normals),
        "materials": len(doc.get("materials") or []), "textures": len(doc.get("textures") or []),
        "images": len(sizes), "max_texture_px": max((max(s) for s in known), default=0),
        "undecodable_images": len(sizes) - len(known),
        "animations": len(doc.get("animations") or []), "skins": len(doc.get("skins") or []),
        "extensions_used": sorted(doc.get("extensionsUsed") or []),
        "extensions_required": sorted(doc.get("extensionsRequired") or []),
        "bbox_min": None if b is None else [round(float(x), 6) for x in b[0]],
        "bbox_max": None if b is None else [round(float(x), 6) for x in b[1]],
        "extents": None if b is None else [round(float(x), 6) for x in (b[1] - b[0])],
        "xr_traits": xr,
    }


def problems(doc: dict, blob: bytes | None) -> list[str]:
    """Structural defects that make a runtime reject or mis-read the file. A pragmatic gate, not the Khronos validator:
    it checks container integrity and every index / byte range, not semantic rules such as tangent handedness."""
    out: list[str] = []
    if (doc.get("asset") or {}).get("version") != "2.0":
        out.append(f"asset.version is {(doc.get('asset') or {}).get('version')!r}, expected '2.0'")
    get = lambda k: doc.get(k) or []  # noqa: E731
    buffers, views, accessors, meshes, nodes = get("buffers"), get("bufferViews"), get("accessors"), get("meshes"), get("nodes")
    materials, textures, images, samplers = get("materials"), get("textures"), get("images"), get("samplers")

    def idx(value, coll, what):
        if not (isinstance(value, int) and not isinstance(value, bool) and 0 <= value < len(coll)):
            out.append(f"{what} = {value!r} is not a valid index (0..{len(coll) - 1})")
            return False
        return True

    for i, buf in enumerate(buffers):
        if "uri" in buf and not str(buf["uri"]).startswith("data:"):
            out.append(f"buffers[{i}] references external file {buf['uri']!r}: not self-contained")
        elif "uri" not in buf:
            if i != 0:
                out.append(f"buffers[{i}] has no uri (only buffer 0 may use the GLB BIN chunk)")
            elif blob is None or buf.get("byteLength", 0) > len(blob):
                out.append(f"buffers[0].byteLength {buf.get('byteLength')} exceeds the BIN chunk ({0 if blob is None else len(blob)} bytes)")
    for i, bv in enumerate(views):
        if idx(bv.get("buffer"), buffers, f"bufferViews[{i}].buffer"):
            if bv.get("byteOffset", 0) + bv.get("byteLength", 0) > buffers[bv["buffer"]].get("byteLength", 0):
                out.append(f"bufferViews[{i}] overruns its buffer")
    for i, acc in enumerate(accessors):
        size = COMPONENT_BYTES.get(acc.get("componentType"), 0) * NUM_COMPONENTS.get(acc.get("type"), 0)
        if not size:
            out.append(f"accessors[{i}] has an invalid componentType / type")
            continue
        if "bufferView" in acc and idx(acc["bufferView"], views, f"accessors[{i}].bufferView"):
            bv = views[acc["bufferView"]]
            need = acc.get("byteOffset", 0) + (bv.get("byteStride") or size) * max(acc.get("count", 0) - 1, 0) + size
            if acc.get("count", 0) and need > bv.get("byteLength", 0):
                out.append(f"accessors[{i}] needs {need} bytes but its bufferView has {bv.get('byteLength', 0)}")
    for i, mesh in enumerate(meshes):
        if not mesh.get("primitives"):
            out.append(f"meshes[{i}] has no primitives")
        for j, prim in enumerate(mesh.get("primitives") or []):
            attrs = prim.get("attributes") or {}
            if "POSITION" not in attrs:
                out.append(f"meshes[{i}].primitives[{j}] has no POSITION")
            for name, ai in attrs.items():
                idx(ai, accessors, f"meshes[{i}].primitives[{j}].{name}")
            if "indices" in prim:
                idx(prim["indices"], accessors, f"meshes[{i}].primitives[{j}].indices")
            if "material" in prim:
                idx(prim["material"], materials, f"meshes[{i}].primitives[{j}].material")
    parent: dict[int, int] = {}
    for i, node in enumerate(nodes):
        if "mesh" in node:
            idx(node["mesh"], meshes, f"nodes[{i}].mesh")
        if "matrix" in node and any(k in node for k in ("translation", "rotation", "scale")):
            out.append(f"nodes[{i}] has both matrix and TRS")
        for c in node.get("children") or []:
            if idx(c, nodes, f"nodes[{i}].children"):
                if c in parent:
                    out.append(f"nodes[{c}] has two parents ({parent[c]} and {i})")
                parent[c] = i
    for i, sc in enumerate(get("scenes")):
        for r in sc.get("nodes") or []:
            if idx(r, nodes, f"scenes[{i}].nodes") and r in parent:
                out.append(f"scenes[{i}] lists nodes[{r}] as a root but it has a parent")
    if "scene" in doc:
        idx(doc["scene"], get("scenes"), "scene")
    for i, tex in enumerate(textures):
        if "source" in tex:
            idx(tex["source"], images, f"textures[{i}].source")
        if "sampler" in tex:
            idx(tex["sampler"], samplers, f"textures[{i}].sampler")
    for i, img in enumerate(images):
        if "bufferView" in img:
            idx(img["bufferView"], views, f"images[{i}].bufferView")
        elif "uri" in img and not str(img["uri"]).startswith("data:"):
            out.append(f"images[{i}] references external file {img['uri']!r}: not self-contained")
    for i, mat in enumerate(materials):
        slots = [(mat.get("pbrMetallicRoughness") or {}).get(k) for k in ("baseColorTexture", "metallicRoughnessTexture")]
        slots += [mat.get(k) for k in ("normalTexture", "occlusionTexture", "emissiveTexture")]
        for slot in slots:
            if isinstance(slot, dict):
                idx(slot.get("index"), textures, f"materials[{i}] texture")
    missing = sorted(set(doc.get("extensionsRequired") or []) - set(doc.get("extensionsUsed") or []))
    if missing:
        out.append(f"extensionsRequired not listed in extensionsUsed: {missing}")
    return out


def with_root_scale(doc: dict, k: float) -> dict:
    """Copy of the document whose scene is wrapped in one node scaled by k (geometry and buffers untouched)."""
    d = copy.deepcopy(doc)
    nodes = d.setdefault("nodes", [])
    roots = scene_roots(d)
    nodes.append({"name": "a3d_render_scale", "scale": [k, k, k], "children": roots})
    scenes = d.setdefault("scenes", [])
    si = d.get("scene", 0)
    if scenes and isinstance(si, int) and 0 <= si < len(scenes):
        scenes[si]["nodes"] = [len(nodes) - 1]
    else:
        scenes.append({"nodes": [len(nodes) - 1]})
        d["scene"] = len(scenes) - 1
    return d
