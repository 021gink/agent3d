"""Mesh loading/saving and statistics. Conventions: meters, +Y up (glTF)."""
from __future__ import annotations

import os

import numpy as np

from .core import SETUP_SH, ToolError

TRIMESH_WRITE = {".glb", ".gltf", ".obj", ".stl", ".ply", ".off"}
BLENDER_WRITE = {".fbx", ".usd", ".usda", ".usdc", ".usdz", ".blend", ".abc"}
READ = {".glb", ".gltf", ".obj", ".stl", ".ply", ".off", ".3mf", ".dae"}


def _trimesh():
    import trimesh

    return trimesh


def load_any(path: str):
    """Return a trimesh.Scene, Trimesh or PointCloud as loaded (no flattening)."""
    trimesh = _trimesh()
    ext = os.path.splitext(path)[1].lower()
    if ext not in READ:
        raise ToolError("INPUT_INVALID", f"unsupported input format {ext}", hint=f"supported: {sorted(READ)}; use post.convert via Blender for others")
    try:
        obj = trimesh.load(path, process=False)
    except ImportError as e:  # trimesh imports its .3mf (lxml) and .dae (pycollada) readers lazily
        raise ToolError("DEPENDENCY_MISSING", f"reading {ext} needs a python module that is not installed: {e}",
                        hint=f"run bash {SETUP_SH} (requirements.txt lists lxml and pycollada)")
    except Exception as e:
        raise ToolError("INPUT_INVALID", f"failed to parse {path}: {e}")
    return obj


def load_mesh(path: str, allow_empty: bool = False):
    """Load and flatten to a single Trimesh with scene transforms baked in."""
    trimesh = _trimesh()
    obj = load_any(path)
    if isinstance(obj, trimesh.Scene):
        geoms = [g for g in obj.dump(concatenate=False) if isinstance(g, trimesh.Trimesh)]
        if not geoms:
            pcs = [g for g in obj.geometry.values() if isinstance(g, trimesh.PointCloud)]
            if pcs:
                raise ToolError("INPUT_INVALID", "input is a point cloud, not a mesh", hint="use post.pc2mesh first")
            raise ToolError("INPUT_INVALID", "scene contains no triangle meshes")
        mesh = geoms[0] if len(geoms) == 1 else trimesh.util.concatenate(geoms)
    elif isinstance(obj, trimesh.Trimesh):
        mesh = obj
    elif isinstance(obj, trimesh.PointCloud):
        raise ToolError("INPUT_INVALID", "input is a point cloud, not a mesh", hint="use post.pc2mesh first")
    else:
        raise ToolError("INPUT_INVALID", f"unsupported geometry type {type(obj).__name__}")
    if len(mesh.faces) == 0 and not allow_empty:
        raise ToolError("INPUT_INVALID", "mesh has zero faces")
    return mesh


def load_points(path: str):
    """Load a point cloud (or mesh vertices) -> (points Nx3, colors Nx3 uint8 or None)."""
    trimesh = _trimesh()
    obj = load_any(path)
    if isinstance(obj, trimesh.Scene):
        geoms = list(obj.dump(concatenate=False))
        if not geoms:
            raise ToolError("INPUT_INVALID", "empty scene")
        obj = geoms[0] if len(geoms) == 1 else trimesh.util.concatenate(geoms)
    pts = np.asarray(obj.vertices, dtype=np.float64)
    cols = None
    try:
        c = obj.colors if isinstance(obj, trimesh.PointCloud) else obj.visual.vertex_colors
        if c is not None and len(c) == len(pts):
            cols = np.asarray(c)[:, :3].astype(np.uint8)
    except Exception:
        cols = None
    return pts, cols


