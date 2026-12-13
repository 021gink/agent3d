"""Local, CPU-only image -> 3D: silhouette extrusion and monocular-depth relief."""
from __future__ import annotations

import os

import numpy as np

from .core import SETUP_SH, P, ToolError, cache_dir, require, tool
from . import meshio, shapes

MAX_SIDE = 1024
DEPTH_MODEL = "depth-anything/Depth-Anything-V2-Small-hf"


def load_rgba(path):
    from PIL import Image, ImageOps

    try:
        im = Image.open(path)
        im = ImageOps.exif_transpose(im).convert("RGBA")
    except Exception as e:
        raise ToolError("INPUT_INVALID", f"cannot read image {path}: {e}")
    if max(im.size) > MAX_SIDE:
        s = MAX_SIDE / max(im.size)
        im = im.resize((max(1, int(im.width * s)), max(1, int(im.height * s))), Image.LANCZOS)
    return im


def rembg_mask(im):
    os.environ.setdefault("U2NET_HOME", cache_dir("models", "u2net"))
    rembg = require("rembg")
    try:
        sess = rembg.new_session("u2netp")
        out = rembg.remove(im.convert("RGB"), session=sess, only_mask=True)
    except Exception as e:
        raise ToolError("EXTERNAL_UNAVAILABLE", f"background removal failed (model download or inference): {e}",
                        hint="weights come from github.com/danielgatis/rembg releases; use mask=threshold or provide an RGBA image")
    return np.asarray(out) > 127


def compute_mask(im, mode: str, threshold: int | None):
    """Returns (bool mask HxW, mode_used)."""
    import cv2

    a = np.asarray(im)
    alpha = a[:, :, 3]
    has_alpha = alpha.min() < 250 and (alpha > 127).mean() < 0.995
    gray = cv2.cvtColor(a[:, :, :3], cv2.COLOR_RGB2GRAY)
    if mode == "auto":
        if has_alpha:
            mode = "alpha"
        else:
            border = np.concatenate([gray[0], gray[-1], gray[:, 0], gray[:, -1]])
            mode = "threshold" if border.std() < 12 else "rembg"
    if mode == "alpha":
        if not has_alpha:
            raise ToolError("INPUT_INVALID", "mask=alpha but image has no meaningful alpha channel")
        m = alpha > 127
    elif mode == "rembg":
        m = rembg_mask(im)
    elif mode in ("threshold", "dark", "light"):
        if threshold is None:
            t, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        else:
            t = threshold
        if mode == "threshold":
            border = np.concatenate([gray[0], gray[-1], gray[:, 0], gray[:, -1]])
            fg_dark = np.median(border) > t
        else:
            fg_dark = mode == "dark"
        # Otsu returns the lowest gray level that maximises between-class variance, which for a
        # two-tone graphic is the foreground level itself, so the dark side needs <=.
        m = gray <= t if fg_dark else gray > t
        mode = f"threshold({'dark' if fg_dark else 'light'} fg, t={int(t)})"
    else:
        raise ToolError("BAD_ARGS", f"unknown mask mode {mode}")
    m = m.astype(np.uint8)
    k = np.ones((3, 3), np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, k)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, k)
    if m.sum() < 16:
        raise ToolError("PROCESSING_FAILED", "foreground mask is empty", hint="try another mask mode or threshold")
    return m.astype(bool), mode


def _vertex_colors_from_image(mesh, im, to_px):
    a = np.asarray(im.convert("RGB"))
    px, py = to_px(mesh.vertices)
    px = np.clip(np.round(px).astype(int), 0, a.shape[1] - 1)
    py = np.clip(np.round(py).astype(int), 0, a.shape[0] - 1)
    import trimesh

    cols = np.c_[a[py, px], np.full(len(px), 255)].astype(np.uint8)
    mesh.visual = trimesh.visual.ColorVisuals(mesh, vertex_colors=cols)


@tool("img.silhouette", level="usable",
      summary="Image -> extruded solid of its silhouette (logos, icons, signs, cookie cutters, flat props). Watertight, colored from the image.",
      requires=["opencv", "manifold3d", "rembg (only for mask=rembg/auto on photos)"],
      limits=["Produces a flat 2.5D slab: no depth/shape inference. Thickness is uniform.",
              "mask=threshold works for clean graphics on uniform backgrounds; photos need mask=rembg (u2netp, ~4.5 MB download, coarse edges).",
              "Colors are per-vertex samples, so fine artwork inside the silhouette is blurry; use img.relief for textured fronts.",
              "Output faces +Z, Y up, centered; width in meters set by `width`."],
      params=[P("input", "path_in", required=True, help="png/jpg/webp"), P("out", "path_out", required=True),
              P("width", "float", 0.2, min=1e-4, help="output width (x) in meters"),
              P("thickness", "float", 0.01, min=1e-5),
              P("mask", "str", "auto", choices=["auto", "alpha", "threshold", "dark", "light", "rembg"]),
              P("threshold", "int", None, min=0, max=255, help="gray threshold; default Otsu"),
              P("simplify_px", "float", 1.0, min=0, max=20, help="contour simplification tolerance in pixels"),
              P("min_area_px", "int", 30, min=0, help="drop contours smaller than this many pixels"),
              P("edge", "str", "none", choices=["none", "round", "chamfer"]),
              P("edge_size", "float", 0.0, min=0),
              P("color_mode", "str", "image", choices=["image", "flat"]), P("color", "str", "#b4b4b4")])
