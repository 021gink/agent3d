"""Post-processing: inspect, repair, decimate, watertight, normalize, convert, pc2mesh, bevel."""
from __future__ import annotations

import os

import numpy as np

from .core import P, ToolError, available_ram_mb, log, require, tool
from . import meshio

IN = P("input", "path_in", required=True, help="input mesh file")
OUT = P("out", "path_out", required=True, help="output file; format from extension")


# --------------------------------------------------------------------------- appearance transfer

def capture_visual(mesh):
    """Snapshot appearance before a topology change. Returns (kind, payload, warnings)."""
    import trimesh

    v = mesh.visual
    if isinstance(v, trimesh.visual.TextureVisuals):
        img = getattr(v.material, "baseColorTexture", None) or getattr(v.material, "image", None)
        if v.uv is not None and img is not None:
            cols = v.to_color().vertex_colors
            return "colors", (mesh.vertices.copy(), np.asarray(cols)), ["UV texture was baked to per-vertex colors (detail limited by vertex density)"]
        return "material", v.material, []
    if getattr(v, "kind", None) == "vertex":
        return "colors", (mesh.vertices.copy(), np.asarray(v.vertex_colors)), []
    if getattr(v, "kind", None) == "face":
        fc = np.asarray(v.face_colors)
        return "colors", (mesh.triangles_center.copy(), fc), []
    return None, None, []


def restore_visual(dst, snap):
    import trimesh
    from scipy.spatial import cKDTree

    kind, payload = snap[0], snap[1]
    if kind == "material":
        dst.visual = trimesh.visual.TextureVisuals(material=payload)
    elif kind == "colors":
        pts, cols = payload
        _, idx = cKDTree(pts).query(dst.vertices, k=1)
        dst.visual = trimesh.visual.ColorVisuals(dst, vertex_colors=cols[idx])
    return dst


# --------------------------------------------------------------------------- pymeshlab bridge

def to_ml(mesh):
    ml = require("pymeshlab")
    ms = ml.MeshSet()
    kw = {}
    if getattr(mesh.visual, "kind", None) == "vertex":
        kw["v_color_matrix"] = np.asarray(mesh.visual.vertex_colors, dtype=np.float64) / 255.0
    ms.add_mesh(ml.Mesh(vertex_matrix=np.asarray(mesh.vertices, dtype=np.float64),
                        face_matrix=np.asarray(mesh.faces, dtype=np.int32), **kw))
    return ms


def from_ml(ms, with_color=False):
    import trimesh

    m = ms.current_mesh()
    out = trimesh.Trimesh(m.vertex_matrix(), m.face_matrix(), process=False)
    if with_color and m.has_vertex_color():
        out.visual = trimesh.visual.ColorVisuals(out, vertex_colors=(m.vertex_color_matrix() * 255).astype(np.uint8))
    return out


# --------------------------------------------------------------------------- tools

@tool("post.inspect", level="stable",
      summary="Report mesh/point-cloud statistics: counts, bbox, watertight, manifoldness, boundary/non-manifold edges, components, volume, materials.",
      requires=["trimesh"],
      limits=["Scenes are flattened for topology stats (per-node stats not reported).", "Component count skipped above 2M faces."],
      params=[IN, P('input_units', 'str', 'm', choices=['m', 'mm'], help='source units for volume_mm3')])
