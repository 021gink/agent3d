"""Mesh loading/saving and statistics. Conventions: meters, +Y up (glTF)."""
from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager

import numpy as np

from .core import SETUP_SH, ToolError, check_workspace, write_atomic

TRIMESH_WRITE = {'.glb', '.gltf', '.obj', '.stl', '.ply', '.off'}
BLENDER_WRITE = {'.fbx', '.usd', '.usda', '.usdc', '.usdz', '.blend', '.abc'}
READ = {'.glb', '.gltf', '.obj', '.stl', '.ply', '.off', '.3mf', '.dae'}
_SIDECARS = threading.Lock()


def load_any(path: str):
    """Return a trimesh.Scene, Trimesh or PointCloud as loaded (no flattening)."""
    import trimesh

    ext = os.path.splitext(path)[1].lower()
    if ext not in READ:
        raise ToolError('INPUT_INVALID', f'unsupported input format {ext}', hint=f'supported: {sorted(READ)}; use post.convert via Blender for others')
    try:
        obj = trimesh.load(path, process=False)
        # STL stores triangle soup. Only share bit-identical positions, not nearby features or UV seams.
        if ext == '.stl':
            for g in obj.geometry.values() if isinstance(obj, trimesh.Scene) else (obj,):
                if isinstance(g, trimesh.Trimesh) and len(g.faces):
                    _, keep, inverse = np.unique(g.vertices, axis=0, return_index=True, return_inverse=True)
                    order = keep.argsort()
                    g.update_vertices(keep[order], inverse=order.argsort()[inverse.reshape(-1)])
        return obj
    except ImportError as e:  # trimesh imports its .3mf (lxml) and .dae (pycollada) readers lazily
        raise ToolError('DEPENDENCY_MISSING', f'reading {ext} needs a python module that is not installed: {e}',
                        hint=f'run bash {SETUP_SH} (requirements.txt lists lxml and pycollada)') from e
    except Exception as e:
        raise ToolError('INPUT_INVALID', f'failed to parse {path}: {e}') from e


def as_mesh(obj, allow_empty=False):
    import trimesh

    if isinstance(obj, trimesh.Scene):
        geoms = [g for g in obj.dump() if isinstance(g, trimesh.Trimesh)]
        if not geoms:
            raise ToolError('INPUT_INVALID', 'scene contains no triangle meshes', hint='use post.pc2mesh for points')
        obj = geoms[0] if len(geoms) == 1 else trimesh.util.concatenate(geoms)
    if not isinstance(obj, trimesh.Trimesh):
        raise ToolError('INPUT_INVALID', 'input is not a triangle mesh', hint='use post.pc2mesh for points')
    if not allow_empty and (not len(obj.faces) or not len(obj.vertices)):
        raise ToolError('INPUT_INVALID', 'mesh has zero faces')
    if not np.isfinite(obj.vertices).all() or (len(obj.faces) and (obj.faces.min() < 0 or obj.faces.max() >= len(obj.vertices))):
        raise ToolError('INPUT_INVALID', 'invalid mesh coordinates or indices')
    return obj


def load_mesh(path: str, allow_empty: bool = False):
    """Load and flatten to a single Trimesh with scene transforms baked in."""
    return as_mesh(load_any(path), allow_empty)


def as_points(obj):
    import trimesh

    points, colors = [], []
    for g in obj.dump() if isinstance(obj, trimesh.Scene) else (obj,):
        if not isinstance(g, (trimesh.Trimesh, trimesh.PointCloud)) or not len(g.vertices):
            continue
        pts = np.asarray(g.vertices, dtype=np.float64)
        if pts.shape[1:] != (3,) or not np.isfinite(pts).all():
            raise ToolError('INPUT_INVALID', 'invalid point coordinates')
        points.append(pts)
        color = g.colors if isinstance(g, trimesh.PointCloud) else getattr(g.visual, 'vertex_colors', None)
        if color is not None and len(color) == len(pts):
            colors.append(np.asarray(color, dtype=np.uint8)[:, :3])
    if not points:
        raise ToolError('INPUT_INVALID', 'empty point cloud')
    return np.vstack(points), np.vstack(colors) if len(colors) == len(points) else None


def load_points(path: str):
    """Load a point cloud (or mesh vertices) -> (points Nx3, colors Nx3 uint8 or None)."""
    return as_points(load_any(path))


