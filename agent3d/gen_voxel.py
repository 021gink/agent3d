"""PicoGK backend (LEAP 71 computational-geometry kernel, OpenVDB voxels) via the PicoPie binding.

PicoPie (Apache-2.0, community-maintained, NOT affiliated with LEAP 71) bundles the native PicoGK
runtime in a manylinux wheel: no .NET, no compiler. We use it for what a voxel/level-set kernel is
genuinely better at than a B-rep/mesh kernel: lattices & TPMS infill, offsets, fillets on arbitrary
geometry, hollowing, and turning messy-but-closed or open meshes into clean solids.

Verified quirks this module compensates for (picopie 0.7.0):
  * Voxels.calculate_properties() volume ignores internal voids  -> volumes come from the mesh.
  * to_mesh() emits zero-area slivers that break watertightness    -> _clean() removes them.
  * from_mesh() needs a closed, outward-wound mesh; open input gives garbage -> checked up front.
  * The voxel size is global per process                           -> _session() re-inits.
Tools: gen.voxel, post.voxel_remesh, post.thicken, post.hollow.
"""
from __future__ import annotations

import math
import os
import threading
from functools import wraps

import numpy as np

from .core import P, ToolError, available_ram_mb, coerce, log, path_value, require, tool
from . import meshio

MAX_NODES = 256
MAX_CELLS_PER_AXIS = 2500
MAX_TRIANGLES = 6_000_000
Y_TO_Z = np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]], dtype=float)  # toolkit (+Y up) -> PicoGK (+Z up)


def _pk():
    return require("picopie", "uv pip install picopie==0.7.0 (bundled in requirements.txt)")


_KERNEL_LOCK = threading.Lock()


def _serialized(fn):
    # PicoGK's voxel size is process-wide; locking init alone would invalidate other live grids.
    @wraps(fn)
    def wrapper(*args, **kwargs):
        with _KERNEL_LOCK:
            return fn(*args, **kwargs)
    return wrapper


def _session(voxel_mm: float):
    pk = _pk()
    if pk.is_initialized():
        if abs(pk.voxel_size() - voxel_mm) < 1e-9:
            return pk
        pk.shutdown()
    pk.init(voxel_size_mm=float(voxel_mm))
    return pk


def _budget(extent_max: float, voxel: float, what: str = "model"):
    cells = extent_max / voxel
    if cells > MAX_CELLS_PER_AXIS:
        raise ToolError("RESOURCE_LIMIT", f"{what} spans {cells:.0f} voxels along its longest axis (cap {MAX_CELLS_PER_AXIS})",
                        hint="increase voxel size / lower resolution")
    avail = available_ram_mb()
    est_mb = 40 * (cells / 1000) ** 2 * 6 + 50  # narrow-band VDB ~ surface area; empirical upper bound
    if avail > 0 and est_mb > avail * 0.7:
        raise ToolError("RESOURCE_LIMIT", f"estimated {est_mb:.0f} MB > available {avail} MB", hint="increase voxel size")


TRIMESH_BYTES_PER_TRI = 900  # measured: cleaning 3.6M tris peaked at 3.1 GB RSS


def _mesh_out(vox, target_faces: int, warnings: list):
    """Voxels -> clean, oriented, watertight trimesh with <= target_faces.

    Dense voxel surfaces (gyroids reach millions of triangles) are decimated on raw arrays FIRST:
    fast_simplification needs ~60 B/tri, trimesh cleanup ~900 B/tri.
    """
    pm = vox.to_mesh()
    n = pm.triangle_count()
    if n == 0:
        raise ToolError("PROCESSING_FAILED", "voxel result is empty (no geometry left)",
                        hint="booleans removed everything, an offset/shell exceeded the part thickness, or features are below the voxel size")
    if n > MAX_TRIANGLES:
        raise ToolError("RESOURCE_LIMIT", f"voxel surface has {n} triangles (cap {MAX_TRIANGLES})",
                        hint="lower resolution / raise voxel_mm, or use a larger gyroid cell")
    V = np.asarray(pm.vertices, dtype=np.float32)
    F = np.asarray(pm.triangles, dtype=np.int32)
    del pm
    avail = available_ram_mb()
    full_ok = avail < 0 or n * TRIMESH_BYTES_PER_TRI / 1e6 < avail * 0.7
    if target_faces and n > 1.5 * target_faces:
        try:
            import fast_simplification as fs

            v, f = fs.simplify(V, F, target_reduction=1 - target_faces / n, agg=7)
            t = _clean(np.asarray(v, np.float64), np.asarray(f, np.int64))
            if t.is_watertight and t.is_winding_consistent:
                return t, n
            log("early decimation broke closure; retrying at full resolution")
        except ImportError:
            pass
    if not full_ok:
        raise ToolError("RESOURCE_LIMIT", f"{n} triangles need ~{n * TRIMESH_BYTES_PER_TRI / 1e6:.0f} MB to clean, {avail} MB available",
                        hint="lower resolution / raise voxel_mm, or use a larger gyroid cell")
    return _decimate(_clean(V.astype(np.float64), F.astype(np.int64)), target_faces, warnings), n


