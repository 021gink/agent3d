"""Run headless Blender as a subprocess. Blender is optional (setup.sh --with-blender)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile

from .core import SETUP_SH, ToolError, cache_dir

SCRIPT = r'''
import bpy, json, os, sys, math
args = json.loads(sys.argv[sys.argv.index("--") + 1])
res_path = sys.argv[sys.argv.index("--") + 2]
bpy.ops.wm.read_factory_settings(use_empty=True)

def imp(p):
    e = os.path.splitext(p)[1].lower()
    if e in (".glb", ".gltf"): bpy.ops.import_scene.gltf(filepath=p)
    elif e == ".obj": bpy.ops.wm.obj_import(filepath=p)
    elif e == ".stl": bpy.ops.wm.stl_import(filepath=p)
    elif e == ".ply": bpy.ops.wm.ply_import(filepath=p)
    elif e == ".fbx": bpy.ops.import_scene.fbx(filepath=p)
    elif e in (".usd", ".usda", ".usdc", ".usdz"): bpy.ops.wm.usd_import(filepath=p)
    elif e == ".abc": bpy.ops.wm.alembic_import(filepath=p)
    elif e == ".blend": bpy.ops.wm.open_mainfile(filepath=p)
    else: raise SystemExit("unsupported input " + e)

def exp(p):
    e = os.path.splitext(p)[1].lower()
    if e == ".glb": bpy.ops.export_scene.gltf(filepath=p, export_format="GLB")
    elif e == ".gltf": bpy.ops.export_scene.gltf(filepath=p, export_format="GLTF_SEPARATE")
    elif e == ".obj": bpy.ops.wm.obj_export(filepath=p)
    elif e == ".stl": bpy.ops.wm.stl_export(filepath=p)
    elif e == ".ply": bpy.ops.wm.ply_export(filepath=p)
    elif e == ".fbx": bpy.ops.export_scene.fbx(filepath=p, path_mode="COPY", embed_textures=True)
    elif e in (".usd", ".usda", ".usdc", ".usdz"): bpy.ops.wm.usd_export(filepath=p)
    elif e == ".abc": bpy.ops.wm.alembic_export(filepath=p)
    elif e == ".blend": bpy.ops.wm.save_as_mainfile(filepath=p)
    else: raise SystemExit("unsupported output " + e)

imp(args["input"])
meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
if args["op"] == "bevel":
    import bmesh
    for o in meshes:
        if o.data.users > 1:
            o.data = o.data.copy()
        # glTF import splits vertices along flat-shaded edges; weld them or the bevel sees loose faces.
        bm = bmesh.new(); bm.from_mesh(o.data)
        bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-6)
        bm.to_mesh(o.data); bm.free()
        bpy.context.view_layer.objects.active = o
        m = o.modifiers.new("a3d_bevel", "BEVEL")
        m.width = args["width"]; m.segments = args["segments"]
        m.limit_method = "ANGLE"; m.angle_limit = math.radians(args["angle"])
        m.harden_normals = True
        o.select_set(True)
        bpy.ops.object.modifier_apply(modifier=m.name)
exp(args["out"])
tris = sum(sum(len(p.vertices) - 2 for p in o.data.polygons) for o in meshes)
with open(res_path, "w") as f:
    json.dump({"blender_version": bpy.app.version_string, "mesh_objects": len(meshes), "triangles_in_blender": tris}, f)
'''


def find_blender() -> str | None:
    cand = [os.environ.get("A3D_BLENDER"), os.path.join(cache_dir(), "blender", "blender"), shutil.which("blender")]
    for c in cand:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


PIPELINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bpy_scripts", "a3d_bpy.py")


def _require_blender() -> str:
    exe = find_blender()
    if not exe:
        raise ToolError("DEPENDENCY_MISSING", "Blender binary not found",
                        hint=f"bash {SETUP_SH} --with-blender (Blender 4.2 LTS) or set A3D_BLENDER=/path/to/blender")
    return exe


def run_pipeline(args: dict, timeout: int = 900) -> dict:
    """Run bpy_scripts/a3d_bpy.py with a JSON args file. Returns the script's result dict."""
    exe = _require_blender()
    with tempfile.TemporaryDirectory(prefix="a3d_bpy_") as td:
        ap = os.path.join(td, "args.json")
        rp = os.path.join(td, "result.json")
        with open(ap, "w") as f:
            json.dump(args, f)
        cmd = [exe, "--background", "--factory-startup", "--python-exit-code", "3", "--python", PIPELINE, "--", ap, rp]
        env = dict(os.environ)
        env.setdefault("OMP_NUM_THREADS", str(os.cpu_count() or 2))
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            raise ToolError("TIMEOUT", f"Blender exceeded {timeout}s", hint="lower samples/resolution/bake_size or raise timeout_s")
        if p.returncode != 0 or not os.path.isfile(rp):
            tail = (p.stdout + p.stderr)[-3000:]
            err = next((ln for ln in reversed(tail.splitlines()) if "Error" in ln or "error" in ln), "")
            raise ToolError("PROCESSING_FAILED", f"Blender pipeline failed (exit {p.returncode}): {err[:300]}",
                            details={"stages": args.get("stages"), "log_tail": tail})
        with open(rp) as f:
            return json.load(f)


def run_script(op: str, args: dict, timeout: int = 600) -> dict:
    exe = _require_blender()
    with tempfile.TemporaryDirectory() as td:
        sp = os.path.join(td, "s.py")
        rp = os.path.join(td, "r.json")
        with open(sp, "w") as f:
            f.write(SCRIPT)
        cmd = [exe, "--background", "--factory-startup", "--python-exit-code", "3", "--python", sp, "--",
               json.dumps({"op": op, **args}), rp]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ToolError("TIMEOUT", f"Blender timed out after {timeout}s")
        if p.returncode != 0 or not os.path.isfile(rp):
            tail = (p.stdout + p.stderr)[-2000:]
            raise ToolError("PROCESSING_FAILED", f"Blender {op} failed (exit {p.returncode})", details={"log_tail": tail})
        with open(rp) as f:
            return json.load(f)
