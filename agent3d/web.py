"""three.js integration.

  render.web   screenshot an asset in real-time three.js (r170, PBR + RoomEnvironment IBL + AgX) inside headless Chromium
               via Playwright. Doubles as a web-compatibility check: reports what three.js actually loaded (triangles,
               materials, textures, extensions, draw calls) and every console error.
  web.package  write a deployable static viewer folder (index.html + viewer.js + model + vendored three or CDN importmap).

Runtime lookup (setup.sh --with-web installs both into $A3D_CACHE/web):
  A3D_WEB_NODE_MODULES  node_modules dir containing `playwright` and `three`
  A3D_THREE_DIR         explicit path to the three package (else <node_modules>/three)
  A3D_CHROMIUM          optional Chromium executable (else Playwright's managed browser)
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse

from .core import SETUP_SH, P, ToolError, cache_dir, tool
from . import looks

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web_assets")
THREE_VERSION = "0.170.0"
CDN = f"https://cdn.jsdelivr.net/npm/three@{THREE_VERSION}"
VIEW_ANGLES = {"front": (0, 10), "right": (90, 10), "back": (180, 10), "left": (270, 10), "iso": (35, 22),
               "iso_back": (215, 22), "top": (0, 85), "hero": (35, 14)}
VIEW_SETS = {1: ["hero"], 2: ["hero", "front"], 4: ["hero", "front", "right", "back"],
             6: ["hero", "front", "right", "back", "left", "top"], 8: list(VIEW_ANGLES)}


def node_modules() -> str | None:
    for cand in (os.environ.get("A3D_WEB_NODE_MODULES"), os.path.join(cache_dir("web"), "node_modules"),
                 os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "node_modules")):
        if cand and os.path.isdir(os.path.join(cand, "playwright")):
            return cand
    return None


def three_dir() -> str | None:
    cands = [os.environ.get("A3D_THREE_DIR")]
    nm = node_modules()
    if nm:
        cands.append(os.path.join(nm, "three"))
    cands.append(os.path.join(cache_dir("web"), "node_modules", "three"))
    for c in cands:
        if c and os.path.isfile(os.path.join(c, "build", "three.module.js")):
            return c
    return None


def three_version() -> str | None:
    d = three_dir()
    if not d:
        return None
    try:
        with open(os.path.join(d, "package.json")) as f:
            return json.load(f).get("version")
    except OSError:
        return None


def _config(rig: str, mode: str, background: str | None, title: str = "", autorotate: bool = False, framing: float = 1.15) -> dict:
    r = looks.rig(rig)
    cfg = {"rig": {"camera": r.get("camera", {}), "lights": r.get("lights", []), "web": r.get("web", {})},
           "mode": mode, "title": title, "autorotate": autorotate, "framing": framing}
    if background:
        cfg["background"] = looks._norm_hex(background)
    return cfg


@tool("render.web", level="usable",
      summary="Render an asset in real-time three.js r170 (PBR, RoomEnvironment IBL, AgX tone mapping, soft shadows) in headless Chromium via Playwright. "
              "Returns PNG view(s) plus what three.js actually loaded (triangles, materials, textures, glTF extensions, draw calls, console errors): "
              "use it to verify an asset is web/engine-ready and looks right outside Blender.",
      requires=["node", "playwright + chromium + three (setup.sh --with-web)"],
      limits=["SwiftShader software WebGL: ~1-4 s per view; huge meshes (> ~3M tris) may time out.",
              "Reads .glb/.gltf only (convert other formats with post.convert).",
              "Rasterised real-time look (no path-traced GI). Use render.studio for hero stills."],
      params=[P("input", "path_in", required=True, help=".glb/.gltf"), P("out", "path_out", required=True, help=".png"),
              P("rig", "str", "studio", choices=sorted(looks.RIGS)),
              P("mode", "str", "beauty", choices=["beauty", "clay", "normals", "wireframe"]),
              P("views", "int", 1, choices=sorted(VIEW_SETS)), P("width", "int", 1024, min=64, max=4096),
              P("height", "int", 768, min=64, max=4096), P("background", "str", None, help="#rrggbb"),
              P("framing", "float", 1.15, min=1.0, max=3.0),
              P("timeout_s", "int", 120, min=5, max=1800)])
def render_web(input, out, rig, mode, views, width, height, background, framing, timeout_s):
    from PIL import Image, ImageDraw

    if not input.lower().endswith((".glb", ".gltf")):
        raise ToolError("INPUT_INVALID", "render.web reads .glb/.gltf", hint="post.convert to .glb first")
    if not out.lower().endswith(".png"):
        raise ToolError("BAD_ARGS", "out must be .png")
    if not shutil.which("node"):
        raise ToolError("DEPENDENCY_MISSING", "node not on PATH", hint="install Node.js >= 18")
    nm, td3 = node_modules(), three_dir()
    if not nm or not td3:
        raise ToolError("DEPENDENCY_MISSING", "playwright/three not installed", hint=f"bash {SETUP_SH} --with-web (or set A3D_WEB_NODE_MODULES)")
    names = VIEW_SETS[views]
    tmp = tempfile.mkdtemp(prefix="a3d_web_")
    try:
        vlist = [{"name": n, "az": VIEW_ANGLES[n][0], "el": VIEW_ANGLES[n][1], "path": os.path.join(tmp, f"{n}.png")} for n in names]
        if views == 1:
            r = looks.rig(rig)
            vlist[0].update(az=r["camera"].get("az", 35), el=r["camera"].get("el", 18), path=os.path.abspath(out))
        args = {"model": os.path.abspath(input), "viewer_dir": ASSETS, "three_dir": td3, "node_modules": nm,
                "width": width, "height": height, "views": vlist, "timeout_ms": timeout_s * 1000,
                "config": _config(rig, mode, background, framing=framing)}
        ap, rp = os.path.join(tmp, "args.json"), os.path.join(tmp, "result.json")
        with open(ap, "w") as f:
            json.dump(args, f)
        try:
            p = subprocess.run(["node", os.path.join(ASSETS, "snap.mjs"), ap, rp], capture_output=True, text=True, timeout=timeout_s + 60)
        except subprocess.TimeoutExpired:
            raise ToolError("TIMEOUT", f"render.web exceeded {timeout_s}s")
        if not os.path.isfile(rp):
            raise ToolError("PROCESSING_FAILED", "snapshot script produced no result", details={"stderr": p.stderr[-2000:]})
        with open(rp) as f:
            res = json.load(f)
        if not res.get("ok"):
            err = res.get("error", "")
            code = "DEPENDENCY_MISSING" if "Executable doesn't exist" in err or "browserType.launch" in err else "PROCESSING_FAILED"
            raise ToolError(code, f"three.js render failed: {err[:400]}",
                            hint="npx playwright install chromium" if code == "DEPENDENCY_MISSING" else "check console in details",
                            details={"console": res.get("console", [])[-20:]})
        if views > 1:
            tiles = [Image.open(v["path"]).convert("RGB") for v in vlist]
            cols = 3 if views == 6 else min(views, 4)
            rows = math.ceil(views / cols)
            sheet = Image.new("RGB", (cols * width, rows * height), (255, 255, 255))
            for i, (v, im) in enumerate(zip(vlist, tiles)):
                d = ImageDraw.Draw(im)
                d.rectangle([0, 0, 8 * len(v["name"]) + 10, 16], fill=(0, 0, 0))
                d.text((4, 2), v["name"], fill=(255, 255, 255))
                sheet.paste(im, ((i % cols) * width, (i // cols) * height))
            sheet.save(out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    st = res.get("stats") or {}
    w = [c for c in res.get("console", []) if "error" in c.lower()][:10]
    if st.get("meshes_without_uv"):
        w.append(f"{st['meshes_without_uv']} mesh(es) have no UVs: engines cannot texture them (look.apply adds UVs)")
    if st.get("non_pot_textures"):
        w.append(f"{st['non_pot_textures']} non-power-of-two texture(s): mipmapping/compression may degrade")
    if st.get("triangles", 0) > 1_500_000:
        w.append(f"{st['triangles']} triangles is heavy for the web; post.decimate to < 500k")
    if st.get("max_texture", 0) > 4096:
        w.append("textures larger than 4096 px are rejected by many mobile GPUs")
    return {"outputs": [out], "warnings": w,
            "stats": {"three": st, "webgl": res.get("webgl"), "views": names, "rig": rig, "mode": mode,
                      "console": res.get("console", [])[-20:]}}


DRACO_DECODER_FILES = ("draco_decoder.js", "draco_decoder.wasm", "draco_wasm_wrapper.js")
_IMPORT_RE = re.compile(r"""(?:import|export)\s[^'"]*?from\s*['"]([^'"]+)['"]|import\s*['"]([^'"]+)['"]|import\(\s*['"]([^'"]+)['"]\s*\)""")


def _vendor_three(src_three: str, dst_three: str) -> list[str]:
    """Copy only the three.js files the viewer imports (transitively), plus the Draco decoder."""
    entry = [os.path.join("build", "three.module.js"),
             os.path.join("examples", "jsm", "controls", "OrbitControls.js"),
             os.path.join("examples", "jsm", "loaders", "GLTFLoader.js"),
             os.path.join("examples", "jsm", "loaders", "DRACOLoader.js"),
             os.path.join("examples", "jsm", "environments", "RoomEnvironment.js"),
             os.path.join("examples", "jsm", "libs", "meshopt_decoder.module.js")]
    seen, stack = set(), list(entry)
    while stack:
        rel = os.path.normpath(stack.pop())
        if rel in seen:
            continue
        seen.add(rel)
        with open(os.path.join(src_three, rel), encoding="utf-8") as f:
            text = f.read()
        for m in _IMPORT_RE.finditer(text):
            spec = next(g for g in m.groups() if g)
            if spec == "three":
                stack.append(os.path.join("build", "three.module.js"))
            elif spec.startswith("."):
                stack.append(os.path.join(os.path.dirname(rel), spec))
    seen.add('LICENSE')
    copied = []
    for rel in sorted(seen):
        d = os.path.join(dst_three, rel)
        os.makedirs(os.path.dirname(d), exist_ok=True)
        shutil.copyfile(os.path.join(src_three, rel), d)
        copied.append(rel)
    draco_rel = os.path.join("examples", "jsm", "libs", "draco", "gltf")
    for f in DRACO_DECODER_FILES:  # DRACOLoader fetches these; the 954 KB draco_encoder.js is never loaded
        src = os.path.join(src_three, draco_rel, f)
        if not os.path.isfile(src):
            raise ToolError('DEPENDENCY_MISSING', f'missing Three.js decoder file {f}')
        os.makedirs(os.path.join(dst_three, draco_rel), exist_ok=True)
        shutil.copyfile(src, os.path.join(dst_three, draco_rel, f))
        copied.append(os.path.join(draco_rel, f))
    return copied


@tool("web.package", level="usable",
      summary="Write a deployable three.js viewer folder for an asset: index.html + viewer.js + model, with orbit controls, beauty/clay/normals/wire modes, "
              "turntable toggle and the same lighting rig names as render.studio. three.js is vendored (offline) or loaded from the jsDelivr CDN.",
      requires=["three (setup.sh --with-web) for offline=true; nothing for offline=false"],
      limits=["Must be served over http(s) (ES modules do not load from file://). Any static host works: `python -m http.server` in the folder.",
              "Reads .glb only; textures must be embedded (look.apply output is)."],
      params=[P("input", "path_in", required=True, help=".glb"), P("out_dir", "dir_out", required=True),
              P("rig", "str", "studio", choices=sorted(looks.RIGS)), P("title", "str", ""),
              P("background", "str", None, help="#rrggbb"), P("autorotate", "bool", False),
              P("offline", "str", "auto", choices=["auto", "true", "false"], help="vendor three.js into the folder (auto: when available locally)")])
def web_package(input, out_dir, rig, title, background, autorotate, offline):
    if not input.lower().endswith(".glb"):
        raise ToolError("INPUT_INVALID", "web.package needs a .glb", hint="post.convert or look.apply to .glb first")
    from . import glbio
    doc, blob = glbio.read_glb(input)
    problems = glbio.problems(doc, blob)
    if problems:
        raise ToolError('INPUT_INVALID', 'viewer requires a valid self-contained GLB', details={'problems': problems})
    if not glbio.summary(doc, blob)['mesh_nodes']:
        raise ToolError('INPUT_INVALID', 'the default scene has no model to display')
    src_three = three_dir()
    vendor = offline == "true" or (offline == "auto" and src_three is not None)
    if offline == "true" and not src_three:
        raise ToolError("DEPENDENCY_MISSING", "three.js not installed locally", hint=f"bash {SETUP_SH} --with-web, or offline=false for the CDN")
    os.makedirs(os.path.join(out_dir, "model"), exist_ok=True)
    model_name = os.path.basename(input)
    model_dst = os.path.join(out_dir, "model", model_name)
    if not (os.path.exists(model_dst) and os.path.samefile(input, model_dst)):  # re-packaging in place: SameFileError
        shutil.copyfile(input, model_dst)
    cfg = _config(rig, "beauty", background, title or os.path.splitext(model_name)[0], autorotate)
    cfg["model"] = f"model/{urllib.parse.quote(model_name)}"  # '#', '?', '%' in a file name broke the fetch URL
    with open(os.path.join(ASSETS, "index.html"), encoding="utf-8") as f:
        html = f.read()
    cfg_js = json.dumps(cfg).replace("</", "<\\/")
    html = html.replace("<!--A3D_CONFIG-->", f"<script>window.__A3D_CONFIG = {cfg_js};</script>")
    if title:
        safe = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        html = html.replace("<title>agent3d viewer</title>", f"<title>{safe}</title>")
    bg = (cfg.get("background") or cfg["rig"]["web"].get("background", "#cfd1d4"))
    html = html.replace("--bg: #cfd1d4", f"--bg: {bg}")
    with open(os.path.join(ASSETS, "viewer.js"), encoding="utf-8") as f:
        viewer_js = f.read()
    copied = []
    if vendor:
        copied = _vendor_three(src_three, os.path.join(out_dir, "three"))
    else:
        html = html.replace('"./three/build/three.module.js"', f'"{CDN}/build/three.module.js"') \
                   .replace('"./three/examples/jsm/"', f'"{CDN}/examples/jsm/"')
        viewer_js = viewer_js.replace("new URL('./three/examples/jsm/libs/draco/gltf/', location.href).href",
                                      f"'{CDN}/examples/jsm/libs/draco/gltf/'")
    index = os.path.join(out_dir, "index.html")
    with open(index, "w", encoding="utf-8") as f:
        f.write(html)
    with open(os.path.join(out_dir, "viewer.js"), "w", encoding="utf-8") as f:
        f.write(viewer_js)
    dependencies = [os.path.join(out_dir, 'three', p) for p in copied]
    return {"outputs": [index, os.path.join(out_dir, "viewer.js"), model_dst, *dependencies],
            "stats": {'dependencies': dependencies if vendor else [CDN],
                      "three": three_version() if vendor else THREE_VERSION, "vendored": vendor, "vendored_files": len(copied),
                      "serve": f"cd {out_dir} && python -m http.server 8000  ->  http://localhost:8000/", "rig": rig}}