def _clean(V, F):
    import trimesh

    t = trimesh.Trimesh(V, F, process=True)
    t.update_faces(t.nondegenerate_faces(height=1e-9))
    t.update_faces(t.unique_faces())
    t.remove_unreferenced_vertices()
    t.merge_vertices()
    comps = t.split(only_watertight=False)
    if len(comps) > 1:
        keep = [c for c in comps if c.is_watertight or len(c.faces) >= 0.001 * len(t.faces)]
        if len(keep) != len(comps):
            t = trimesh.util.concatenate(keep)
    return _orient(t)


def _orient(t):
    # Never fix_normals(): it points every component outward, which flips cavity surfaces and
    # turns a hollow part into a "solid" with inflated volume. Only fix the global sign.
    if t.is_winding_consistent and t.volume < 0:
        t.invert()
    return t


def _drop_islands(t):
    """Remove solid bodies floating inside the main body's cavity (unprintable loose pieces)."""
    import trimesh

    comps = t.split(only_watertight=False)
    if len(comps) < 3:
        return t, 0
    solids = [c for c in comps if c.is_watertight and c.volume > 0]
    if len(solids) < 2:
        return t, 0
    main = max(solids, key=lambda c: c.volume)
    islands = {id(c) for c in solids if c is not main and bool(main.contains(c.vertices[:1])[0])}
    if not islands:
        return t, 0
    return trimesh.util.concatenate([c for c in comps if id(c) not in islands]), len(islands)


def _decimate(t, target_faces: int, warnings: list):
    """fast_simplification (~10x faster than pymeshlab on dense voxel meshes); pymeshlab fallback if it breaks closure."""
    if not target_faces or len(t.faces) <= target_faces:
        return t
    try:
        import fast_simplification as fs

        v, f = fs.simplify(np.asarray(t.vertices, np.float32), np.asarray(t.faces, np.int32),
                           target_reduction=1 - target_faces / len(t.faces), agg=7)
        r = t.__class__(np.asarray(v, np.float64), f, process=True)
        if r.is_watertight and r.is_winding_consistent:
            return _orient(r)
        log("fast_simplification broke closure; falling back to pymeshlab")
    except ImportError:
        pass
    from .post import from_ml, to_ml

    ms = to_ml(t)
    ms.apply_filter("meshing_decimation_quadric_edge_collapse", targetfacenum=int(target_faces), preservetopology=True,
                    preserveboundary=True, optimalplacement=True, planarquadric=True)
    r = _orient(from_ml(ms))
    if not r.is_watertight:
        warnings.append(f"decimation to {target_faces} faces broke watertightness; kept full-resolution mesh ({len(t.faces)} faces)")
        return t
    return r


def _require_closed(t, where):
    boundary, nonmanifold = meshio.edges_info(t)
    if boundary or nonmanifold or not t.is_watertight or not t.is_winding_consistent or not abs(t.volume):
        raise ToolError("INPUT_INVALID", f"{where}: mesh is not closed ({boundary} boundary edges, {nonmanifold} non-manifold) or has inconsistent winding",
                        hint="PicoGK voxelization needs a closed solid: run post.watertight first, or post.thicken for open surfaces",
                        details={"boundary_edges": boundary, "nonmanifold_edges": nonmanifold})


def _tm_to_pk(t, pk, where: str):
    """trimesh (already in PicoGK coordinates) -> picopie Mesh; requires closed, consistently wound input."""
    _require_closed(t, where)
    faces = t.faces if t.volume > 0 else t.faces[:, ::-1]
    return pk.Mesh.from_arrays(np.asarray(t.vertices, np.float32), np.ascontiguousarray(faces, np.int32))


def _vec(node, key, n=3, default=None):
    v = node.get(key, default)
    if v is None:
        raise ToolError("BAD_ARGS", f"voxel node '{node.get('op')}' needs '{key}'")
    if not isinstance(v, (list, tuple)):
        raise ToolError('BAD_ARGS', f'{key} must be a vector')
    return coerce(P(key, 'floats', required=True, length=n), v)


def _num(node, key, default=None, positive=True):
    v = node.get(key, default)
    if v is None:
        raise ToolError("BAD_ARGS", f"voxel node '{node.get('op')}' needs '{key}'")
    v = coerce(P(key, 'float', required=True), v)
    if not math.isfinite(v) or (positive and v <= 0):
        raise ToolError("BAD_ARGS", f"'{key}' must be {'> 0' if positive else 'finite'}, got {v}")
    return v


def _axis_frame(S, a, b):
    a, b = np.asarray(a), np.asarray(b)
    d = b - a
    length = float(np.linalg.norm(d))
    if length <= 0:
        raise ToolError("BAD_ARGS", "axis endpoints 'a' and 'b' coincide")
    return S.LocalFrame(tuple(a), local_z=tuple(d / length)), length


