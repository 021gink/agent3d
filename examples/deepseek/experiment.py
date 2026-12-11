"""Method-of-difference experiment: which single circumstance makes the DeepSeek viz illegible?

Each variant changes exactly ONE thing against the baseline. Everything else (colours, ring radius,
pitch, expert count per layer, camera view, pixel size) is held constant, so any difference in the
measured outcome is attributable to that one change.

Metrics are pixel statistics, not opinions:
  fg_frac     fraction of pixels covered by geometry
  contrast    luminance std over covered pixels
  warm_frac   orange/yellow pixels (activated experts + token + LM head)
  cyan_frac   cyan/teal pixels (residual stream + shared expert)

Environment:
  A3D_EXTRA_LD_LIBRARY_PATH  optional directories prepended to LD_LIBRARY_PATH for the a3d calls (for example
                             a userland OSMesa unpacked from .deb files on a host without root). Unset: unchanged.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
A3D = os.path.join(ROOT, "bin", "a3d")
OUT = os.path.join(HERE, "exp")
SCRIPTS = os.path.join(OUT, "scripts")
sys.path.insert(0, HERE)

import gen_deepseek as G  # noqa: E402

SIZE = 1400
TOKEN_LAYER = 30


def a3d(tool: str, **params) -> dict:
    env = dict(os.environ)
    extra = os.environ.get("A3D_EXTRA_LD_LIBRARY_PATH", "")
    if extra:  # never leave an empty entry: "a:" puts the current directory on the loader path
        env["LD_LIBRARY_PATH"] = os.pathsep.join(p for p in (extra, env.get("LD_LIBRARY_PATH", "")) if p)
    p = subprocess.run([A3D, tool, "--args-json", json.dumps(params)],
                       capture_output=True, text=True, cwd=ROOT, env=env)
    try:
        res = json.loads(p.stdout)
    except json.JSONDecodeError:
        raise SystemExit(f"{tool}: no JSON (exit {p.returncode})\n{p.stdout[-1500:]}\n{p.stderr[-1500:]}")
    if not res.get("ok"):
        raise SystemExit(f"{tool} failed: {json.dumps(res.get('error'), ensure_ascii=False)}")
    return res


def measure(png: str) -> dict:
    im = np.asarray(Image.open(png).convert("RGB"), dtype=np.float32) / 255.0
    r, g, b = im[..., 0], im[..., 1], im[..., 2]
    mx, mn = im.max(-1), im.min(-1)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0.0)
    fg = (mx < 0.90) | (sat > 0.12)
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    # hue in degrees
    d = np.maximum(mx - mn, 1e-6)
    hue = np.zeros_like(mx)
    m = mx == r
    hue[m] = (60 * ((g - b) / d) % 360)[m]
    m = mx == g
    hue[m] = (60 * ((b - r) / d) + 120)[m]
    m = mx == b
    hue[m] = (60 * ((r - g) / d) + 240)[m]
    warm = fg & (sat > 0.45) & ((hue < 60) | (hue > 340))
    cyan = fg & (sat > 0.25) & (hue > 150) & (hue < 215)
    return {
        "fg_frac": round(float(fg.mean()), 4),
        "contrast": round(float(lum[fg].std()), 4) if fg.any() else 0.0,
        "warm_frac": round(float(warm.mean()), 5),
        "cyan_frac": round(float(cyan.mean()), 5),
    }


def cutaway_script() -> str:
    """Baseline geometry with the front half (y<0) of the expert wall boolean-cut away."""
    L: list[str] = []
    A = L.append
    A("# cutaway variant: identical to baseline except the front half of the expert wall is removed")
    z_lo, z_hi = -12.0, G.TOP_Z + 12.0
    zt = G.layer_center(TOKEN_LAYER)
    A(f'stream_done = cyl({G.fmt(G.STREAM_R)},{G.fmt(zt - z_lo)},segs=32,axis=z) '
      f'| move(0,0,{G.fmt((zt + z_lo) / 2)}) | {G.mat("stream_on")}')
    A(f'stream_todo = cyl({G.fmt(G.STREAM_R)},{G.fmt(z_hi - zt)},segs=32,axis=z) '
      f'| move(0,0,{G.fmt((zt + z_hi) / 2)}) | {G.mat("stream_off")}')
    A(f'embed = pipe({G.fmt(G.R + 14)},{G.fmt(G.R - 4)},3,segs=96,axis=z) | move(0,0,{G.fmt(z_lo - 3)}) | {G.mat("embed")}')
    A(f'head = pipe({G.fmt(G.R + 14)},{G.fmt(G.R - 4)},3,segs=96,axis=z) | move(0,0,{G.fmt(z_hi + 3)}) | {G.mat("head")}')
    A(f'_dense = pipe({G.fmt(G.R - 8)},{G.fmt(G.SHARED_RO + 2)},{G.fmt(G.EXP_H)},segs=96,axis=z) | {G.mat("dense")}')
    A(f'inst(_dense, at={G.at_list([(0, 0, G.layer_center(i)) for i in range(G.DENSE_LAYERS)])}, '
      f'name="dense_ffn", group="dense")')
    moe = list(range(G.DENSE_LAYERS, G.LAYERS))
    # the one change: a real solid (radial+array) so it can take a boolean cut
    A(f'_expert = box({G.fmt(G.EXP_W)},{G.fmt(G.EXP_W)},{G.fmt(G.EXP_H)}) | {G.mat("expert")}')
    A(f'wall = _expert | radial({G.ROUTED_EXPERTS},r={G.fmt(G.R)},axis=z) '
      f'| array({len(moe)},step=(0,0,{G.fmt(G.PITCH)})) '
      f'| move(0,0,{G.fmt(G.layer_center(moe[0]))}) '
      f'| cut(box(400,200,2000,at=(0,-100,300)))')
    A(f'_shared = pipe({G.fmt(G.SHARED_RO)},{G.fmt(G.SHARED_RI)},{G.fmt(G.EXP_H)},segs=48,axis=z) | {G.mat("shared")}')
    A(f'inst(_shared, at={G.at_list([(0, 0, G.layer_center(i)) for i in moe])}, name="shared_expert", group="moe")')
    lit = []
    for i in moe:
        if i > TOKEN_LAYER:
            continue
        for k in G.routed_experts_for_layer(i, 7):
            x, y = G.polar(k, G.ROUTED_EXPERTS, G.R)
            if y >= 0:  # keep only what the cutaway leaves behind
                lit.append((x, y, G.layer_center(i)))
    A(f'_lit = box({G.fmt(G.LIT_W)},{G.fmt(G.LIT_W)},{G.fmt(G.LIT_H)}) | {G.mat("lit")}')
    A(f'inst(_lit, at={G.at_list(lit)}, name="activated_experts", group="moe")')
    A(f'token = sphere({G.fmt(G.TOKEN_R)}) | move(0,0,{G.fmt(zt)}) | {G.mat("token")}')
    A(f'token_halo = pipe({G.fmt(G.R + 16)},{G.fmt(G.R + 2)},1.6,segs=96,axis=z) '
      f'| move(0,0,{G.fmt(zt + G.EXP_H / 2 + 1.6)}) | {G.mat("token")}')
    return "\n".join(L) + "\n"


def main() -> None:
    os.makedirs(SCRIPTS, exist_ok=True)
    results: dict[str, dict] = {}

    def write(name: str, text: str) -> str:
        p = os.path.join(SCRIPTS, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p

    # V0 baseline
    base = write("v0_baseline.forma", G.tower_script(TOKEN_LAYER, 7))
    png = os.path.join(OUT, "v0_baseline.png")
    a3d("gen.forma", script_file=base, render=png, view="iso", size=SIZE, unit="mm", scene=True)
    results["V0 baseline (forma, 61L, full wall)"] = measure(png)

    # V1 renderer only: same GLB, pyrender instead of forma
    glb = os.path.join(OUT, "v0_baseline.glb")
    a3d("gen.forma", script_file=base, out=glb, unit="mm", scene=True)
    png = os.path.join(OUT, "v1_pyrender.png")
    a3d("render.preview", input=glb, out=png, views=1, size=SIZE)
    results["V1 renderer=pyrender"] = measure(png)

    # V2 occlusion only: cutaway, still forma
    cut = write("v2_cutaway.forma", cutaway_script())
    png = os.path.join(OUT, "v2_cutaway.png")
    a3d("gen.forma", script_file=cut, render=png, view="iso", size=SIZE, unit="mm", scene=True)
    results["V2 occlusion=cutaway"] = measure(png)

    # V3 density only: 12 layers instead of 61, still forma, still full wall
    keep = (G.LAYERS, G.TOP_Z)
    G.LAYERS, G.TOP_Z = 12, 12 * G.PITCH
    dense = write("v3_12layers.forma", G.tower_script(min(TOKEN_LAYER, 11), 7))
    G.LAYERS, G.TOP_Z = keep
    png = os.path.join(OUT, "v3_12layers.png")
    a3d("gen.forma", script_file=dense, render=png, view="iso", size=SIZE, unit="mm", scene=True)
    results["V3 density=12 layers"] = measure(png)

    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