@contextmanager
def _sidecar_lock(directory):
    # A model and its sidecars must come from the same writer, even across CLI processes.
    with _SIDECARS:
        if os.name != 'posix':
            yield
            return
        import fcntl
        fd = os.open(directory or '.', os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def _write_set(path, main, sidecars):
    directory = os.path.dirname(path)
    targets = [path]
    for name in sidecars:
        if not name or '/' in name or '\\' in name or name in ('.', '..') or os.path.isabs(name):
            raise ToolError('INPUT_INVALID', 'invalid sidecar filename')
        dst = os.path.join(directory, name)
        check_workspace(dst, 'sidecar')
        if dst == path:
            raise ToolError('INPUT_INVALID', 'sidecar name collides with asset')
        targets.append(dst)
    with _sidecar_lock(directory):
        for target, data in zip(targets[1:], sidecars.values()):
            write_atomic(target, data.encode() if isinstance(data, str) else data)
        write_atomic(path, main.encode() if isinstance(main, str) else main)
    return targets  # main file first: callers and ${id.outputs.0} take outputs[0] as the asset


def save(obj, path: str) -> list[str]:
    """Save Trimesh/Scene/PointCloud. Returns list of files written."""
    import trimesh

    path = os.fspath(path)
    ext = os.path.splitext(path)[1].lower()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if ext in BLENDER_WRITE:
        raise ToolError('BAD_ARGS', f'{ext} requires Blender', hint='save as .glb then call post.convert')
    if ext not in TRIMESH_WRITE:
        raise ToolError('BAD_ARGS', f'unsupported output format {ext}', hint=f'supported: {sorted(TRIMESH_WRITE | BLENDER_WRITE)}')
    if isinstance(obj, trimesh.Scene):
        if not obj.graph.nodes_geometry:
            raise ToolError('INPUT_INVALID', 'empty scene')
        clouds = [isinstance(g, trimesh.PointCloud) for g in obj.geometry.values()]
        if all(clouds) and ext not in ('.glb', '.gltf'):
            pts, colors = as_points(obj)
            obj = trimesh.PointCloud(pts, colors=colors)
        elif ext in ('.stl', '.off', '.ply'):
            if any(clouds):
                raise ToolError('BAD_ARGS', 'use GLB for mixed point and mesh scenes')
            obj = as_mesh(obj)
    if isinstance(obj, trimesh.PointCloud):
        if ext not in ('.ply', '.glb', '.gltf'):
            raise ToolError('BAD_ARGS', f'point clouds can only be saved as .ply/.glb/.gltf, not {ext}')
        if not len(obj.vertices):
            raise ToolError('INPUT_INVALID', 'empty point cloud')
        if ext != '.ply':
            obj = trimesh.Scene(obj)
    if isinstance(obj, trimesh.Trimesh) and not len(obj.faces):
        raise ToolError('PROCESSING_FAILED', 'refusing to export an empty mesh')
    base = os.path.splitext(os.path.basename(path))[0]
    if ext == '.gltf':
        files = obj.export(file_type='gltf')
        rename = {n: f'{base}_{n}' for n in files if not n.endswith('.gltf')}  # avoid collisions in shared dirs
        doc = json.loads(next(data for n, data in files.items() if n.endswith('.gltf')))
        for coll in ('buffers', 'images'):
            for item in doc.get(coll, []):
                if item.get('uri') in rename:
                    item['uri'] = rename[item['uri']]
        return _write_set(path, json.dumps(doc), {new: files[old] for old, new in rename.items()})
    if ext == '.obj':
        from trimesh.exchange.obj import export_obj
        res = export_obj(obj, include_texture=True, return_texture=True, mtl_name=f'{base}.mtl')
        text, tex = res if isinstance(res, tuple) else (res, {})
        return _write_set(path, text, tex or {})
    data = obj.export(file_type=ext[1:])
    write_atomic(path, data.encode() if isinstance(data, str) else data)
    return [path]


def edges_info(mesh) -> tuple[int, int]:
    """(boundary_edges, nonmanifold_edges) computed from cached undirected edge indices."""
    if not len(mesh.faces):
        return 0, 0
    counts = np.bincount(mesh.edges_unique_inverse)
    return int((counts == 1).sum()), int((counts > 2).sum())


def stats(mesh, full: bool = True) -> dict:
    import trimesh
    bmin, bmax = mesh.bounds if len(mesh.faces) and len(mesh.vertices) else np.zeros((2, 3))
    s = {'vertices': int(len(mesh.vertices)), 'faces': int(len(mesh.faces)),
         'bbox_min': bmin.round(6).tolist(), 'bbox_max': bmax.round(6).tolist(),
         'extents': (bmax - bmin).round(6).tolist()}
    if not full or not len(mesh.faces):
        return s
    boundary, nonmanifold = edges_info(mesh)
    s.update({
        'watertight': bool(mesh.is_watertight), 'winding_consistent': bool(mesh.is_winding_consistent),
        'is_volume': bool(mesh.is_volume), 'boundary_edges': boundary, 'nonmanifold_edges': nonmanifold,
        'degenerate_faces': int((mesh.area_faces < 1e-12).sum()),
        'components': int(len(trimesh.graph.connected_components(mesh.face_adjacency, nodes=np.arange(len(mesh.faces))))) if len(mesh.faces) < 2_000_000 else -1,
        'surface_area': round(float(mesh.area), 6),
        'volume': float(f'{mesh.volume:.12g}') if mesh.is_volume else None,
        'euler_number': int(mesh.euler_number), 'has_uv': getattr(mesh.visual, 'uv', None) is not None,
        'visual_kind': getattr(mesh.visual, 'kind', None),
    })
    return s


def welded(mesh):
    """Use an independent topology for algorithms that do not consume seam attributes."""
    if mesh.is_watertight:
        return mesh
    m = mesh.copy()
    m.merge_vertices(merge_tex=True, merge_norm=True)
    return m


def to_manifold(mesh):
    """trimesh -> manifold3d.Manifold, raising INPUT_INVALID if not a valid manifold."""
    import manifold3d as m3

    mesh = welded(mesh)
    if not len(mesh.faces) or not mesh.is_watertight:
        raise ToolError('INPUT_INVALID', 'expected a closed triangle mesh', hint='run post.watertight first')
    mm = m3.Mesh(vert_properties=np.asarray(mesh.vertices, dtype=np.float32), tri_verts=np.asarray(mesh.faces, dtype=np.uint32))
    man = m3.Manifold(mm)
    if man.status() != m3.Error.NoError or man.is_empty():
        raise ToolError('INPUT_INVALID', f'mesh is not a valid manifold ({man.status().name})', hint='run post.watertight first')
    return man
