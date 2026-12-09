"""2D verification of the shipped Geneva drive: relief geometry, running clearances, dwell play.

The interesting quantity is not "is the relief wide enough" but "what does the relief cost".
The wheel's locking arc lies exactly on the circle rho = r_L, so the swept relief grazes the disc
rim: with zero clearance it is 85 deg wide there, and any running clearance flares it out to over
200 deg. That flare is what the arc sinks into during the dwell, and it is the whole of the play.
"""
import json
import math
import os

import numpy as np
import shapely
from shapely import affinity
from shapely.geometry import Point

import geneva as G
import build as B
import play_scan as P

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "build")
G.SEG, G.R_L = 720, B.R_L

N_PSI = 1440
PSI = np.linspace(0, 2 * math.pi, N_PSI, endpoint=False)
_W0 = None


def wheel0():
    global _W0
    if _W0 is None:
        _W0 = G.wheel2d(0.0)
    return _W0


def clearance_field(rho, n_phi=2881):
    """min over crank phases of the distance from each point of the rho circle to the wheel."""
    o2 = np.array(G.O2)
    px0, py0 = rho * np.cos(PSI), rho * np.sin(PSI)
    best = np.full(N_PSI, np.inf)
    for phi in np.linspace(-G.BETA, G.BETA, n_phi):
        d = G.wheel_angle(phi)
        wx = px0 * math.cos(phi) - py0 * math.sin(phi)
        wy = px0 * math.sin(phi) + py0 * math.cos(phi)
        cx, cy = wx - o2[0], wy - o2[1]
        qx = o2[0] + cx * math.cos(-d) - cy * math.sin(-d)
        qy = o2[1] + cx * math.sin(-d) + cy * math.cos(-d)
        best = np.minimum(best, shapely.distance(wheel0(), shapely.points(qx, qy)))
    return best


def run_width(mask):
    """Longest circular run of True, in degrees."""
    n = len(mask)
    if mask.all():
        return 360.0
    if not mask.any():
        return 0.0
    r = np.roll(mask, -int(np.argmin(mask)))
    run = best = 0
    for v in r:
        run = run + 1 if v else 0
        best = max(best, run)
    return best * 360.0 / n


def main():
    lock, forb = G.lock_disc_profile()
    gam = G.gamma_of(B.R_L)
    full = math.pi * B.R_L ** 2
    report = {}

    print(f"N={G.N}  a={G.A}  R={G.R:.4f}  pin circle={G.RC:.4f}  r_L={B.R_L}")
    print(f"beta={math.degrees(G.BETA):.2f}  step={math.degrees(G.STEP):.1f}  "
          f"engagement={2*math.degrees(G.BETA):.1f}  dwell={360-2*math.degrees(G.BETA):.1f}")
    print(f"\nlocking arc subtends gamma={gam:.2f} deg at O1 (2*gamma={2*gam:.2f}); "
          f"beta={math.degrees(G.BETA):.2f}")
    print(f"arc half-width from O2 = {G.arc_half_width(B.R_L):.2f} deg, slot wall at "
          f"{G.slot_edge():.2f} deg -> margin {G.slot_edge()-G.arc_half_width(B.R_L):.2f} deg")
    report["gamma"] = gam
    report["arc_margin"] = G.slot_edge() - G.arc_half_width(B.R_L)
    report["lock_kept_pct"] = lock.area / full * 100.0
    print(f"locking disc keeps {lock.area/full*100:.1f}% of the full circle "
          f"(relief {full-lock.area:.2f} mm^2)")

    print("\nrelief width on circles about O1, by distance field "
          f"[raw sweep | with {G.LOCK_CLEAR} mm clearance]")
    report["relief"] = {}
    for frac in (0.85, 0.90, 0.95, 0.99, 0.999):
        f = clearance_field(frac * B.R_L)
        raw, clr = run_width(f <= 0.0), run_width(f <= G.LOCK_CLEAR)
        report["relief"][f"{frac:.3f}"] = [round(raw, 2), round(clr, 2)]
        print(f"  rho = {frac:.3f} r_L = {frac*B.R_L:6.3f} mm :  {raw:7.2f}  |  {clr:7.2f} deg")

    # pin/slot clearance is set by the slot width alone and must not depend on the relief
    rows = []
    for phi in np.linspace(-G.BETA, G.BETA, 433):
        w = G.wheel2d(G.wheel_angle(phi))
        pin = Point(G.RC * math.cos(phi), G.RC * math.sin(phi)).buffer(G.PIN_R, 180)
        dl = affinity.rotate(lock, math.degrees(phi), origin=G.O1)
        rows.append((math.degrees(phi), pin.distance(w), dl.distance(w),
                     pin.intersection(w).area + dl.intersection(w).area))
    report["pin_gap"] = [round(min(r[1] for r in rows), 6), round(max(r[1] for r in rows), 6)]
    report["lock_gap_indexing"] = [round(min(r[2] for r in rows), 6),
                                   round(max(r[2] for r in rows), 6)]
    report["interference_area_max"] = max(r[3] for r in rows)
    print(f"\nengagement, 433 phases: pin/slot gap {report['pin_gap'][0]:.6f} .. "
          f"{report['pin_gap'][1]:.6f} mm (design {G.CLEAR})")
    print(f"                       locking gap {report['lock_gap_indexing'][0]:.6f} .. "
          f"{report['lock_gap_indexing'][1]:.6f} mm (design {G.LOCK_CLEAR})")
    print(f"                       interference area max {report['interference_area_max']:.9f} mm^2")

    print(f"\ndwell play, shipped design (locking fit {G.LOCK_CLEAR} mm)")
    m = P.measure(B.R_L, G.LOCK_CLEAR)
    report["play"] = m
    print(f"  phases with free play: {m['free_fraction']:.1f}% of the dwell")
    print(f"  worst rotation +{m['worst_pos']:.4f} / -{m['worst_neg']:.4f} deg")

    print("\nplay vs locking fit (the design lever)")
    report["play_vs_clear"] = []
    for cl in (0.0, 0.02, 0.05, 0.10, 0.15, 0.25):
        mm = P.measure(B.R_L, cl)
        report["play_vs_clear"].append(mm)
        print(f"  clearance {cl:5.2f} mm -> {mm['free_fraction']:5.1f}% of dwell free, "
              f"worst {mm['worst']:.4f} deg")

    with open(os.path.join(OUT, "verify2d.json"), "w") as f:
        json.dump(report, f, indent=1)
    print(f"\nwrote {os.path.join(OUT, 'verify2d.json')}")


if __name__ == "__main__":
    main()
