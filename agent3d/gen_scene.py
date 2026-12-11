"""gen.scene: compose a multi-object glTF scene from a JSON spec (named nodes, instancing, seeded scatter)."""
from __future__ import annotations

import os

import numpy as np

from .core import P, ToolError, check_workspace, tool
from . import meshio, shapes

MAX_INSTANCES = 5000

SPEC_HELP = """{
  "ground": {"size": [20, 20], "color": "#7d8a6a"},            # optional plane at y=0
  "objects": [
    {"name": "crate", "source": {"kind": "hardsurface", "preset": "crate"},
     "transform": {"translate": [0, 0, 0], "rotate": [0, 30, 0]}, "color": "#9c7a4f",
     "place_on_ground": true, "array": {"count": [3, 1, 1], "spacing": [1.2, 0, 0]}},
    {"name": "rocks", "scatter": {"source": {"kind": "rock", "radius": 0.4}, "count": 25,
     "area": [[-8, -8], [8, 8]], "scale": [0.5, 1.6], "min_distance": 0.8, "random_yaw": true}, "color": "#8a8a85"}
  ]
}
source.kind: primitive{shape,...} | csg{tree} | extrude{polygon,height,...} | hardsurface{preset,params} | rock{radius,roughness,squash,detail} | tree{height} | file{path}"""


def _source_parts(src: dict, seed: int, base_dir: str):
    """Return list of (trimesh, color_or_None)."""
    from . import gen_hardsurface

    if not isinstance(src, dict) or "kind" not in src:
        raise ToolError("BAD_ARGS", "object source must be an object with 'kind'")
    kind = src["kind"]
    args = {k: v for k, v in src.items() if k != "kind"}
    if kind == "primitive":
        shape = args.pop("shape", None)
        if not shape:
            raise ToolError("BAD_ARGS", "primitive source needs 'shape'")
        return [(shapes.to_trimesh(shapes.primitive(shape, **args)), None)]
    if kind == "csg":
        return [(shapes.to_trimesh(shapes.build_node(args.get("tree"), base_dir=base_dir)), None)]
    if kind == "extrude":
        cs = shapes.polygon_cs(args.get("polygon"), args.get("holes"))
        return [(shapes.to_trimesh(shapes.extrude_cs(cs, args.get("height", 0.1), args.get("edge", "none"), float(args.get("edge_size", 0)))), None)]
    if kind == "hardsurface":
        man, _ = gen_hardsurface.build(args.get("preset", ""), args.get("params"), seed)
        return [(shapes.to_trimesh(man), None)]
    if kind == "rock":
        return [(shapes.rock(seed=seed, **args), None)]
    if kind == "tree":
        return [(m, c) for m, c in shapes.lowpoly_tree(seed=seed, **args)]
    if kind == "file":
        p = args.get("path", "")
        p = p if os.path.isabs(p) else os.path.join(base_dir, p)
        check_workspace(p, "scene file source")  # a path inside the spec bypasses the typed-parameter check
        if not os.path.isfile(p):
            raise ToolError("INPUT_NOT_FOUND", f"scene file source not found: {p}")
        return [(meshio.load_mesh(p), "__keep__")]
    raise ToolError("BAD_ARGS", f"unknown source kind {kind!r}")


def _unique(base: str, taken: set) -> str:
    name, i = base, 1
    while name in taken:
        name, i = f"{base}_{i}", i + 1
    taken.add(name)
    return name


def _poisson_xz(rng, n, lo, hi, min_d, max_tries=30):
    pts = np.empty((0, 2))
    tries = 0
    while len(pts) < n and tries < n * max_tries:
        tries += 1
        p = rng.uniform(lo, hi)
        if min_d <= 0 or not len(pts) or np.hypot(*(pts - p).T).min() >= min_d:
            pts = np.vstack([pts, p])
    return pts


@tool("gen.scene", level="usable",
      summary="Compose a glTF scene from a JSON spec: named nodes, per-object PBR color, arrays, seeded Poisson-disk scatter on the ground plane, geometry instancing.",
      requires=["manifold3d", "trimesh"],
      limits=["Layout is exactly what the spec says: no physics, no automatic collision avoidance (overlaps are reported as warnings).",
              "Scatter is on flat ground (y=0) only.", f"Max {MAX_INSTANCES} instances.",
              "Best output format is .glb (keeps node hierarchy and instancing); .obj/.stl flatten the scene.",
              "Spec format:\n" + SPEC_HELP],
      params=[
          P("spec", "json", required=True, help="scene spec (inline JSON or @file.json); see limits"),
          P("seed", "int", 0),
          P("out", "path_out", required=True),
      ])
