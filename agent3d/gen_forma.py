"""Forma backend (wrong-nebula/forma, pure-Rust polyhedral CAD kernel, GPL-3.0).

Forma is invoked strictly as an external binary over stdin/stdout (never linked), so the GPL does
not propagate into this toolkit. setup.sh downloads a pinned, checksum-verified static musl build.

Tools: gen.forma (Forma-Pipe script -> mesh/STEP/PNG/SVG), gen.forma_spec, post.features.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile

from .core import P, ToolError, cache_dir, log, tool
from . import meshio

FORMA_VERSION = "0.4.6"
NATIVE_OUT = {".glb", ".obj", ".stl", ".3mf", ".step"}
VIA_GLB_OUT = {".gltf", ".ply", ".off"}
VIEWS = ["quad", "front", "back", "right", "left", "top", "iso"]
UNITS = ["m", "cm", "mm", "um", "in", "ft"]
PART_KEYS = ("tris", "watertight", "non_manifold_edges", "boundary_edges", "genus", "components",
             "volume", "surface_area", "bbox_min", "bbox_max", "size")


def find_forma() -> str | None:
    for cand in (os.environ.get("A3D_FORMA"), os.path.join(cache_dir("bin"), "forma"), shutil.which("forma")):
        if cand:
            path = os.path.abspath(os.path.expanduser(cand))
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path  # eval runs in a private cwd
    return None


def _forma() -> str:
    exe = find_forma()
    if not exe:
        raise ToolError("DEPENDENCY_MISSING", "forma binary not found",
                        hint="run `bash setup.sh` (downloads pinned forma static binary) or set A3D_FORMA=/path/to/forma")
    return exe


def forma_version() -> str | None:
    exe = find_forma()
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
        return out.split()[-1] if out else None
    except Exception:
        return None


def _exec(args: list[str], stdin: str | None, timeout_s: int, cwd: str | None = None) -> tuple[int, str, str]:
    try:
        p = subprocess.run([_forma(), *args], input=stdin, capture_output=True, text=True, timeout=timeout_s, cwd=cwd)
    except subprocess.TimeoutExpired:
        raise ToolError("TIMEOUT", f"forma exceeded {timeout_s}s", hint="simplify the script (fewer booleans / lower segs / subsurf levels) or raise timeout_s")
    if p.stderr.strip():
        log("forma:", p.stderr.strip()[:2000])
    return p.returncode, p.stdout, p.stderr


def _parse_json(stdout: str) -> dict:
    s = stdout.strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        # tolerate any banner line before the JSON document
        i = s.find("{")
        try:
            return json.loads(s[i:]) if i >= 0 else {}
        except json.JSONDecodeError:
            return {}


def _raise_for(rc: int, obs: dict, stdout: str, stderr: str) -> None:
    msg = obs.get("error") or stderr.strip() or stdout.strip()[:500] or f"forma exited with {rc}"
    if rc == 2:
        raise ToolError("BAD_ARGS", f"forma CLI usage error: {msg}")
    if rc == 3:
        raise ToolError("PROCESSING_FAILED", f"strict manifold check failed: {msg}",
                        hint="the failing op was auto-rolled back; fix operands (overlap, thickness) or pass strict=false to keep a non-manifold result",
                        details={"forma": obs})
    raise ToolError("INPUT_INVALID", f"forma script error: {msg}",
                    hint="call gen.forma_spec for the language reference; errors cite the script line", details={"forma": obs})


@tool("gen.forma", level="usable",
      summary="Evaluate a Forma-Pipe CAD script (box|bevel|shell|cut, gears, threads, loft, sweep, text3d, patterns) with the Forma pure-Rust kernel. "
              "Strict watertight booleans, semantic edge selectors, analytic B-rep STEP export, zero-GPU studio render and dimensioned SVG blueprint. "
              "Best tool here for mechanical/hard-surface parts. Read gen.forma_spec first.",
      requires=["forma binary (setup.sh)"],
      limits=["Polyhedral kernel: curved faces are faceted (segs=); STEP lifts planes/cylinders/cones/spheres/tori analytically, freeform becomes planar facets.",
              "Output axes: .glb is meters +Y up (toolkit convention). .stl/.obj/.3mf/.step keep the script unit and +Z up (CAD convention).",
              "Without scene=true only the LAST modified part is exported/rendered.",
              "load() is disabled unless allow_import_dir is given (sandboxed by default).",
              "Organic/sculpted shapes are out of scope: use gen.voxel (implicit) or img.* tools.",
              "Third-party engine (GPL-3.0, v0.x): language may change between versions; the binary version is pinned in setup.sh."],
      params=[
          P("script", "str", None, help="Forma-Pipe source inline. Exactly one of script / script_file."),
          P("script_file", "path_in", None, help="path to a .forma script"),
          P("out", "path_out", None, help="mesh/CAD output: .glb .obj .stl .3mf .step (native) or .gltf .ply .off (via glb)"),
          P("render", "path_out", None, help="studio preview PNG (zero-GPU, ~3 ms)"),
          P("view", "str", "quad", choices=VIEWS),
          P("size", "int", 512, min=64, max=2048, help="preview PNG size in px"),
          P("draw", "path_out", None, help="3-view dimensioned SVG blueprint"),
          P("unit", "str", "m", choices=UNITS, help="model unit of the script numbers (scripts may also call units())"),
          P("scene", "bool", False, help="export/render ALL named parts (assembly) instead of only the last one"),
          P("strict", "bool", True, help="reject any op producing non-watertight / non-manifold geometry"),
          P("critique", "bool", False, help="run Forma's deterministic craftsmanship lint + assembly contact graph"),
          P("allow_import_dir", "dir_in", None, help="enable load() for meshes inside this directory"),
          P("timeout_s", "int", 60, min=1, max=3600),
      ])
def gen_forma(script, script_file, out, render, view, size, draw, unit, scene, strict, critique, allow_import_dir, timeout_s):
    if bool(script) == bool(script_file):
        raise ToolError("BAD_ARGS", "give exactly one of script / script_file")
    if not (out or render or draw):
        raise ToolError("BAD_ARGS", "nothing to produce: set at least one of out / render / draw")
    if script:
        src = script
    else:
        with open(script_file, encoding="utf-8") as f:
            src = f.read()
    warnings: list[str] = []

    tmpdir = tempfile.mkdtemp(prefix="a3d_forma_")
    try:
        args = ["eval", "--json", "--unit", unit, "--strict" if strict else "--no-strict"]
        args += ["--allow-import-dir", os.path.abspath(allow_import_dir)] if allow_import_dir else ["--no-fs"]
        if scene:
            args.append("--scene")
        if critique:
            args.append("--critique")
        convert_to = None
        if out:
            ext = os.path.splitext(out)[1].lower()
            if ext in NATIVE_OUT:
                args += ["--out", os.path.abspath(out)]
            elif ext in VIA_GLB_OUT:
                convert_to = out
                args += ["--out", os.path.join(tmpdir, "part.glb")]
            else:
                raise ToolError("BAD_ARGS", f"unsupported output {ext}", hint=f"use one of {sorted(NATIVE_OUT | VIA_GLB_OUT)}")
        if render:
            args += ["--render", os.path.abspath(render), "--view", view, "--size", str(size)]
        if draw:
            args += ["--draw", os.path.abspath(draw)]
        args.append("-")
        rc, so, se = _exec(args, src, timeout_s, cwd=tmpdir)
        obs = _parse_json(so)
        if rc != 0 or not obs.get("ok", False):
            _raise_for(rc, obs, so, se)

        outputs: list[str] = []
        if convert_to:
            outputs += meshio.save(meshio.load_any(os.path.join(tmpdir, "part.glb")), convert_to)
        elif out:
            outputs.append(out)
        outputs += [p for p in (render, draw) if p]
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    parts = {name: {k: v for k, v in info.items() if k in PART_KEYS} for name, info in (obs.get("parts") or {}).items()}
    for name, info in parts.items():
        if not info.get("watertight", True):
            warnings.append(f"part '{name}' is not watertight (strict=false)")
    warnings += [str(x) for x in obs.get("warnings") or []]
    stats = {"engine": "forma", "forma_version": forma_version(), "forma_elapsed_ms": round(float(obs.get("elapsed_ms", 0)), 3),
             "parts": parts, "diff": obs.get("diff")}
    for key in ("lint", "critique", "contacts", "sections", "features"):
        if key in obs:
            stats[key] = obs[key]
    if out and os.path.splitext(out)[1].lower() in (".glb", ".gltf", ".ply", ".off", ".obj", ".stl"):
        try:
            m = meshio.load_mesh(outputs[0]).copy()
            m.merge_vertices(merge_tex=True, merge_norm=True)  # Forma splits vertices at hard edges for flat shading
            stats["mesh"] = meshio.stats(m)
        except ToolError as e:
            warnings.append(f"post-export stats unavailable: {e.message}")
    return {"outputs": outputs, "stats": stats, "warnings": warnings}


@tool("gen.forma_spec", level="stable",
      summary="Return the Forma-Pipe language reference (~500 tokens) or a topic page / GBNF grammar. Read before writing gen.forma scripts.",
      requires=["forma binary (setup.sh)"],
      params=[P("topic", "str", None, choices=["deform", "curves", "uv", "remesh", "scene"]),
              P("gbnf", "bool", False, help="return the GBNF grammar for constrained decoding instead")])
def gen_forma_spec(topic, gbnf):
    args = ["spec"]
    if gbnf:
        args.append("--gbnf")
    elif topic:
        args += ["--topic", topic]
    rc, so, se = _exec(args, None, 15)
    if rc != 0:
        raise ToolError("PROCESSING_FAILED", f"forma spec failed: {se.strip() or so.strip()}")
    return {"stats": {"forma_version": forma_version(), "spec": so.strip(),
                      "conventions": "Forma scripts are Z-up. gen.forma converts .glb output to meters +Y up."}}


@tool("post.features", level="usable",
      summary="Extract CAD facts from a mesh with Forma: planes, bores/bosses (cylinders with radius/axis), symmetry, wall-thickness percentiles, watertight/genus invariants. "
              "Use to verify dimensions of generated parts without reading geometry.",
      requires=["forma binary (setup.sh)"],
      limits=["Feature recognition is heuristic: works on CAD-like faceted parts; scanned/organic meshes yield few or noisy features.",
              "Reads .glb/.obj/.stl only."],
      params=[P("input", "path_in", required=True, help=".glb/.obj/.stl"),
              P("unit", "str", "m", choices=UNITS,
                help="unit to report dimensions in: .glb numbers are meters (glTF) and are converted, .obj/.stl numbers are reported as stored"),
              P("up", "str", "auto", choices=["auto", "y", "z"], help="auto: glb is Y-up, stl/obj Z-up"),
              P("timeout_s", "int", 60, min=1, max=3600)])
def post_features(input, unit, up, timeout_s):
    ext = os.path.splitext(input)[1].lower()
    if ext not in (".glb", ".obj", ".stl"):
        raise ToolError("INPUT_INVALID", f"forma inspect reads .glb/.obj/.stl, not {ext}", hint="post.convert to .glb first")
    args = ["inspect", "--json", "--unit", unit]
    if up == "y":
        args.append("--yup")
    elif up == "z":
        args.append("--no-yup")
    args.append(os.path.abspath(input))
    rc, so, se = _exec(args, None, timeout_s)
    obs = _parse_json(so)
    if rc != 0 or obs.get("ok") is False:
        raise ToolError("INPUT_INVALID", f"forma inspect failed: {obs.get('error') or se.strip() or so.strip()[:300]}")
    obs.pop("ok", None)
    return {"stats": {"forma_version": forma_version(), **obs}}
