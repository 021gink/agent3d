"""gen.scene: compose a multi-object glTF scene from a JSON spec (named nodes, instancing, seeded scatter)."""
from __future__ import annotations

import math
import os

import numpy as np

from .core import P, ToolError, coerce, path_value, tool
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
        return [(shapes.to_trimesh(shapes.extrude_cs(cs, args.get('height', 0.1), args.get('edge', 'none'), args.get('edge_size', 0))), None)]
    if kind == "hardsurface":
        man, _ = gen_hardsurface.build(args.get("preset", ""), args.get("params"), seed)
        return [(shapes.to_trimesh(man), None)]
    if kind in ('rock', 'tree'):
        keys = {'radius', 'roughness', 'squash', 'detail'} if kind == 'rock' else {'height', 'trunk_color', 'leaf_color'}
        if set(args) - keys:
            raise ToolError('BAD_ARGS', f'unknown {kind} params: {sorted(set(args)-keys)}')
        if kind == 'rock':
            return [(shapes.rock(seed=seed, **args), None)]
        return shapes.lowpoly_tree(seed=seed, **args)
    if kind == "file":
        p = _param(args, 'path', 'str', None)
        if not p.strip():
            raise ToolError('BAD_ARGS', 'missing file path')
        p = path_value(os.path.join(base_dir, os.path.expanduser(p)), 'scene file source')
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
    if not min_d:
        return rng.uniform(lo, hi, (n, 2))
    # Rejected draws consume RNG state too. Do not draw unused candidates in advance.
    pts, grid, used = np.empty((n, 2)), {}, 0
    for _ in range(n * max_tries):
        p = rng.uniform(lo, hi)
        x, z = (math.floor(float(v) / min_d) for v in p)
        if any(np.hypot(*(q - p)) < min_d for i in (x-1, x, x+1) for j in (z-1, z, z+1)
               for q in grid.get((i, j), ())):
            continue
        grid.setdefault((x, z), []).append(p)
        pts[used] = p
        used += 1
        if used == n:
            break
    return pts[:used]


def _overlaps(nodes, limit=200):
    bounds = np.asarray([[n['bbox_min'], n['bbox_max']] for n in nodes], dtype=float)
    lo, hi = bounds[:, 0], bounds[:, 1]
    count, examples = 0, []
    for i, node in enumerate(nodes[:-1]):
        extent = np.minimum(hi[i], hi[i+1:]) - np.maximum(lo[i], lo[i+1:])
        overlap = (extent > 1e-4).all(axis=1)
        count += int(np.count_nonzero(overlap))
        if len(examples) < limit:
            for j in np.flatnonzero(overlap)[:limit-len(examples)]:
                examples.append([node['node'], nodes[i+1+j]['node']])
    return count, examples


def _param(obj, key, kind, default, **limits):
    return coerce(P(key, kind, required=True, **limits), obj.get(key, default))


