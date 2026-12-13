"""render.preview / render.turntable: headless raster previews via pyrender + OSMesa (Mesa llvmpipe, CPU)."""
from __future__ import annotations

import atexit
import math
import os
import shutil
import subprocess
import tempfile
import threading

import numpy as np

from .core import P, ToolError, require, tool
from . import meshio

VIEWS = {
    "front": (0, 12), "right": (90, 12), "back": (180, 12), "left": (270, 12),
    "iso": (40, 30), "iso_back": (220, 30), "top": (0, 88), "bottom": (0, -88),
}
MAX_PREVIEW_METALLIC = 0.3
VIEW_SETS = {1: ["iso"], 2: ["front", "iso"], 4: ["front", "right", "back", "iso"],
             6: ["front", "right", "back", "left", "iso", "top"], 8: list(VIEWS)}
_RENDERERS: dict = {}
_GL_LOCK = threading.Lock()  # one OSMesa context per size, shared by every call in this process


def world_normals(normals, T):
    """Direction vectors through the inverse transpose, so non-uniform scale keeps them perpendicular."""
    n = np.asarray(normals, dtype=float) @ np.linalg.inv(np.asarray(T, dtype=float)[:3, :3])
    return n / (np.linalg.norm(n, axis=1, keepdims=True) + 1e-12)


def look_at(eye, target, up=(0, 1, 0)):
    eye, target, up = (np.asarray(x, dtype=float) for x in (eye, target, up))
    z = eye - target
    z /= np.linalg.norm(z)
    if abs(np.dot(z, up)) > 0.999:
        up = np.array([0, 0, -1.0]) if z[1] > 0 else np.array([0, 0, 1.0])
    x = np.cross(up, z)
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    M = np.eye(4)
    M[:3, 0], M[:3, 1], M[:3, 2], M[:3, 3] = x, y, z, eye
    return M


def _build_scene(path, mode, smooth, bg):
    pyrender = require("pyrender", "pip install pyrender PyOpenGL==3.1.9 and system mesa-libOSMesa")
    import trimesh

    obj = meshio.load_any(path)
    tscene = obj if isinstance(obj, trimesh.Scene) else trimesh.Scene(obj)
    if not tscene.geometry:
        raise ToolError("INPUT_INVALID", "nothing to render")
    scene = pyrender.Scene(bg_color=list(bg) + [1.0], ambient_light=[0.12, 0.12, 0.12])
    tris = 0
    for node in tscene.graph.nodes_geometry:
        T, gname = tscene.graph[node]
        g = tscene.geometry[gname]
        if isinstance(g, trimesh.PointCloud):
            cols = g.colors if (g.colors is not None and len(g.colors) == len(g.vertices)) else None
            pm = pyrender.Mesh.from_points(g.vertices, colors=cols)
        else:
            tris += len(g.faces)
            if mode == "normals":
                g = g.copy()
                n = world_normals(g.face_normals, T)
                g.visual = trimesh.visual.ColorVisuals(g, face_colors=((n * 0.5 + 0.5) * 255).astype(np.uint8))
            elif mode == "clay":
                # Vertex colours: pyrender refuses face colours on smooth meshes.
                g = trimesh.Trimesh(g.vertices, g.faces, process=False)
                g.visual = trimesh.visual.ColorVisuals(g, vertex_colors=np.tile([200, 200, 205, 255], (len(g.vertices), 1)))
            else:
                mat = getattr(g.visual, "material", None)
                mf = getattr(mat, "metallicFactor", None)
                # Only copy when there is a metallic factor to clamp: vertex-colored meshes were deep-copied for nothing.
                if mat is not None and hasattr(mat, "metallicFactor") and (mf is None or mf > MAX_PREVIEW_METALLIC):
                    # No environment map in pyrender: metals (and glTF's default metallic=1) render flat dark.
                    import copy

                    g = g.copy()
                    g.visual.material = copy.copy(mat)
                    g.visual.material.metallicFactor = MAX_PREVIEW_METALLIC
            pm = pyrender.Mesh.from_trimesh(g, smooth=bool(smooth) and mode != "normals")
        scene.add(pm, pose=T)
    return scene, tscene.bounds, tris


def _renderer(size):
    pyrender = require("pyrender")
    r = _RENDERERS.get(size)
    if r is None:
        try:
            r = _RENDERERS[size] = pyrender.OffscreenRenderer(size, size)
        except Exception as e:
            raise ToolError("DEPENDENCY_MISSING", f"offscreen GL context failed: {e}",
                            hint="needs PYOPENGL_PLATFORM=osmesa and mesa-libOSMesa (setup.sh installs it)")
    return r


