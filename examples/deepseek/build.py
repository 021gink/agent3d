"""Build the DeepSeek-V3 token-flow model with the agent3d toolkit.

Writes Forma-Pipe scripts, drives `a3d gen.forma` for the mesh/render/SVG outputs, then assembles
the token-ascent frames into an mp4 with ffmpeg.

    python3 examples/deepseek/build.py --frames 61
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
A3D = os.path.join(ROOT, "bin", "a3d")
sys.path.insert(0, HERE)

import gen_deepseek as G  # noqa: E402


def a3d(tool: str, **params) -> dict:
    p = subprocess.run([A3D, tool, "--args-json", json.dumps(params)],
                       capture_output=True, text=True, cwd=ROOT)
    try:
        res = json.loads(p.stdout)
    except json.JSONDecodeError:
        raise SystemExit(f"{tool} produced no JSON (exit {p.returncode}):\n{p.stdout[-2000:]}\n{p.stderr[-2000:]}")
    if not res.get("ok"):
        raise SystemExit(f"{tool} failed: {json.dumps(res.get('error'), ensure_ascii=False)}")
    return res


def write(path: str, text: str) -> str:
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(HERE, "out"))
    ap.add_argument("--scripts", default=os.path.join(HERE, "scripts"))
    ap.add_argument("--frames", type=int, default=0, help="token-ascent frames to render (0 = static only)")
    ap.add_argument("--size", type=int, default=1600)
    ap.add_argument("--fps", type=int, default=12)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()

    os.makedirs(a.out, exist_ok=True)
    os.makedirs(a.scripts, exist_ok=True)
    t0 = time.time()
    report: dict = {"outputs": [], "frames": []}

    tower = write(os.path.join(a.scripts, "tower.forma"), G.tower_script(None, a.seed))
    layer = write(os.path.join(a.scripts, "layer.forma"), G.layer_script(a.seed))

    # full 61-layer model: mesh + three camera angles + blueprint
    glb = os.path.join(a.out, "deepseek_tower.glb")
    r = a3d("gen.forma", script_file=tower, out=glb, render=os.path.join(a.out, "tower_iso.png"),
            view="iso", size=a.size, unit="mm", scene=True)
    report["outputs"] += r["outputs"]
    report["tower_stats"] = {"forma_elapsed_ms": r["stats"]["forma_elapsed_ms"],
                             "parts": sorted(r["stats"]["parts"]),
                             "mesh": r["stats"].get("mesh", {})}
    for view in ("front", "top"):
        r = a3d("gen.forma", script_file=tower, render=os.path.join(a.out, f"tower_{view}.png"),
                view=view, size=a.size, unit="mm", scene=True)
        report["outputs"] += r["outputs"]
    r = a3d("gen.forma", script_file=tower, draw=os.path.join(a.out, "tower_blueprint.svg"),
            unit="mm", scene=True)
    report["outputs"] += r["outputs"]

    # one MoE layer exploded
    r = a3d("gen.forma", script_file=layer, out=os.path.join(a.out, "deepseek_layer.glb"),
            render=os.path.join(a.out, "layer_iso.png"), draw=os.path.join(a.out, "layer_blueprint.svg"),
            view="iso", size=a.size, unit="mm", scene=True)
    report["outputs"] += r["outputs"]

    # token ascending the residual stream
    if a.frames:
        fdir = os.path.join(a.out, "frames")
        os.makedirs(fdir, exist_ok=True)
        for i in range(a.frames):
            src = write(os.path.join(a.scripts, f"frame_{i:03d}.forma"), G.tower_script(i, a.seed))
            png = os.path.join(fdir, f"frame_{i:03d}.png")
            a3d("gen.forma", script_file=src, render=png, view="iso", size=a.size, unit="mm", scene=True)
            report["frames"].append(png)
        if shutil.which("ffmpeg"):
            mp4 = os.path.join(a.out, "token_flow.mp4")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(a.fps),
                            "-i", os.path.join(fdir, "frame_%03d.png"), "-c:v", "libx264",
                            "-pix_fmt", "yuv420p", "-crf", "18", mp4], check=True)
            report["outputs"].append(mp4)
        else:
            report["warnings"] = ["ffmpeg not found: frames rendered but no mp4 assembled"]

    report["elapsed_s"] = round(time.time() - t0, 1)
    report["config"] = {"layers": G.LAYERS, "dense_layers": G.DENSE_LAYERS,
                        "moe_layers": G.LAYERS - G.DENSE_LAYERS, "routed_experts": G.ROUTED_EXPERTS,
                        "shared_experts": G.SHARED_EXPERTS, "top_k": G.TOP_K,
                        "expert_groups": G.EXPERT_GROUPS, "topk_group": G.TOPK_GROUP}
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
