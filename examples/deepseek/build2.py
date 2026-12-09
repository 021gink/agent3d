"""Rebuild the DeepSeek-V3 token-flow visual at a legible scale, 16:9, with a legend.

Driven by the method-of-difference experiment in experiment.py: dropping the layer count was worth
~6x on activated-expert visibility while swapping the renderer was worth ~0. So this keeps the
61-layer tower only as small context and puts a readable 12-layer magnification next to it.

    python3 examples/deepseek/build2.py --frames 12
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
A3D = os.path.join(ROOT, "bin", "a3d")
sys.path.insert(0, HERE)

import gen_deepseek as G  # noqa: E402

W, H = 1920, 1080
BG = (14, 17, 24)
FG = (232, 236, 244)
DIM = (140, 150, 168)

# Forma's iso camera sits at azimuth -45 deg, so this sector is the near arc of the expert wall.
WEDGE = (-105.0, 15.0)

LEGEND = [
    ((245, 160, 45), "activated experts", "top-8 of 256 routed, per MoE layer"),
    ((40, 195, 160), "shared expert", "always on, 1 per MoE layer"),
    ((150, 215, 255), "residual stream", "the token's path up the layers"),
    ((125, 85, 225), "dense FFN", "layers 1-3 only"),
    ((245, 200, 70), "embedding / LM head", "bottom / top of the whole tower"),
]


def font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for p in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
              "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if os.path.isfile(p):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    return ImageFont.load_default()


def a3d(tool: str, **params) -> dict:
    p = subprocess.run([A3D, tool, "--args-json", json.dumps(params)],
                       capture_output=True, text=True, cwd=ROOT)
    try:
        res = json.loads(p.stdout)
    except json.JSONDecodeError:
        raise SystemExit(f"{tool}: no JSON (exit {p.returncode})\n{p.stdout[-1500:]}\n{p.stderr[-1500:]}")
    if not res.get("ok"):
        raise SystemExit(f"{tool} failed: {json.dumps(res.get('error'), ensure_ascii=False)}")
    return res


def write(path: str, text: str) -> str:
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def render(script: str, png: str, size: int) -> str:
    a3d("gen.forma", script_file=script, render=png, view="iso", size=size, unit="mm", scene=True)
    return png


def knock(path: str, box: tuple[int, int]) -> Image.Image:
    """Re-composite a Forma render (light studio backdrop) onto the dark canvas and crop to content.

    Forma has no background option, so the backdrop is unmixed here: the backdrop colour is taken as
    the image median (it covers most of the frame), then every pixel is treated as a linear blend of
    geometry and backdrop, solved for coverage, and laid over BG.
    """
    a = np.asarray(Image.open(path).convert("RGB")).astype(np.float32)
    ref = np.median(a.reshape(-1, 3), axis=0)
    a[:34, :70] = ref  # drop the baked-in "ISO" view label
    mn, mx = a.min(axis=2), a.max(axis=2)
    cover = np.clip((ref.min() - mn) / max(ref.min() - 40.0, 1.0), 0.0, 1.0)
    cover[(mx - mn) > 18] = 1.0  # saturated pixels are geometry, never backdrop
    out = a + (np.array(BG, dtype=np.float32) - ref) * (1.0 - cover)[..., None]
    im = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))
    bbox = im.getbbox()
    if bbox:
        pad = 12
        im = im.crop((max(bbox[0] - pad, 0), max(bbox[1] - pad, 0),
                      min(bbox[2] + pad, im.width), min(bbox[3] + pad, im.height)))
    im.thumbnail(box)
    return im


def compose(tower_png: str, detail_png: str, out: str, caption: str, layer: int) -> str:
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    d.text((60, 40), "DeepSeek-V3 inference: how one token flows through 61 layers", font=font(34), fill=FG)
    d.text((60, 88), caption, font=font(21), fill=DIM)

    d.text((60, 146), "whole model: 61 layers", font=font(23), fill=FG)
    t = knock(tower_png, (640, 640))
    im.paste(t, (60 + (640 - t.width) // 2, 178 + (640 - t.height) // 2))
    for j, line in enumerate(("3 dense FFN layers + 58 DeepSeekMoE layers",
                              "256 routed + 1 shared expert per MoE layer",
                              "671B parameters, 37B activated per token")):
        d.text((60, 842 + 28 * j), line, font=font(18), fill=DIM)

    d.text((720, 146), "magnified: layers 1-12, front of the expert wall cut away", font=font(23), fill=FG)
    m = knock(detail_png, (820, 720))
    im.paste(m, (720 + (820 - m.width) // 2, 178 + (720 - m.height) // 2))

    y = 196
    for col, head, sub in LEGEND:
        d.rectangle([1560, y, 1582, y + 22], fill=col)
        d.text((1596, y - 1), head, font=font(19), fill=FG)
        d.text((1596, y + 25), sub, font=font(15), fill=DIM)
        y += 76

    d.text((1560, 620), "how to read the magnified view", font=font(17), fill=FG)
    for j, line in enumerate(("the front 120 degrees of the unlit",
                              "expert wall is removed so the stream",
                              "and the shared expert are visible;",
                              "the orange pillars keep their true",
                              "angular position on the ring")):
        d.text((1560, 650 + 24 * j), line, font=font(15), fill=DIM)

    # layer strip: where the token is in the real 61-layer stack, and what the magnified panel covers
    x0, x1, y0, y1 = 60, 1860, 992, 1010
    seg = (x1 - x0) / 61.0
    for i in range(61):
        col = (125, 85, 225) if i < G.DENSE_LAYERS else (58, 66, 82)
        if i == layer:
            col = (245, 220, 90)
        d.rectangle([x0 + i * seg + 1, y0, x0 + (i + 1) * seg - 1, y1], fill=col)
    d.rectangle([x0, y0 - 7, x0 + 12 * seg, y0 - 3], fill=(150, 215, 255))
    d.text((60, 954), f"token at layer {layer + 1} of 61", font=font(19), fill=FG)
    d.text((x0 + 12 * seg + 14, 956), "blue bar = the 12 layers shown in the magnified panel",
           font=font(16), fill=DIM)
    d.text((x1 - 82, 956), "layer 61", font=font(16), fill=DIM)
    d.text((60, 1024), "layers 13-61 repeat the same MoE block, so the animation stops at 12",
           font=font(16), fill=DIM)

    im.save(out)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(HERE, "out2"))
    ap.add_argument("--frames", type=int, default=12)
    ap.add_argument("--fps", type=int, default=4)
    ap.add_argument("--detail-layers", type=int, default=12)
    ap.add_argument("--size", type=int, default=900)
    a = ap.parse_args()
    os.makedirs(os.path.join(a.out, "scripts"), exist_ok=True)
    os.makedirs(os.path.join(a.out, "frames"), exist_ok=True)
    scripts = os.path.join(a.out, "scripts")

    tower = write(os.path.join(scripts, "tower.forma"), G.tower_script(None, 7))
    tower_png = render(tower, os.path.join(a.out, "panel_tower.png"), a.size)

    keep = (G.LAYERS, G.TOP_Z)
    G.LAYERS, G.TOP_Z = a.detail_layers, a.detail_layers * G.PITCH
    frames = []
    for i in range(a.frames):
        layer = round(i * (a.detail_layers - 1) / max(a.frames - 1, 1))
        src = write(os.path.join(scripts, f"detail_{i:03d}.forma"),
                    G.tower_script(layer, 7, detail=True, wedge=WEDGE))
        png = render(src, os.path.join(a.out, "frames", f"detail_{i:03d}.png"), a.size)
        cap = f"token at layer {layer + 1} of {a.detail_layers} shown  ({layer + 1} of 61 in the real model)"
        frames.append(compose(tower_png, png, os.path.join(a.out, "frames", f"frame_{i:03d}.png"), cap, layer))
    G.LAYERS, G.TOP_Z = keep

    report = {"frames": frames, "panel_tower": tower_png}
    if shutil.which("ffmpeg"):
        mp4 = os.path.join(a.out, "deepseek_token_flow_16x9.mp4")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(a.fps),
                        "-i", os.path.join(a.out, "frames", "frame_%03d.png"),
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", mp4], check=True)
        report["video"] = mp4
    else:
        report["warnings"] = ["ffmpeg not found: no mp4"]
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
