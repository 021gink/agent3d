"""img.triposr: single image -> 3D mesh with TripoSR on CPU (isolated subprocess)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

from .core import P, ToolError, available_ram_mb, cache_dir, tool
from . import meshio

MIN_RAM_MB = 2600


def paths():
    base = cache_dir()
    return os.path.join(base, "triposr_src"), os.path.join(base, "models", "triposr")


@tool("img.triposr", level="experimental",
      summary="Single object photo -> full 3D mesh with vertex colors using TripoSR (Stability/VAST, MIT) on CPU. ~1-2 min, peak ~3.3 GB RAM.",
      requires=["setup.sh --with-triposr (torch CPU, 1.6 GB weights)", ">= 2.6 GB free RAM"],
      limits=["Quality is a coarse blob-ish reconstruction: thin parts (chair legs, handles) get fused or lost; back side is hallucinated.",
              "Vertex colors only (no UV texture); colors are washed out.",
              "Resolution is capped at 224 on this 4 GB sandbox (256 was OOM-killed in probing even with encoder freed).",
              "Input must be a single centered object; background is removed with rembg u2netp.",
              "Deterministic for identical input on the same machine; not bit-identical across CPUs.",
              "Runs in a subprocess; an OOM kill is reported as RESOURCE_LIMIT."],
      params=[P("input", "path_in", required=True), P("out", "path_out", required=True),
              P("resolution", "int", 160, min=32, max=224, help="marching cubes grid"),
              P("foreground_ratio", "float", 0.85, min=0.3, max=1.0),
              P("remove_bg", "bool", True, help="run rembg; set false if the image is already RGBA-cut-out"),
              P("height", "float", 0.0, min=0, help="if > 0, scale so the object is this tall (m)"),
              P("timeout", "int", 900, min=60, max=3600)])
def triposr(input, out, resolution, foreground_ratio, remove_bg, height, timeout):
    src, md = paths()
    if not (os.path.isfile(os.path.join(md, "model.ckpt")) and os.path.isdir(os.path.join(src, "tsr"))):
        raise ToolError("DEPENDENCY_MISSING", "TripoSR source/weights not installed", hint="bash public/agent3d/setup.sh --with-triposr")
    ram = available_ram_mb()
    if 0 < ram < MIN_RAM_MB:
        raise ToolError("RESOURCE_LIMIT", f"only {ram} MB RAM available, TripoSR needs >= {MIN_RAM_MB} MB")
    with tempfile.TemporaryDirectory() as td:
        rp = os.path.join(td, "res.json")
        raw = os.path.join(td, "raw.glb")
        args = {"input": os.path.abspath(input), "out": raw, "resolution": resolution, "fg": foreground_ratio,
                "remove_bg": remove_bg, "src": src, "md": md, "u2net": cache_dir("models", "u2net"), "res": rp}
        env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        try:
            p = subprocess.run([sys.executable, "-m", "agent3d._triposr_worker", json.dumps(args)],
                               capture_output=True, text=True, timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            raise ToolError("TIMEOUT", f"TripoSR exceeded {timeout}s")
        if p.returncode in (-9, 137):
            raise ToolError("RESOURCE_LIMIT", "TripoSR worker was killed (out of memory)", hint="lower resolution")
        if p.returncode != 0 or not os.path.isfile(rp):
            raise ToolError("PROCESSING_FAILED", f"TripoSR worker failed (exit {p.returncode})", details={"stderr_tail": p.stderr[-2000:]})
        with open(rp) as f:
            res = json.load(f)
        mesh = meshio.load_mesh(raw)
    import numpy as np
    import trimesh

    # TripoSR native frame is Z-up, object facing -X; convert to glTF Y-up facing +Z (same as the official demo).
    mesh.apply_transform(trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0]))
    mesh.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [0, 1, 0]))
    b = mesh.bounds
    mesh.apply_translation([-(b[0][0] + b[1][0]) / 2, -b[0][1], -(b[0][2] + b[1][2]) / 2])
    if height > 0:
        mesh.apply_scale(height / max(mesh.extents[1], 1e-9))
    files = meshio.save(mesh, out)
    st = meshio.stats(mesh)
    st.update(res)
    w = ["experimental: verify with render.preview; consider post.decimate (output is dense marching-cubes)"]
    if not st.get("watertight"):
        w.append("output not watertight")
    return {"outputs": files, "stats": st, "warnings": w}
