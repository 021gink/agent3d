#!/usr/bin/env python3
"""End-to-end selftest: every registered tool is invoked through the real CLI (bin/a3d), exactly as an agent would.

  bin/a3d is not used for this script itself; run with the toolkit venv:
    ~/.cache/agent3d/venv/bin/python tests/selftest.py [--quick] [--core-only] [--only substr] [--out DIR]

Checks per case: exit code matches the error code contract, stdout is one JSON document, every reported output
exists and is non-empty, plus case-specific assertions (watertight, volume, determinism, ...).
--quick skips the slow ML/SfM cases (img.triposr, video.sfm).
--core-only additionally skips every case that needs an optional dependency (forma, Blender, torch, OSMesa,
ffmpeg, pycolmap), so the suite is runnable on a bare core install.
Cases whose dependencies are missing are reported SKIP, not FAIL. A case that consumes an artifact produced by
another case re-runs that producer on demand, so --only works on an empty output directory.
The suite FAILS if any registered tool has no case. After the cases it runs tests/repo_checks.py (shell scripts,
launchers, examples, docs); a failed check fails the suite like a failed case. Writes <out>/selftest_report.json.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
A3D = os.path.join(ROOT, "bin", "a3d")
sys.path.insert(0, ROOT)

from agent3d.core import EXIT_CODES as EXIT  # noqa: E402  (single source of truth for the exit-code contract)

# Dependencies probed through sys.doctor (stats.modules / stats.capabilities). Everything not listed in OPTIONAL
# ships with the core requirements.txt.
OPTIONAL = {"forma", "blender", "torch", "transformers", "triposr_weights", "osmesa", "ffmpeg", "pycolmap", "web",
            "three_live", "tripo"}
LIVE_CASES = ("live_validate", "live_validate_strict", "live_validate_syntax", "live_compile_glb", "live_compile_usdz",
              "live_compile_glb_to_glb", "live_render", "live_sim", "live_sim_expect_fail", "xr_usdz", "xr_usdz_gate",
              "xr_live_roundtrip")
TRIPO_CASES = ("tripo_plan", "tripo_balance", "tripo_generate", "tripo_generate_reuse_out", "tripo_guard", "tripo_nowait",
               "tripo_resume", "tripo_failed", "tripo_broke", "tripo_bad_task")
NEEDS = {
    **{c: ("three_live",) for c in LIVE_CASES},
    **{c: ("tripo",) for c in TRIPO_CASES},
    "look_blender": ("blender",), "studio": ("blender",), "studio_turntable_gif": ("blender",), "blender_script": ("blender",),
    "look_blender_flat": ("blender",), "inspect_3mf": ("lxml",), "inspect_dae": ("collada",),
    "web_render": ("web",), "web_package_offline": ("web",),
    "forma_flange": ("forma",), "forma_flange_repeat": ("forma",), "forma_step": ("forma",),
    "forma_ply_via_glb": ("forma",), "forma_strict_fail": ("forma",), "forma_syntax_err": ("forma",),
    "forma_nothing": ("forma",), "forma_spec": ("forma",), "features": ("forma",),
    "bevel": ("blender",),
    "preview": ("osmesa",), "turntable_mp4": ("osmesa", "ffmpeg"),
    "relief": ("torch", "transformers"),
    "triposr": ("torch", "transformers", "triposr_weights"),
    "frames": ("ffmpeg",), "sfm": ("pycolmap", "ffmpeg"),
}
# Which arg names name an output vs an input file; used to rebuild missing prerequisites for --only.
OUT_KEYS = ("out", "render", "draw", "out_dir")
IN_KEYS = ("input", "script_file", "allow_import_dir")
# Extra environment variables for single cases (case id -> {NAME: value}); filled by cases().
CASE_ENV: dict[str, dict[str, str]] = {}


TL_SCENE = """\
const steel = new THREE.MeshStandardMaterial({ color: 0x9aa4b1, metalness: 0.9, roughness: 0.3 });
const gear = new THREE.Mesh(new THREE.Mechanical.SpurGearGeometry({ teeth: 24, module: 0.004, faceWidth: 0.012, bore: 0.008 }), steel);
gear.name = 'gear';
gear.position.set(0, 0.006, 0);
gear.userData.xr = { grab: '1-hand', dimensions: true, explode: { direction: [0, 1, 0], distance: 0.1 } };
gear.userData.interactivity = { onSelect: [{ action: 'toggleTransform', property: 'rotation', from: [0,0,0,1], to: [0,0.7071,0,0.7071], duration: 0.5 }] };
scene.add(gear);
const base = new THREE.Mesh(new THREE.BoxGeometry(0.2, 0.01, 0.2), new THREE.MeshStandardMaterial({ color: 0x1e293b }));
base.name = 'base';
base.position.set(0, -0.005, 0);
scene.add(base);
"""


def a3d(tool, args: dict, timeout=900, extra_env=None, cwd=None):
    argv = [A3D, tool]
    for k, v in args.items():
        argv += [f"--{k}", v if isinstance(v, str) else json.dumps(v)]
    env = {**os.environ, **(extra_env or {})}
    env.pop("FAL_KEY", None) if tool == "ext.image_to_3d" else None
    t0 = time.monotonic()
    p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env, cwd=cwd)
    try:
        res = json.loads(p.stdout)
    except json.JSONDecodeError:
        res = {"ok": False, "_stdout_not_json": p.stdout[-500:], "_stderr": p.stderr[-1500:]}
    return p.returncode, res, time.monotonic() - t0


def path_without(work, *names):
    """A PATH equal to the current one minus `names`: one folder of symlinks to every other executable, so bash,
    env and python stay reachable even when the hidden tool lives in /usr/bin next to them."""
    shadow = os.path.join(work, "_path_without_" + "_".join(names))
    os.makedirs(shadow, exist_ok=True)
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not os.path.isdir(d):
            continue
        for f in os.listdir(d):
            src, dst = os.path.join(d, f), os.path.join(shadow, f)
            if f in names or os.path.lexists(dst) or not (os.path.isfile(src) and os.access(src, os.X_OK)):
                continue
            os.symlink(src, dst)
    return shadow


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def mesh_stats(res):
    st = res.get("stats", {})
    return st.get("mesh", st)


def wt(res):
    assert mesh_stats(res).get("watertight") is True, f"not watertight: {mesh_stats(res).get('boundary_edges')} boundary edges"


def close(a, b, rel, what):
    assert abs(a - b) <= rel * abs(b), f"{what}: {a} vs expected {b} (+-{rel:.0%})"


def glb_look(path):
    """(baseColorFactor of material 0, NORMAL array of primitive 0 or None), read straight from the GLB chunks."""
    from agent3d import glbio

    doc, blob = glbio.read_glb(path)
    normal = doc["meshes"][0]["primitives"][0]["attributes"].get("NORMAL")
    return (doc["materials"][0]["pbrMetallicRoughness"]["baseColorFactor"],
            None if normal is None else glbio.read_accessor(doc, blob, normal))


def make_assets(d):
    """Synthetic inputs: logo PNG, textured image, open mesh."""
    import numpy as np
    import trimesh
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (512, 512), "white")
    dr = ImageDraw.Draw(img)
    import math

    pts = [(256 + (200 if i % 2 == 0 else 85) * math.cos(math.pi / 5 * i - math.pi / 2),
            256 + (200 if i % 2 == 0 else 85) * math.sin(math.pi / 5 * i - math.pi / 2)) for i in range(10)]
    dr.polygon(pts, fill=(200, 40, 40))
    dr.ellipse((226, 226, 286, 286), fill="white")  # hole
    img.save(os.path.join(d, "star.png"))

    # Otsu's threshold equals the foreground level on a pure two-tone image; regression guard for gray <= t.
    flat = Image.new("RGB", (400, 300), "white")
    ImageDraw.Draw(flat).rectangle((120, 80, 280, 220), fill=(88, 88, 88))
    flat.save(os.path.join(d, "two_tone.png"))

    rng = np.random.default_rng(0)
    tex = Image.new("RGB", (512, 512), (120, 110, 100))
    dt = ImageDraw.Draw(tex)
    for _ in range(400):
        x, y, r = rng.integers(0, 512), rng.integers(0, 512), rng.integers(4, 28)
        dt.ellipse((x - r, y - r, x + r, y + r), fill=tuple(int(c) for c in rng.integers(0, 255, 3)))
    tex.save(os.path.join(d, "texture.png"))

    s = trimesh.creation.icosphere(3, radius=0.5)
    keep = s.vertices[s.faces].mean(axis=1)[:, 1] < 0.25
    trimesh.Trimesh(s.vertices, s.faces[keep]).export(os.path.join(d, "open_cap.stl"))

    tmp = trimesh.creation.box((1, 1, 1))
    pc = trimesh.PointCloud(tmp.sample(4000, return_index=False) if hasattr(tmp, "sample") else tmp.vertices)
    pc.export(os.path.join(d, "points.ply"))

    # Workspace-jail fixtures: one manifold mesh inside the jail directory, one outside it.
    os.makedirs(os.path.join(d, "jail"), exist_ok=True)
    tmp.export(os.path.join(d, "jail", "inside.glb"))
    tmp.export(os.path.join(d, "outside_jail.glb"))
    # .3mf / .dae are read through lxml / pycollada; without them the inspect_3mf / inspect_dae cases are SKIP (NEEDS).
    for kind in ("3mf", "dae"):
        try:
            data = tmp.export(file_type=kind)
        except ImportError:
            continue
        with open(os.path.join(d, f"box.{kind}"), "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode("utf-8"))

    # qa.check fixture: a base resting on y=0, a lid touching it, and a Z-axis screw (r=0.03)
    # centred at y=0.8 -> lowest point 0.77 above ground, 0.32 above the lid top (0.45).
    base = trimesh.creation.box((1.0, 0.4, 0.6))
    base.apply_translation((0, 0.2, 0))
    lid = trimesh.creation.box((0.9, 0.05, 0.5))
    lid.apply_translation((0, 0.425, 0))
    screw = trimesh.creation.cylinder(radius=0.03, height=0.1)
    screw.apply_translation((0.3, 0.8, 0))
    trimesh.Scene({"base": base, "lid": lid, "screw": screw}).export(os.path.join(d, "qa_float.glb"))

    # three-live fixtures: a grabbable/selectable gear on a base, a syntax error, an unknown userData.xr key.
    with open(os.path.join(d, "tl_scene.js"), "w") as f:
        f.write(TL_SCENE)
    with open(os.path.join(d, "tl_bad.js"), "w") as f:
        f.write("const m = new THREE.Mesh(new THREE.BoxGeometry(1,1,1)\nscene.add(m);\n")
    with open(os.path.join(d, "tl_typo.js"), "w") as f:
        f.write("const m = new THREE.Mesh(new THREE.BoxGeometry(0.1,0.1,0.1), new THREE.MeshStandardMaterial());\n"
                "m.name = 'cube';\nm.position.y = 0.05;\nm.userData.xr = { grabb: true };\nscene.add(m);\n")
    # Tripo journals refuse reuse and bundles reject foreign files; start every run from clean directories.
    import shutil

    for sub in ("tripo_gen", "tripo_nowait", "tripo_fail", "tripo_broke", "tripo_guard", "bundle", "bundle_gate", "bundle_bad"):
        shutil.rmtree(os.path.join(d, sub), ignore_errors=True)

    with open(os.path.join(d, "twist.py"), "w") as f:
        f.write("for o in A3D_OBJECTS:\n    m = o.modifiers.new('tw', 'SIMPLE_DEFORM')\n    m.deform_method = 'TWIST'\n"
                "    m.angle = A3D_ARGS.get('angle', 0.5)\nA3D_RESULT['n'] = len(A3D_OBJECTS)\n")


def cases(o, quick):
    """(id, tool, args, expect_error_code|None, check(res)|None, slow)"""
    j = lambda *p: os.path.join(o, *p)  # noqa: E731
    C = []
    add = lambda *a, slow=False: C.append((*a, slow))  # noqa: E731

    # ---------------- sys
    add("doctor", "sys.doctor", {}, None, lambda r: r["stats"]["capabilities"])
    # `list` is a CLI command, not a tool: it goes through the same argv path an agent uses.
    add("list_category", "list", {"category": "xr"}, None,
        lambda r: assert_(sorted(t["name"] for t in r["tools"]) == ["xr.check", "xr.traits", "xr.usdz"], f"xr tools: {r['tools']}"))
    add("list_bad_category", "list", {"category": "nosuch"}, "BAD_ARGS", None)
    add("doctor_unprobed", "sys.doctor", {"render_check": "false"}, None,
        lambda r: assert_(r["stats"]["capabilities"]["osmesa"] is None
                          and not any("osmesa" in w and "unavailable" in w for w in r["warnings"]),
                          "render_check=false: OSMesa is unknown, not reported missing"))

    # ---------------- gen (manifold3d)
    add("primitive_box", "gen.primitive", {"shape": "rounded_box", "size": "1,0.5,0.8", "bevel": 0.05, "out": j("rbox.glb")}, None, wt)
    add("primitive_torus", "gen.primitive", {"shape": "torus", "radius": 0.5, "inner_radius": 0.15, "out": j("torus.glb")}, None,
        lambda r: (wt(r), close(r["stats"]["volume"], 2 * 3.14159 ** 2 * 0.5 * 0.15 ** 2, 0.03, "torus volume")))
    add("primitive_cube", "gen.primitive", {"shape": "box", "size": "0.1,0.1,0.1", "out": j("cube.glb")}, None, wt)
    csg = {"op": "difference", "children": [{"prim": "box", "size": [1, 1, 1]}, {"prim": "cylinder", "radius": 0.3, "height": 2}]}
    add("csg", "gen.csg", {"tree": csg, "out": j("csg.glb")}, None, wt)
    add("csg_repeat", "gen.csg", {"tree": csg, "out": j("csg2.glb")}, None, wt)
    add("primitive_gltf", "gen.primitive", {"shape": "box", "out": j("box.gltf")}, None,
        lambda r: assert_(r["outputs"][0].endswith(".gltf") and len(r["outputs"]) > 1, f"main file first, then sidecars: {r['outputs']}"))
    # A path inside a JSON spec is not a typed path parameter: the tool itself has to keep it inside A3D_WORKSPACE.
    jail = {"A3D_WORKSPACE": j("jail")}
    CASE_ENV.update(csg_mesh_jail_ok=jail, csg_mesh_jail=jail)
    add("csg_mesh_jail_ok", "gen.csg", {"tree": {"mesh": j("jail", "inside.glb")}, "out": j("jail", "leaf.glb")}, None, wt)
    add("csg_mesh_jail", "gen.csg", {"tree": {"mesh": j("outside_jail.glb")}, "out": j("jail", "x.glb")}, "BAD_ARGS", None)
    add("extrude", "gen.extrude", {"polygon": [[0, 0], [1, 0], [1, 1], [0.5, 1.5], [0, 1]], "height": 0.2, "edge": "chamfer",
                                   "edge_size": 0.02, "out": j("extrude.stl")}, None, wt)
    add("hardsurface_gear", "gen.hardsurface", {"preset": "gear", "out": j("gear.glb")}, None, wt)
    add("hardsurface_pipe", "gen.hardsurface", {"preset": "pipe", "out": j("pipe.glb")}, None, None)
    add("scene", "gen.scene", {"spec": {"ground": {"size": [6, 6]}, "objects": [
        {"name": "crate", "source": {"kind": "hardsurface", "preset": "crate"}, "place_on_ground": True,
         "array": {"count": [3, 1, 1], "spacing": [1.2, 0, 0]}},
        {"name": "rocks", "scatter": {"source": {"kind": "rock", "radius": 0.3}, "count": 8, "area": [[-2.5, -2.5], [2.5, 2.5]],
                                      "min_distance": 0.6}}]}, "out": j("scene.glb")}, None, None)

    # ---------------- gen (Forma)
    flange = ('units("mm")\nflange = box(80, 40, 8) | bevel(vertical, 4) | cut(cyl(10, 20))\n'
              '  | cut(cyl(3, 20), at=[(-30,-12,0),(-30,12,0),(30,-12,0),(30,12,0)])')
    add("forma_flange", "gen.forma", {"script": flange, "unit": "mm", "out": j("flange.glb"), "render": j("flange.png"),
                                      "draw": j("flange.svg")}, None,
        lambda r: (wt(r), close(r["stats"]["mesh"]["extents"][0], 0.08, 0.001, "flange width (m)"),
                   assert_(r["stats"]["parts"]["flange"]["genus"] == 5, "5 through-holes -> genus 5")))
    add("forma_flange_repeat", "gen.forma", {"script": flange, "unit": "mm", "out": j("flange2.glb")}, None, None)
    add("forma_step", "gen.forma", {"script": "a = gear(20, m=0.002, h=0.01, bore=0.005)", "out": j("gear.step")}, None,
        lambda r: assert_(open(j("gear.step")).read(13) == "ISO-10303-21;", "STEP header"))
    add("forma_ply_via_glb", "gen.forma", {"script": "a = torus(0.5, 0.1) | subsurf(1)", "out": j("ftorus.ply")}, None, None)
    add("forma_strict_fail", "gen.forma", {"script": "a = box(1,1,1) | cut(box(2,2,2))", "out": j("x.glb")}, "PROCESSING_FAILED", None)
    add("forma_syntax_err", "gen.forma", {"script": "a = box(1,1", "out": j("x.glb")}, "INPUT_INVALID", None)
    add("forma_nothing", "gen.forma", {"script": "a = box(1,1,1)"}, "BAD_ARGS", None)
    add("forma_spec", "gen.forma_spec", {}, None, lambda r: assert_("box(" in r["stats"]["spec"], "spec mentions box("))

    # ---------------- gen (PicoGK)
    infill = {"op": "subtract", "children": [
        {"op": "infill", "cell": 6, "wall": 0.6, "skin": 1.2, "child": {"op": "smooth", "r": 2, "mode": "fillet", "child": {
            "op": "union", "children": [{"op": "box", "size": [40, 30, 10]}, {"op": "cylinder", "a": [0, 0, 0], "b": [0, 0, 25], "r": 8}]}}},
        {"op": "box", "center": [0, -20, 10], "size": [60, 40, 40]}]}
    add("voxel_infill", "gen.voxel", {"tree": infill, "voxel_mm": 0.4, "out": j("voxel_infill.glb")}, None, wt)
    add("voxel_beams_mm", "gen.voxel", {"tree": {"op": "beams", "beams": [[[0, 0, 0], [20, 0, 0], 1.5], [[20, 0, 0], [20, 20, 20], 1.5, 0.8]],
                                                  "spheres": [[[0, 0, 0], 3]]}, "out_units": "mm", "out": j("beams.stl")}, None, wt)
    add("voxel_sphere_volume", "gen.voxel", {"tree": {"op": "sphere", "r": 10}, "voxel_mm": 0.2, "out_units": "mm", "out": j("vsphere.stl")}, None,
        lambda r: (wt(r), close(r["stats"]["volume"], 4 / 3 * 3.14159 * 1000, 0.01, "sphere volume mm3")))
    add("voxel_empty", "gen.voxel", {"tree": {"op": "subtract", "children": [{"op": "sphere", "r": 5}, {"op": "sphere", "r": 10}]},
                                     "out": j("x.glb")}, "PROCESSING_FAILED", None)
    add("voxel_bad_op", "gen.voxel", {"tree": {"op": "teapot"}, "out": j("x.glb")}, "BAD_ARGS", None)
    add("voxel_too_big", "gen.voxel", {"tree": {"op": "sphere", "r": 1000}, "voxel_mm": 0.1, "out": j("x.glb")}, "RESOURCE_LIMIT", None)

    # ---------------- post
    add("inspect", "post.inspect", {"input": j("torus.glb")}, None, None)
    add("inspect_3mf", "post.inspect", {"input": j("box.3mf")}, None, lambda r: assert_(r["stats"]["faces"] == 12, "3MF box read back"))
    add("inspect_dae", "post.inspect", {"input": j("box.dae")}, None, lambda r: assert_(r["stats"]["faces"] == 12, "COLLADA box read back"))
    add("features", "post.features", {"input": j("flange.glb"), "unit": "mm"}, None,
        lambda r: assert_(sorted(round(c["diameter"]) for c in r["stats"]["features"]["cylinders"]) == [6, 6, 6, 6, 20], "bores 4x6 + 20 mm"))
    add("repair", "post.repair", {"input": j("open_cap.stl"), "out": j("repaired.glb")}, None, None)
    add("decimate", "post.decimate", {"input": j("voxel_infill.glb"), "out": j("decimated.glb"), "target_faces": 20000}, None, None)
    add("watertight_fill", "post.watertight", {"input": j("open_cap.stl"), "out": j("wt_fill.glb"), "method": "fill"}, None, wt)
    add("watertight_voxel", "post.watertight", {"input": j("open_cap.stl"), "out": j("wt_voxel.glb"), "method": "voxel"}, None, wt)
    add("voxel_remesh", "post.voxel_remesh", {"input": j("torus.glb"), "out": j("torus_remesh.glb"), "offset": 0.02}, None, wt)
    add("voxel_remesh_open", "post.voxel_remesh", {"input": j("open_cap.stl"), "out": j("x.glb")}, "INPUT_INVALID", None)
    add("thicken", "post.thicken", {"input": j("open_cap.stl"), "out": j("cap_solid.stl"), "thickness": 0.03, "resolution": 200}, None, wt)
    add("hollow", "post.hollow", {"input": j("cube.glb"), "out": j("cube_hollow.glb"), "wall": 0.004, "resolution": 200}, None,
        lambda r: (wt(r), close(r["stats"]["volume_ratio"], 1 - 0.92 ** 3, 0.03, "hollow volume ratio")))
    add("hollow_gyroid", "post.hollow", {"input": j("cube.glb"), "out": j("cube_gyroid.glb"), "wall": 0.004, "infill": "gyroid",
                                         "cell": 0.02, "resolution": 160}, None, wt)
    add("normalize", "post.normalize", {"input": j("beams.stl"), "out": j("beams_norm.glb"), "input_units": "mm", "input_up": "z",
                                        "scale_mode": "none"}, None, None)
    add("convert", "post.convert", {"input": j("csg.glb"), "out": j("csg.obj")}, None, None)
    # Cases run with cwd = <out>: a relative out must give relative sidecars too (one path form per result).
    same_form = lambda r: assert_(all(p.startswith("rel/") for p in r["outputs"]) and len(r["outputs"]) > 1,
                                  f"main file and sidecars in the caller's path form: {r['outputs']}")
    add("rel_gltf_sidecars", "gen.primitive", {"shape": "box", "out": "rel/box.gltf"}, None, same_form)
    add("rel_obj_sidecars", "post.convert", {"input": j("csg.glb"), "out": "rel/csg.obj"}, None, same_form)
    # ffmpeg hidden from PATH: render.studio must refuse an .mp4 before it looks for Blender or renders a frame.
    add("studio_mp4_no_ffmpeg", "render.studio", {"input": j("csg.glb"), "out": j("studio.mp4"), "frames": "2"},
        "DEPENDENCY_MISSING", lambda r: assert_("ffmpeg" in r["error"]["message"], f"names ffmpeg: {r['error']}"))
    CASE_ENV["studio_mp4_no_ffmpeg"] = {"PATH": path_without(o, "ffmpeg")}
    add("pc2mesh", "post.pc2mesh", {"input": j("points.ply"), "out": j("pc_mesh.ply")}, None, None)
    add("bevel", "post.bevel", {"input": j("csg.glb"), "out": j("csg_bevel.glb"), "width": 0.02}, None, None)
    add("missing_input", "post.inspect", {"input": j("does_not_exist.glb")}, "INPUT_NOT_FOUND", None)
    add("bad_choice", "post.watertight", {"input": j("torus.glb"), "out": j("x.glb"), "method": "magic"}, "BAD_ARGS", None)

    # ---------------- render
    add("preview", "render.preview", {"input": j("voxel_infill.glb"), "out": j("voxel_infill_sheet.png")}, None, None)
    add("turntable_mp4", "render.turntable", {"input": j("csg.glb"), "out": j("turntable.mp4"), "frames": 48, "elevation": 25}, None, None)

    # ---------------- look-dev / QA / three.js / pipeline
    add("look_library", "look.library", {}, None,
        lambda r: assert_("painted_metal" in r["stats"]["materials"] and "studio" in r["stats"]["rigs"], "library lists presets and rigs"))
    add("look_trimesh", "look.apply", {"input": j("scene.glb"), "out": j("scene_tm.glb"), "palette": "scifi", "backend": "trimesh"}, None,
        lambda r: assert_(r["stats"]["materials"], "trimesh backend assigned materials"))
    add("look_blender", "look.apply", {"input": j("gear.glb"), "out": j("gear_look.glb"), "palette": "industrial",
                                       "bake_size": 256, "bevel": 0.004}, None,
        lambda r: assert_(r["stats"]["baked"] and r["stats"]["uv_unwrapped"], "procedural channels baked + UVs"))
    # looks.py colours are sRGB hex and glTF factors are linear: both back ends write the same factor (#808080 -> 0.216).
    grey = {"input": j("cube.glb"), "palette": "none", "materials": {"*": "#808080"}}
    add("look_trimesh_linear", "look.apply", {**grey, "out": j("cube_grey_tm.glb"), "backend": "trimesh"}, None,
        lambda r: close(glb_look(r["outputs"][0])[0][0], 0.2159, 0.02, "trimesh backend base colour factor"))
    add("look_blender_flat", "look.apply", {**grey, "out": j("cube_grey_bl.glb"), "backend": "blender", "bake": "false"}, None,
        lambda r: (close(glb_look(r["outputs"][0])[0][0], 0.2159, 0.02, "Blender backend base colour factor"),
                   assert_(float(abs(glb_look(r["outputs"][0])[1]).max(axis=1).min()) > 0.999,
                           "a cube keeps flat faces: its 90-degree edges are sharper than smooth_angle")))
    add("look_bad_palette", "look.apply", {"input": j("gear.glb"), "out": j("x.glb"), "palette": "neon"}, "BAD_ARGS", None)
    add("look_bad_material", "look.apply", {"input": j("gear.glb"), "out": j("x.glb"), "materials": {"*": "unobtainium"},
                                            "backend": "trimesh"}, "BAD_ARGS", None)
    add("qa_floating", "qa.check", {"input": j("qa_float.glb")}, None,
        lambda r: (assert_(not r["stats"]["checks"]["no_floating_parts"], "floating screw detected"),
                   close(r["stats"]["floating"][0]["lift_m"], 0.77, 0.02, "screw height above ground"),
                   close(r["stats"]["floating"][0]["gap_m"], 0.32, 0.08, "screw gap to lid")))
    add("qa_gear", "qa.check", {"input": j("gear.glb"), "symmetry": "x"}, None,
        lambda r: assert_(r["stats"]["checks"]["no_floating_parts"] and r["stats"]["checks"]["stable"], f"gear: {r['stats']['hints']}"))
    add("qa_baked", "qa.check", {"input": j("gear_look.glb"), "require_uv": "true", "require_materials": "true"}, None,
        lambda r: assert_(r["stats"]["parts"] == 1 and r["stats"]["passed"],
                          f"UV seams must not split a baked part: parts={r['stats']['parts']} hints={r['stats']['hints']}"))
    add("studio", "render.studio", {"input": j("gear_look.glb"), "out": j("gear_studio.png"), "width": 320, "height": 240,
                                    "samples": 8}, None, lambda r: assert_(r["stats"]["image"]["mean_luminance"] > 0.05, "not black"))
    add("studio_turntable_gif", "render.studio", {"input": j("gear.glb"), "out": j("gear_tt.gif"), "mode": "clay", "rig": "turntable",
                                                  "frames": 4, "width": 160, "height": 120, "samples": 4}, None, None)
    add("studio_bad_ext", "render.studio", {"input": j("gear.glb"), "out": j("x.jpg")}, "BAD_ARGS", None)
    add("blender_script", "blender.script", {"script_file": j("twist.py"), "input": j("gear.glb"), "out": j("gear_twist.glb"),
                                             "script_args": {"angle": 0.5}}, None,
        lambda r: assert_(r["stats"]["result"]["n"] >= 1, "script saw imported objects"))
    add("web_render", "render.web", {"input": j("gear_look.glb"), "out": j("gear_web.png"), "views": 2, "width": 320, "height": 240}, None,
        lambda r: assert_(r["stats"]["three"]["textures"] > 0 and r["stats"]["three"]["meshes_without_uv"] == 0, "baked maps reach three.js"))
    add("web_render_stl", "render.web", {"input": j("extrude.stl"), "out": j("x.png")}, "INPUT_INVALID", None)
    add("web_package", "web.package", {"input": j("gear.glb"), "out_dir": j("gear_site"), "offline": "false"}, None,
        lambda r: assert_("cdn.jsdelivr.net" in Path(r["outputs"][0]).read_text(encoding="utf-8"), "CDN importmap"))
    draco = Path(o, "gear_site_offline", "three", "examples", "jsm", "libs", "draco", "gltf")
    add("web_package_offline", "web.package", {"input": j("gear.glb"), "out_dir": j("gear_site_offline"), "offline": "true"}, None,
        lambda r: assert_(sorted(p.name for p in draco.iterdir()) == ["draco_decoder.js", "draco_decoder.wasm", "draco_wasm_wrapper.js"],
                          f"only the Draco decoder is vendored: {sorted(p.name for p in draco.iterdir())}"))
    add("pipe", "pipe.run", {"workdir": j("pipe"), "steps": [
        {"id": "p", "tool": "gen.primitive", "args": {"shape": "rounded_box", "size": "0.2,0.1,0.1", "bevel": 0.01, "out": "p.glb"}},
        {"tool": "qa.check", "args": {"input": "${p.outputs.0}"}}]}, None,
        lambda r: assert_(r["stats"]["ok_steps"] == 2, "both steps ran"))
    add("pipe_bad_ref", "pipe.run", {"steps": [{"tool": "qa.check", "args": {"input": "${nope.outputs.0}"}}]}, "BAD_ARGS", None)

    # ---------------- image / video
    add("silhouette", "img.silhouette", {"input": j("star.png"), "out": j("star.glb"), "edge": "round", "edge_size": 0.002}, None, wt)
    add("silhouette_twotone", "img.silhouette", {"input": j("two_tone.png"), "out": j("two_tone.glb"), "edge": "round",
                                                 "edge_size": 0.002}, None, wt)
    add("relief", "img.relief", {"input": j("texture.png"), "out": j("relief.glb"), "grid": 128}, None, None)
    add("frames", "video.frames", {"input": j("turntable.mp4"), "out_dir": j("frames"), "count": 24}, None, None)
    add("ext_unavailable", "ext.image_to_3d", {"input": j("star.png"), "out": j("x.glb")}, "EXTERNAL_UNAVAILABLE", None)
    add("triposr", "img.triposr", {"input": j("star.png"), "out": j("triposr.glb"), "resolution": 128}, None, None, slow=True)
    add("sfm", "video.sfm", {"input": j("turntable.mp4"), "out_dir": j("sfm"), "frames": 36}, None, None, slow=True)
    # ---------------- XR traits / readiness (core) and three-live
    add("xr_traits", "xr.traits", {"input": j("gear.glb"), "out": j("gear_xr.glb"),
                                   "traits": {"*": {"grab": "1-hand", "dimensions": True}}}, None,
        lambda r: assert_(all(set(v) >= {"grab", "dimensions"} for v in r["stats"]["xr_traits"].values()), "traits on mesh nodes"))
    add("xr_traits_unknown", "xr.traits", {"input": j("gear.glb"), "out": j("x.glb"), "traits": {"*": {"billbord": True}}},
        "BAD_ARGS", None)
    add("xr_traits_no_node", "xr.traits", {"input": j("gear.glb"), "out": j("x.glb"), "traits": {"nope": {"grab": True}}},
        "BAD_ARGS", None)
    add("xr_check", "xr.check", {"input": j("gear_xr.glb")}, None,
        lambda r: assert_(r["stats"]["checks"]["structure"] and r["stats"]["checks"]["self_contained"], f"{r['stats']['errors']}"))
    add("xr_check_gate", "xr.check", {"input": j("gear_xr.glb"), "tri_budget": 10, "fail": "true"}, "INPUT_INVALID", None)
    add("live_validate", "live.validate", {"input": j("tl_scene.js")}, None,
        lambda r: assert_(r["stats"]["valid"] and r["stats"]["counts"]["error"] == 0, "scene validates"))
    add("live_validate_strict", "live.validate", {"input": j("tl_typo.js"), "fail_on": "warning"}, "INPUT_INVALID", None)
    add("live_validate_syntax", "live.validate", {"input": j("tl_bad.js")}, "INPUT_INVALID", None)
    add("live_compile_glb", "live.compile", {"input": j("tl_scene.js"), "out": j("tl_scene.glb")}, None,
        lambda r: assert_("gear" in r["stats"]["xr_traits"], "userData.xr reaches extras.xr"))
    add("live_compile_usdz", "live.compile", {"input": j("tl_scene.js"), "out": j("tl_scene.usdz")}, None,
        lambda r: assert_(r["stats"]["root_is_usd"] and not r["stats"]["compressed_entries"], "valid USDZ package"))
    add("live_compile_glb_to_glb", "live.compile", {"input": j("gear.glb"), "out": j("x.glb")}, "BAD_ARGS", None)
    add("live_render", "live.render", {"input": j("tl_scene.js"), "out": j("tl_sheet.png"), "grid": "true"}, None,
        lambda r: assert_(r["stats"]["size"] and r["stats"]["size"][0] >= 512, "sheet rendered"))
    add("live_sim", "live.sim", {"input": j("tl_scene.js"), "duration": 1.0, "actions": [{"at": 0.2, "type": "select", "target": "gear"}],
                                 "snapshot_frames": "0,30,60", "out_strip": j("tl_strip.png"), "expect_events": ["select:gear"]}, None, None)
    add("live_sim_expect_fail", "live.sim", {"input": j("tl_scene.js"), "duration": 0.5, "expect_events": ["select:gear"]},
        "INPUT_INVALID", None)
    add("xr_live_roundtrip", "live.sim", {"input": j("gear_xr.glb"), "duration": 0.5}, None,
        lambda r: assert_(any(e.startswith("xrTrait:grab:") for e in r["stats"]["triggered_events"]),
                          f"three-live reads traits written by xr.traits: {r['stats']['triggered_events']}"))
    add("xr_usdz", "xr.usdz", {"input": j("gear_xr.glb"), "out": j("gear_xr.usdz")}, None,
        lambda r: assert_(r["stats"]["readiness_passed"] and r["stats"]["root_is_usd"], "gated USDZ"))
    add("xr_usdz_gate", "xr.usdz", {"input": j("beams.stl"), "out": j("x.usdz")}, "BAD_ARGS", None)

    # ---------------- Tripo (real tripo-cli against tests/tripo_mock.py; never the real service)
    tp = {"input": "a small brass gear"}
    add("tripo_plan", "tripo.plan", {**tp, "scenario": "ar-web"}, None,
        lambda r: assert_(r["stats"]["generation_credits_estimate"] and "USDZ" in r["stats"]["deliverables"], "plan + estimate"))
    add("tripo_balance", "tripo.balance", {}, None, lambda r: assert_(r["stats"]["balance"] == 1000, "mock balance"))
    add("tripo_generate", "tripo.generate", {**tp, "out": j("tripo_gen")}, None,
        lambda r: assert_(r["stats"]["status"] == "success" and r["stats"]["triangles"] > 0, "model downloaded and checked"))
    add("tripo_generate_reuse_out", "tripo.generate", {**tp, "out": j("tripo_gen")}, "BAD_ARGS", None)
    add("tripo_guard", "tripo.generate", {**tp, "out": j("tripo_guard"), "max_credits": 1}, "RESOURCE_LIMIT", None)
    add("tripo_nowait", "tripo.generate", {**tp, "out": j("tripo_nowait"), "wait": "false"}, None,
        lambda r: assert_(r["stats"]["task_id"] and r["outputs"][0].endswith("tripo_task.json"), "journaled"))
    add("tripo_resume", "tripo.task", {"out": j("tripo_nowait"), "wait": "true", "download": "true"}, None,
        lambda r: assert_(r["stats"]["status"] == "success" and r["stats"]["journaled"] and r["stats"].get("triangles"), "resumed"))
    add("tripo_failed", "tripo.generate", {"input": "FAIL please", "out": j("tripo_fail")}, "PROCESSING_FAILED", None)
    add("tripo_broke", "tripo.generate", {"input": "BROKE please", "out": j("tripo_broke")}, "RESOURCE_LIMIT", None)
    add("tripo_bad_task", "tripo.task", {"task_id": "00000000-0000-0000-0000-000000000000"}, "BAD_ARGS", None)

    # ---------------- ship (core)
    add("ship_check", "ship.check", {"input": j("gear_xr.glb"), "preset": "xr", "require_traits": "true"}, None,
        lambda r: assert_(r["stats"]["passed"], f"gear ships to xr: {r['stats']['errors']}"))
    add("ship_check_gate", "ship.check", {"input": j("gear.glb"), "preset": "xr", "require_traits": "true", "fail": "true"},
        "INPUT_INVALID", None)
    add("ship_bundle", "ship.bundle", {"files": [j("gear_xr.glb"), j("star.png")], "out_dir": j("bundle"), "preset": "xr"}, None,
        lambda r: assert_(r["stats"]["files"] == 2 and r["stats"]["gates"]["gear_xr.glb"]["passed"], "bundled with gate"))
    add("ship_bundle_missing", "ship.bundle", {"files": [j("star.png"), j("no_such_file.png")], "out_dir": j("bundle_bad")},
        "INPUT_NOT_FOUND", None)
    add("ship_bundle_gate", "ship.bundle", {"files": [j("gear_xr.glb")], "out_dir": j("bundle_gate"), "preset": "mobile"}, None,
        lambda r: assert_(r["stats"]["gates"]["gear_xr.glb"]["passed"], "mobile gate"))
    add("ship_verify", "ship.verify", {"bundle": j("bundle")}, None, lambda r: assert_(r["stats"]["ok"], "bundle verifies"))
    add("ship_verify_missing", "ship.verify", {"bundle": j("frames_nope")}, "INPUT_NOT_FOUND", None)
    return [c for c in C if not (quick and c[5])]


def assert_(cond, msg):
    assert cond, msg


def probe_deps():
    """Ask sys.doctor what is actually usable here -> {key: bool}."""
    _rc, res, _dt = a3d("sys.doctor", {"render_check": True})
    st = res.get("stats", {})
    have = {k: bool(v) for k, v in (st.get("modules") or {}).items() if not k.endswith("_error")}
    have.update({k: bool(v) for k, v in (st.get("capabilities") or {}).items()})
    return have


def artifact_graph(all_cases):
    """(producer_of, consumes) keyed by artifact basename and case id, derived from the cases' own arguments."""
    producer = {}
    for cid, _tool, args, *_ in all_cases:
        for k, v in args.items():
            if k in OUT_KEYS and isinstance(v, str):
                producer.setdefault(os.path.basename(v), cid)
    consumes = {}
    for cid, _tool, args, *_ in all_cases:
        for k, v in args.items():
            if k in IN_KEYS and isinstance(v, str):
                b = os.path.basename(v)
                if producer.get(b, cid) != cid:
                    consumes.setdefault(cid, set()).add(b)
    return producer, consumes


