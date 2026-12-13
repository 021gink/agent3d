"""Deterministic geometry kernel built on manifold3d (exact, watertight booleans).

Coordinate convention: +Y up, meters. manifold3d extrudes along +Z, so profiles are built in
XY and rotated so that the extrusion axis becomes +Y via Z_TO_Y.
"""
from __future__ import annotations

import math

import numpy as np

from .core import P, ToolError, coerce, linear_rgba, path_value

MAX_NODES = 2000
MAX_SEGMENTS = 256


def _m3():
    import manifold3d

    return manifold3d


def Z_TO_Y(man):
    return man.rotate((-90.0, 0.0, 0.0))


def seg(n) -> int:
    return coerce(P('segments', 'int', required=True, min=3, max=MAX_SEGMENTS), n)


def _vec3(v, name, default=None, positive=False):
    if v is None:
        v = default
    if isinstance(v, dict):
        if not v or set(v) - set('xyz'):
            raise ToolError('BAD_ARGS', f'{name}: use x, y, z components')
        fallback = default if isinstance(default, (list, tuple)) else [default] * 3
        v = [v.get(axis, fallback[i]) for i, axis in enumerate('xyz')]
    elif isinstance(v, (int, float)):
        v = [v] * 3
    elif isinstance(v, np.ndarray):
        v = v.tolist()
    v = coerce(P(name, 'floats', required=True, length=3), v)
    if positive and min(v) <= 0:
        raise ToolError("BAD_ARGS", f"{name} must be > 0, got {v}")
    return v


def _pos(v, name):
    v = coerce(P(name, 'float', required=True), v)
    if v <= 0:
        raise ToolError("BAD_ARGS", f"{name} must be > 0, got {v}")
    return v


# --------------------------------------------------------------------------- transforms

def transform_matrix(t: dict | None) -> np.ndarray:
    """{"translate":[x,y,z], "rotate":[rx,ry,rz] (deg, applied X then Y then Z), "scale": s|[sx,sy,sz]} -> 4x4.
    Order: scale, then rotate, then translate."""
    M = np.eye(4)
    if t is None:
        return M
    if not isinstance(t, dict):
        raise ToolError('BAD_ARGS', 'transform must be an object')
    unknown = set(t) - {"translate", "rotate", "scale"}
    if unknown:
        raise ToolError("BAD_ARGS", f"unknown transform keys {sorted(unknown)}", hint="use translate/rotate/scale")
    s = _vec3(t.get("scale"), "scale", 1.0, positive=True)
    r = _vec3(t.get("rotate"), "rotate", 0.0)
    tr = _vec3(t.get("translate"), "translate", 0.0)
    rx, ry, rz = (math.radians(a) for a in r)
    Rx = np.array([[1, 0, 0], [0, math.cos(rx), -math.sin(rx)], [0, math.sin(rx), math.cos(rx)]])
    Ry = np.array([[math.cos(ry), 0, math.sin(ry)], [0, 1, 0], [-math.sin(ry), 0, math.cos(ry)]])
    Rz = np.array([[math.cos(rz), -math.sin(rz), 0], [math.sin(rz), math.cos(rz), 0], [0, 0, 1]])
    M[:3, :3] = Rz @ Ry @ Rx @ np.diag(s)
    M[:3, 3] = tr
    return M


def transform_bounds(bounds, matrix):
    low, high = bounds
    center = matrix[:3, :3] @ ((low + high) * 0.5) + matrix[:3, 3]
    half = np.abs(matrix[:3, :3]) @ ((high - low) * 0.5)
    return center - half, center + half


def apply_tf(man, t: dict | None):
    if not t:
        return man
    M = transform_matrix(t)
    return man.transform(M[:3, :])


def align_z_to(d: np.ndarray) -> np.ndarray:
    """Rotation matrix mapping +Z onto unit vector d."""
    z = np.array([0.0, 0.0, 1.0])
    d = np.asarray(d, dtype=float)
    if d.shape != (3,) or not np.isfinite(d).all() or not d.any():
        raise ToolError('BAD_ARGS', 'expected a non-zero finite direction')
    d = d / math.hypot(*d)
    v = np.cross(z, d)
    c = float(d[2])
    s = math.hypot(d[0], d[1])
    if not s:
        return np.eye(3) if c > 0 else np.diag([1.0, -1.0, -1.0])
    if c < -0.99:
        # 1 + cos(theta) rounds to zero near pi; form the quaternion from the other half-angle.
        from scipy.spatial.transform import Rotation
        half_sin = math.sqrt((1 - c) / 2)
        return Rotation.from_quat([*(v / s * half_sin), s / (2 * half_sin)]).as_matrix()
    vx = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + vx + vx @ vx * (1.0 / (1.0 + c))