def inspect(input, input_units='m'):
    import trimesh

    obj = meshio.load_any(input)
    st = {"file_bytes": os.path.getsize(input), "format": os.path.splitext(input)[1].lower()}
    if isinstance(obj, trimesh.Scene):
        st["scene_nodes"] = len(obj.graph.nodes_geometry)
        st["geometries"] = len(obj.geometry)
        mats = set()
        for g in obj.geometry.values():
            mat = getattr(getattr(g, "visual", None), "material", None)
            if mat is not None:
                mats.add(getattr(mat, "name", None) or id(mat))
        st["materials"] = len(mats)
    if isinstance(obj, trimesh.PointCloud) or (isinstance(obj, trimesh.Scene) and
            all(isinstance(g, trimesh.PointCloud) for g in obj.geometry.values())):
        pts, cols = meshio.as_points(obj)
        st.update({'kind': 'pointcloud', 'points': len(pts), 'has_color': cols is not None,
                   'bbox_min': pts.min(0).round(6).tolist(), 'bbox_max': pts.max(0).round(6).tolist()})
        return {'stats': st}
    mesh = meshio.as_mesh(obj)
    st.update({'kind': 'mesh', **meshio.stats(mesh)})
    if mesh.is_volume:
        st['volume_mm3'] = float(mesh.volume) * (1e9 if input_units == 'm' else 1)
    w = []
    if not st.get("watertight", False):
        w.append("not watertight: not printable / booleans may fail; see post.watertight")
    if st.get("nonmanifold_edges"):
        w.append("has non-manifold edges; see post.repair")
    return {"stats": st, "warnings": w}


@tool("post.repair", level="usable",
      summary="Clean a mesh: merge duplicate vertices, drop degenerate/duplicate faces, fix non-manifold edges/vertices, close holes up to a size, reorient faces coherently, drop tiny components.",
      requires=["trimesh", "pymeshlab"],
      limits=["Does NOT guarantee watertightness (large holes, self-intersections remain) - use post.watertight for that.",
              "Flattens scenes to one mesh; UV textures are baked to vertex colors.",
              "Hole closing uses flat fan/ear triangulation; filled regions are not curvature-continuous."],
      params=[IN, OUT,
              P("max_hole_edges", "int", 100, min=0, max=100000, help="close boundary loops with <= this many edges (0 = do not close)"),
              P("min_component_ratio", "float", 0.0, min=0, max=1, help="drop connected components with fewer faces than ratio * largest")])
def repair(input, out, max_hole_edges, min_component_ratio):
    import trimesh

    mesh = meshio.load_mesh(input)
    before = meshio.stats(mesh)
    snap = capture_visual(mesh)
    m = trimesh.Trimesh(mesh.vertices, mesh.faces, process=True)  # merges exact duplicates
    m.update_faces(m.nondegenerate_faces())
    m.update_faces(m.unique_faces())
    m.remove_unreferenced_vertices()
    if not len(m.faces):
        raise ToolError('INPUT_INVALID', 'no non-degenerate faces to repair')
    ms = to_ml(m)
    for f, kw in [("meshing_remove_duplicate_vertices", {}), ("meshing_remove_null_faces", {}),
                  ("meshing_repair_non_manifold_edges", {"method": 0}), ("meshing_repair_non_manifold_vertices", {}),
                  ("meshing_remove_unreferenced_vertices", {})]:
        ms.apply_filter(f, **kw)
    if max_hole_edges > 0:
        try:
            ms.apply_filter("meshing_close_holes", maxholesize=int(max_hole_edges), selfintersection=False)
        except Exception as e:
            log(f"close_holes failed: {e}")
    try:
        ms.apply_filter("meshing_re_orient_faces_coherently")
    except Exception as e:
        log(f"reorient failed: {e}")
    r = from_ml(ms)
    if min_component_ratio > 0:
        comps = r.split(only_watertight=False)
        if len(comps) > 1:
            biggest = max(len(c.faces) for c in comps)
            keep = [c for c in comps if len(c.faces) >= min_component_ratio * biggest]
            r = trimesh.util.concatenate(keep)
    r.fix_normals()
    restore_visual(r, snap)
    files = meshio.save(r, out)
    after = meshio.stats(r)
    w = list(snap[2])
    if not after["watertight"]:
        w.append(f"still not watertight ({after['boundary_edges']} boundary edges); try larger max_hole_edges or post.watertight")
    return {"outputs": files, "warnings": w, "stats": {"before": before, "after": after}}