OPS_LEAF = ["sphere", "capsule", "box", "cylinder", "cone", "pipe", "torus", "beams", "mesh"]
OPS_TREE = ["union", "subtract", "intersect", "offset", "shell", "smooth", "infill"]


def _preflight(tree, voxel_mm):
    stack, count = [(tree, 0)], 0
    while stack:
        node, depth = stack.pop()
        count += 1
        if count > MAX_NODES or depth > 32:
            raise ToolError('RESOURCE_LIMIT', f'voxel tree exceeds {MAX_NODES} nodes or depth 32')
        if not isinstance(node, dict) or node.get('op') not in OPS_TREE + OPS_LEAF:
            raise ToolError('BAD_ARGS', 'unknown or missing voxel op')
        op = node['op']
        if op in ('union', 'subtract', 'intersect'):
            children = node.get('children')
            if not isinstance(children, list) or len(children) < (1 if op == 'union' else 2):
                raise ToolError('BAD_ARGS', f'{op}: not enough children')
            if count + len(children) + len(stack) > MAX_NODES:
                raise ToolError('RESOURCE_LIMIT', f'voxel tree exceeds {MAX_NODES} nodes')
            stack.extend((child, depth+1) for child in children)
        elif op in OPS_TREE:
            stack.append((node.get('child'), depth+1))
            if op == 'infill':
                cell, wall = _num(node, 'cell', 8), _num(node, 'wall', .8)
                skin = _num(node, 'skin', 1.2, positive=False)
                if cell < 4*voxel_mm or wall < voxel_mm or wall >= cell/2 or skin < 0:
                    raise ToolError('BAD_ARGS', 'infill needs cell >= 4 voxels, 1 voxel <= wall < cell/2 and skin >= 0')
        elif op in ('cylinder', 'cone', 'pipe'):
            if _vec(node, 'a') == _vec(node, 'b'):
                raise ToolError('BAD_ARGS', 'axis endpoints coincide')
            if op == 'pipe' and _num(node, 'r_in') >= _num(node, 'r_out'):
                raise ToolError('BAD_ARGS', 'pipe needs r_in < r_out')
            if op == 'cone' and _num(node, 'r2', positive=False) < 0:
                raise ToolError('BAD_ARGS', 'cone r2 must be non-negative')
        elif op == 'torus' and not any(_vec(node, 'axis', default=[0,0,1])):
            raise ToolError('BAD_ARGS', 'zero torus axis')
        elif op == 'mesh' and (node.get('units', 'm') not in ('m','mm','cm','in') or node.get('up', 'y') not in ('y','z')):
            raise ToolError('BAD_ARGS', 'mesh units must be m|cm|mm|in and up must be y|z')
        elif op == 'beams':
            beams, spheres = _lattice_elements(node)
            if any(min(r, r2)*2 < voxel_mm for _, _, r, r2 in beams) or any(r*2 < voxel_mm for _, r in spheres):
                raise ToolError('BAD_ARGS', 'lattice diameters must span at least one voxel')


def _lattice_elements(node):
    """Validate a 'beams' node -> ([(a, b, r, r2)], [(center, r)])."""
    beams, spheres = node.get('beams', []), node.get('spheres', [])
    if not isinstance(beams, list) or not isinstance(spheres, list) or not (beams or spheres):
        raise ToolError("BAD_ARGS", "beams node needs 'beams' [[a,b,r(,r2)],...] and/or 'spheres' [[c,r],...]")
    if len(beams) + len(spheres) > 100_000:
        raise ToolError("RESOURCE_LIMIT", "more than 100k lattice elements")
    out_b, out_s = [], []
    for i, bm in enumerate(beams):
        if not isinstance(bm, list) or len(bm) not in (3, 4):
            raise ToolError('BAD_ARGS', f'beam {i} must be [[x,y,z],[x,y,z],r] or [...,r,r2]')
        a, b = (_vec({}, 'endpoint', default=v) for v in bm[:2])
        r, r2 = (_num({}, 'radius', default=v) for v in (bm[2], bm[-1]))
        if a == b:
            raise ToolError('BAD_ARGS', 'beam endpoints coincide')
        out_b.append((a, b, r, r2))
    for i, sp in enumerate(spheres):
        if not isinstance(sp, list) or len(sp) != 2:
            raise ToolError('BAD_ARGS', f'sphere {i} must be [[x,y,z],r]')
        out_s.append((_vec({}, 'center', default=sp[0]), _num({}, 'radius', default=sp[1])))
    return out_b, out_s


