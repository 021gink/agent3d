"""qa.check: physical-plausibility and asset-readiness gate for generated assets.

Procedural/code-generated 3D fails mostly on physics, not on shape (3DCodeBench: detached parts, misaligned
structure). This tool turns those failure modes into machine-readable facts an agent can fix:

  floating       part clusters that touch neither the rest of the assembly nor the ground
  disconnected   the assembly splits into several contact clusters
  penetration    watertight parts overlapping by more than `max_penetration` of the smaller part
  stability      centre of mass outside the ground-contact support polygon -> it would tip over
  symmetry       mirror error about the x or z mid-plane (vehicles, furniture, characters)
  readiness      triangle budget, UVs, materials, non-manifold / degenerate geometry, expected real-world size
"""
from __future__ import annotations

import json
import os

import numpy as np

from .core import P, ToolError, tool, write_atomic
from . import meshio


def _parts(path, split_components, max_parts):
    import trimesh

    obj = meshio.load_any(path)
    scene = obj if isinstance(obj, trimesh.Scene) else trimesh.Scene({os.path.splitext(os.path.basename(path))[0]: obj})
    parts, templates = [], {}
    for node in scene.graph.nodes_geometry:
        T, gname = scene.graph[node]
        g = scene.geometry[gname]
        if not isinstance(g, trimesh.Trimesh) or len(g.faces) == 0:
            continue
        # UV/normal seams duplicate vertices: a textured mesh would look open and split into one piece per UV
        # island. Weld by position so the checks see geometry, not texture layout (g keeps UVs for readiness).
        if len(parts) >= max_parts:
            raise ToolError('RESOURCE_LIMIT', f'more than {max_parts} mesh instances')
        if gname not in templates:
            m = trimesh.Trimesh(g.vertices.copy(), g.faces.copy(), process=False)
            m.merge_vertices(merge_tex=True, merge_norm=True)
            templates[gname] = m
        m = templates[gname].copy()
        m.apply_transform(T)
        parts.append((str(node), m, g))
    if not parts:
        raise ToolError("INPUT_INVALID", "no triangle meshes in input")
    instances, triangles = len(parts), sum(len(g.faces) for _, _, g in parts)
    if split_components:
        out = []
        for name, m, g in parts:
            comps = m.split(only_watertight=False, repair=False)
            if len(out) + max(1, len(comps)) > max_parts:
                raise ToolError('RESOURCE_LIMIT', f'more than {max_parts} components')
            if len(comps) <= 1:
                out.append((name, m, g))
            else:
                comps = sorted(comps, key=lambda c: -c.area)
                out += [(f"{name}#{i}" if i else name, c, g) for i, c in enumerate(comps)]
        parts = out
    return parts, instances, triangles


class _DSU:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, a):
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b):
        self.p[self.find(a)] = self.find(b)


def _points(m, n, seed):
    import trimesh

    pts, _ = trimesh.sample.sample_surface(m, n, seed=seed)
    v = m.vertices
    if len(v) > 1500:
        v = v[np.random.default_rng(seed).choice(len(v), 1500, replace=False)]
    return np.vstack([pts, v])


MAX_SAMPLE_POINTS = 1_000_000