@tool("post.decimate", level="stable",
      summary="Quadric edge-collapse decimation to a target face count or ratio (pymeshlab, topology- and boundary-preserving options).",
      requires=["pymeshlab", "trimesh"],
      limits=["UV textures are baked to vertex colors (UV-preserving decimation not implemented).",
              "Face count is a target; result may differ slightly. preserve_topology may stop early on thin features."],
      params=[IN, OUT,
              P("target_faces", "int", None, min=4, help="absolute target; overrides ratio"),
              P("ratio", "float", 0.5, min=0.001, max=1.0, help="fraction of faces to keep"),
              P("preserve_boundary", "bool", True), P("preserve_topology", "bool", True),
              P("quality", "float", 0.3, min=0, max=1, help="triangle quality threshold (higher = rounder triangles)")])
def decimate(input, out, target_faces, ratio, preserve_boundary, preserve_topology, quality):
    mesh = meshio.load_mesh(input)
    n0 = len(mesh.faces)
    target = int(target_faces) if target_faces else max(4, int(n0 * ratio))
    snap = capture_visual(mesh)
    w = list(snap[2])
    if target >= n0:
        w.append(f"target {target} >= input faces {n0}; mesh unchanged")
        r = mesh
    else:
        ms = to_ml(meshio.welded(mesh))
        ms.apply_filter("meshing_decimation_quadric_edge_collapse", targetfacenum=target, qualitythr=float(quality),
                        preserveboundary=bool(preserve_boundary), preservetopology=bool(preserve_topology),
                        preservenormal=True, optimalplacement=True, autoclean=True)
        r = from_ml(ms)
        restore_visual(r, snap)
    files = meshio.save(r, out)
    st = meshio.stats(r)
    st.update({"input_faces": n0, "target_faces": target, "reduction": round(1 - len(r.faces) / n0, 4)})
    if abs(len(r.faces) - target) > max(50, 0.05 * target) and target < n0:
        w.append(f"reached {len(r.faces)} faces vs target {target}")
    return {"outputs": files, "stats": st, "warnings": w}


def voxel_remesh(mesh, resolution: int):
    from scipy import ndimage
    from skimage import measure

    ext = float(mesh.extents.max())
    if ext <= 0:
        raise ToolError("INPUT_INVALID", "mesh has zero extent")
    pitch = ext / resolution
    vox = mesh.voxelized(pitch)
    vox = vox.fill()
    mat = np.pad(vox.matrix.astype(np.float32), 2)
    mat = ndimage.gaussian_filter(mat, 0.7)
    v, f, _, _ = measure.marching_cubes(mat, 0.5)
    v = v - 2  # undo padding
    T = vox.transform
    v = (T[:3, :3] @ v.T).T + T[:3, 3]
    import trimesh

    r = trimesh.Trimesh(v, f[:, ::-1], process=True)
    r.fix_normals()
    return r


@tool("post.watertight", level="usable",
      summary="Make a mesh watertight. method=fill closes holes topologically (keeps detail, may fail); method=voxel remeshes via voxelization + marching cubes (always watertight, loses detail below resolution); auto tries fill then voxel.",
      requires=["trimesh", "pymeshlab", "scikit-image", "scipy"],
      limits=["voxel: features thinner than ~2 voxels vanish or fuse; sharp edges are rounded; open surfaces (planes, single-sided cloth) get thickened into slabs or vanish.",
              "voxel memory ~ 12 bytes x resolution^3 (~0.7 GB at the 384 cap); refused when that exceeds 60% of free RAM.",
              "Appearance is transferred by nearest-vertex color; textures become vertex colors."],
      params=[IN, OUT, P("method", "str", "auto", choices=["auto", "fill", "voxel"]),
              P("resolution", "int", 160, min=16, max=384, help="voxel grid size along the longest axis"),
              P("target_faces", "int", None, min=100, help="decimate the voxel result to this many faces")])