def _mesh_leaf(node, cache):
    """Load a 'mesh' leaf -> (trimesh, vertices in PicoGK mm / +Z up)."""
    path = os.path.realpath(path_value(node.get('path'), 'mesh node path'))
    if path not in cache:
        if not os.path.isfile(path):
            raise ToolError('INPUT_NOT_FOUND', f'mesh not found: {path}')
        t = meshio.welded(meshio.load_mesh(path))
        _require_closed(t, path)
        cache[path] = t
    t = cache[path]
    units = node.get("units", "m")
    scale = {"m": 1000.0, "cm": 10.0, "mm": 1.0, "in": 25.4}.get(units)
    if scale is None:
        raise ToolError("BAD_ARGS", "mesh units must be m|cm|mm|in")
    v = np.asarray(t.vertices) * scale
    if node.get("up", "y") == "y":
        v = v @ Y_TO_Z.T
    return t, v + np.asarray(_vec(node, "translate", default=[0, 0, 0]))


def _leaf_bbox(node, cache):
    op = node["op"]
    if op == "sphere":
        c, r = np.asarray(_vec(node, "center", default=[0, 0, 0])), _num(node, "r")
        return c - r, c + r
    if op == "capsule":
        a, b, r = np.asarray(_vec(node, "a")), np.asarray(_vec(node, "b")), _num(node, "r")
        if node.get("r2") is not None:
            r = max(r, _num(node, "r2"))
        return np.minimum(a, b) - r, np.maximum(a, b) + r
    if op == "box":
        c, s = np.asarray(_vec(node, "center", default=[0, 0, 0])), np.asarray(_vec(node, "size"))
        if min(s) <= 0:
            raise ToolError("BAD_ARGS", "box size must be > 0")
        return c - s / 2, c + s / 2
    if op in ("cylinder", "cone", "pipe"):
        a, b = np.asarray(_vec(node, "a")), np.asarray(_vec(node, "b"))
        if op == "cylinder":
            r = _num(node, "r")
        elif op == "cone":
            r = max(_num(node, "r1"), _num(node, "r2", positive=False))
        else:
            r = _num(node, "r_out")
        return np.minimum(a, b) - r, np.maximum(a, b) + r
    if op == "torus":
        c = np.asarray(_vec(node, "center", default=[0, 0, 0]))
        r = _num(node, "R") + _num(node, "r")
        return c - r, c + r
    if op == "beams":
        beams, spheres = _lattice_elements(node)
        lo, hi = [], []
        for a, b, r, r2 in beams:
            a, b, r = np.asarray(a), np.asarray(b), max(r, r2)
            lo.append(np.minimum(a, b) - r)
            hi.append(np.maximum(a, b) + r)
        for c, r in spheres:
            c = np.asarray(c)
            lo.append(c - r)
            hi.append(c + r)
        return np.min(lo, axis=0), np.max(hi, axis=0)
    if op == "mesh":
        _, v = _mesh_leaf(node, cache)
        return v.min(axis=0), v.max(axis=0)
    raise ToolError("BAD_ARGS", f"unknown voxel op '{op}'", hint=f"ops: {OPS_LEAF + OPS_TREE}")


def _declared_bbox(node, depth=0, cache=None):
    """Conservative (min, max) in mm that a tree node can occupy, from its declared parameters only.

    gen.voxel budgets on this BEFORE building: every operand of a boolean is materialised in voxels,
    so a 20000^3-voxel request takes the whole machine down long before the post-build bbox is known.
    """
    if not isinstance(node, dict) or "op" not in node:
        raise ToolError("BAD_ARGS", f"voxel node must be an object with 'op', got {str(node)[:80]}",
                        hint=f"ops: {OPS_LEAF + OPS_TREE}")
    if cache is None:
        cache = {}
        _preflight(node, 0.)
    if depth > 32:
        raise ToolError("RESOURCE_LIMIT", "voxel tree exceeds depth 32")
    op = node["op"]
    if op in OPS_LEAF:
        return _leaf_bbox(node, cache)
    if op in ("union", "subtract", "intersect"):
        ch = node.get("children")
        if not isinstance(ch, list) or len(ch) < (1 if op == "union" else 2):
            raise ToolError("BAD_ARGS", f"'{op}' needs 'children' with >= {1 if op == 'union' else 2} nodes")
        boxes = [_declared_bbox(c, depth + 1, cache) for c in ch]
        return np.min([b[0] for b in boxes], axis=0), np.max([b[1] for b in boxes], axis=0)
    if "child" not in node:
        raise ToolError("BAD_ARGS", f"'{op}' needs 'child'")
    lo, hi = _declared_bbox(node["child"], depth + 1, cache)
    if op == "offset":
        d = abs(_num(node, "d", positive=False))
    elif op == "shell":
        d = _num(node, "t")
    elif op == "smooth":
        if node.get("mode", "both") not in ("both", "fillet", "round"):
            raise ToolError("BAD_ARGS", "smooth mode must be both|fillet|round")
        d = _num(node, "r")
    elif op == "infill":
        return lo, hi  # lattice and skin both stay inside the child
    else:
        raise ToolError("BAD_ARGS", f"unknown voxel op '{op}'", hint=f"ops: {OPS_LEAF + OPS_TREE}")
    return lo - d, hi + d


