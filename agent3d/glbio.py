"""Lossless GLB container access.

trimesh re-encodes geometry and drops what it does not model (skins, animations, extensions, extras). Tools that only
annotate or measure an asset (xr.traits, xr.check, xr.usdz, ship.check, ship.bundle, the GLB checks of live.compile and
tripo.*) therefore read or patch the JSON chunk directly and leave the binary payload byte-identical.
"""
from __future__ import annotations

import base64
from collections import Counter
from dataclasses import dataclass
import io
import json
import math
import os
import struct

import numpy as np

from .core import ToolError, write_atomic

MAGIC = b"glTF"
CHUNK_JSON, CHUNK_BIN = 0x4E4F534A, 0x004E4942
COMPONENT_BYTES = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
NUM_COMPONENTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
TRIANGLE_MODES = {4: lambda n: n // 3, 5: lambda n: max(n - 2, 0), 6: lambda n: max(n - 2, 0)}
KTX2_IDENTIFIER = b"\xabKTX 20\xbb\r\n\x1a\n"


@dataclass(frozen=True)
class GLBChunk:
    """One GLB chunk, with its payload kept byte-for-byte (including padding)."""

    chunk_type: int
    data: bytes


@dataclass(frozen=True)
class GLBContainer:
    """Parsed GLB document plus the original ordered chunks for lossless patching."""

    doc: dict
    blob: bytes | None
    chunks: tuple[GLBChunk, ...]


def _bad_glb(path: str, message: str) -> ToolError:
    return ToolError(
        "INPUT_INVALID",
        f"{os.path.basename(path)}: {message}",
        hint="needs a binary glTF 2.0 file; post.convert to .glb first",
    )


def _json_chunk(doc: dict) -> bytes:
    try:
        raw = json.dumps(doc, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as e:
        raise ToolError("INPUT_INVALID", f"glTF JSON cannot be serialized ({e})") from e
    return raw + b" " * (-len(raw) % 4)


def _padded_bin(blob: bytes) -> bytes:
    return blob + b"\x00" * (-len(blob) % 4)


def read_glb_container(path: str) -> GLBContainer:
    """Read GLB sequentially by chunk and retain every payload, including unknown chunks.

    The header length must match the physical file size exactly. GLB payloads are read one
    chunk at a time rather than by loading the complete container into a second byte string.
    """
    try:
        f = open(path, "rb")
    except OSError as e:
        raise ToolError("INPUT_NOT_FOUND", f"cannot read {path}: {e.strerror or e}") from e
    with f:
        size = os.fstat(f.fileno()).st_size
        if size < 20:
            raise _bad_glb(path, "file is too short for a GLB header and JSON chunk")
        header = f.read(12)
        if len(header) != 12 or header[:4] != MAGIC:
            raise _bad_glb(path, "missing glTF magic")
        version, declared = struct.unpack_from("<II", header, 4)
        if version != 2:
            raise _bad_glb(path, f"GLB container version {version}, expected 2")
        if declared != size:
            relation = "truncated" if declared > size else "has trailing bytes"
            raise _bad_glb(path, f"header declares {declared} bytes but the file has {size} ({relation})")

        offset = 12
        chunks: list[GLBChunk] = []
        doc = None
        blob = None
        while offset < declared:
            remaining = declared - offset
            if remaining < 8:
                raise _bad_glb(path, f"{remaining} trailing byte(s) cannot form a chunk header")
            chunk_header = f.read(8)
            if len(chunk_header) != 8:
                raise _bad_glb(path, "truncated chunk header")
            chunk_length, chunk_type = struct.unpack("<II", chunk_header)
            offset += 8
            if chunk_length % 4:
                raise _bad_glb(path, f"chunk 0x{chunk_type:08x} length {chunk_length} is not 4-byte aligned")
            if chunk_length > declared - offset:
                raise _bad_glb(path, f"chunk 0x{chunk_type:08x} overruns the declared container length")
            payload = f.read(chunk_length)
            if len(payload) != chunk_length:
                raise _bad_glb(path, f"chunk 0x{chunk_type:08x} is truncated")
            offset += chunk_length
            chunk = GLBChunk(chunk_type, payload)

            if not chunks and chunk_type != CHUNK_JSON:
                raise _bad_glb(path, "the first chunk must be JSON")
            if chunk_type == CHUNK_JSON:
                if doc is not None:
                    raise _bad_glb(path, "multiple JSON chunks")
                try:
                    parsed = json.loads(payload.rstrip(b"\x00 ").decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as e:
                    raise _bad_glb(path, f"JSON chunk does not parse ({e})") from e
                if not isinstance(parsed, dict):
                    raise _bad_glb(path, "JSON chunk must contain an object")
                doc = parsed
            elif chunk_type == CHUNK_BIN:
                if blob is not None:
                    raise _bad_glb(path, "multiple BIN chunks")
                if len(chunks) != 1:
                    raise _bad_glb(path, "the BIN chunk, when present, must be the second chunk")
                blob = payload
            chunks.append(chunk)

        if offset != declared:
            raise _bad_glb(path, f"parsed {offset} bytes but the header declares {declared}")
        if not isinstance(doc, dict):
            raise _bad_glb(path, "no JSON chunk")
        return GLBContainer(doc, blob, tuple(chunks))


def read_glb(path: str) -> tuple[dict, bytes | None]:
    """-> (JSON document, BIN chunk or None); retained for existing callers."""
    container = read_glb_container(path)
    return container.doc, container.blob


def write_glb(
    path: str,
    doc: dict,
    blob: bytes | None,
    chunks: tuple[GLBChunk, ...] | list[GLBChunk] | None = None,
) -> None:
    """Write a GLB; optional original chunks preserve every unrecognized payload verbatim."""
    encoded_json = _json_chunk(doc)
    json_chunk = GLBChunk(CHUNK_JSON, encoded_json)
    if chunks is None:
        output_chunks = [json_chunk]
        if blob is not None:
            output_chunks.append(GLBChunk(CHUNK_BIN, _padded_bin(blob)))
    else:
        original = list(chunks)
        json_seen = False
        bin_seen = False
        output_chunks = []
        for chunk in original:
            if chunk.chunk_type == CHUNK_JSON:
                if json_seen:
                    raise ToolError("INPUT_INVALID", "cannot write a GLB with multiple JSON chunks")
                output_chunks.append(json_chunk)
                json_seen = True
            elif chunk.chunk_type == CHUNK_BIN:
                if bin_seen:
                    raise ToolError("INPUT_INVALID", "cannot write a GLB with multiple BIN chunks")
                output_chunks.append(GLBChunk(CHUNK_BIN, _padded_bin(blob) if blob is not None else chunk.data))
                bin_seen = True
            else:
                output_chunks.append(chunk)
        if not json_seen:
            raise ToolError("INPUT_INVALID", "cannot preserve chunks without an original JSON chunk")
        if blob is not None and not bin_seen:
            output_chunks.insert(1, GLBChunk(CHUNK_BIN, _padded_bin(blob)))

    body_parts = []
    total = 12
    for chunk in output_chunks:
        if len(chunk.data) % 4:
            raise ToolError("INPUT_INVALID", f"chunk 0x{chunk.chunk_type:08x} is not 4-byte aligned")
        total += 8 + len(chunk.data)
        if total > 0xFFFFFFFF:
            raise ToolError("RESOURCE_LIMIT", "GLB exceeds the 4 GiB container limit")
        body_parts.extend((struct.pack("<II", len(chunk.data), chunk.chunk_type), chunk.data))
    write_atomic(path, MAGIC + struct.pack("<II", 2, total) + b"".join(body_parts))

def node_name(doc: dict, i: int) -> str:
    nodes = doc.get("nodes") if isinstance(doc, dict) else None
    node = nodes[i] if isinstance(nodes, list) and 0 <= i < len(nodes) else None
    return (node.get("name") or f"node_{i}") if isinstance(node, dict) else f"node_{i}"


def _local_matrix(node: dict) -> np.ndarray:
    """Return a node-local affine transform; malformed and non-finite values are rejected."""
    try:
        if "matrix" in node:
            values = np.asarray(node["matrix"], dtype=np.float64)
            if values.shape != (16,) or not np.isfinite(values).all():
                raise ValueError("matrix must contain 16 finite numbers")
            return values.reshape(4, 4).T  # glTF stores column-major
        translation = np.asarray(node.get("translation", (0.0, 0.0, 0.0)), dtype=np.float64)
        rotation = np.asarray(node.get("rotation", (0.0, 0.0, 0.0, 1.0)), dtype=np.float64)
        scale = np.asarray(node.get("scale", (1.0, 1.0, 1.0)), dtype=np.float64)
        if translation.shape != (3,) or rotation.shape != (4,) or scale.shape != (3,):
            raise ValueError("TRS must have lengths 3, 4 and 3")
        if not (np.isfinite(translation).all() and np.isfinite(rotation).all() and np.isfinite(scale).all()):
            raise ValueError("TRS values must be finite")
        norm = float(np.linalg.norm(rotation))
        if not np.isfinite(norm) or norm <= 1e-12:
            raise ValueError("rotation quaternion must be non-zero")
        # glTF requires unit quaternions; preserve the authored components instead of
        # silently normalizing them and changing the transform represented by the file.
        x, y, z, w = rotation
        r = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                      [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                      [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]], dtype=np.float64)
        m = np.eye(4)
        m[:3, :3] = r * scale  # R @ diag(s)
        m[:3, 3] = translation
        return m
    except (TypeError, ValueError, OverflowError) as e:
        raise ToolError("INPUT_INVALID", f"invalid node transform: {e}") from e


def scene_roots(doc: dict) -> list[int]:
    nodes = doc.get("nodes") or []
    scenes = doc.get("scenes") or []
    if not isinstance(nodes, list) or not isinstance(scenes, list):
        raise ToolError("INPUT_INVALID", "nodes and scenes must be arrays")
    if scenes:
        si = doc.get("scene", 0)
        if not (isinstance(si, int) and not isinstance(si, bool) and 0 <= si < len(scenes)):
            raise ToolError("INPUT_INVALID", f"scene = {si!r} is not a valid scene index")
        active = scenes[si]
        if not isinstance(active, dict):
            raise ToolError("INPUT_INVALID", f"scenes[{si}] must be an object")
        roots = active.get("nodes") or []
    elif "scene" in doc:
        raise ToolError("INPUT_INVALID", "scene is defined but scenes is empty")
    else:
        children = {c for n in nodes for c in (n.get("children") or [])}
        roots = [i for i in range(len(nodes)) if i not in children]
    if not isinstance(roots, list):
        raise ToolError("INPUT_INVALID", "active scene nodes must be an array")
    children = {c for n in nodes for c in (n.get("children") or [])}
    seen = set()
    for root in roots:
        if not (isinstance(root, int) and not isinstance(root, bool) and 0 <= root < len(nodes)):
            raise ToolError("INPUT_INVALID", f"active scene contains invalid root node {root!r}")
        if root in seen:
            raise ToolError("INPUT_INVALID", f"active scene lists nodes[{root}] more than once")
        if root in children:
            raise ToolError("INPUT_INVALID", f"active scene lists nodes[{root}] as a root but it has a parent")
        seen.add(root)
    return roots

def _node_graph_problems(nodes: list) -> list[str]:
    """Check child references, unique parents and cycles across all (not just active-scene) nodes."""
    errors: list[str] = []
    parents: dict[int, int] = {}
    adjacency: list[list[int]] = [[] for _ in nodes]
    for i, node in enumerate(nodes):
        if not isinstance(node, dict):
            errors.append(f"nodes[{i}] is not an object")
            continue
        children = node.get("children", [])
        if not isinstance(children, list):
            errors.append(f"nodes[{i}].children is not an array")
            continue
        for c in children:
            if not (isinstance(c, int) and not isinstance(c, bool) and 0 <= c < len(nodes)):
                errors.append(f"nodes[{i}].children contains invalid node index {c!r}")
                continue
            adjacency[i].append(c)
            if c in parents:
                errors.append(f"nodes[{c}] has two parents ({parents[c]} and {i})")
            else:
                parents[c] = i

    # Iterative three-colour DFS avoids Python recursion limits on deep imported scenes.
    state = bytearray(len(nodes))  # 0 unseen, 1 active, 2 complete
    for start in range(len(nodes)):
        if state[start]:
            continue
        state[start] = 1
        stack: list[tuple[int, int]] = [(start, 0)]
        while stack:
            current, child_pos = stack[-1]
            if child_pos >= len(adjacency[current]):
                state[current] = 2
                stack.pop()
                continue
            child = adjacency[current][child_pos]
            stack[-1] = (current, child_pos + 1)
            if state[child] == 1:
                errors.append(f"node hierarchy contains a cycle through nodes[{child}]")
            elif state[child] == 0:
                state[child] = 1
                stack.append((child, 0))
    return errors


def world_matrices(doc: dict) -> dict[int, np.ndarray]:
    """node index -> world matrix for the default scene; invalid cycles never silently disappear."""
    nodes = doc.get("nodes") or []
    graph_errors = _node_graph_problems(nodes)
    if graph_errors:
        raise ToolError("INPUT_INVALID", graph_errors[0])
    roots = scene_roots(doc)
    out: dict[int, np.ndarray] = {}
    stack = [(i, np.eye(4, dtype=np.float64)) for i in reversed(roots)]
    limit = np.finfo(np.float32).max
    while stack:
        i, parent = stack.pop()
        local = _local_matrix(nodes[i])
        with np.errstate(over="ignore", invalid="ignore"):
            world = parent @ local
        if not np.isfinite(world).all() or np.max(np.abs(world)) > limit:
            raise ToolError("INPUT_INVALID", f"nodes[{i}] world transform is outside finite float32 range")
        out[i] = world
        children = nodes[i].get("children") or []
        for child in reversed(children):
            stack.append((child, world))
    return out


def read_accessor(doc: dict, blob: bytes | None, index: int) -> np.ndarray | None:
    """Return a float32 accessor view; interleaved attributes remain zero-copy and read-only.

    Sparse, external-buffer and non-float accessors still return None. Their structure and sparse
    index payloads are checked by :func:`problems` before consumers rely on them.
    """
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
        return np.ndarray((count, n), dtype="<f4", buffer=blob, offset=start, strides=(stride, 4))
    except (KeyError, IndexError, TypeError, ValueError, BufferError):
        return None

def _normalized_bounds(acc: dict, lo, hi) -> tuple[np.ndarray, np.ndarray]:
    """Decode normalized integer accessor bounds using glTF's component conversion."""
    lo = np.asarray(lo, dtype=np.float64)
    hi = np.asarray(hi, dtype=np.float64)
    if not acc.get("normalized", False):
        return lo, hi
    limits = {5120: 127.0, 5121: 255.0, 5122: 32767.0, 5123: 65535.0}
    divisor = limits.get(acc.get("componentType"))
    if divisor is None:
        return lo, hi
    lo, hi = lo / divisor, hi / divisor
    if acc.get("componentType") in (5120, 5122):
        lo = np.maximum(lo, -1.0)
        hi = np.maximum(hi, -1.0)
    return lo, hi


def _mesh_local_bounds(doc: dict, blob: bytes | None, mesh_index: int,
                       cache: dict[int, tuple[np.ndarray, np.ndarray] | None]):
    """Return an untransformed mesh AABB; shared mesh instances reuse this cached value."""
    if mesh_index in cache:
        return cache[mesh_index]
    meshes, accessors = doc.get("meshes") or [], doc.get("accessors") or []
    if not (0 <= mesh_index < len(meshes)):
        cache[mesh_index] = None
        return None
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    for prim in (meshes[mesh_index].get("primitives") or []):
        attrs = prim.get("attributes") or {}
        ai = attrs.get("POSITION") if isinstance(attrs, dict) else None
        if not (isinstance(ai, int) and not isinstance(ai, bool) and 0 <= ai < len(accessors)):
            continue
        acc = accessors[ai]
        if not isinstance(acc, dict):
            continue
        if isinstance(acc.get("min"), list) and isinstance(acc.get("max"), list) \
                and len(acc["min"]) == len(acc["max"]) == 3:
            a, b = _normalized_bounds(acc, acc["min"], acc["max"])
        else:
            pts = read_accessor(doc, blob, ai)
            if pts is None or not len(pts):
                continue
            a, b = pts.min(0).astype(np.float64), pts.max(0).astype(np.float64)
        if a.shape != (3,) or b.shape != (3,) or not (np.isfinite(a).all() and np.isfinite(b).all()):
            continue
        lo, hi = np.minimum(lo, a), np.maximum(hi, b)
    result = (lo, hi) if np.all(np.isfinite(lo)) and np.all(np.isfinite(hi)) else None
    cache[mesh_index] = result
    return result


def node_visible(node: dict) -> bool:
    """Resolve core/extension visibility; the extension takes precedence when both are present."""
    visible = node.get("visible", True)
    extensions = node.get("extensions")
    if isinstance(extensions, dict):
        visibility = extensions.get("KHR_node_visibility")
        if isinstance(visibility, dict) and "visible" in visibility:
            visible = visibility["visible"]
    return visible is not False


def visible_node_indices(doc: dict, world: dict[int, np.ndarray] | None = None) -> set[int]:
    """Active-scene nodes which are visible, excluding descendants of hidden parents."""
    nodes = doc.get("nodes") or []
    roots = scene_roots(doc)
    if world is None:
        world = world_matrices(doc)
    visible: set[int] = set()
    stack = [(i, True) for i in reversed(roots)]
    while stack:
        i, parent_visible = stack.pop()
        if i not in world:
            continue
        current_visible = parent_visible and node_visible(nodes[i])
        if current_visible:
            visible.add(i)
        for child in reversed(nodes[i].get("children") or []):
            stack.append((child, current_visible))
    return visible


def node_labels(doc: dict) -> dict[int, str]:
    """Disambiguate duplicate names and suffix collisions without changing node names."""
    nodes = doc.get("nodes") or []
    names = [node_name(doc, i) for i in range(len(nodes))]
    counts = Counter(names)
    labels: dict[int, str] = {}
    used: set[str] = set()
    for i, name in enumerate(names):
        label = f"{name}#{i}" if counts[name] > 1 else name
        # A unique source name may itself look like another node's generated suffix.
        # Keep adding a stable node-index discriminator until the label is globally unique.
        while label in used:
            label = f"{label}@{i}"
        labels[i] = label
        used.add(label)
    return labels


def _transform_bounds(lo: np.ndarray, hi: np.ndarray, matrix: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Transform an AABB through an affine matrix using center/half-extents."""
    linear = matrix[:3, :3]
    center = (lo + hi) * 0.5
    half = (hi - lo) * 0.5
    transformed_center = linear @ center + matrix[:3, 3]
    transformed_half = np.abs(linear) @ half
    return transformed_center - transformed_half, transformed_center + transformed_half


def node_bounds(doc: dict, blob: bytes | None = None, *,
                world: dict[int, np.ndarray] | None = None, include_hidden: bool = False) -> dict[int, tuple[np.ndarray, np.ndarray]]:
    """World-space AABBs per node; callers may share world transforms and mesh-local bounds."""
    nodes, meshes = doc.get("nodes") or [], doc.get("meshes") or []
    world = world_matrices(doc) if world is None else world
    selected = set(world) if include_hidden else visible_node_indices(doc, world)
    local_cache: dict[int, tuple[np.ndarray, np.ndarray] | None] = {}
    out: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    for i in sorted(selected):
        mi = nodes[i].get("mesh")
        if not (isinstance(mi, int) and not isinstance(mi, bool) and 0 <= mi < len(meshes)):
            continue
        local = _mesh_local_bounds(doc, blob, mi, local_cache)
        if local is None:
            continue
        a, b = local
        # Eight-corner-equivalent affine AABB transform without materializing corners.
        out[i] = _transform_bounds(a, b, world[i])
    return out


def scene_bounds(doc: dict, blob: bytes | None = None, *,
                 world: dict[int, np.ndarray] | None = None, include_hidden: bool = False) -> tuple[np.ndarray, np.ndarray] | None:
    bounds = list(node_bounds(doc, blob, world=world, include_hidden=include_hidden).values())
    if not bounds:
        return None
    return np.min([x[0] for x in bounds], axis=0), np.max([x[1] for x in bounds], axis=0)


def _ktx2_dimensions(raw: bytes) -> tuple[int, int] | None:
    """Read KTX2 level-0 dimensions from its 80-byte fixed header."""
    if len(raw) < 80 or not raw.startswith(KTX2_IDENTIFIER):
        return None
    width, height = struct.unpack_from("<II", raw, 20)
    if width <= 0 or height <= 0:
        return None
    return int(width), int(height)


def _image_payload(img: dict, views: list, blob: bytes | None) -> bytes | None:
    try:
        if "bufferView" in img and blob is not None:
            bv = views[img["bufferView"]]
            start = bv.get("byteOffset", 0)
            return blob[start:start + bv["byteLength"]]
        uri = img.get("uri", "")
        if isinstance(uri, str) and uri.startswith("data:"):
            return base64.b64decode(uri.split(",", 1)[1])
    except (IndexError, KeyError, TypeError, ValueError):
        return None
    return None


def image_sizes(doc: dict, blob: bytes | None) -> list[tuple[int, int] | None]:
    """Pixel size of embedded images, including KTX2 level-0 dimensions."""
    from PIL import Image

    views, out = doc.get("bufferViews") or [], []
    for img in doc.get("images") or []:
        try:
            raw = _image_payload(img, views, blob)
            if raw is None:
                out.append(None)
                continue
            ktx2 = _ktx2_dimensions(raw)
            if ktx2 is not None:
                out.append(ktx2)
                continue
            with Image.open(io.BytesIO(raw)) as im:
                out.append((int(im.size[0]), int(im.size[1])))
        except Exception:
            out.append(None)
    return out


def summary(doc: dict, blob: bytes | None = None, *, include_hidden: bool = False) -> dict:
    """Runtime-facing summary; malformed scene transforms produce empty geometry for diagnostics."""
    doc = doc if isinstance(doc, dict) else {}
    nodes = doc.get("nodes") if isinstance(doc.get("nodes"), list) else []
    meshes = doc.get("meshes") if isinstance(doc.get("meshes"), list) else []
    accessors = doc.get("accessors") if isinstance(doc.get("accessors"), list) else []
    try:
        world = world_matrices(doc)
        selected = set(world) if include_hidden else visible_node_indices(doc, world)
    except Exception:
        # `problems()` reports the structural fault. Summary remains usable so readiness
        # can return a structured failed gate instead of crashing while formatting stats.
        world, selected = {}, set()

    def count(ai):
        return int(accessors[ai].get("count", 0)) if isinstance(ai, int) and not isinstance(ai, bool) and 0 <= ai < len(accessors) and isinstance(accessors[ai], dict) else 0

    tris = verts = prims = no_uv = no_normals = non_tri = mesh_nodes = 0
    for i in sorted(selected):
        node = nodes[i]
        mi = node.get("mesh") if isinstance(node, dict) else None
        if not (isinstance(mi, int) and not isinstance(mi, bool) and 0 <= mi < len(meshes)):
            continue
        mesh_nodes += 1
        mesh = meshes[mi]
        if not isinstance(mesh, dict):
            continue
        for prim in mesh.get("primitives") or []:
            if not isinstance(prim, dict):
                continue
            attrs = prim.get("attributes") or {}
            n_pos = count(attrs.get("POSITION")) if isinstance(attrs, dict) else 0
            prims += 1
            verts += n_pos
            mode = prim.get("mode", 4)
            if isinstance(mode, int) and not isinstance(mode, bool) and mode in TRIANGLE_MODES:
                tris += TRIANGLE_MODES[mode](count(prim["indices"]) if "indices" in prim else n_pos)
            else:
                non_tri += 1
            no_uv += not isinstance(attrs, dict) or "TEXCOORD_0" not in attrs
            no_normals += not isinstance(attrs, dict) or "NORMAL" not in attrs
    sizes = image_sizes(doc, blob)
    known = [item for item in sizes if item]
    bounds = scene_bounds(doc, blob, world=world, include_hidden=include_hidden) if world else None
    labels = node_labels(doc)
    xr = {labels[i]: sorted(n["extras"]["xr"]) for i, n in enumerate(nodes)
          if isinstance(n, dict) and isinstance(n.get("extras"), dict)
          and isinstance(n["extras"].get("xr"), dict) and n["extras"]["xr"]}
    asset = doc.get("asset") if isinstance(doc.get("asset"), dict) else {}
    used = doc.get("extensionsUsed") if isinstance(doc.get("extensionsUsed"), list) else []
    required = doc.get("extensionsRequired") if isinstance(doc.get("extensionsRequired"), list) else []
    materials = doc.get("materials") if isinstance(doc.get("materials"), list) else []
    textures = doc.get("textures") if isinstance(doc.get("textures"), list) else []
    animations = doc.get("animations") if isinstance(doc.get("animations"), list) else []
    skins = doc.get("skins") if isinstance(doc.get("skins"), list) else []
    return {
        "generator": asset.get("generator"),
        "nodes": len(nodes), "visible_mesh_nodes": sum(1 for i in selected if isinstance(nodes[i], dict) and "mesh" in nodes[i]),
        "mesh_nodes": mesh_nodes, "meshes": len(meshes), "primitives": prims,
        "triangles": int(tris), "vertices": int(verts), "non_triangle_primitives": non_tri,
        "primitives_without_uv": int(no_uv), "primitives_without_normals": int(no_normals),
        "materials": len(materials), "textures": len(textures),
        "images": len(sizes), "max_texture_px": max((max(item) for item in known), default=0),
        "undecodable_images": len(sizes) - len(known),
        "animations": len(animations), "skins": len(skins),
        "extensions_used": sorted(used), "extensions_required": sorted(required),
        "bbox_min": None if bounds is None else [round(float(x), 6) for x in bounds[0]],
        "bbox_max": None if bounds is None else [round(float(x), 6) for x in bounds[1]],
        "extents": None if bounds is None else [round(float(x), 6) for x in (bounds[1] - bounds[0])],
        "xr_traits": xr,
    }

def _element_byte_size(accessor_type: str, component_size: int) -> int:
    """glTF accessor element size, including the 4-byte column padding of small matrices."""
    if accessor_type.startswith("MAT"):
        dim = int(accessor_type[-1])
        column = dim * component_size
        column_stride = (column + 3) // 4 * 4 if component_size < 4 else column
        return dim * column_stride
    return NUM_COMPONENTS[accessor_type] * component_size


def _problems_impl(doc: dict, blob: bytes | None) -> list[str]:
    """Return structural defects in a GLB / glTF document.

    This is a bounded structural validator rather than the Khronos semantic validator. It checks
    binary ranges, sparse accessor indices, graph integrity, transforms, and the core skin /
    animation references used by runtimes, while retaining the project's existing XR delivery gates.
    """
    out: list[str] = []

    def array(key: str) -> list:
        value = doc.get(key, [])
        if value is None:
            out.append(f"{key} must be an array, not null")
            return []
        if not isinstance(value, list):
            out.append(f"{key} must be an array")
            return []
        return value

    def index(value, coll, where: str) -> bool:
        if not (isinstance(value, int) and not isinstance(value, bool) and 0 <= value < len(coll)):
            out.append(f"{where} = {value!r} is not a valid index (0..{len(coll) - 1})")
            return False
        return True

    def integer(value, where: str, minimum: int = 0) -> bool:
        if not (isinstance(value, int) and not isinstance(value, bool) and value >= minimum):
            out.append(f"{where} must be an integer >= {minimum}")
            return False
        return True

    def finite_numbers(value, count: int, where: str) -> bool:
        limit = np.finfo(np.float32).max
        if not isinstance(value, list) or len(value) != count:
            out.append(f"{where} must contain {count} numbers")
            return False
        for v in value:
            try:
                numeric = float(v)
                valid = not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(numeric) and abs(numeric) <= float(limit)
            except (TypeError, ValueError, OverflowError):
                valid = False
            if not valid:
                out.append(f"{where} contains a non-finite or out-of-float32-range value")
                return False
        return True

    if not isinstance(doc, dict):
        return ["glTF JSON root must be an object"]
    asset = doc.get("asset")
    if not isinstance(asset, dict) or asset.get("version") != "2.0":
        out.append(f"asset.version is {(asset if isinstance(asset, dict) else {}).get('version')!r}, expected '2.0'")

    buffers = array("buffers")
    views = array("bufferViews")
    accessors = array("accessors")
    meshes = array("meshes")
    nodes = array("nodes")
    scenes = array("scenes")
    skins = array("skins")
    animations = array("animations")
    cameras = array("cameras")
    materials = array("materials")
    textures = array("textures")
    images = array("images")
    samplers = array("samplers")

    # GLB BIN chunk must contain the declared buffer bytes plus at most three zero padding bytes.
    for i, buf in enumerate(buffers):
        if not isinstance(buf, dict):
            out.append(f"buffers[{i}] is not an object")
            continue
        byte_length = buf.get("byteLength")
        if not integer(byte_length, f"buffers[{i}].byteLength"):
            continue
        uri = buf.get("uri")
        if uri is not None and not isinstance(uri, str):
            out.append(f"buffers[{i}].uri must be a string")
        if isinstance(uri, str) and not uri.startswith("data:"):
            out.append(f"buffers[{i}] references external file {uri!r}: not self-contained")
        elif uri is None:
            if i != 0:
                out.append(f"buffers[{i}] has no uri (only buffer 0 may use the GLB BIN chunk)")
            elif blob is None:
                if byte_length:
                    out.append(f"buffers[0].byteLength {byte_length} requires a BIN chunk")
            else:
                if byte_length > len(blob):
                    out.append(f"buffers[0].byteLength {byte_length} exceeds the BIN chunk ({len(blob)} bytes)")
                elif len(blob) - byte_length > 3:
                    out.append(f"BIN chunk has {len(blob) - byte_length} bytes beyond buffers[0].byteLength (max padding is 3)")
                elif any(blob[byte_length:]):
                    out.append("BIN chunk padding after buffers[0].byteLength must be zero")

    # BufferView ranges and their base buffer references.
    for i, view in enumerate(views):
        if not isinstance(view, dict):
            out.append(f"bufferViews[{i}] is not an object")
            continue
        bi = view.get("buffer")
        valid_buffer = index(bi, buffers, f"bufferViews[{i}].buffer")
        offset = view.get("byteOffset", 0)
        length = view.get("byteLength")
        valid_offset = integer(offset, f"bufferViews[{i}].byteOffset")
        valid_length = integer(length, f"bufferViews[{i}].byteLength", 1)
        stride = view.get("byteStride")
        valid_stride = True
        if stride is not None:
            valid_stride = integer(stride, f"bufferViews[{i}].byteStride", 4)
            if valid_stride and (stride > 252 or stride % 4):
                out.append(f"bufferViews[{i}].byteStride must be a multiple of 4 in [4, 252]")
                valid_stride = False
        if valid_buffer and valid_offset and valid_length:
            buf = buffers[bi]
            bl = buf.get("byteLength") if isinstance(buf, dict) else None
            if isinstance(bl, int) and offset + length > bl:
                out.append(f"bufferViews[{i}] overruns buffer {bi} ({offset + length} > {bl})")

    # Accessors, including base strides and sparse overlays.
    component_bytes = COMPONENT_BYTES
    for i, acc in enumerate(accessors):
        where = f"accessors[{i}]"
        if not isinstance(acc, dict):
            out.append(f"{where} is not an object")
            continue
        ctype, atype = acc.get("componentType"), acc.get("type")
        if ctype not in component_bytes or atype not in NUM_COMPONENTS:
            out.append(f"{where} has an invalid componentType / type")
            continue
        comp_size = component_bytes[ctype]
        elem_size = _element_byte_size(atype, comp_size)
        count = acc.get("count")
        if not integer(count, f"{where}.count", 1):
            continue
        byte_offset = acc.get("byteOffset", 0)
        offset_ok = integer(byte_offset, f"{where}.byteOffset")
        if offset_ok and byte_offset % comp_size:
            out.append(f"{where}.byteOffset is not aligned to its {comp_size}-byte component")
        view_index = acc.get("bufferView")
        if view_index is not None:
            if index(view_index, views, f"{where}.bufferView") and offset_ok:
                view = views[view_index]
                if isinstance(view, dict):
                    stride = view.get("byteStride") or elem_size
                    if stride < elem_size:
                        out.append(f"{where} element size {elem_size} exceeds byteStride {stride}")
                    need = byte_offset + stride * (count - 1) + elem_size
                    if need > view.get("byteLength", 0):
                        out.append(f"{where} needs {need} bytes but its bufferView has {view.get('byteLength', 0)}")
                    bi = view.get("buffer")
                    if isinstance(bi, int) and not isinstance(bi, bool) and 0 <= bi < len(buffers):
                        buffer_offset = view.get("byteOffset", 0)
                        if (buffer_offset + byte_offset) % comp_size:
                            out.append(f"{where} data offset is not aligned to its component size")
        elif "sparse" not in acc:
            out.append(f"{where} has neither bufferView nor sparse data")

        if "normalized" in acc and not isinstance(acc["normalized"], bool):
            out.append(f"{where}.normalized must be boolean")
        for bound_name in ("min", "max"):
            if bound_name in acc and not finite_numbers(acc[bound_name], NUM_COMPONENTS[atype], f"{where}.{bound_name}"):
                pass
        if "min" in acc and "max" in acc and isinstance(acc["min"], list) and isinstance(acc["max"], list):
            if len(acc["min"]) == len(acc["max"]) and all(
                isinstance(a, (int, float)) and not isinstance(a, bool) and isinstance(b, (int, float))
                and not isinstance(b, bool) and a > b for a, b in zip(acc["min"], acc["max"])
            ):
                out.append(f"{where}.min contains a value greater than max")

        sparse = acc.get("sparse")
        if sparse is not None:
            if not isinstance(sparse, dict):
                out.append(f"{where}.sparse must be an object")
                continue
            sparse_count = sparse.get("count")
            if not integer(sparse_count, f"{where}.sparse.count", 1):
                continue
            if sparse_count > count:
                out.append(f"{where}.sparse.count {sparse_count} exceeds accessor count {count}")
            indices = sparse.get("indices")
            values = sparse.get("values")
            if not isinstance(indices, dict):
                out.append(f"{where}.sparse.indices must be an object")
                indices = {}
            if not isinstance(values, dict):
                out.append(f"{where}.sparse.values must be an object")
                values = {}
            index_type = indices.get("componentType")
            index_size = {5121: 1, 5123: 2, 5125: 4}.get(index_type)
            if index_size is None:
                out.append(f"{where}.sparse.indices.componentType must be UNSIGNED_BYTE, UNSIGNED_SHORT or UNSIGNED_INT")
            iv = indices.get("bufferView")
            ibv = views[iv] if index(iv, views, f"{where}.sparse.indices.bufferView") else None
            ioff = indices.get("byteOffset", 0)
            if not integer(ioff, f"{where}.sparse.indices.byteOffset"):
                ibv = None
            elif index_size and ioff % index_size:
                out.append(f"{where}.sparse.indices.byteOffset is not component-aligned")
            if isinstance(ibv, dict) and integer(sparse_count, f"{where}.sparse.count", 1) and integer(ioff, f"{where}.sparse.indices.byteOffset"):
                if "byteStride" in ibv:
                    out.append(f"{where}.sparse.indices bufferView must not define byteStride")
                if ioff + sparse_count * (index_size or 1) > ibv.get("byteLength", 0):
                    out.append(f"{where}.sparse.indices overrun their bufferView")
                elif index_size and blob is not None and ibv.get("buffer", 0) == 0 and not (
                    buffers and isinstance(buffers[0], dict) and buffers[0].get("uri")
                ):
                    start = ibv.get("byteOffset", 0) + ioff
                    dtype = {1: "u1", 2: "<u2", 4: "<u4"}[index_size]
                    try:
                        sparse_indices = np.frombuffer(blob, dtype=dtype, count=sparse_count, offset=start)
                        if np.any(sparse_indices >= count):
                            out.append(f"{where}.sparse.indices contains an index >= accessor count {count}")
                        if len(sparse_indices) > 1 and np.any(sparse_indices[1:] <= sparse_indices[:-1]):
                            out.append(f"{where}.sparse.indices must be strictly increasing")
                    except (ValueError, BufferError):
                        out.append(f"{where}.sparse.indices exceed the GLB BIN chunk")

            vv = values.get("bufferView")
            vbv = views[vv] if index(vv, views, f"{where}.sparse.values.bufferView") else None
            voff = values.get("byteOffset", 0)
            if not integer(voff, f"{where}.sparse.values.byteOffset"):
                vbv = None
            elif voff % comp_size:
                out.append(f"{where}.sparse.values.byteOffset is not component-aligned")
            if isinstance(vbv, dict) and integer(sparse_count, f"{where}.sparse.count", 1) and integer(voff, f"{where}.sparse.values.byteOffset"):
                if "byteStride" in vbv:
                    out.append(f"{where}.sparse.values bufferView must not define byteStride")
                if voff + sparse_count * elem_size > vbv.get("byteLength", 0):
                    out.append(f"{where}.sparse.values overrun their bufferView")

    # Mesh references and primitive-level accessor indices.
    for i, mesh in enumerate(meshes):
        if not isinstance(mesh, dict):
            out.append(f"meshes[{i}] is not an object")
            continue
        primitives = mesh.get("primitives")
        if not isinstance(primitives, list) or not primitives:
            out.append(f"meshes[{i}] has no primitives")
            continue
        for j, prim in enumerate(primitives):
            where = f"meshes[{i}].primitives[{j}]"
            if not isinstance(prim, dict):
                out.append(f"{where} is not an object")
                continue
            attrs = prim.get("attributes") or {}
            if not isinstance(attrs, dict):
                out.append(f"{where}.attributes is not an object")
                attrs = {}
            if "POSITION" not in attrs:
                out.append(f"{where} has no POSITION")
            for name, ai in attrs.items():
                if index(ai, accessors, f"{where}.{name}") and name == "POSITION":
                    position = accessors[ai]
                    if isinstance(position, dict):
                        ctype, atype = position.get("componentType"), position.get("type")
                        quantized_types = {5120, 5121, 5122, 5123}
                        if ctype in quantized_types:
                            if "KHR_mesh_quantization" not in (doc.get("extensionsRequired") or []):
                                out.append(f"{where}.POSITION uses integer components but KHR_mesh_quantization is not required")
                            if atype != "VEC3":
                                out.append(f"{where}.POSITION quantized accessor must be VEC3")
                            if "min" not in position or "max" not in position:
                                out.append(f"{where}.POSITION quantized accessor requires min and max")
                            if "bufferView" in position and index(position["bufferView"], views, f"{where}.POSITION.bufferView"):
                                position_view = views[position["bufferView"]]
                                element_stride = position_view.get("byteStride", _element_byte_size("VEC3", component_bytes[ctype]))
                                absolute_offset = position_view.get("byteOffset", 0) + position.get("byteOffset", 0)
                                if absolute_offset % 4 or element_stride % 4:
                                    out.append(f"{where}.POSITION quantized elements must be 4-byte aligned")
                        elif ctype != 5126 or atype != "VEC3":
                            out.append(f"{where}.POSITION must be a float VEC3 or a KHR_mesh_quantization integer VEC3")
            if "indices" in prim and index(prim["indices"], accessors, f"{where}.indices"):
                accessor = accessors[prim["indices"]]
                if isinstance(accessor, dict) and (accessor.get("type") != "SCALAR" or accessor.get("componentType") not in (5121, 5123, 5125)):
                    out.append(f"{where}.indices must reference an unsigned SCALAR accessor")
            if "material" in prim:
                index(prim["material"], materials, f"{where}.material")
            mode = prim.get("mode", 4)
            if not (isinstance(mode, int) and not isinstance(mode, bool) and 0 <= mode <= 6):
                out.append(f"{where}.mode must be an integer from 0 to 6")

    # Node references, transform ranges, graph cycles and scene roots.
    graph_errors = _node_graph_problems(nodes)
    out.extend(graph_errors)
    parents: dict[int, int] = {}
    for i, node in enumerate(nodes):
        if not isinstance(node, dict):
            continue
        for key, coll in (("mesh", meshes), ("skin", skins), ("camera", cameras)):
            if key in node:
                index(node[key], coll, f"nodes[{i}].{key}")
        if "visible" in node and not isinstance(node["visible"], bool):
            out.append(f"nodes[{i}].visible must be boolean")
        node_extensions = node.get("extensions")
        if node_extensions is not None and not isinstance(node_extensions, dict):
            out.append(f"nodes[{i}].extensions must be an object")
        elif isinstance(node_extensions, dict) and "KHR_node_visibility" in node_extensions:
            visibility = node_extensions["KHR_node_visibility"]
            if not isinstance(visibility, dict):
                out.append(f"nodes[{i}].extensions.KHR_node_visibility must be an object")
            elif "visible" in visibility and not isinstance(visibility["visible"], bool):
                out.append(f"nodes[{i}].extensions.KHR_node_visibility.visible must be boolean")
        if "extras" in node and not isinstance(node["extras"], dict):
            out.append(f"nodes[{i}].extras must be an object for XR metadata")
        elif isinstance(node.get("extras"), dict) and "xr" in node["extras"] and not isinstance(node["extras"]["xr"], dict):
            out.append(f"nodes[{i}].extras.xr must be an object")
        if "matrix" in node and any(k in node for k in ("translation", "rotation", "scale")):
            out.append(f"nodes[{i}] has both matrix and TRS")
        if "matrix" in node and finite_numbers(node["matrix"], 16, f"nodes[{i}].matrix"):
            m = node["matrix"]
            if any(abs(float(m[k])) > 1e-6 for k in (3, 7, 11)) or abs(float(m[15]) - 1.0) > 1e-6:
                out.append(f"nodes[{i}].matrix must be an affine transform (last row 0,0,0,1)")
        else:
            if "translation" in node:
                finite_numbers(node["translation"], 3, f"nodes[{i}].translation")
            if "scale" in node:
                finite_numbers(node["scale"], 3, f"nodes[{i}].scale")
            if "rotation" in node:
                if finite_numbers(node["rotation"], 4, f"nodes[{i}].rotation"):
                    q = np.asarray(node["rotation"], dtype=np.float64)
                    if float(np.linalg.norm(q)) <= 1e-12:
                        out.append(f"nodes[{i}].rotation quaternion must be non-zero")
        for child in node.get("children") or [] if isinstance(node.get("children", []), list) else []:
            if isinstance(child, int) and not isinstance(child, bool) and 0 <= child < len(nodes):
                parents[child] = i
    for i, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            out.append(f"scenes[{i}] is not an object")
            continue
        roots = scene.get("nodes", [])
        if not isinstance(roots, list):
            out.append(f"scenes[{i}].nodes must be an array")
            continue
        for root in roots:
            if index(root, nodes, f"scenes[{i}].nodes") and root in parents:
                out.append(f"scenes[{i}] lists nodes[{root}] as a root but it has a parent")
    if "scene" in doc:
        index(doc["scene"], scenes, "scene")

    # Skin joint and inverse-bind-matrix references.
    for i, skin in enumerate(skins):
        if not isinstance(skin, dict):
            out.append(f"skins[{i}] is not an object")
            continue
        joints = skin.get("joints")
        if not isinstance(joints, list) or not joints:
            out.append(f"skins[{i}].joints must be a non-empty array")
        else:
            for j, joint in enumerate(joints):
                index(joint, nodes, f"skins[{i}].joints[{j}]")
        if "skeleton" in skin:
            index(skin["skeleton"], nodes, f"skins[{i}].skeleton")
        if "inverseBindMatrices" in skin and index(skin["inverseBindMatrices"], accessors, f"skins[{i}].inverseBindMatrices"):
            acc = accessors[skin["inverseBindMatrices"]]
            if isinstance(acc, dict) and (acc.get("type") != "MAT4" or acc.get("componentType") != 5126):
                out.append(f"skins[{i}].inverseBindMatrices must be a float MAT4 accessor")
            if isinstance(acc, dict) and isinstance(joints, list) and acc.get("count", 0) < len(joints):
                out.append(f"skins[{i}].inverseBindMatrices has fewer matrices than joints")

    # Animation sampler and channel references.
    for i, animation in enumerate(animations):
        if not isinstance(animation, dict):
            out.append(f"animations[{i}] is not an object")
            continue
        samps = animation.get("samplers", [])
        channels = animation.get("channels", [])
        if not isinstance(samps, list) or not isinstance(channels, list):
            out.append(f"animations[{i}] samplers and channels must be arrays")
            continue
        for j, sampler in enumerate(samps):
            if not isinstance(sampler, dict):
                out.append(f"animations[{i}].samplers[{j}] is not an object")
                continue
            input_index = sampler.get("input")
            output_index = sampler.get("output")
            input_ok = index(input_index, accessors, f"animations[{i}].samplers[{j}].input")
            output_ok = index(output_index, accessors, f"animations[{i}].samplers[{j}].output")
            if input_ok:
                source = accessors[input_index]
                if isinstance(source, dict) and (source.get("componentType") != 5126 or source.get("type") != "SCALAR"):
                    out.append(f"animations[{i}].samplers[{j}].input must be a float SCALAR accessor")
            if sampler.get("interpolation", "LINEAR") not in ("LINEAR", "STEP", "CUBICSPLINE"):
                out.append(f"animations[{i}].samplers[{j}].interpolation is invalid")
            # Output type depends on the target path; checked per channel below.
            if output_ok and not isinstance(accessors[output_index], dict):
                out.append(f"animations[{i}].samplers[{j}].output is not an accessor object")
        for j, channel in enumerate(channels):
            where = f"animations[{i}].channels[{j}]"
            if not isinstance(channel, dict):
                out.append(f"{where} is not an object")
                continue
            si = channel.get("sampler")
            sampler_ok = index(si, samps, f"{where}.sampler")
            target = channel.get("target")
            if not isinstance(target, dict):
                out.append(f"{where}.target must be an object")
                continue
            path = target.get("path")
            if path not in ("translation", "rotation", "scale", "weights"):
                out.append(f"{where}.target.path is invalid")
            ni = target.get("node")
            if ni is None:
                out.append(f"{where}.target.node is required")
            else:
                index(ni, nodes, f"{where}.target.node")
            if sampler_ok and path in ("translation", "scale", "rotation", "weights"):
                sampler = samps[si]
                oi = sampler.get("output") if isinstance(sampler, dict) else None
                if isinstance(oi, int) and not isinstance(oi, bool) and 0 <= oi < len(accessors):
                    expected = {"translation": "VEC3", "scale": "VEC3", "rotation": "VEC4", "weights": "SCALAR"}[path]
                    if isinstance(accessors[oi], dict) and accessors[oi].get("type") != expected:
                        out.append(f"{where} output accessor must have type {expected} for path {path}")

    # Texture, image, material references retained from the original XR structure gate.
    for i, tex in enumerate(textures):
        if not isinstance(tex, dict):
            out.append(f"textures[{i}] is not an object")
            continue
        if "source" in tex:
            index(tex["source"], images, f"textures[{i}].source")
        if "sampler" in tex:
            index(tex["sampler"], samplers, f"textures[{i}].sampler")
    for i, img in enumerate(images):
        if not isinstance(img, dict):
            out.append(f"images[{i}] is not an object")
            continue
        if "bufferView" in img:
            valid_view = index(img["bufferView"], views, f"images[{i}].bufferView")
        elif "uri" in img and not str(img["uri"]).startswith("data:"):
            out.append(f"images[{i}] references external file {img['uri']!r}: not self-contained")
            valid_view = False
        elif "uri" not in img:
            out.append(f"images[{i}] must have either uri or bufferView")
            valid_view = False
        else:
            valid_view = True
        if valid_view and (blob is not None or isinstance(img.get("uri"), str)):
            raw_image = _image_payload(img, views, blob)
            declared_ktx2 = img.get("mimeType") == "image/ktx2"
            has_ktx2_magic = raw_image is not None and raw_image.startswith(KTX2_IDENTIFIER)
            if raw_image is not None and (declared_ktx2 or has_ktx2_magic) and _ktx2_dimensions(raw_image) is None:
                out.append(f"images[{i}] has an invalid or incomplete KTX2 header (expected non-zero pixelWidth and pixelHeight)")
    for i, mat in enumerate(materials):
        if not isinstance(mat, dict):
            out.append(f"materials[{i}] is not an object")
            continue
        slots = [(mat.get("pbrMetallicRoughness") or {}).get(k) for k in ("baseColorTexture", "metallicRoughnessTexture")]
        slots += [mat.get(k) for k in ("normalTexture", "occlusionTexture", "emissiveTexture")]
        for slot in slots:
            if isinstance(slot, dict):
                index(slot.get("index"), textures, f"materials[{i}] texture")
    extensions_used = doc.get("extensionsUsed") or []
    extensions_required = doc.get("extensionsRequired") or []
    missing = sorted(set(extensions_required) - set(extensions_used))
    if missing:
        out.append(f"extensionsRequired not listed in extensionsUsed: {missing}")
    if any(isinstance(node, dict) and isinstance(node.get("extensions"), dict)
           and "KHR_node_visibility" in node["extensions"] for node in nodes) \
            and "KHR_node_visibility" not in extensions_used:
        out.append("nodes use KHR_node_visibility but extensionsUsed does not declare it")

    # Catch overflows that arise only after multiplying a chain of individually finite transforms.
    if not graph_errors and not any("matrix" in str(e) or "transform" in str(e) for e in out):
        try:
            world_matrices(doc)
        except ToolError as e:
            out.append(str(e))
    return out


def problems(doc: dict, blob: bytes | None) -> list[str]:
    """Validate malformed, partially typed JSON without leaking parser exceptions to callers."""
    try:
        return _problems_impl(doc, blob)
    except Exception as e:  # malformed user JSON must become a diagnostic, not an uncaught crash
        return [f"glTF structure could not be validated safely ({type(e).__name__}: {e})"]