@tool("gen.scene", level="usable",
      summary="Compose a glTF scene from a JSON spec: named nodes, per-object PBR color, arrays, seeded Poisson-disk scatter on the ground plane, geometry instancing.",
      requires=["manifold3d", "trimesh"],
      limits=["Layout is exactly what the spec says: no physics, no automatic collision avoidance (overlaps are reported as warnings).",
              "Scatter is on flat ground (y=0) only.", f"Max {MAX_INSTANCES} instances.",
              "Best output format is .glb (keeps node hierarchy and instancing); .obj/.stl flatten the scene.",
              "Spec format:\n" + SPEC_HELP],
      params=[
          P("spec", "json", required=True, container="object", help="scene spec (inline JSON or @file.json); see limits"),
          P("seed", "int", 0, min=0),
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
    if g is not None:
        if not isinstance(g, dict):
            raise ToolError('BAD_ARGS', 'ground must be an object')
        gx, gz = _param(g, 'size', 'floats', [10, 10], length=2, min=1e-12)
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
        metallic = _param(obj, 'metallic', 'float', 0, min=0, max=1)
        rough = _param(obj, 'roughness', 'float', .6, min=0, max=1)
        obj_seed = _param(obj, 'seed', 'int', seed * 1000 + oi, min=0)
        if "scatter" in obj:
            sc = obj["scatter"]
            if not isinstance(sc, dict) or 'array' in obj or 'source' in obj:
                raise ToolError('BAD_ARGS', 'scatter must be an object with its own source, not an array')
            count = _param(sc, 'count', 'int', 10, min=1)
            if count + n_inst > MAX_INSTANCES:
                raise ToolError('RESOURCE_LIMIT', f'{name}: scatter exceeds {MAX_INSTANCES} total instances')
            area = sc.get('area', [[-5, -5], [5, 5]])
            if not isinstance(area, list) or len(area) != 2:
                raise ToolError('BAD_ARGS', 'area must be [[x0,z0],[x1,z1]]')
            lo, hi = (np.asarray(coerce(P('area', 'floats', required=True, length=2), v)) for v in area)
            if np.any(hi <= lo):
                raise ToolError('BAD_ARGS', 'scatter area extents must be positive')
            distance = _param(sc, 'min_distance', 'float', 0, min=0)
            random_yaw = _param(sc, 'random_yaw', 'bool', True)
            pts = _poisson_xz(rng, count, lo, hi, distance)
            if len(pts) < count:
                warnings.append(f"{name}: scatter placed {len(pts)}/{count} (min_distance too large for area)")
            variants = _param(sc, 'variants', 'int', min(4, count), min=1, max=64)
            scale = sc.get('scale', 1.0)
            smin, smax = coerce(P('scale', 'floats', length=2, min=1e-12), scale if isinstance(scale, list) else [scale]*2)
            if smin > smax:
                raise ToolError('BAD_ARGS', 'invalid scatter scale interval')
            protos = [_source_parts(sc.get('source'), obj_seed + v, base_dir) for v in range(min(variants, len(pts)))]
            placements = []
            for k, (x, z) in enumerate(pts):
                s = float(rng.uniform(smin, smax))
                yaw = float(rng.uniform(0, 360)) if random_yaw else 0.0
                placements.append((k % variants, {"translate": [float(x), 0.0, float(z)], "rotate": [0, yaw, 0], "scale": s}))
        else:
            if "source" not in obj:
                raise ToolError("BAD_ARGS", f"objects[{oi}] needs 'source' or 'scatter'")
            protos = [_source_parts(obj["source"], obj_seed, base_dir)]
            base_tf = obj.get('transform', {})
            if not isinstance(base_tf, dict):
                raise ToolError('BAD_ARGS', 'transform must be an object')
            arr = obj.get('array')
            placements = []
            if 'array' in obj:
                if not isinstance(arr, dict):
                    raise ToolError('BAD_ARGS', 'array must be an object')
                cnt = _param(arr, 'count', 'ints', [1, 1, 1], length=3, min=1)
                if math.prod(cnt) + n_inst > MAX_INSTANCES:
                    raise ToolError('RESOURCE_LIMIT', f'{name}: array exceeds {MAX_INSTANCES} total instances')
                sp = _param(arr, 'spacing', 'floats', [1, 1, 1], length=3)
                tr = shapes._vec3(base_tf.get('translate'), 'translate', 0.)
                for i in range(cnt[0]):
                    for j in range(cnt[1]):
                        for k in range(cnt[2]):
                            t = dict(base_tf)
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
                names.append((gname, m, m.bounds))
            geom_names.append(names)

        place_on_ground = _param(obj, 'place_on_ground', 'bool', 'scatter' in obj)
        for k, (vi, tf) in enumerate(placements):
            n_inst += 1
            if n_inst > MAX_INSTANCES:
                raise ToolError("RESOURCE_LIMIT", f"more than {MAX_INSTANCES} instances")
            M = shapes.transform_matrix(tf)
            if place_on_ground:
                if M[1, 0] == M[1, 2] == 0 and M[1, 1] > 0:
                    M[1, 3] = -M[1, 1] * min(b[0, 1] for _, _, b in geom_names[vi])
                else:
                    M[1, 3] = -min((m.vertices @ M[1, :3]).min() for _, m, _ in geom_names[vi])
            node = _unique(f"{name}_{k}" if len(placements) > 1 else name, taken)
            bmin, bmax = np.full(3, np.inf), np.full(3, -np.inf)
            for gname, m, bounds in geom_names[vi]:
                nn = _unique(f"{node}/{gname}", taken) if len(geom_names[vi]) > 1 else node
                if gname in scene.geometry:
                    # Instancing: later placements reference the existing geometry instead of storing a copy.
                    scene.graph.update(frame_to=nn, frame_from=scene.graph.base_frame, matrix=M, geometry=gname)
                else:
                    scene.add_geometry(m, node_name=nn, geom_name=gname, transform=M)
                low, high = shapes.transform_bounds(bounds, M)
                bmin, bmax = np.minimum(bmin, low), np.maximum(bmax, high)
            nodes.append({"node": node, "bbox_min": [round(float(x), 4) for x in bmin], "bbox_max": [round(float(x), 4) for x in bmax]})

    if not nodes:
        raise ToolError("BAD_ARGS", "spec produced no objects")
    # AABB overlap report (cheap, conservative: AABBs overlapping does not imply meshes intersect)
    overlap_count, overlaps = _overlaps(nodes)
    if overlap_count:
        warnings.append(f"{overlap_count} node pairs have overlapping bounding boxes (see stats.aabb_overlaps)")
    files = meshio.save(scene, out)
    sb = scene.bounds
    return {"outputs": files, "warnings": warnings, "stats": {
        "nodes": len(nodes), "unique_geometries": len(scene.geometry),
        "triangles": int(sum(len(scene.geometry[scene.graph[n][1]].faces) for n in scene.graph.nodes_geometry)),
        "scene_bbox_min": [round(float(x), 4) for x in sb[0]], "scene_bbox_max": [round(float(x), 4) for x in sb[1]],
        "node_bboxes": nodes[:200], "aabb_overlaps": overlaps, "aabb_overlap_count": overlap_count}}