# Output suffixes that imply an optional encoder, whatever the tool: a case writing one must say so in NEEDS, or it
# FAILs instead of SKIPping on a host without it.
SUFFIX_NEEDS = {".mp4": "ffmpeg"}


def harness_problems(all_cases):
    """Static consistency of the case table itself (NEEDS vs what each case writes)."""
    problems = []
    for cid, _tool, args, expect, *_ in all_cases:
        for k, v in args.items():
            if k in OUT_KEYS and isinstance(v, str) and expect is None:
                dep = SUFFIX_NEEDS.get(os.path.splitext(v)[1].lower())
                if dep and dep not in NEEDS.get(cid, ()):
                    problems.append(f"case {cid} writes {os.path.basename(v)} but NEEDS[{cid!r}] lacks {dep!r}")
    return problems


def judge(cid, tool, expect, check, rc, res, cwd="."):
    """-> list of problems (empty means PASS). Relative outputs are resolved against the cwd the case ran in."""
    problems = []
    if "_stdout_not_json" in res:
        problems.append(f"stdout is not JSON: {res['_stdout_not_json']!r} stderr: {res['_stderr'][-400:]!r}")
    elif expect is None:
        if not res.get("ok"):
            problems.append(f"expected ok, got {res.get('error')}")
        elif rc != 0:
            problems.append(f"ok but exit code {rc}")
        for p in res.get("outputs", []):
            f = os.path.join(cwd, p)
            if not os.path.isfile(f) or os.path.getsize(f) == 0:
                problems.append(f"output missing/empty: {p}")
        if res.get("ok") and check:
            try:
                check(res)
            except AssertionError as e:
                problems.append(f"check failed: {e}")
            except Exception as e:  # noqa: BLE001
                problems.append(f"check crashed: {e.__class__.__name__}: {e}")
    else:
        code = (res.get("error") or {}).get("code")
        if res.get("ok") or code != expect:
            problems.append(f"expected error {expect}, got ok={res.get('ok')} code={code}")
        if rc != EXIT[expect]:
            problems.append(f"expected exit {EXIT[expect]}, got {rc}")
    return problems