def save(obj, path: str) -> list[str]:
    """Save Trimesh/Scene/PointCloud. Returns list of files written."""
    trimesh = _trimesh()
    ext = os.path.splitext(path)[1].lower()
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    if ext in BLENDER_WRITE:
        raise ToolError("BAD_ARGS", f"{ext} requires Blender", hint="save as .glb then call post.convert")
    if ext not in TRIMESH_WRITE:
        raise ToolError("BAD_ARGS", f"unsupported output format {ext}", hint=f"supported: {sorted(TRIMESH_WRITE | BLENDER_WRITE)}")
    if isinstance(obj, trimesh.PointCloud) and ext not in (".ply", ".glb", ".gltf"):
        raise ToolError("BAD_ARGS", f"point clouds can only be saved as .ply/.glb, not {ext}")
    if ext in (".stl", ".off") and isinstance(obj, trimesh.Scene):
        obj = obj.dump(concatenate=True)
    if ext == ".gltf":
        import json

        files = obj.export(file_type="gltf")
        d = os.path.dirname(path)  # sidecars in the same form as `path` (relative stays relative)
        base = os.path.splitext(os.path.basename(path))[0]
        rename = {n: f"{base}_{n}" for n in files if not n.endswith(".gltf")}  # avoid collisions in shared dirs
        sidecars = []
        for name, data in files.items():
            if name.endswith(".gltf"):
                doc = json.loads(data)
                for coll in ("buffers", "images"):
                    for item in doc.get(coll, []):
                        if item.get("uri") in rename:
                            item["uri"] = rename[item["uri"]]
                target, data = path, json.dumps(doc).encode()
            else:
                target = os.path.join(d, rename[name])
                sidecars.append(target)
            with open(target, "wb") as f:
                f.write(data)
        return [path] + sidecars  # main file first, like .obj: callers and ${id.outputs.0} take outputs[0] as the asset
    if ext == ".obj":
        d = os.path.dirname(path)
        base = os.path.splitext(os.path.basename(path))[0]
        from trimesh.exchange.obj import export_obj

        res = export_obj(obj, include_texture=True, return_texture=True, mtl_name=f"{base}.mtl")
        text, tex = res if isinstance(res, tuple) else (res, {})
        with open(path, "w" if isinstance(text, str) else "wb") as f:
            f.write(text)
        written = [path]
        for name, data in (tex or {}).items():
            p = os.path.join(d, name)
            with open(p, "wb") as f:
                f.write(data)
            written.append(p)
        return written
    obj.export(path)
    return [path]


def edges_info(mesh) -> tuple[int, int]:
    """(boundary_edges, nonmanifold_edges) computed from face adjacency counts."""
    if len(mesh.faces) == 0:
        return 0, 0
    e = np.sort(mesh.edges, axis=1).astype(np.int64)
    # One int64 key per undirected edge: a 1-D unique is ~10x faster than a row-wise unique on (3F, 2).
    _, counts = np.unique(e[:, 0] * (int(e[:, 1].max()) + 1) + e[:, 1], return_counts=True)
    return int((counts == 1).sum()), int((counts > 2).sum())


def stats(mesh, full: bool = True) -> dict:
    trimesh = _trimesh()
    bmin, bmax = (mesh.bounds if len(mesh.vertices) else np.zeros((2, 3)))
    s = {
        "vertices": int(len(mesh.vertices)),
        "faces": int(len(mesh.faces)),
        "bbox_min": [round(float(x), 6) for x in bmin],
        "bbox_max": [round(float(x), 6) for x in bmax],
        "extents": [round(float(x), 6) for x in (bmax - bmin)],
    }
    if not full or len(mesh.faces) == 0:
        return s
    boundary, nonmanifold = edges_info(mesh)
    areas = mesh.area_faces
    s.update({
        "watertight": bool(mesh.is_watertight),
        "winding_consistent": bool(mesh.is_winding_consistent),
        "is_volume": bool(mesh.is_volume),
        "boundary_edges": boundary,
        "nonmanifold_edges": nonmanifold,
        "degenerate_faces": int((areas < 1e-12).sum()),
        "components": int(len(trimesh.graph.connected_components(mesh.face_adjacency, nodes=np.arange(len(mesh.faces))))) if len(mesh.faces) < 2_000_000 else -1,
        "surface_area": round(float(mesh.area), 6),
        "volume": round(float(mesh.volume), 6) if mesh.is_volume else None,
        "euler_number": int(mesh.euler_number),
        "has_uv": bool(getattr(mesh.visual, "uv", None) is not None),
        "visual_kind": getattr(mesh.visual, "kind", None),
    })
    return s


def to_manifold(mesh):
    """trimesh -> manifold3d.Manifold, raising INPUT_INVALID if not a valid manifold."""
    import manifold3d as m3

    mm = m3.Mesh(vert_properties=np.asarray(mesh.vertices, dtype=np.float32),
                 tri_verts=np.asarray(mesh.faces, dtype=np.uint32))
    man = m3.Manifold(mm)
    if man.status() != m3.Error.NoError:
        raise ToolError("INPUT_INVALID", f"mesh is not a valid manifold ({man.status().name})", hint="run post.watertight first")
    return man