# --------------------------------------------------------------------------- primitives

PRIMITIVES = ["box", "rounded_box", "chamfer_box", "sphere", "ellipsoid", "cylinder", "cone", "capsule", "torus", "tube", "wedge", "prism"]
PRIMITIVE_KEYS = {"size", "radius", "height", "inner_radius", "bevel", "segments", "sides"}


def primitive(shape: str, size=None, radius=None, height=None, inner_radius=None, bevel=0.0, segments=48, sides=6, **extra):
    """All primitives are centered at origin, Y-up, watertight."""
    if extra:
        # Silently ignoring unknown keys turns a typo like "radiuss" into a default-sized part.
        raise ToolError("BAD_ARGS", f"unknown primitive params {sorted(extra)} for '{shape}'",
                        hint=f"valid: {sorted(PRIMITIVE_KEYS)}")
    m3 = _m3()
    M = m3.Manifold
    n = seg(segments)
    sides = coerce(P('sides', 'int', required=True, min=3, max=64), sides)
    bevel = coerce(P('bevel', 'float', required=True, min=0), bevel)
    if inner_radius is not None:
        inner_radius = _pos(inner_radius, 'inner_radius')
    size = _vec3(size, "size", 1.0, positive=True)
    sx, sy, sz = size
    if shape == "box":
        return M.cube((sx, sy, sz), True)
    if shape in ("rounded_box", "chamfer_box"):
        b = float(bevel)
        if b <= 0:
            return M.cube((sx, sy, sz), True)
        if b * 2 >= min(size):
            raise ToolError("BAD_ARGS", f"bevel {b} too large for size {size}", hint="bevel must be < min(size)/2")
        if shape == "chamfer_box":
            parts = [M.cube((sx, sy - 2 * b, sz - 2 * b), True), M.cube((sx - 2 * b, sy, sz - 2 * b), True),
                     M.cube((sx - 2 * b, sy - 2 * b, sz), True)]
            return M.batch_hull(parts)
        sph = []
        for dx in (-1, 1):
            for dy in (-1, 1):
                for dz in (-1, 1):
                    sph.append(M.sphere(b, max(8, n // 2)).translate((dx * (sx / 2 - b), dy * (sy / 2 - b), dz * (sz / 2 - b))))
        return M.batch_hull(sph)
    if shape == "sphere":
        r = _pos(radius if radius is not None else sx / 2, "radius")
        return M.sphere(r, n)
    if shape == "ellipsoid":
        return M.sphere(1.0, n).scale((sx / 2, sy / 2, sz / 2))
    if shape in ("cylinder", "cone", "tube", "prism"):
        h = _pos(height if height is not None else sy, "height")
        r = _pos(radius if radius is not None else sx / 2, "radius")
        if shape == "cylinder":
            return Z_TO_Y(M.cylinder(h, r, r, n, True))
        if shape == "prism":
            k = int(sides)
            if not 3 <= k <= 64:
                raise ToolError("BAD_ARGS", "sides must be in [3, 64]")
            return Z_TO_Y(M.cylinder(h, r, r, k, True))
        if shape == "cone":
            return Z_TO_Y(M.cylinder(h, r, 0.0, n, True))
        ri = float(inner_radius if inner_radius is not None else r * 0.7)
        if not 0 < ri < r:
            raise ToolError("BAD_ARGS", f"inner_radius must be in (0, radius={r}), got {ri}")
        return Z_TO_Y(M.cylinder(h, r, r, n, True) - M.cylinder(h * 1.01, ri, ri, n, True))
    if shape == "capsule":
        h = _pos(height if height is not None else sy, "height")
        r = _pos(radius if radius is not None else sx / 2, "radius")
        if h <= 2 * r:
            return M.sphere(r, n)
        half = h / 2 - r
        return M.batch_hull([M.sphere(r, n).translate((0, half, 0)), M.sphere(r, n).translate((0, -half, 0))])
    if shape == "torus":
        R = _pos(radius if radius is not None else sx / 2 * 0.75, "radius")
        r = float(inner_radius if inner_radius is not None else R * 0.33)
        if not 0 < r < R:
            raise ToolError("BAD_ARGS", "torus inner_radius (tube radius) must be in (0, radius)")
        cs = m3.CrossSection.circle(r, max(8, n // 2)).translate((R, 0))
        return Z_TO_Y(cs.revolve(n))
    if shape == "wedge":
        pts = np.array([[-sx / 2, -sy / 2], [sx / 2, -sy / 2], [-sx / 2, sy / 2]])
        man = m3.CrossSection([pts]).extrude(sz).translate((0, 0, -sz / 2))
        return man
    raise ToolError("BAD_ARGS", f"unknown primitive '{shape}'", hint=f"one of {PRIMITIVES}")


# --------------------------------------------------------------------------- 2D profiles / extrusion

def polygon_cs(outer, holes=None):
    m3 = _m3()
    from shapely.geometry import Polygon
    if holes is not None and not isinstance(holes, (list, tuple)):
        raise ToolError('BAD_ARGS', 'holes must be an array of rings')
    rings, total = [], 0
    for ring in [outer, *(holes or [])]:
        try:
            points = np.asarray(ring, dtype=np.float64)
        except (TypeError, ValueError, OverflowError) as e:
            raise ToolError('BAD_ARGS', 'each ring must contain [x,y] pairs') from e
        if points.ndim != 2 or points.shape[1] != 2 or len(points) < 3 or not np.isfinite(points).all():
            raise ToolError('BAD_ARGS', 'each ring needs >= 3 finite [x,y] pairs')
        total += len(points)
        if total > 20000:
            raise ToolError('RESOURCE_LIMIT', 'profile exceeds 20000 points including holes')
        rings.append(points)
    outer, *holes = rings
    poly = Polygon(outer, holes)
    if not poly.is_valid or poly.area <= 0 or not poly.boundary.is_simple:
        raise ToolError('BAD_ARGS', 'invalid or intersecting polygon rings; holes must be inside the outline')

    def area(p):
        return 0.5 * float(np.sum(p[:, 0] * np.roll(p[:, 1], -1) - np.roll(p[:, 0], -1) * p[:, 1]))

    if area(outer) < 0:
        outer = outer[::-1]
    contours = [outer]
    for h in holes:
        contours.append(h[::-1] if area(h) > 0 else h)
    cs = m3.CrossSection(contours, m3.FillRule.Positive)
    if cs.is_empty() or cs.area() <= 0:
        raise ToolError("INPUT_INVALID", "polygon has zero area (self-intersecting or degenerate?)")
    return cs


def extrude_cs(cs, height: float, edge: str = "none", edge_size: float = 0.0, twist=0.0, scale_top=1.0, segments=12, axis="y"):
    """Extrude a CrossSection along +Y (axis='y', base at y=0) or along Z centered on z=0 (axis='z', profile stays in XY).
    edge='round' | 'chamfer' uses a Minkowski sum, so concave profiles get true rounded/chamfered edges."""
    m3 = _m3()
    M = m3.Manifold
    h = _pos(height, "height")
    if axis not in ('y', 'z') or edge not in ('none', 'round', 'chamfer'):
        raise ToolError('BAD_ARGS', 'invalid extrusion axis or edge style')
    twist = coerce(P('twist', 'float', required=True), twist)
    scale_top = coerce(P('scale_top', 'float', required=True, min=0), scale_top)
    edge_size = coerce(P('edge_size', 'float', required=True, min=0), edge_size)
    orient = Z_TO_Y if axis == "y" else (lambda m: m.translate((0, 0, -h / 2)))
    if edge == "none":
        st = (float(scale_top), float(scale_top))
        div = 16 if twist else 0
        return orient(cs.extrude(h, div, float(twist), st))
    e = float(edge_size)
    if e <= 0:
        raise ToolError("BAD_ARGS", f"edge='{edge}' needs edge_size > 0", hint="pass edge_size, or edge='none' for sharp edges")
    if e * 2 >= h:
        raise ToolError("BAD_ARGS", f"edge_size {e} too large for height {h}")
    inner = cs.offset(-e, m3.JoinType.Miter if edge == "chamfer" else m3.JoinType.Round)
    if inner.is_empty() or inner.area() <= 0:
        raise ToolError("BAD_ARGS", f"edge_size {e} erases the profile", hint="use a smaller edge_size")
    if inner.num_vert() > 4000:
        raise ToolError("RESOURCE_LIMIT", "profile too detailed for rounded edges (>4000 verts)", hint="use edge='none' or simplify")
    core = inner.extrude(h - 2 * e).translate((0, 0, e))
    if edge == "round":
        tool_shape = M.sphere(e, seg(segments))
    elif edge == "chamfer":
        pts = np.array([[e, 0, 0], [-e, 0, 0], [0, e, 0], [0, -e, 0], [0, 0, e], [0, 0, -e]], dtype=np.float64)
        tool_shape = M.hull_points(pts)
    else:
        raise ToolError("BAD_ARGS", f"edge must be none|round|chamfer, got {edge!r}")
    return orient(core.minkowski_sum(tool_shape))


# --------------------------------------------------------------------------- CSG tree

def build_node(node, depth=0, counter=None, base_dir="."):
    """Evaluate a CSG JSON node into a Manifold.

    node := {"prim": <primitive>, ...primitive params, "transform": {...}}
          | {"extrude": {"polygon": [[x,y],...], "holes": [...], "height": h, "edge": "none|round|chamfer", "edge_size": e}, "transform": {...}}
          | {"op": "union|difference|intersection|hull", "children": [node, ...], "transform": {...}}
          | {"mesh": "path/to/manifold.glb", "transform": {...}}
    """
    m3 = _m3()
    counter = counter if counter is not None else [0]
    counter[0] += 1
    if counter[0] > MAX_NODES:
        raise ToolError("RESOURCE_LIMIT", f"CSG tree has more than {MAX_NODES} nodes")
    if depth > 64:
        raise ToolError("RESOURCE_LIMIT", "CSG tree deeper than 64")
    if not isinstance(node, dict):
        raise ToolError("BAD_ARGS", f"CSG node must be an object, got {type(node).__name__}")
    tf = node.get("transform")
    if "prim" in node:
        params = {k: v for k, v in node.items() if k not in ("prim", "transform")}
        man = primitive(node["prim"], **params)
    elif "extrude" in node:
        e = node["extrude"]
        if not isinstance(e, dict):
            raise ToolError("BAD_ARGS", "CSG 'extrude' must be an object with polygon/height/...")
        cs = polygon_cs(e.get("polygon"), e.get("holes"))
        man = extrude_cs(cs, e.get("height", 1.0), e.get("edge", "none"), e.get("edge_size", 0.0),
                         e.get("twist", 0.0), e.get("scale_top", 1.0))
    elif "op" in node:
        op = node["op"]
        kids = node.get("children") or []
        if not isinstance(kids, list) or not kids:
            raise ToolError("BAD_ARGS", f"op '{op}' needs an array of children")
        ms = [build_node(k, depth + 1, counter, base_dir) for k in kids]
        if op == "union":
            man = m3.Manifold.batch_boolean(ms, m3.OpType.Add)
        elif op == "difference":
            man = ms[0] - m3.Manifold.batch_boolean(ms[1:], m3.OpType.Add) if len(ms) > 1 else ms[0]
        elif op == "intersection":
            man = m3.Manifold.batch_boolean(ms, m3.OpType.Intersect)
        elif op == "hull":
            man = m3.Manifold.batch_hull(ms)
        else:
            raise ToolError("BAD_ARGS", f"unknown op '{op}'", hint="union|difference|intersection|hull")
    elif "mesh" in node:
        import os

        from .meshio import load_mesh, to_manifold

        if not isinstance(node['mesh'], str) or not node['mesh'].strip():
            raise ToolError('BAD_ARGS', 'mesh must be a path')
        p = path_value(os.path.join(base_dir, os.path.expanduser(node['mesh'])), 'CSG mesh leaf')
        if not os.path.isfile(p):
            raise ToolError("INPUT_NOT_FOUND", f"CSG mesh not found: {p}")
        man = to_manifold(load_mesh(p))
    else:
        raise ToolError("BAD_ARGS", f"CSG node needs one of prim/extrude/op/mesh, got keys {sorted(node)}")
    return apply_tf(man, tf)


# --------------------------------------------------------------------------- mesh conversion + materials

def to_trimesh(man):
    import trimesh

    if man.is_empty():
        raise ToolError("PROCESSING_FAILED", "geometry is empty (boolean removed everything?)")
    mm = man.to_mesh()
    v = np.asarray(mm.vert_properties, dtype=np.float64)[:, :3]
    f = np.asarray(mm.tri_verts, dtype=np.int64)
    # process=False: manifold's indexing is already watertight; trimesh's merge would weld
    # distinct-but-coincident vertices and create non-manifold edges.
    return trimesh.Trimesh(vertices=v, faces=f, process=False)


def material(mesh, color=None, metallic=0.0, roughness=0.6, name="mat"):
    import trimesh

    rgba = linear_rgba(color)
    mat = trimesh.visual.material.PBRMaterial(
        name=name, baseColorFactor=rgba, alphaMode='BLEND' if rgba[3] < 1 else None,
        metallicFactor=float(metallic), roughnessFactor=float(roughness), doubleSided=False)
    mesh.visual = trimesh.visual.TextureVisuals(material=mat)
    return mesh


# --------------------------------------------------------------------------- organic-ish props (seeded)

def rock(radius=0.5, roughness=0.35, squash=0.7, detail=3, seed=0):
    import trimesh

    rng = np.random.default_rng(int(seed))
    detail = coerce(P('detail', 'int', required=True, min=1, max=5), detail)
    radius, squash = _pos(radius, 'radius'), _pos(squash, 'squash')
    roughness = coerce(P('roughness', 'float', required=True, min=0, max=1), roughness)
    m = trimesh.creation.icosphere(subdivisions=detail, radius=1.0)
    v = m.vertices.copy()
    k = rng.normal(size=(12, 3)) * np.array([1.5, 1.5, 1.5])
    ph = rng.uniform(0, 2 * np.pi, size=12)
    amp = rng.uniform(0.4, 1.0, size=12) / np.arange(1, 13) ** 0.7
    noise = (np.sin(v @ k.T + ph) * amp).sum(1)
    noise = noise / (np.abs(noise).max() + 1e-9)
    r = 1.0 + float(roughness) * 0.5 * noise
    v = v * r[:, None]
    # flatten facets a bit for a faceted stone look
    planes = rng.normal(size=(6, 3))
    planes /= np.linalg.norm(planes, axis=1, keepdims=True)
    for n in planes:
        d = v @ n
        cut = np.quantile(d, 0.9)
        v -= np.clip(d - cut, 0, None)[:, None] * n * 0.9
    v *= np.array([1.0, float(squash), 1.0]) * float(radius)
    out = trimesh.Trimesh(v, m.faces, process=True)
    out.fix_normals()
    return out


def lowpoly_tree(height=3.0, seed=0, trunk_color="#6b4a2b", leaf_color="#3f7a3a"):
    """Returns list of (mesh, color) parts. Not a single manifold (trunk and canopy overlap)."""
    import trimesh

    rng = np.random.default_rng(int(seed))
    h = _pos(height, "height")
    trunk_h = h * 0.35
    trunk = trimesh.creation.cylinder(radius=h * 0.045, height=trunk_h, sections=8)
    trunk.apply_transform(trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0]))
    trunk.apply_translation([0, trunk_h / 2, 0])
    parts = [(trunk, trunk_color)]
    layers = int(rng.integers(2, 4))
    y = trunk_h * 0.7
    for i in range(layers):
        lh = (h - trunk_h * 0.7) / layers * 1.4
        rr = h * (0.28 - 0.06 * i) * rng.uniform(0.9, 1.1)
        cone = trimesh.creation.cone(radius=rr, height=lh, sections=int(rng.integers(6, 9)))
        cone.apply_transform(trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0]))
        cone.apply_transform(trimesh.transformations.rotation_matrix(rng.uniform(0, 2 * np.pi), [0, 1, 0]))
        cone.apply_translation([0, y, 0])
        parts.append((cone, leaf_color))
        y += lh * 0.55
    return parts