class _Builder:
    def __init__(self, pk, cache):
        self.pk, self.cache = pk, cache
        import picopie.shapes as S

        self.S = S
        self.count = 0

    def build(self, node, depth=0):
        if not isinstance(node, dict) or "op" not in node:
            raise ToolError("BAD_ARGS", f"voxel node must be an object with 'op', got {str(node)[:80]}",
                            hint=f"ops: {OPS_LEAF + OPS_TREE}")
        self.count += 1
        if self.count > MAX_NODES or depth > 32:
            raise ToolError("RESOURCE_LIMIT", f"voxel tree exceeds {MAX_NODES} nodes or depth 32")
        op = node["op"]
        fn = getattr(self, "op_" + op, None)
        if fn is None:
            raise ToolError("BAD_ARGS", f"unknown voxel op '{op}'", hint=f"ops: {OPS_LEAF + OPS_TREE}")
        return fn(node, depth)

    def _child(self, node, depth):
        if "child" not in node:
            raise ToolError("BAD_ARGS", f"'{node['op']}' needs 'child'")
        return self.build(node["child"], depth + 1)

    def _children(self, node, depth, minimum):
        ch = node.get("children")
        if not isinstance(ch, list) or len(ch) < minimum:
            raise ToolError("BAD_ARGS", f"'{node['op']}' needs 'children' with >= {minimum} nodes")
        return (self.build(c, depth + 1) for c in ch)

    # leaves (mm, Z-up)
    def op_sphere(self, n, d):
        return self.pk.Voxels.sphere(center=tuple(_vec(n, "center", default=[0, 0, 0])), radius=_num(n, "r"))

    def op_capsule(self, n, d):
        r2 = n.get("r2")
        return self.pk.Voxels.capsule(tuple(_vec(n, "a")), tuple(_vec(n, "b")), _num(n, "r"), None if r2 is None else _num(n, "r2"))

    def op_box(self, n, d):
        c = _vec(n, "center", default=[0, 0, 0])
        sx, sy, sz = _vec(n, "size")
        if min(sx, sy, sz) <= 0:
            raise ToolError("BAD_ARGS", "box size must be > 0")
        # ShapeKernel Box: frame at base center, length along local Z, width along X, depth along Y
        return self.S.Box(self.S.LocalFrame((c[0], c[1], c[2] - sz / 2)), length=sz, width=sx, depth=sy).to_voxels()

    def op_cylinder(self, n, d):
        fr, length = _axis_frame(self.S, _vec(n, "a"), _vec(n, "b"))
        return self.S.Cylinder(fr, length=length, radius=_num(n, "r")).to_voxels()

    def op_cone(self, n, d):
        fr, length = _axis_frame(self.S, _vec(n, "a"), _vec(n, "b"))
        r1, r2 = _num(n, "r1"), _num(n, "r2", positive=False)
        if r2 < 0:
            raise ToolError("BAD_ARGS", "cone r2 must be >= 0")
        return self.S.Cone(fr, length, r1, max(r2, 1e-4)).to_voxels()

    def op_pipe(self, n, d):
        fr, length = _axis_frame(self.S, _vec(n, "a"), _vec(n, "b"))
        ri, ro = _num(n, "r_in"), _num(n, "r_out")
        if ri >= ro:
            raise ToolError("BAD_ARGS", "pipe needs r_in < r_out")
        return self.S.Pipe(fr, length=length, inner_radius=ri, outer_radius=ro).to_voxels()

    def op_torus(self, n, d):
        c = _vec(n, "center", default=[0, 0, 0])
        ax = np.asarray(_vec(n, "axis", default=[0, 0, 1]))
        if np.linalg.norm(ax) == 0:
            raise ToolError("BAD_ARGS", "torus axis must be non-zero")
        fr = self.S.LocalFrame(tuple(c), local_z=tuple(ax / np.linalg.norm(ax)))
        return self.S.Ring(fr, ring_radius=_num(n, "R"), radius=_num(n, "r")).to_voxels()

    def op_beams(self, n, d):
        L = self.pk.Lattice()
        beams, spheres = _lattice_elements(n)
        for a, b, r, r2 in beams:
            L.add_beam(tuple(a), tuple(b), r, r2)
        for c, r in spheres:
            L.add_sphere(tuple(c), r)
        return self.pk.Voxels.from_lattice(L)

    def op_mesh(self, n, d):
        t, v = _mesh_leaf(n, self.cache)
        faces = t.faces if t.volume > 0 else t.faces[:, ::-1]
        mesh = self.pk.Mesh.from_arrays(np.asarray(v, np.float32), np.ascontiguousarray(faces, np.int32))
        return self.pk.Voxels.from_mesh(mesh)

    # tree ops
    def op_union(self, n, d):
        ch = self._children(n, d, 1)
        r = next(ch)
        for c in ch:
            r.bool_add_(c)
        return r

    def op_subtract(self, n, d):
        ch = self._children(n, d, 2)
        r = next(ch)
        for c in ch:
            r.bool_subtract_(c)
        return r

    def op_intersect(self, n, d):
        ch = self._children(n, d, 2)
        r = next(ch)
        for c in ch:
            r.bool_intersect_(c)
        return r

    def op_offset(self, n, d):
        return self._child(n, d).offset_(_num(n, "d", positive=False))

    def op_shell(self, n, d):
        return self._child(n, d).shell_(_num(n, "t"))

    def op_smooth(self, n, d):
        v, r = self._child(n, d), _num(n, "r")
        mode = n.get("mode", "both")
        if mode == "both":
            return v.triple_offset_(r)
        if mode == "fillet":  # closing: rounds concave edges/corners
            return v.offset_(r).offset_(-r)
        if mode == "round":  # opening: rounds convex edges, removes features thinner than 2r
            return v.offset_(-r).offset_(r)
        raise ToolError("BAD_ARGS", "smooth mode must be both|fillet|round")

    def op_infill(self, n, d):
        v = self._child(n, d)
        cell, wall, skin = _num(n, "cell", 8.0), _num(n, "wall", 0.8), _num(n, "skin", 1.2, positive=False)
        if wall >= cell / 2:
            raise ToolError("BAD_ARGS", "infill wall must be < cell/2")
        G = self.S.ImplicitGyroid
        gyroid = G(unit_size=cell, thickness_ratio=G.thickness_ratio_for(wall, cell))
        core = v.offset(-skin) if skin > 0 else v.copy()
        lattice = gyroid.intersect(core)
        if skin <= 0:
            return lattice
        return v.shell_(skin).bool_add_(lattice)