def silhouette(input, out, width, thickness, mask, threshold, simplify_px, min_area_px, edge, edge_size, color_mode, color):
    import cv2

    m3 = require("manifold3d")
    im = load_rgba(input)
    m, used = compute_mask(im, mask, threshold)
    cnts, _ = cv2.findContours(m.astype(np.uint8) * 255, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    outlines = []
    for c in cnts:
        if cv2.contourArea(c) < min_area_px:
            continue
        if simplify_px > 0:
            c = cv2.approxPolyDP(c, simplify_px, True)
        if len(c) < 3:
            continue
        if cv2.contourArea(c) > 0:
            outlines.append(c[:, 0, :].astype(np.float64))
    if not outlines:
        raise ToolError("PROCESSING_FAILED", "no usable contours", hint="lower min_area_px or change mask")
    vertices = np.vstack(outlines)
    cx, cy = (vertices.min(0) + vertices.max(0)) / 2
    s = width / np.ptp(vertices[:, 0])
    polys = [(p - [cx, cy]) * [s, -s] for p in outlines]
    cs = m3.CrossSection(polys, m3.FillRule.EvenOdd)
    man = shapes.extrude_cs(cs, thickness, edge, edge_size, axis="z")
    mesh = shapes.to_trimesh(man)
    if color_mode == "image":
        _vertex_colors_from_image(mesh, im, lambda v: (v[:, 0] / s + cx, cy - v[:, 1] / s))
    else:
        shapes.material(mesh, color)
    files = meshio.save(mesh, out)
    st = meshio.stats(mesh)
    st.update({"mask_mode": used, "contours": len(polys), "image_size": list(im.size), "meters_per_px": s})
    return {"outputs": files, "stats": st}


def _boundary_edges(cell):
    """Directed exterior edges of the two front-facing triangles in every retained cell."""
    w = cell.shape[1] + 1
    padded = np.pad(cell, 1)
    edges = []
    for adjacent, start, end in ((padded[1:-1, :-2], 0, w), (padded[2:, 1:-1], w, w+1),
                                 (padded[1:-1, 2:], w+1, 1), (padded[:-2, 1:-1], 1, 0)):
        row, col = np.nonzero(cell & ~adjacent)
        base = row * w + col
        edges.append(np.column_stack((base + start, base + end)))
    return np.vstack(edges)


_depth_pipe = None


def estimate_depth(im):
    """Relative inverse depth in [0,1] (1 = nearest), same HxW as the image."""
    global _depth_pipe
    os.environ.setdefault("HF_HOME", cache_dir("hf"))
    require("torch", f"bash {SETUP_SH} --with-ml")
    tr = require("transformers", f"bash {SETUP_SH} --with-ml")
    import torch

    torch.set_num_threads(os.cpu_count() or 1)
    if _depth_pipe is None:
        try:
            _depth_pipe = tr.pipeline("depth-estimation", model=DEPTH_MODEL, device="cpu")
        except Exception as e:
            raise ToolError("EXTERNAL_UNAVAILABLE", f"cannot load {DEPTH_MODEL} from HuggingFace: {e}",
                            hint="needs huggingface.co reachable on first run (~100 MB); then cached in A3D_CACHE/hf")
    with torch.no_grad():
        res = _depth_pipe(im.convert("RGB"))
    d = res["predicted_depth"]
    d = torch.nn.functional.interpolate(d[None] if d.ndim == 3 else d[None, None], size=(im.height, im.width), mode="bicubic", align_corners=False)
    d = d.squeeze().cpu().numpy().astype(np.float64)
    return d


@tool("img.relief", level="experimental",
      summary="Image -> 2.5D textured relief mesh from monocular depth (Depth-Anything-V2-Small on CPU). Optional solid backing makes it watertight.",
      requires=["torch (CPU)", "transformers", "HF weights ~100 MB on first run"],
      limits=["2.5D only: one height value per pixel; back side is flat; no occluded geometry.",
              "Depth is RELATIVE (affine-ambiguous), not metric; `depth` sets the max relief height arbitrarily.",
              "Depth discontinuities become stretched 'curtain' triangles at object edges.",
              "~2-6 s on 2 vCPUs for a 518 px inference; first call downloads weights."],
      params=[P("input", "path_in", required=True), P("out", "path_out", required=True),
              P("width", "float", 0.3, min=1e-4, help="output width in meters"),
              P("depth", "float", 0.25, min=0, max=5, help="max relief height as a fraction of width"),
              P("grid", "int", 256, min=16, max=768, help="mesh resolution along the longest image side"),
              P("mask", "str", "none", choices=["none", "auto", "alpha", "threshold", "rembg"], help="cut background away"),
              P("solid", "bool", True, help="add flat back + side walls (watertight when the mask is a simple region)"),
              P("base", "float", 0.02, min=0, help="backing thickness as a fraction of width"),
              P("smooth", "float", 1.0, min=0, max=10, help="gaussian sigma (grid cells) applied to depth")])
def relief(input, out, width, depth, grid, mask, solid, base, smooth):
    import trimesh
    from PIL import Image
    from scipy import ndimage

    im = load_rgba(input)
    d = estimate_depth(im)
    if mask != "none":
        m, _ = compute_mask(im, mask, None)
    else:
        m = np.ones(d.shape, bool)
    W, H = im.size
    s = grid / max(W, H)
    gw, gh = max(2, int(W * s)), max(2, int(H * s))
    dg = np.asarray(Image.fromarray(d.astype(np.float32)).resize((gw, gh), Image.BILINEAR), dtype=np.float64)
    mg = np.asarray(Image.fromarray(m.astype(np.uint8) * 255).resize((gw, gh), Image.NEAREST)) > 127
    if smooth > 0:
        dg = ndimage.gaussian_filter(dg, smooth)
    vals = dg[mg]
    if not len(vals) or not np.isfinite(vals).all():
        raise ToolError('PROCESSING_FAILED', 'no finite foreground depth samples at this grid size')
    lo, hi = np.percentile(vals, [1, 99])
    z = np.clip((dg - lo) / max(hi - lo, 1e-9), 0, 1)
    sx = width / (gw - 1)
    zmax = depth * width
    ii, jj = np.meshgrid(np.arange(gw), np.arange(gh))
    sy = width * H / W / (gh - 1)
    V = np.c_[(ii.ravel() - (gw - 1) / 2) * sx, ((gh - 1) / 2 - jj.ravel()) * sy, z.ravel() * zmax]
    UV = np.c_[ii.ravel() / (gw - 1), 1 - jj.ravel() / (gh - 1)]
    idx = np.arange(gw * gh).reshape(gh, gw)
    a, b, c, e = idx[:-1, :-1], idx[:-1, 1:], idx[1:, :-1], idx[1:, 1:]
    cell = mg[:-1, :-1] & mg[:-1, 1:] & mg[1:, :-1] & mg[1:, 1:]
    F = np.r_[np.c_[a[cell], c[cell], b[cell]], np.c_[b[cell], c[cell], e[cell]]]
    if len(F) == 0:
        raise ToolError("PROCESSING_FAILED", "mask left no geometry")
    w = []
    used = np.flatnonzero(np.bincount(F.ravel()))
    remap = -np.ones(len(V), int)
    remap[used] = np.arange(len(used))
    Vt, UVt, Ft = V[used], UV[used], remap[F]
    if solid:
        n = len(Vt)
        Vb = Vt.copy()
        Vb[:, 2] = -base * width
        i0, i1 = remap[_boundary_edges(cell)].T  # boundary edges keep the top face's winding
        walls = np.r_[np.c_[i1, i0, i0 + n], np.c_[i1, i0 + n, i1 + n]]
        Fall = np.r_[Ft, Ft[:, ::-1] + n, walls]
        mesh = trimesh.Trimesh(np.r_[Vt, Vb], Fall, process=False)
        if mesh.is_watertight:
            mesh.fix_normals()
        uv = np.r_[UVt, UVt]
    else:
        mesh = trimesh.Trimesh(Vt, Ft, process=False)
        uv = UVt
    tex = im.convert("RGB")
    mesh.visual = trimesh.visual.TextureVisuals(uv=uv, image=tex)
    files = meshio.save(mesh, out)
    st = meshio.stats(mesh)
    st.update({"grid": [gw, gh], "depth_model": DEPTH_MODEL, "relief_height_m": zmax})
    if solid and not st["watertight"]:
        w.append("solid requested but result is not watertight (mask has touching/diagonal cells); run post.watertight")
    return {"outputs": files, "stats": st, "warnings": w}