@atexit.register
def _release_renderers():
    while _RENDERERS:
        _RENDERERS.popitem()[1].delete()


def _render_views(path, views, size, mode, smooth, bg, fov_deg=35.0, sink=None):
    """Render each view; sink(index, name, rgb) receives frames as they finish instead of keeping them."""
    pyrender = require("pyrender")
    scene, bounds, tris = _build_scene(path, mode, smooth, bg)
    center = bounds.mean(0)
    radius = max(float(np.linalg.norm(bounds[1] - bounds[0])) / 2, 1e-6)
    fov = math.radians(fov_deg)
    dist = radius / math.sin(fov / 2) * 1.05
    cam = pyrender.PerspectiveCamera(yfov=fov, znear=dist * 0.01, zfar=dist * 4)
    cam_node = scene.add(cam)
    # Camera-relative 3-point rig, key well off the view axis.
    # color must be float: pyrender treats integer color arrays as 0-255, so [1, 1, 1] means 1/255 (black light).
    rig = [(scene.add(pyrender.DirectionalLight(color=[1.0, 1.0, 1.0], intensity=i)), daz, delv)
           for i, daz, delv in ((2.6, 50, 35), (0.8, -70, 10), (1.0, 160, 45))]

    def dirpos(az_deg, el_deg):
        a, e = math.radians(az_deg), math.radians(max(-89.0, min(89.0, el_deg)))
        return center + dist * np.array([math.sin(a) * math.cos(e), math.sin(e), math.cos(a) * math.cos(e)])

    images = []
    with _GL_LOCK:
        r = _renderer(size)
        for i, name in enumerate(views):
            az, el = VIEWS[name] if isinstance(name, str) else name
            eye = dirpos(az, el)
            scene.set_pose(cam_node, look_at(eye, center))
            for node, daz, delv in rig:
                scene.set_pose(node, look_at(dirpos(az + daz, el + delv), center))
            color, depth = r.render(scene)
            fg = depth > 0
            lum = color.astype(np.float32).mean(2)[fg]
            contrast = float(lum.std()) if lum.size > 10 else 0.0
            if sink is not None:
                sink(i, name, color)
                color = None
            images.append((name, color, float(fg.mean()), contrast))
    return images, bounds, tris


def gif_durations(frames, fps):
    """Per-frame GIF delays in whole centiseconds that add up to the clip length frames / fps."""
    total = round(100 * frames / fps)
    return [10 * (total * (i + 1) // frames - total * i // frames) for i in range(frames)]


def encode_frames(frames_dir, out, fps, crf=18):
    """Encode f0000.png ... from frames_dir into .gif or .mp4 with the same timing for every tool."""
    from PIL import Image

    files = sorted(f for f in os.listdir(frames_dir) if f.startswith("f") and f.endswith(".png"))
    if not files:
        raise ToolError("PROCESSING_FAILED", "no frames were rendered")
    if out.lower().endswith(".gif"):
        def frames():
            for f in files[1:]:
                with Image.open(os.path.join(frames_dir, f)) as im:
                    yield im.convert("RGB")
        with Image.open(os.path.join(frames_dir, files[0])) as first:
            first.convert("RGB").save(out, save_all=True, append_images=frames(),
                                      duration=gif_durations(len(files), fps), loop=0)
        return
    if not shutil.which("ffmpeg"):
        raise ToolError("DEPENDENCY_MISSING", "ffmpeg not found", hint="use .gif output")
    # yuv420p needs even dimensions; an odd size (e.g. 385) made libx264 fail.
    p = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(fps), "-i", os.path.join(frames_dir, "f%04d.png"),
                        "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", str(crf),
                        "-r", str(fps), "-movflags", "+faststart", out], capture_output=True, text=True)
    if p.returncode != 0:
        raise ToolError("PROCESSING_FAILED", "ffmpeg encode failed", details={"stderr": p.stderr[-1500:]})


def _label(img, text):
    from PIL import ImageDraw

    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, img.width, 16], fill=(0, 0, 0))
    d.text((4, 2), text, fill=(255, 255, 255))
    return img