def _distances(surface, points):
    import trimesh

    # Limit candidate triangles per proximity query, especially for samples near a pole.
    batch = max(8, min(512, 500_000 // max(len(surface.faces), 1)))
    distances = np.empty(len(points))
    for start in range(0, len(points), batch):
        sl = slice(start, start + batch)
        distances[sl] = trimesh.proximity.closest_point(surface, points[sl])[1]
    return distances


def _gap(a, pa, b, pb):
    return float(min(_distances(b, pa).min(), _distances(a, pb).min()))


def _mirror_error(parts, samples, axis, mid, diagonal):
    import trimesh

    meshes = [m for _, m, _ in parts]
    surface = meshes[0] if len(meshes) == 1 else trimesh.util.concatenate(meshes)
    distances = []
    for points in samples:
        mirrored = points.copy()
        mirrored[:, axis] = 2 * mid - mirrored[:, axis]
        distances.append(_distances(surface, mirrored))
    return float(np.percentile(np.concatenate(distances), 90)) / diagonal


def _inside(outer, pts):
    try:
        return bool(outer.is_watertight and outer.contains(pts[:64]).mean() > 0.9)
    except Exception:
        return False


@tool("qa.check", level="usable",
      summary="Physical-plausibility + asset-readiness gate: floating/detached parts, disconnected assemblies, interpenetration, tip-over stability, "
              "symmetry, real-world size, triangle budget, UVs/materials, manifoldness. Returns stats.passed, a 0-100 score and concrete fix hints. "
              "Run after every generation step that composes parts.",
      requires=["trimesh", "scipy", "manifold3d (penetration)", "shapely (stability)"],
      limits=["Contact is measured between surfaces with tolerance tol x bbox diagonal; touching curved parts are sampled, so very thin contacts may need a larger tol.",
              "Penetration is computed only for watertight part pairs (exact manifold intersection volume).",
              "Stability assumes uniform density and the ground at the lowest point (or ground_y)."],
      params=[P("input", "path_in", required=True),
              P("ground", "bool", True, help="asset should rest on a ground plane (enables floating + stability checks)"),
              P("ground_y", "float", None, help="ground height in metres (+Y up); default = lowest point"),
              P("tol", "float", 0.003, min=1e-6, max=0.2, help="contact tolerance as a fraction of the bbox diagonal"),
              P("split_components", "bool", True, help="treat disconnected pieces inside one node as separate parts"),
              P("max_parts", "int", 300, min=1, max=5000),
              P("max_penetration", "float", 0.05, min=0, max=1, help="allowed overlap volume / smaller part volume"),
              P("symmetry", "str", "none", choices=["none", "x", "z"], help="mirror plane normal to check"),
              P('max_degenerate_faces', 'int', 0, min=0, help='allowed faces with area below 1e-14 square metres'),
              P("expect_extents", "floats", None, length=3, min=0, help="expected size x,y,z in metres (glTF axes)"),
              P("extents_tol", "float", 0.2, min=0.0, max=10),
              P("tri_budget", "int", None, min=1), P("require_uv", "bool", False), P("require_materials", "bool", False),
              P('fail', 'bool', False, help='return INPUT_INVALID if a check fails; still write the report'),
              P('strict', 'bool', False, help='also require closed, consistently wound parts and fail on any issue'),
              P("report", "path_out", None, help="also write the full report as JSON"),
              P("samples", "int", 1200, min=100, max=20000, help="surface samples per part")])
def qa_check(input, ground, ground_y, tol, split_components, max_parts, max_penetration, symmetry, expect_extents, extents_tol,
             tri_budget, require_uv, require_materials, report, samples, fail=False, strict=False, max_degenerate_faces=0):
    parts, instances, tris = _parts(input, split_components, max_parts)
    total_points = sum(samples + min(1500, len(m.vertices)) for _, m, _ in parts)
    if total_points > MAX_SAMPLE_POINTS:
        raise ToolError('RESOURCE_LIMIT', f'{total_points} sample points exceed {MAX_SAMPLE_POINTS}',
                        hint='lower samples or split the assembly')
    bounds = np.asarray([m.bounds for _, m, _ in parts])
    lo, hi = bounds[:, 0].min(0), bounds[:, 1].max(0)
    diag = float(np.linalg.norm(hi - lo)) or 1.0
    eps = tol * diag
    gy = float(lo[1]) if ground_y is None else float(ground_y)
    n = len(parts)
    pts = [_points(m, samples, i) for i, (_, m, _) in enumerate(parts)]
    bmin, bmax = bounds[:, 0] - eps, bounds[:, 1] + eps
    dsu = _DSU(n)
    contacts, contact_idx, nested, pens = [], [], [], []
    for i in range(n):
        for j in range(i + 1, n):
            if np.any(bmin[i] > bmax[j]) or np.any(bmin[j] > bmax[i]):
                continue
            gap = _gap(parts[i][1], pts[i], parts[j][1], pts[j])
            if gap <= eps:
                dsu.union(i, j)
                contacts.append([parts[i][0], parts[j][0], round(gap, 6)])
            elif _inside(parts[i][1], pts[j]) or _inside(parts[j][1], pts[i]):
                dsu.union(i, j)
                nested.append([parts[i][0], parts[j][0]])
            # Entirely enclosed solids and crossing thin shells may have no sampled surface contact.
            if np.all(np.minimum(bmax[i], bmax[j]) - np.maximum(bmin[i], bmin[j]) > 2 * eps):
                contact_idx.append((i, j))
    # penetration between watertight overlapping pairs
    vol, manifolds = {}, {}

    def _manifold(k):  # a part touching many others is converted once, not once per contact
        if k not in manifolds:
            try:
                manifolds[k] = meshio.to_manifold(parts[k][1])
            except ToolError:
                manifolds[k] = None
        return manifolds[k]

    try:
        import manifold3d  # noqa: F401  (availability probe: penetration is skipped without it)

        for ia, ib in contact_idx:
            ma, mb = parts[ia][1], parts[ib][1]
            if not (ma.is_watertight and mb.is_watertight):
                continue
            fa, fb = _manifold(ia), _manifold(ib)
            if fa is None or fb is None:
                continue
            iv = float((fa ^ fb).volume())
            for k, m in ((ia, ma), (ib, mb)):
                vol.setdefault(k, abs(float(m.volume)))
            small = max(min(vol[ia], vol[ib]), 1e-18)
            if iv > 0:
                dsu.union(ia, ib)
            if iv / small > max_penetration:
                pens.append({"parts": [parts[ia][0], parts[ib][0]], "overlap_ratio": round(iv / small, 4)})
    except ImportError:
        pass

    clusters: dict[int, list[int]] = {}
    for i in range(n):
        clusters.setdefault(dsu.find(i), []).append(i)
    grounded = [float(parts[i][1].bounds[0][1]) - gy <= eps for i in range(n)]
    floating = []
    if ground:
        from scipy.spatial import cKDTree

        for idx in clusters.values():
            if not any(grounded[i] for i in idx):
                lift = min(float(parts[i][1].bounds[0][1]) for i in idx) - gy
                members = set(idx)
                others = [k for k in range(n) if k not in members]
                gap = None
                if others:
                    d, _ = cKDTree(np.vstack([pts[k] for k in others])).query(np.vstack([pts[i] for i in idx]))
                    gap = float(d.min())
                move = lift if gap is None else min(lift, gap)
                floating.append({"parts": [parts[i][0] for i in idx][:20], "lift_m": round(lift, 6),
                                 "gap_m": None if gap is None else round(gap, 6),
                                 "fix": f"close the {move:.4g} m gap (move toward the nearest part or the ground) or add a support"})
    disconnected = len(clusters) > 1 and not ground
    cluster_list = sorted(([parts[i][0] for i in idx] for idx in clusters.values()), key=len, reverse=True)

    stability = None
    if ground:
        try:
            from shapely.geometry import MultiPoint, Point

            masses, coms = [], []
            for _, m, _ in parts:
                if m.is_watertight and m.volume > 0:
                    masses.append(float(m.volume))
                    coms.append(np.asarray(m.center_mass))
                else:
                    masses.append(float(m.area) * eps)
                    coms.append(np.asarray(m.centroid))
            com = (np.array(coms) * np.array(masses)[:, None]).sum(0) / max(sum(masses), 1e-18)
            contact = np.vstack([p[np.abs(p[:, 1] - gy) <= eps] for p in pts] + [np.zeros((0, 3))])
            if len(contact) >= 3:
                hull = MultiPoint([(x, z) for x, _, z in contact]).convex_hull.buffer(eps)
                inside = hull.contains(Point(com[0], com[2]))
                margin = float(hull.exterior.distance(Point(com[0], com[2]))) if hasattr(hull, "exterior") else 0.0
                stability = {"stable": bool(inside), "com": [round(float(c), 6) for c in com],
                             "support_area_m2": round(float(hull.area), 8), "com_margin_m": round(margin if inside else -margin, 6)}
            else:
                stability = {"stable": False, "com": [round(float(c), 6) for c in com], "support_area_m2": 0.0,
                             "note": "fewer than 3 ground-contact samples (point/edge contact)"}
        except ImportError:
            stability = None

    sym = None
    if symmetry != "none":
        ax = 0 if symmetry == "x" else 2
        mid = (lo[ax] + hi[ax]) / 2
        err = _mirror_error(parts, pts, ax, mid, diag)
        sym = {"axis": symmetry, "p90_error_rel": round(err, 5), "symmetric": err < 0.01}

    geoms = {}
    for name, m, g in parts:
        geoms.setdefault(id(g), g)
    unique_tris = sum(len(g.faces) for g in geoms.values())
    nm_edges = sum(meshio.edges_info(g)[1] for g in geoms.values())
    degenerate = int(sum((g.area_faces < 1e-14).sum() for g in geoms.values()))
    no_uv = sum(1 for g in geoms.values() if getattr(g.visual, "uv", None) is None)
    no_mat = sum(1 for g in geoms.values() if getattr(g.visual, "material", None) is None and getattr(g.visual, "kind", None) != "vertex")
    ext = (hi - lo).tolist()

    checks, hints = {}, []
    checks["no_floating_parts"] = not floating
    if floating:
        hints += [f"floating: {f['parts'][:4]} {f['lift_m']:.4g} m above ground"
                  + (f", {f['gap_m']:.4g} m from nearest part" if f["gap_m"] is not None else "") + f" -> {f['fix']}"
                  for f in floating[:5]]
    checks["single_assembly"] = not disconnected
    if disconnected:
        hints.append(f"assembly splits into {len(clusters)} contact clusters; join them or set ground=true if they rest on a floor")
    checks["no_penetration"] = not pens
    hints += [f"parts {p['parts']} overlap {p['overlap_ratio']:.0%} of the smaller volume; offset or union them" for p in pens[:5]]
    if stability is not None:
        checks["stable"] = bool(stability["stable"])
        if not stability["stable"]:
            hints.append("centre of mass is outside the ground support polygon: widen the base, move mass down or add feet")
    if sym is not None:
        checks["symmetric"] = sym["symmetric"]
        if not sym["symmetric"]:
            hints.append(f"mirror error {sym['p90_error_rel']:.2%} of diagonal about {symmetry}: align left/right parts")
    if expect_extents:
        rel = [abs(a - b) / max(b, 1e-9) for a, b in zip(ext, expect_extents)]
        checks["real_world_size"] = all(r <= extents_tol for r in rel)
        if not checks["real_world_size"]:
            hints.append(f"extents {[round(e, 4) for e in ext]} m vs expected {expect_extents} m: check units (post.normalize)")
    if tri_budget:
        checks["tri_budget"] = tris <= tri_budget
        if tris > tri_budget:
            hints.append(f"{tris} tris > budget {tri_budget}: post.decimate")
    checks['degenerate_faces'] = degenerate <= max_degenerate_faces
    if not checks['degenerate_faces']:
        hints.append(f'{degenerate} degenerate faces exceed {max_degenerate_faces}: post.repair')
    checks["manifold_edges"] = nm_edges == 0
    if nm_edges:
        hints.append(f"{nm_edges} non-manifold edges: post.repair / post.watertight")
    if require_uv:
        checks["has_uv"] = no_uv == 0
        if no_uv:
            hints.append(f"{no_uv} mesh(es) without UVs: look.apply (Blender) unwraps")
    if require_materials:
        checks["has_materials"] = no_mat == 0
        if no_mat:
            hints.append(f"{no_mat} mesh(es) without materials: look.apply")
    if strict:
        checks['closed_parts'] = all(m.is_watertight and m.is_winding_consistent for _, m, _ in parts)
        if not checks['closed_parts']:
            hints.append('strict mode requires closed, consistently wound parts')
    score = round(100 * sum(checks.values()) / max(len(checks), 1))
    passed = all(checks.values())
    stats = {"passed": passed, "score": score, "checks": checks, "hints": hints,
             "parts": n, "clusters": len(clusters), "cluster_members": cluster_list[:10], "contacts": len(contacts),
             "nested": nested[:20], "floating": floating, "penetrations": pens, "stability": stability, "symmetry": sym,
             "extents_m": [round(e, 6) for e in ext], "ground_y": round(gy, 6), "tolerance_m": round(eps, 8),
             'instances': instances, 'unique_geometries': len(geoms), 'unique_triangles': unique_tris,
             "triangles": tris, "nonmanifold_edges": int(nm_edges), "degenerate_faces": degenerate,
             "meshes_without_uv": no_uv, "meshes_without_material": no_mat}
    outputs = []
    if report:
        write_atomic(report, json.dumps(stats, indent=2).encode())
        outputs.append(report)
    if (strict or fail) and not passed:
        raise ToolError('INPUT_INVALID', 'quality gate failed', hint='; '.join(hints[:3]), details=stats)
    return {"outputs": outputs, "stats": stats, "warnings": hints}