def _finish(t_zup_mm, out, out_units, color, metallic, roughness, voxel_mm, warnings, extra=None):
    from . import shapes

    t = t_zup_mm
    if out_units == "m":
        t = t.__class__((np.asarray(t.vertices) @ Y_TO_Z) * 0.001, t.faces, process=False)  # Z-up mm -> Y-up m
    shapes.material(t, color, metallic, roughness)
    st = meshio.stats(t)
    st.update({"engine": "picogk", "picopie_version": getattr(_pk(), "__version__", None),
               "voxel_mm": voxel_mm, "out_units": out_units, "axes": "+Y up" if out_units == "m" else "+Z up"})
    if extra:
        st.update(extra)
    if not st.get('watertight') or not st.get('winding_consistent'):
        raise ToolError("PROCESSING_FAILED", "voxel result is not watertight after cleanup", details=st)
    return {"outputs": meshio.save(t, out), "stats": st, "warnings": warnings}


MAT = [P("color", "str", "#b4b4b4"), P("metallic", "float", 0.0, min=0, max=1), P("roughness", "float", 0.6, min=0, max=1)]


@tool("gen.voxel", level="usable",
      summary="Implicit/voxel modeling with LEAP 71 PicoGK (OpenVDB): JSON tree of sphere/capsule/box/cylinder/cone/pipe/torus/beams(lattice)/mesh leaves "
              "combined by union/subtract/intersect/offset/shell/smooth(fillet|round|both)/infill(gyroid TPMS). Always watertight. "
              "Use for lattices, gyroid infill, organic fillets/blends, thick-walled housings, additive-manufacturing parts.",
      requires=["picopie"],
      limits=["Authoring units are mm, +Z up. Output: out_units=m -> meters +Y up (toolkit convention); out_units=mm -> mm +Z up (slicers/CAD).",
              "Resolution = voxel_mm: features thinner than ~2 voxels vanish; edges are never perfectly sharp (use gen.forma for crisp CAD edges).",
              f"Longest axis capped at {MAX_CELLS_PER_AXIS} voxels; smooth/offset cost grows with r/voxel_mm (r=2mm @0.4mm on a 40mm part ~7s).",
              "Raw voxel meshes are dense; result is decimated to target_faces (topology-preserving).",
              "No transforms on primitives: give absolute positions. 'mesh' leaves must be closed (post.watertight first).",
              "Binding is community-maintained (PicoPie, not LEAP 71); single-material output."],
      params=[P("tree", "json", required=True, container="object", help='e.g. {"op":"infill","cell":6,"wall":0.8,"skin":1.2,"child":{"op":"sphere","r":20}}'),
              P("out", "path_out", required=True),
              P("voxel_mm", "float", 0.4, min=0.02, max=20, help="voxel edge length in mm"),
              P("target_faces", "int", 150000, min=0, help="decimate result to this many faces (0 = keep raw)"),
              P("out_units", "str", "m", choices=["m", "mm"]),
              *MAT])