def watertight(input, out, method, resolution, target_faces):
    import trimesh

    mesh = meshio.load_mesh(input)
    snap = capture_visual(mesh)
    w = list(snap[2])
    used = None
    r = None
    if method in ("auto", "fill"):
        ms = to_ml(trimesh.Trimesh(mesh.vertices, mesh.faces, process=True))
        for f, kw in [("meshing_remove_duplicate_vertices", {}), ("meshing_remove_duplicate_faces", {}),
                      ("meshing_remove_null_faces", {}),
                      ("meshing_repair_non_manifold_edges", {"method": 0}), ("meshing_repair_non_manifold_vertices", {})]:
            ms.apply_filter(f, **kw)
        try:
            ms.apply_filter("meshing_close_holes", maxholesize=100000, selfintersection=False)
        except Exception as e:
            log(f"close_holes: {e}")
        r = from_ml(ms)
        comps = r.split(only_watertight=False)
        if len(comps) > 1:
            total = sum(len(c.faces) for c in comps)
            frag = [c for c in comps if not c.is_watertight and len(c.faces) < 0.01 * total]
            if frag:
                r = trimesh.util.concatenate([c for c in comps if not (not c.is_watertight and len(c.faces) < 0.01 * total)])
                w.append(f"dropped {len(frag)} small open fragment(s) ({sum(len(c.faces) for c in frag)} faces) that cannot be closed")
        r.fix_normals()
        used = "fill"
        if not r.is_watertight:
            if method == "fill":
                raise ToolError("PROCESSING_FAILED", "hole filling did not produce a watertight mesh",
                                hint="use method=voxel", details=meshio.stats(r))
            r = None
    if r is None:
        need_mb = (resolution + 4) ** 3 * 4 * 3 / 1e6  # float32 grid + filter copy + bool
        avail = available_ram_mb()
        if avail > 0 and need_mb > avail * 0.6:
            raise ToolError("RESOURCE_LIMIT", f"voxel resolution {resolution} needs ~{need_mb:.0f} MB, {avail} MB available",
                            hint="lower resolution")
        r = voxel_remesh(mesh, int(resolution))
        used = "voxel"
        if target_faces and len(r.faces) > target_faces:
            ms = to_ml(r)
            ms.apply_filter("meshing_decimation_quadric_edge_collapse", targetfacenum=int(target_faces),
                            preservetopology=True, preserveboundary=True, optimalplacement=True)
            r = from_ml(ms)
            r.fix_normals()
        w.append(f"voxel remesh at resolution {resolution}: detail below {mesh.extents.max() / resolution:.4g} units is lost")
    restore_visual(r, snap)
    st = meshio.stats(r)
    st["method_used"] = used
    if not st.get('watertight'):
        raise ToolError("PROCESSING_FAILED", "result is not watertight", details=st)
    return {"outputs": meshio.save(r, out), "stats": st, "warnings": w}


UNITS = {"m": 1.0, "cm": 0.01, "mm": 0.001, "in": 0.0254, "ft": 0.3048}
UP_TO_Y = {  # rotation matrices mapping the given up-axis to +Y (right-handed)
    "y": np.eye(3),
    "z": np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]], dtype=float),
    "-z": np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]], dtype=float),
    "x": np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1]], dtype=float),
    "-x": np.array([[0, 1, 0], [-1, 0, 0], [0, 0, 1]], dtype=float),
    "-y": np.diag([1.0, -1.0, -1.0]),
}


@tool("post.normalize", level="stable",
      summary="Normalize units, up-axis, scale and origin. Operates on the whole scene: textures, materials and hierarchy are preserved.",
      requires=["trimesh"],
      limits=["Does not infer orientation from content: you must state input_up (no automatic 'which way is up' detection).",
              "glTF/GLB is Y-up by spec; output_up=z is meant for STL/OBJ consumers (CAD, slicers)."],
      params=[IN, OUT,
              P("input_units", "str", "m", choices=list(UNITS)), P("input_up", "str", "y", choices=list(UP_TO_Y)),
              P("output_up", "str", "y", choices=["y", "z"]),
              P("scale_mode", "str", "none", choices=["none", "fit_longest", "fit_height"]),
              P("target", "float", 1.0, min=1e-9, help="target size in meters for fit_longest / fit_height"),
              P("origin", "str", "bottom_center", choices=["none", "center", "bottom_center", "min_corner"])])
