"""sys.doctor: report which capabilities are actually usable right now."""
from __future__ import annotations

import importlib
import os
import platform
import shutil

from .core import P, available_ram_mb, cache_dir, tool

MODULES = ["numpy", "scipy", "trimesh", "manifold3d", "pymeshlab", "fast_simplification", "open3d", "cv2", "PIL",
           "skimage", "shapely", "pycolmap", "pyrender", "OpenGL", "rembg", "onnxruntime", "torch", "transformers", "picopie",
           "lxml", "collada"]  # the last two: trimesh's .3mf / .dae readers

TOOL_NEEDS = {
    "gen.primitive": ["manifold3d", "trimesh"],
    "gen.csg": ["manifold3d", "trimesh"],
    "gen.extrude": ["manifold3d", "trimesh"],
    "gen.hardsurface": ["manifold3d", "trimesh"],
    "gen.scene": ["manifold3d", "trimesh"],
    "gen.forma": ["forma"],
    "gen.forma_spec": ["forma"],
    "post.features": ["forma"],
    "gen.voxel": ["picopie", "fast_simplification"],
    "post.voxel_remesh": ["picopie", "fast_simplification"],
    "post.thicken": ["picopie", "fast_simplification"],
    "post.hollow": ["picopie", "fast_simplification"],
    "post.inspect": ["trimesh"],
    "post.normalize": ["trimesh"],
    "post.convert": ["trimesh"],
    "post.repair": ["trimesh", "pymeshlab"],
    "post.decimate": ["trimesh", "pymeshlab"],
    "post.watertight": ["trimesh", "pymeshlab", "skimage", "scipy"],
    "post.pc2mesh": ["trimesh", "open3d"],
    "post.bevel": ["trimesh", "blender"],
    "render.preview": ["pyrender", "osmesa"],
    "render.turntable": ["pyrender", "osmesa"],
    "img.silhouette": ["cv2", "manifold3d"],
    "img.relief": ["torch", "transformers"],
    "img.triposr": ["torch", "transformers", "triposr_weights"],
    "video.frames": ["ffmpeg", "ffprobe", "cv2"],
    "video.sfm": ["pycolmap"],
    "ext.image_to_3d": ["FAL_KEY"],
    "look.library": [],
    "look.apply": ["trimesh"],
    "render.studio": ["blender"],
    "blender.script": ["blender"],
    "render.web": ["web"],
    "web.package": [],
    "qa.check": ["trimesh", "scipy", "shapely"],
    "pipe.run": [],
    "sys.doctor": [],
    "live.validate": ["three_live"],
    "live.compile": ["three_live", "numpy"],
    "live.render": ["three_live", "PIL"],
    "live.sim": ["three_live"],
    "xr.traits": ["numpy"],
    "xr.check": ["numpy"],
    "xr.usdz": ["three_live", "numpy"],
    "tripo.plan": ["tripo"],
    "tripo.balance": ["tripo", "tripo_key"],
    "tripo.generate": ["tripo", "tripo_key", "numpy"],
    "tripo.task": ["tripo", "tripo_key", "numpy"],
    "ship.check": ["numpy"],
    "ship.bundle": ["numpy"],
    "ship.verify": [],
}


def _osmesa_ok():
    try:
        import numpy as np
        import pyrender
        import trimesh

        s = pyrender.Scene()
        s.add(pyrender.Mesh.from_trimesh(trimesh.creation.box()))
        P_ = np.eye(4)
        P_[2, 3] = 3
        s.add(pyrender.PerspectiveCamera(yfov=0.8), pose=P_)
        r = pyrender.OffscreenRenderer(32, 32)
        _, d = r.render(s)
        r.delete()
        return bool((d > 0).any())
    except Exception:
        return False


@tool("sys.doctor", level="stable",
      summary="Probe the environment: hardware, importable modules (+versions), offscreen GL, ffmpeg, Blender, model weights, external API keys (presence only). Run first in a new sandbox.",
      params=[P("render_check", "bool", True,
                help="try a 32px OSMesa render; false leaves capabilities.osmesa and the tools that need it null (not probed)"),
              P("fast", "bool", False, help="discover installed modules without importing them or rendering")])
def doctor(render_check=True, fast=False):
    from .blender import find_blender
    from .gen_forma import FORMA_VERSION, forma_version
    from .img_triposr import paths
    from . import live as _live
    from . import tripo as _tripo
    from . import web as _web

    from importlib.util import find_spec

    mods = {}
    if fast:
        render_check = False
    for m in MODULES:
        try:
            if fast:
                mods[m] = "installed (not imported)" if find_spec(m) is not None else None
                continue
            x = importlib.import_module(m)
            mods[m] = getattr(x, "__version__", "ok")
        except Exception as e:
            mods[m] = None
            mods[m + "_error"] = str(e)[:160]
    src, md = paths()
    du = shutil.disk_usage(cache_dir())
    caps = {
        "osmesa": _osmesa_ok() if render_check else None,
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "ffprobe": shutil.which("ffprobe") is not None,
        "blender": find_blender(),
        "forma": forma_version(),
        "triposr_weights": os.path.isfile(os.path.join(md, "model.ckpt")) and os.path.isdir(os.path.join(src, "tsr")),
        "FAL_KEY": bool(os.environ.get("FAL_KEY")),
        "cuda": False,
        "node": shutil.which("node"),
        "three": _web.three_version(),
        "web": bool(shutil.which("node") and _web.node_modules() and _web.three_dir()),
        "three_live": _live.find_cli(),
        "tripo": _tripo.find_cli(),
        "tripo_key": _tripo.key_present(),
    }
    if fast:
        caps["cuda"] = None
    elif mods.get("torch"):
        import torch
        caps["cuda"] = bool(torch.cuda.is_available())
    have = {k: bool(v) for k, v in mods.items() if not k.endswith("_error")}
    have.update({k: bool(v) for k, v in caps.items()})
    unprobed = set() if render_check else {"osmesa"}  # skipped is not the same as missing

    if fast:
        unprobed.update(m for m in MODULES if mods.get(m))

    def _ready(needs):
        if not all(have.get(n, False) for n in needs if n not in unprobed):
            return False
        return None if unprobed.intersection(needs) else True

    ready = {t: _ready(needs) for t, needs in TOOL_NEEDS.items()}
    w = [f"{t}: unavailable (needs {', '.join(n for n in needs if not have.get(n) and n not in unprobed)})"
         for t, needs in TOOL_NEEDS.items() if ready[t] is False]
    if unknown := sorted(t for t, r in ready.items() if r is None):
        w.append(f"render_check=false: {sorted(unprobed)} not probed, tools_ready is null (unknown) for {unknown}")
    if caps["forma"] and caps["forma"] != FORMA_VERSION:
        w.append(f"forma {caps['forma']} != pinned {FORMA_VERSION}: Forma-Pipe syntax may differ from gen.forma_spec docs")
    from .core import REGISTRY

    if undeclared := sorted(set(REGISTRY) - set(TOOL_NEEDS)):
        w.append(f"tools with no dependency declaration: {undeclared}")
    if stale := sorted(set(TOOL_NEEDS) - set(REGISTRY)):
        w.append(f"TOOL_NEEDS declares tools that are not registered: {stale}")
    return {"stats": {
        "python": platform.python_version(), "cpus": os.cpu_count(), "ram_available_mb": available_ram_mb(),
        "cache_dir": cache_dir(), "cache_free_gb": round(du.free / 1e9, 1),
        "modules": mods, "capabilities": caps, "tools_ready": ready}, "warnings": w}