@_serialized
def gen_voxel(tree, out, voxel_mm, target_faces, out_units, color, metallic, roughness):
    _preflight(tree, voxel_mm)
    cache = {}
    lo, hi = _declared_bbox(tree, cache=cache)
    _budget(float(np.max(hi - lo)), voxel_mm, "declared model bbox")
    pk = _session(voxel_mm)
    b = _Builder(pk, cache)
    try:
        vox = b.build(tree)
    except pk.PicoPieError as e:
        raise ToolError("PROCESSING_FAILED", f"PicoGK error: {e}")
    if vox.is_empty():
        raise ToolError("PROCESSING_FAILED", "voxel result is empty", hint="check boolean operands overlap and offsets/shells are thinner than the part")
    bbox = vox.calculate_properties()[1]
    _budget(float(max(bbox.size)), voxel_mm)
    w: list[str] = []
    t, raw = _mesh_out(vox, target_faces, w)
    extra = {"nodes": b.count, "raw_faces": int(raw), "volume_mm3": round(float(t.volume), 3),
             "bbox_mm": [list(map(float, bbox.min)), list(map(float, bbox.max))]}
    return _finish(t, out, out_units, color, metallic, roughness, voxel_mm, w, extra)


def _canon(mesh, resolution: int):
    """Scale a toolkit mesh so its longest extent spans `resolution` voxels of size 1 (unit-agnostic)."""
    ext = float(mesh.extents.max())
    if ext <= 0:
        raise ToolError("INPUT_INVALID", "mesh has zero extent")
    s = resolution / ext
    return s, mesh.bounds.mean(axis=0)


def _res_hint(extent: float, thickness: float) -> str:
    need = math.ceil(2 * extent / thickness)
    if need <= MAX_CELLS_PER_AXIS:
        return f"raise resolution to >= {need}"
    return (f"needs resolution {need} > cap {MAX_CELLS_PER_AXIS}: at the cap the minimum is "
            f"{2 * extent / MAX_CELLS_PER_AXIS:.4g} input units; thicken more or split the part")


def _from_canon(t, s, center):
    return t.__class__(np.asarray(t.vertices) / s + center, t.faces, process=False)


IN = P("input", "path_in", required=True)
OUT = P("out", "path_out", required=True)
RES = P("resolution", "int", 300, min=32, max=MAX_CELLS_PER_AXIS,
        help="voxels along the longest axis. Cost ~ resolution^2 (surface): 300 ~ 5-15 s, 600 ~ 4x that")
TF = P("target_faces", "int", 100000, min=0, help="decimate result (0 = keep raw)")


def _load_closed(input, resolution, pk_warn: list):
    from .post import capture_visual

    mesh = meshio.load_mesh(input)
    snap = capture_visual(mesh)
    pk_warn += list(snap[2])
    s, c = _canon(mesh, resolution)
    pk = _session(1.0)
    t = mesh.__class__((np.asarray(mesh.vertices) - c) * s, mesh.faces, process=True)
    return mesh, snap, s, c, pk, t


def _save_post(r, snap, out, mesh, s, warnings, extra):
    from .post import restore_visual

    restore_visual(r, snap)
    st = meshio.stats(r)
    st.update({"engine": "picogk", "voxel_size": round(1.0 / s, 8), "input_faces": int(len(mesh.faces)), **extra})
    if not st.get('watertight') or not st.get('winding_consistent'):
        raise ToolError("PROCESSING_FAILED", "result is not watertight", details=st)
    return {"outputs": meshio.save(r, out), "stats": st, "warnings": warnings}


@tool("post.voxel_remesh", level="usable",
      summary="Rebuild a CLOSED mesh as a clean uniform watertight solid via PicoGK (sparse OpenVDB, resolution up to 2500). Optional offset (grow/shrink) and smoothing in input units. "
              "Fixes self-intersections, inner shells, overlapping parts of a closed assembly (unions them). Units/axes preserved.",
      requires=["picopie"],
      limits=["Input must be closed with consistent winding: open meshes -> post.watertight (fill) or post.thicken.",
              "Detail below 1/resolution of the longest extent is lost; sharp edges soften by ~1 voxel.",
              "UVs/textures are dropped (color transferred to vertices)."],
      params=[IN, OUT, RES, TF,
              P("offset", "float", 0.0, help="grow (+) / shrink (-) surface, in input units"),
              P("smooth", "float", 0.0, min=0, help="fillet+round radius in input units (0 = none)")])
@_serialized
def voxel_remesh(input, out, resolution, target_faces, offset, smooth):
    w: list[str] = []
    mesh, snap, s, c, pk, t = _load_closed(input, resolution, w)
    _budget(resolution + 2 * abs(offset) * s, 1.0)
    vox = pk.Voxels.from_mesh(_tm_to_pk(t, pk, "input"))
    if offset:
        vox.offset_(offset * s)
    if smooth:
        vox.triple_offset_(smooth * s)
    r, _ = _mesh_out(vox, target_faces, w)
    return _save_post(_from_canon(r, s, c), snap, out, mesh, s, w, {"offset": offset, "smooth": smooth})