def normalize(input, out, input_units, input_up, output_up, scale_mode, target, origin):
    import trimesh

    obj = meshio.load_any(input)
    scene = obj if isinstance(obj, trimesh.Scene) else trimesh.Scene(obj)
    if not scene.geometry:
        raise ToolError("INPUT_INVALID", "empty scene")
    M = np.eye(4)
    M[:3, :3] = UP_TO_Y[input_up] * UNITS[input_units]
    scene.apply_transform(M)
    b = scene.bounds
    ext = b[1] - b[0]
    s = 1.0
    if scale_mode == "fit_longest":
        s = target / max(float(ext.max()), 1e-12)
    elif scale_mode == "fit_height":
        if ext[1] <= 1e-12:
            raise ToolError("INPUT_INVALID", "mesh has zero height; cannot fit_height")
        s = target / float(ext[1])
    S = np.eye(4)
    S[:3, :3] *= s
    scene.apply_transform(S)
    b = scene.bounds
    c = (b[0] + b[1]) / 2
    shift = {"none": np.zeros(3), "center": -c, "bottom_center": np.array([-c[0], -b[0][1], -c[2]]), "min_corner": -b[0]}[origin]
    T = np.eye(4)
    T[:3, 3] = shift
    scene.apply_transform(T)
    if output_up == "z":
        R = np.eye(4)
        R[:3, :3] = UP_TO_Y["z"].T
        scene.apply_transform(R)
    files = meshio.save(scene, out)
    b = scene.bounds
    return {"outputs": files, "stats": {"scale_applied": s * UNITS[input_units], "bbox_min": b[0].round(6).tolist(),
                                        "bbox_max": b[1].round(6).tolist(), "extents": (b[1] - b[0]).round(6).tolist()}}


@tool("post.convert", level="stable",
      summary="Convert between glb/gltf/obj/stl/ply/off (trimesh, keeps materials where the format can). fbx/usd/usdz/blend/abc go through Blender if installed.",
      requires=["trimesh", "(blender for fbx/usd)"],
      limits=["STL/OFF have no materials; OBJ keeps textures via .mtl; PLY keeps vertex colors only.",
              "Blender path: only available after `setup.sh --with-blender`; FBX/USD materials are best-effort.",
              "Input formats: glb gltf obj stl ply off 3mf dae (+ fbx/usd/blend via Blender)."],
      params=[IN, OUT])
def convert(input, out):
    from . import blender

    in_ext = os.path.splitext(input)[1].lower()
    out_ext = os.path.splitext(out)[1].lower()
    if out_ext in meshio.BLENDER_WRITE or in_ext in (".fbx", ".usd", ".usda", ".usdc", ".usdz", ".blend", ".abc"):
        res = blender.run_script("convert", {"input": os.path.abspath(input), "out": os.path.abspath(out)})
        return {"outputs": [out], "stats": {"backend": "blender", **res}}
    obj = meshio.load_any(input)
    files = meshio.save(obj, out)
    w = []
    if out_ext in (".stl", ".off"):
        w.append("materials/colors dropped (format has none)")
    return {"outputs": files, "stats": {"backend": "trimesh"}, "warnings": w}


@tool("post.pc2mesh", level="experimental",
      summary="Point cloud -> surface mesh via Open3D screened Poisson (or ball pivoting), with normal estimation and low-density trimming.",
      requires=["open3d"],
      limits=["Needs a DENSE, reasonably uniform cloud. On sparse SfM clouds (video.sfm output) results are blobby and over-smoothed.",
              "Poisson invents surface in unobserved regions; density trimming removes some but not all of it.",
              "Normals orientation is estimated; inside-out patches can appear."],
      params=[P("input", "path_in", required=True, help="point cloud .ply (or any mesh; its vertices are used)"), OUT,
              P("method", "str", "poisson", choices=["poisson", "ball_pivot"]),
              P("depth", "int", 8, min=4, max=11),
              P("trim", "float", 3.0, min=0, help="remove Poisson surface farther than trim * mean point spacing from any input point (0 = off)"),
              P("voxel_downsample", "float", 0.0, min=0, help="downsample voxel size in input units (0 = off)")])