@tool("render.preview", level="stable",
      summary="Render a contact sheet PNG of a mesh/scene/point cloud from N canonical views (CPU raster via OSMesa). Use it to visually verify any generated asset.",
      requires=["pyrender", "OSMesa"],
      limits=["Rasterizer preview, not path tracing: no shadows, no GI, simplified PBR. ~0.2-1 s per view at 512 px.",
              "Very large meshes (> ~5M tris) are slow on llvmpipe.",
              "stats.coverage is the fraction of pixels covered by geometry per view (0 = nothing visible: camera/scale problem)."],
      params=[P("input", "path_in", required=True), P("out", "path_out", required=True, help=".png"),
              P("views", "int", 4, choices=sorted(VIEW_SETS)), P("size", "int", 384, min=64, max=2048, help="pixels per view"),
              P("mode", "str", "color", choices=["color", "clay", "normals"]), P("smooth", "bool", False),
              P("background", "floats", [0.93, 0.93, 0.95], length=3, min=0, max=1)])
def preview(input, out, views, size, mode, smooth, background):
    from PIL import Image

    if not out.lower().endswith(".png"):
        raise ToolError("BAD_ARGS", "out must be a .png")
    names = VIEW_SETS[views]
    images, bounds, tris = _render_views(input, names, size, mode, smooth, background)
    cols = min(len(images), 4 if len(images) != 6 else 3)
    rows = math.ceil(len(images) / cols)
    sheet = Image.new("RGB", (cols * size, rows * size), (255, 255, 255))
    for i, (name, color, _cov, _con) in enumerate(images):
        tile = _label(Image.fromarray(color), name)
        sheet.paste(tile, ((i % cols) * size, (i // cols) * size))
    ext = (bounds[1] - bounds[0])
    footer = f"{os.path.basename(input)}  tris={tris}  extents={ext[0]:.3g} x {ext[1]:.3g} x {ext[2]:.3g}  ({mode})"
    from PIL import ImageDraw

    canvas = Image.new("RGB", (sheet.width, sheet.height + 18), (0, 0, 0))
    canvas.paste(sheet, (0, 0))
    ImageDraw.Draw(canvas).text((4, sheet.height + 3), footer, fill=(255, 255, 255))
    canvas.save(out)
    cov = {n: round(c, 4) for n, _, c, _ in images}
    con = {n: round(k, 2) for n, _, _, k in images}
    w = [f"view '{n}' shows almost nothing (coverage {c})" for n, c in cov.items() if c < 0.005]
    w += [f"view '{n}' has almost no shading contrast ({k}); geometry detail may be invisible" for n, k in con.items()
          if k < 3 and cov[n] >= 0.005]
    return {"outputs": [out], "stats": {"views": names, "coverage": cov, "contrast": con, "triangles": tris}, "warnings": w}


@tool("render.turntable", level="stable",
      summary="Render a 360-degree turntable animation (.mp4 via ffmpeg/libx264, or .gif via Pillow).",
      requires=["pyrender", "OSMesa", "ffmpeg (for .mp4)"],
      limits=["Same rasterizer as render.preview. 48 frames at 384 px take ~10-30 s on 2 vCPUs."],
      params=[P("input", "path_in", required=True), P("out", "path_out", required=True, help=".mp4 or .gif"),
              P("frames", "int", 36, min=4, max=360), P("size", "int", 384, min=64, max=1024),
              P("elevation", "float", 20.0, min=-89, max=89), P("fps", "int", 24, min=1, max=60),
              P("mode", "str", "color", choices=["color", "clay", "normals"])])
def turntable(input, out, frames, size, elevation, fps, mode):
    from PIL import Image

    ext = os.path.splitext(out)[1].lower()
    if ext not in (".mp4", ".gif"):
        raise ToolError("BAD_ARGS", "out must be .mp4 or .gif")
    if ext == ".mp4" and not shutil.which("ffmpeg"):  # check before spending time rendering every frame
        raise ToolError("DEPENDENCY_MISSING", "ffmpeg not found", hint="use .gif output")
    views = [(360.0 * i / frames, elevation) for i in range(frames)]
    with tempfile.TemporaryDirectory(prefix="a3d_turntable_") as td:
        def save(i, _name, color):
            Image.fromarray(color).save(os.path.join(td, f"f{i:04d}.png"))
        _render_views(input, views, size, mode, False, (0.93, 0.93, 0.95), sink=save)
        encode_frames(td, out, fps, crf=20)
    return {"outputs": [out], "stats": {"frames": frames, "size": size}}