def start_tripo_mock(d):
    """Serve a tiny model through tests/tripo_mock.py and point every child tripo-cli at it with a fake key.
    The real TRIPO_API_KEY / base URL are always overridden, so the selftest can never spend credits."""
    import trimesh

    import tripo_mock

    model = os.path.join(d, "tripo_fixture.glb")
    box = trimesh.creation.box((0.1, 0.1, 0.1))
    box.apply_translation((0, 0.05, 0))
    box.export(model)
    with open(model, "rb") as f1, open(os.path.join(d, "star.png"), "rb") as f2:
        srv = tripo_mock.start(f1.read(), f2.read())
    os.environ.update(TRIPO_API_KEY="tsk_selftest_not_a_real_key", TRIPO_API_BASE_URL=srv.base_url,
                      TRIPO_HOME=os.path.join(d, "tripo_home"))
    return srv


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="skip img.triposr and video.sfm (several minutes on CPU)")
    ap.add_argument("--core-only", action="store_true", help="also skip cases needing an optional dependency")
    ap.add_argument("--only", default="", help="run only case ids containing this substring (prerequisites are rebuilt)")
    ap.add_argument("--out", default=os.path.join(os.environ.get("TMPDIR", "/tmp"), "a3d_selftest"))
    ap.add_argument("--require", default="", help="comma-separated case ids that must run (a SKIP counts as a failure); "
                                                   "CI uses it so an install gap cannot hide a dependency path")
    a = ap.parse_args()
    if not os.access(A3D, os.X_OK):  # every case would die with PermissionError; say what happened instead
        print(f"{A3D} is not executable. Archives and some editors drop the bit: chmod +x bin/a3d bin/a3d-mcp",
              file=sys.stderr)
        return 2
    a.out = os.path.abspath(a.out)  # the CLI processes below do not run in this process's working directory
    os.makedirs(a.out, exist_ok=True)
    make_assets(a.out)
    _mock = start_tripo_mock(a.out)  # daemon thread; lives until the process exits

    from agent3d.core import list_tools

    all_cases = cases(a.out, a.quick)
    covered = {c[1] for c in cases(a.out, False)}
    uncovered = sorted({t["name"] for t in list_tools()} - covered)
    have = probe_deps()
    producer, consumes = artifact_graph(all_cases)
    by_id = {c[0]: c for c in all_cases}

    report, fails, skipped = [], 0, 0
    harness = harness_problems(cases(a.out, False))
    for p in harness:
        print(f"FAIL harness: {p}", flush=True)
    fails += len(harness)
    ran: dict[str, str] = {}  # case id -> PASS | FAIL | SKIP

    def run_case(cid, depth=0):
        """Run a case and its missing prerequisites. Returns its status."""
        nonlocal fails, skipped
        if cid in ran:
            return ran[cid]
        cid_, tool, args, expect, check, _slow = by_id[cid]
        missing = [d for d in NEEDS.get(cid, ()) if not have.get(d)]
        if a.core_only and set(NEEDS.get(cid, ())) & OPTIONAL:
            missing = missing or [f"--core-only skips {sorted(set(NEEDS.get(cid, ())) & OPTIONAL)}"]
        if missing:
            ran[cid] = "SKIP"
            skipped += 1
            report.append({"id": cid, "tool": tool, "status": "SKIP", "seconds": 0.0, "problems": [],
                           "outputs": [], "level": None, "warnings": [], "skipped_because": missing})
            print(f"SKIP {cid:24s} {tool:20s} {'':7s}  missing: {', '.join(missing)}", flush=True)
            return "SKIP"
        for b in sorted(consumes.get(cid, ())):
            if not os.path.exists(os.path.join(a.out, b)) and depth < 8:
                pid = producer[b]
                if run_case(pid, depth + 1) != "PASS":
                    ran[cid] = "SKIP"
                    skipped += 1
                    report.append({"id": cid, "tool": tool, "status": "SKIP", "seconds": 0.0, "problems": [],
                                   "outputs": [], "level": None, "warnings": [],
                                   "skipped_because": [f"prerequisite case '{pid}' did not produce {b}"]})
                    print(f"SKIP {cid:24s} {tool:20s} {'':7s}  prerequisite '{pid}' unavailable", flush=True)
                    return "SKIP"
        # cwd = <out>: whatever a back-end CLI drops into its working directory (tripo-cli writes .tripo/context.json)
        # stays with the other test artifacts instead of landing in the repository.
        rc, res, dt = a3d(tool, args, extra_env=CASE_ENV.get(cid), cwd=a.out)
        problems = judge(cid, tool, expect, check, rc, res, cwd=a.out)
        status = "PASS" if not problems else "FAIL"
        ran[cid] = status
        fails += bool(problems)
        outs = res.get("outputs", [])
        print(f"{status} {cid:24s} {tool:20s} {dt:7.1f}s  " + ("; ".join(problems) if problems else
              (f"-> {os.path.basename(outs[0])}" if outs else (f"error {expect} as expected" if expect else ""))), flush=True)
        report.append({"id": cid, "tool": tool, "status": status, "seconds": round(dt, 2), "problems": problems,
                       "outputs": outs, "level": res.get("level"), "warnings": res.get("warnings", [])})
        return status

    for cid, *_ in all_cases:
        if a.only and a.only not in cid:
            continue
        run_case(cid)

    det = []
    for x, y in (("csg.glb", "csg2.glb"), ("flange.glb", "flange2.glb")):
        px, py = os.path.join(a.out, x), os.path.join(a.out, y)
        if os.path.isfile(px) and os.path.isfile(py):
            same = sha(px) == sha(py)
            det.append({"pair": [x, y], "byte_identical": same})
            print(f"{'PASS' if same else 'FAIL'} determinism {x} == {y}")
            fails += not same
    if uncovered and not a.only:
        print(f"FAIL coverage: tools without a selftest case: {uncovered}")
        fails += 1
    for cid in filter(None, (x.strip() for x in a.require.split(","))):
        if cid not in by_id:
            print(f"FAIL require: no case '{cid}'")
            fails += 1
        elif ran.get(cid) not in ("PASS", "FAIL"):  # a FAIL is already counted
            print(f"FAIL require: case '{cid}' did not run ({ran.get(cid, 'not selected')})")
            fails += 1
    repo = {}
    if not a.only:  # launchers, shell scripts, examples, docs: what no tool case can see
        import repo_checks

        repo = repo_checks.run_all()
        fails += repo_checks.report(repo)
    summary = {"passed": sum(r["status"] == "PASS" for r in report), "failed": fails, "skipped": skipped,
               "cases": len(report), "quick": a.quick, "core_only": a.core_only, "uncovered_tools": uncovered,
               "determinism": det, "repo_checks": repo, "results": report}
    with open(os.path.join(a.out, "selftest_report.json"), "w") as f:
        json.dump(summary, f, indent=2)
    print(f"\n{summary['passed']}/{len(report)} cases passed, {fails} failure(s), {skipped} skipped. "
          f"Report: {os.path.join(a.out, 'selftest_report.json')}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