@tool("post.thicken", level="usable",
      summary="Turn an OPEN surface (plane, cloth, single-sided scan, photogrammetry shell) into a closed printable solid of given wall thickness via PicoGK mesh_shell.",
      requires=["picopie"],
      limits=["Thickness is centered on the surface (t/2 each side); edges become rounded.",
              "Also works on closed meshes (yields a hollow double wall), but post.hollow is the right tool for that.",
              "thickness must be >= ~2 voxels (longest extent / resolution)."],
      params=[IN, OUT, P("thickness", "float", required=True, min=1e-9, help="wall thickness in input units"), RES, TF])
@_serialized
def thicken(input, out, thickness, resolution, target_faces):
    w: list[str] = []
    mesh = meshio.load_mesh(input)
    from .post import capture_visual

    snap = capture_visual(mesh)
    w += list(snap[2])
    s, c = _canon(mesh, resolution)
    if thickness * s < 2:
        raise ToolError("BAD_ARGS", f"thickness {thickness} is only {thickness * s:.2f} voxels at resolution {resolution}",
                        hint=_res_hint(mesh.extents.max(), thickness))
    _budget(resolution + thickness * s, 1.0)
    pk = _session(1.0)
    v = (np.asarray(mesh.vertices) - c) * s
    pm = pk.Mesh.from_arrays(v.astype(np.float32), np.asarray(mesh.faces, np.int32))
    vox = pk.Voxels.mesh_shell(pm, thickness * s / 2)
    r, _ = _mesh_out(vox, target_faces, w)
    return _save_post(_from_canon(r, s, c), snap, out, mesh, s, w, {"thickness": thickness})


@tool("post.hollow", level="usable",
      summary="Hollow a CLOSED mesh to a wall thickness for printing/casting, optionally filling the cavity with a gyroid TPMS lattice (PicoGK). Reports mass saving.",
      requires=["picopie"],
      limits=["No drain/escape holes are cut: subtract them with gen.csg/gen.voxel if printing resin/SLS.",
              "Wall and gyroid sizes are in input units; walls thinner than ~2 voxels are rejected.",
              "Gyroid is single-scale and uniform (no stress-driven grading)."],
      params=[IN, OUT, P("wall", "float", required=True, min=1e-9, help="outer wall thickness, input units"),
              P("infill", "str", "none", choices=["none", "gyroid"]),
              P("cell", "float", None, min=1e-9, help="gyroid cell size, input units (default: 8 x wall)"),
              P("cell_wall", "float", None, min=1e-9, help="gyroid sheet thickness, input units (default: 0.6 x wall)"),
              RES, TF])
@_serialized
def hollow(input, out, wall, infill, cell, cell_wall, resolution, target_faces):
    w: list[str] = []
    mesh, snap, s, c, pk, t = _load_closed(input, resolution, w)
    if infill == 'gyroid':
        cell, cell_wall = cell or 8 * wall, cell_wall or .6 * wall
        if cell * s < 4 or cell_wall * s < 1 or cell_wall >= cell / 2:
            raise ToolError('BAD_ARGS', 'insufficient gyroid resolution or wall >= half a cell')
    if wall * s < 2:
        raise ToolError("BAD_ARGS", f"wall {wall} is only {wall * s:.2f} voxels", hint=_res_hint(mesh.extents.max(), wall))
    _budget(resolution, 1.0)
    solid = pk.Voxels.from_mesh(_tm_to_pk(t, pk, "input"))
    core = solid.offset(-wall * s)
    if core.is_empty():
        raise ToolError("BAD_ARGS", f"wall {wall} >= half the part thickness: nothing left to hollow", hint="use a thinner wall")
    shell = solid.copy().bool_subtract_(core)
    extra = {"wall": wall, "infill": infill}
    if infill == "gyroid":
        import picopie.shapes as S

        if cell_wall * s < 1.5:
            w.append(f"gyroid sheet ({cell_wall}) is only {cell_wall * s:.2f} voxels: may break up; raise resolution")
        g = S.ImplicitGyroid(unit_size=cell * s, thickness_ratio=S.ImplicitGyroid.thickness_ratio_for(cell_wall * s, cell * s))
        shell.bool_add_(g.intersect(core.offset(wall * s * 0.25)))  # overlap into the wall so lattice fuses
        extra.update({"cell": cell, "cell_wall": cell_wall})
    r, _ = _mesh_out(shell, target_faces, w)
    r, n_islands = _drop_islands(r)
    if n_islands:
        w.append(f"removed {n_islands} lattice fragment(s) floating loose in the cavity")
        extra["islands_removed"] = n_islands
    r = _from_canon(r, s, c)
    solid_vol = abs(float(mesh.volume)) if mesh.is_volume else None
    if solid_vol:
        extra["volume_ratio"] = round(float(r.volume) / solid_vol, 4)
    return _save_post(r, snap, out, mesh, s, w, extra)
