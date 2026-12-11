"""Dump everything the web scene needs: the exact law, the 2D profiles, and the sweep evidence.

The browser re-implements wheel_angle() and checks itself against the table exported here, so the
animation is provably driven by the same law the verification used.
"""
import json
import math
import os
import shutil

import numpy as np
from shapely.geometry import Point, MultiPolygon
from shapely.geometry.polygon import orient

import geneva as G
import build as B
import play_scan as P
import verify2d as V

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")


def rings(geom):
    """Exterior + interior rings of a polygon/multipolygon as [[x,y],...] in mm."""
    if geom.is_empty:
        return []
    polys = list(geom.geoms) if isinstance(geom, MultiPolygon) else [geom]
    out = []
    for p in polys:
        if p.area < 1e-6:
            continue
        p = orient(p, 1.0)
        out.append(dict(outer=[[round(x, 4), round(y, 4)] for x, y in p.exterior.coords],
                        holes=[[[round(x, 4), round(y, 4)] for x, y in r.coords] for r in p.interiors]))
    return out


def main():
    G.SEG, G.R_L = 720, B.R_L
    lock, forb = G.lock_disc_profile()
    disc = Point(G.O1).buffer(G.R_L, G.SEG)
    relief = disc.intersection(forb)
    wheel = G.wheel2d(B.DELTA0)                 # matches the exported mesh at rotation 0

    # exact 2D clearance and interference, same 720 phases as the 3D sweep
    rows, _ = G.sweep(720, lock=lock)
    edge = math.degrees(G.BETA)
    gam = G.gamma_of(B.R_L)

    # The relief is not one number: the wheel's locking arc lies almost exactly on the circle
    # rho = r_L, so the clearance band flares out to ~200 deg at the rim and collapses to ~72 deg a
    # millimetre in. Measured as a distance field, which needs no polygon union and no buffer.
    widths = {}
    for frac in (0.85, 0.90, 0.95, 0.99, 0.999):
        f = V.clearance_field(frac * G.R_L)
        widths[f"{frac:.3f}"] = [round(V.run_width(f <= 0.0), 2),
                                 round(V.run_width(f <= G.LOCK_CLEAR), 2)]

    # how far the wheel can turn at each dwell phase before the arc lands on the disc
    lock_p = P.lock_for(B.R_L, G.LOCK_CLEAR)
    play = []
    for phi in np.linspace(G.BETA + 1e-4, 2 * math.pi - G.BETA - 1e-4, 361):
        play.append([round(math.degrees(phi), 4),
                     round(P.play(lock_p, phi, +1, B.R_L), 4),
                     round(P.play(lock_p, phi, -1, B.R_L), 4)])

    data = dict(
        params=dict(N=G.N, a=G.A, R=G.R, rc=G.RC, r_lock=B.R_L, pin_r=G.PIN_R,
                    clear=G.CLEAR, lock_clear=G.LOCK_CLEAR, slot_hw=G.SLOT_HW,
                    slot_r_in=G.SLOT_R_IN, beta=math.degrees(G.BETA), step=math.degrees(G.STEP),
                    phi0=math.degrees(B.PHI0), delta0=math.degrees(B.DELTA0),
                    z_wheel=list(G.Z_WHEEL), z_disc=list(G.Z_DISC), z_arm=list(G.Z_ARM),
                    o1=list(G.O1), o2=list(G.O2)),
        derived=dict(gamma=gam, arc_half_width=G.arc_half_width(B.R_L), slot_edge=G.slot_edge(),
                     arc_margin=G.slot_edge() - G.arc_half_width(B.R_L),
                     lock_kept=lock.area / (math.pi * B.R_L ** 2) * 100.0,
                     relief_area=relief.area, relief_width_field=widths),
        lock=rings(lock),
        relief=rings(relief),
        wheel=rings(wheel),
        sweep=[[round(r["phi"], 4), round(r["gap"], 6), round(r["inter"], 9),
                round(r["pin_gap"], 6), round(r["lock_gap"], 6)] for r in rows],
        play=play,
        law=[[round(math.degrees(p), 4), round(math.degrees(G.wheel_angle(p)), 6)]
             for p in np.linspace(-math.pi, math.pi, 3601)],
    )

    os.makedirs(WEB, exist_ok=True)
    path = os.path.join(WEB, "geneva_data.js")
    with open(path, "w") as f:
        f.write("window.__GENEVA = ")
        json.dump(data, f, separators=(",", ":"))
        f.write(";\n")

    # headline numbers from the two verification runs, so the page quotes the real results
    v3 = json.load(open(os.path.join(B.OUT, "verify3d.json")))
    v2 = json.load(open(os.path.join(B.OUT, "verify2d.json")))
    verify = dict(
        phases=len(v3["phases"]),
        interference_phases=v3["interference_phases"],
        max_inter_mm3=v3["max_inter_mm3"],
        lint_clean=all(r["clean"] for r in v3["lint"]),
        lint=[dict(phi=r["phi"], contact=r["dw"]) for r in v3["lint"]],
        free_fraction=v2["play"]["free_fraction"],
        worst_play=v2["play"]["worst"],
        play_vs_clear=[[m["clear"], m["free_fraction"], m["worst"]] for m in v2["play_vs_clear"]],
    )
    vpath = os.path.join(WEB, "verify.js")
    with open(vpath, "w") as f:
        f.write("window.__GENEVA_VERIFY = ")
        json.dump(verify, f, separators=(",", ":"))
        f.write(";\n")

    # build/geneva.glb is authoritative; the page loads a copy so web/ can be served on its own.
    model = os.path.join(WEB, "model", "geneva.glb")
    os.makedirs(os.path.dirname(model), exist_ok=True)
    shutil.copyfile(os.path.join(B.OUT, "geneva.glb"), model)

    idx = [r for r in rows if abs(((r["phi"] + 180) % 360) - 180) < edge - 7.0]
    print(f"lock kept {data['derived']['lock_kept']:.1f}%  relief {relief.area:.2f} mm^2")
    print(f"gamma {gam:.2f}  arc margin {data['derived']['arc_margin']:.2f} deg")
    print("relief width [raw sweep | with clearance]:")
    for k, (a, b) in widths.items():
        print(f"  rho = {k} r_L :  {a:7.2f}  |  {b:7.2f} deg")
    print(f"2D sweep 720 phases: interference in {sum(1 for r in rows if r['inter'] > 1e-9)}, "
          f"indexing gap {min(r['gap'] for r in idx):.4f} .. {max(r['gap'] for r in idx):.4f} mm")
    free = [p for p in play if p[1] > 0 or p[2] > 0]
    print(f"dwell play: {len(free)}/{len(play)} phases, worst {max(max(p[1], p[2]) for p in play):.4f} deg")
    print(f"wrote {path} ({os.path.getsize(path)/1024:.0f} KB), {vpath} and {model}")


if __name__ == "__main__":
    main()