def gen_scene(spec, seed, out):
    import trimesh

    if not isinstance(spec, dict) or not isinstance(spec.get("objects", []), list):
        raise ToolError("BAD_ARGS", "spec must be an object with an 'objects' list")
    base_dir = os.getcwd()
    rng = np.random.default_rng(int(seed))
    scene = trimesh.Scene()
    nodes = []
    warnings = []
    n_inst = 0
    taken, taken_geoms = set(), set()  # node / geometry names: duplicates used to overwrite earlier nodes

    g = spec.get("ground")
    if g:
        gx, gz = (g.get("size") or [10, 10])
        plane = trimesh.Trimesh(vertices=[[-gx / 2, 0, -gz / 2], [gx / 2, 0, -gz / 2], [gx / 2, 0, gz / 2], [-gx / 2, 0, gz / 2]],
                                faces=[[0, 2, 1], [0, 3, 2]], process=False)
        shapes.material(plane, g.get("color", "#808080"), 0.0, 0.9, name="ground")
        scene.add_geometry(plane, node_name="ground", geom_name="ground")
        taken.add("ground")
        taken_geoms.add("ground")

    for oi, obj in enumerate(spec.get("objects", [])):
        if not isinstance(obj, dict):
            raise ToolError("BAD_ARGS", f"objects[{oi}] must be an object")
        name = str(obj.get("name") or f"object_{oi}")
        color = obj.get("color")
        metallic = float(obj.get("metallic", 0.0))
        rough = float(obj.get("roughness", 0.6))
        obj_seed = int(obj.get("seed", seed * 1000 + oi))
        if "scatter" in obj:
            sc = obj["scatter"]
            count = int(sc.get("count", 10))
            # Guard before sampling: placement is O(n^2) and used to run ahead of the MAX_INSTANCES check.
            if count > MAX_INSTANCES:
                raise ToolError("RESOURCE_LIMIT", f"{name}: scatter count {count} > {MAX_INSTANCES} instances")
            lo, hi = np.array(sc.get("area", [[-5, -5], [5, 5]]), dtype=float)
            pts = _poisson_xz(rng, count, lo, hi, float(sc.get("min_distance", 0.0)))
            if len(pts) < count:
                warnings.append(f"{name}: scatter placed {len(pts)}/{count} (min_distance too large for area)")
            variants = int(sc.get("variants", min(4, max(1, count))))
            if not 1 <= variants <= 64:
                raise ToolError("BAD_ARGS", f"{name}: scatter variants must be in [1, 64], got {variants}")
            protos = [_source_parts(sc.get("source"), obj_seed + v, base_dir) for v in range(variants)]
            sscale = sc.get("scale", [1.0, 1.0])
            if isinstance(sscale, (int, float)):
                sscale = [sscale, sscale]
            try:
                smin, smax = (float(x) for x in sscale)
            except (TypeError, ValueError):
                raise ToolError("BAD_ARGS", f"{name}: scatter scale must be a number or [min, max], got {sscale!r}")
            placements = []
            for k, (x, z) in enumerate(pts):
                s = float(rng.uniform(smin, smax))
                yaw = float(rng.uniform(0, 360)) if sc.get("random_yaw", True) else 0.0
                placements.append((k % variants, {"translate": [float(x), 0.0, float(z)], "rotate": [0, yaw, 0], "scale": s}))
        else:
            if "source" not in obj:
                raise ToolError("BAD_ARGS", f"objects[{oi}] needs 'source' or 'scatter'")
            protos = [_source_parts(obj["source"], obj_seed, base_dir)]
            base_tf = obj.get("transform") or {}
            arr = obj.get("array")
            placements = []
            if arr:
                cnt = [int(c) for c in arr.get("count", [1, 1, 1])]
                if cnt[0] * cnt[1] * cnt[2] > MAX_INSTANCES:
                    raise ToolError("RESOURCE_LIMIT", f"{name}: array count {cnt} > {MAX_INSTANCES} instances")
                sp = [float(s) for s in arr.get("spacing", [1, 1, 1])]
                for i in range(cnt[0]):
                    for j in range(cnt[1]):
                        for k in range(cnt[2]):
                            t = dict(base_tf)
                            tr = list(t.get("translate", [0, 0, 0]))
                            t["translate"] = [tr[0] + i * sp[0], tr[1] + j * sp[1], tr[2] + k * sp[2]]
                            placements.append((0, t))
            else:
                placements.append((0, base_tf))

        geom_names = []
        for vi, parts in enumerate(protos):
            names = []
            for pi, (mesh, pcolor) in enumerate(parts):
                m = mesh.copy()
                if pcolor != "__keep__":
                    shapes.material(m, pcolor if (pcolor and color is None) else (color or pcolor), metallic, rough, name=f"{name}_mat{pi}")
                gname = _unique(f"{name}_v{vi}_p{pi}", taken_geoms)
                names.append((gname, m))
            geom_names.append(names)

        place_on_ground = bool(obj.get("place_on_ground", "scatter" in obj))
        for k, (vi, tf) in enumerate(placements):
            n_inst += 1
            if n_inst > MAX_INSTANCES:
                raise ToolError("RESOURCE_LIMIT", f"more than {MAX_INSTANCES} instances")
            M = shapes.transform_matrix(tf)
            if place_on_ground:
                allv = np.vstack([trimesh.transform_points(m.vertices, M) for _, m in geom_names[vi]])
                M[1, 3] -= allv[:, 1].min()
            node = _unique(f"{name}_{k}" if len(placements) > 1 else name, taken)
            bmin, bmax = np.full(3, np.inf), np.full(3, -np.inf)
            for gname, m in geom_names[vi]:
                nn = _unique(f"{node}/{gname}", taken) if len(geom_names[vi]) > 1 else node
                if gname in scene.geometry:
                    # Instancing: later placements reference the existing geometry instead of storing a copy.
                    scene.graph.update(frame_to=nn, frame_from=scene.graph.base_frame, matrix=M, geometry=gname)
                else:
                    scene.add_geometry(m, node_name=nn, geom_name=gname, transform=M)
                tv = trimesh.transform_points(trimesh.bounds.corners(m.bounds), M)
                bmin, bmax = np.minimum(bmin, tv.min(0)), np.maximum(bmax, tv.max(0))
            nodes.append({"node": node, "bbox_min": [round(float(x), 4) for x in bmin], "bbox_max": [round(float(x), 4) for x in bmax]})

    if not nodes:
        raise ToolError("BAD_ARGS", "spec produced no objects")
    # AABB overlap report (cheap, conservative: AABBs overlapping does not imply meshes intersect)
    overlaps = []
    B = np.array([[n["bbox_min"], n["bbox_max"]] for n in nodes])
    lo, hi = B[:, 0], B[:, 1]
    # Chunked broadcast: the pairwise Python loop was ~12.5M iterations at MAX_INSTANCES.
    for i0 in range(0, len(nodes), 128):
        sl = slice(i0, min(i0 + 128, len(nodes)))
        inter = np.minimum(hi[sl, None, :], hi[None, :, :]) - np.maximum(lo[sl, None, :], lo[None, :, :])
        rows, cols = np.nonzero((inter > 1e-4).all(-1))
        overlaps += [[nodes[i0 + r]["node"], nodes[c]["node"]] for r, c in zip(rows, cols) if i0 + r < c]
    if overlaps:
        warnings.append(f"{len(overlaps)} node pairs have overlapping bounding boxes (see stats.aabb_overlaps)")
    files = meshio.save(scene, out)
    sb = scene.bounds
    return {"outputs": files, "warnings": warnings, "stats": {
        "nodes": len(nodes), "unique_geometries": len(scene.geometry),
        "triangles": int(sum(len(scene.geometry[scene.graph[n][1]].faces) for n in scene.graph.nodes_geometry)),
        "scene_bbox_min": [round(float(x), 4) for x in sb[0]], "scene_bbox_max": [round(float(x), 4) for x in sb[1]],
        "node_bboxes": nodes[:200], "aabb_overlaps": overlaps[:200]}}