def pc2mesh(input, out, method, depth, trim, voxel_downsample):
    o3d = require("open3d")
    import trimesh

    pts, cols = meshio.load_points(input)
    if len(pts) < 100:
        raise ToolError("INPUT_INVALID", f"only {len(pts)} points; need >= 100")
    pc = o3d.geometry.PointCloud(o3d.utility.Vector3dVector(pts))
    if cols is not None:
        pc.colors = o3d.utility.Vector3dVector(cols.astype(np.float64) / 255.0)
    if voxel_downsample > 0:
        pc = pc.voxel_down_sample(voxel_downsample)
    reduced = np.asarray(pc.points)
    if len(reduced) < 100:
        raise ToolError('INPUT_INVALID', f'only {len(reduced)} points after downsampling; need >= 100')
    diag = float(np.linalg.norm(np.ptp(reduced, axis=0)))
    if diag <= 0:
        raise ToolError('INPUT_INVALID', 'point cloud has zero extent')
    pc.estimate_normals(o3d.geometry.KDTreeSearchParamHybrid(radius=diag * 0.03, max_nn=30))
    pc.orient_normals_consistent_tangent_plane(15)
    spacing = float(np.mean(np.asarray(pc.compute_nearest_neighbor_distance())))
    if method == "poisson":
        mesh, _ = o3d.geometry.TriangleMesh.create_from_point_cloud_poisson(pc, depth=int(depth))
        if trim > 0:
            # Distance-based trimming: quantile-of-density trimming punches random holes in uniform clouds.
            from scipy.spatial import cKDTree

            d, _ = cKDTree(np.asarray(pc.points)).query(np.asarray(mesh.vertices), k=1)
            mesh.remove_vertices_by_mask(d > trim * spacing)
        mesh = mesh.crop(pc.get_axis_aligned_bounding_box())
    else:
        mesh = o3d.geometry.TriangleMesh.create_from_point_cloud_ball_pivoting(
            pc, o3d.utility.DoubleVector([spacing * 1.5, spacing * 3, spacing * 6]))
    mesh.remove_unreferenced_vertices()  # keeps vertex colors aligned
    V, F = np.asarray(mesh.vertices), np.asarray(mesh.triangles)
    if len(F) == 0:
        raise ToolError("PROCESSING_FAILED", "surface reconstruction produced no faces")
    tm = trimesh.Trimesh(V, F, process=False)
    # Estimated normals can come out globally inward; signed volume is a reliable sign test even for nearly-closed surfaces.
    if tm.volume < 0:
        tm.invert()
    if mesh.has_vertex_colors():
        tm.visual = trimesh.visual.ColorVisuals(tm, vertex_colors=(np.asarray(mesh.vertex_colors) * 255).astype(np.uint8))
    files = meshio.save(tm, out)
    return {"outputs": files, "stats": {"input_points": len(pts), **meshio.stats(tm)},
            "warnings": ["experimental: verify with render.preview"]}


@tool("post.bevel", level="usable",
      summary="Bevel sharp edges of any mesh with Blender's Bevel modifier (angle-limited), e.g. to soften CSG/hard-surface output.",
      requires=["blender (setup.sh --with-blender)"],
      limits=["Requires Blender binary; returns DEPENDENCY_MISSING otherwise.",
              "Can self-intersect on edges shorter than 2*width; output may need post.inspect.",
              "Materials are re-exported by Blender's glTF exporter (PBR colors preserved, vertex colors best-effort)."],
      params=[IN, OUT, P("width", "float", 0.01, min=1e-6, help="bevel width in scene units"),
              P("segments", "int", 3, min=1, max=12), P("angle", "float", 30.0, min=1, max=180, help="only edges sharper than this (degrees)")])
def bevel(input, out, width, segments, angle):
    from . import blender

    res = blender.run_script("bevel", {"input": os.path.abspath(input), "out": os.path.abspath(out),
                                       "width": width, "segments": segments, "angle": angle})
    mesh = meshio.load_mesh(out).copy()
    mesh.merge_vertices(merge_tex=True, merge_norm=True)  # Blender's exporter splits verts at sharp edges
    st = {**res, **meshio.stats(mesh)}
    w = [] if st.get("watertight") else ["bevelled mesh is not watertight (overlapping bevels on short edges?)"]
    return {"outputs": [out], "stats": st, "warnings": w}
