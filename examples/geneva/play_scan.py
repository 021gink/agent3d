"""How much dwell play does the running clearance cost?

With zero clearance the swept relief on the rim is 85.25 deg and the locking arc subtends
2*gamma = 106.90 deg, so the arc is always backed and the wheel is fully locked. Any clearance
inflates the relief near the rim (the arc grazes rho = r_L there) and opens a gap the arc can sink
into. This measures play as a function of clearance and of the locking radius.
"""
import math

import numpy as np
from shapely import affinity
from shapely.geometry import Point
from shapely.ops import unary_union

import geneva as G
import build as B

G.SEG = 720
_W0 = {}


def wheel0(r_l):
    """Wheel at rest (delta = 0) for a given locking radius, cached."""
    if r_l not in _W0:
        G.R_L = r_l
        _W0[r_l] = G.wheel2d(0.0)
    return _W0[r_l]


def wheel_at(delta, r_l):
    return affinity.rotate(wheel0(r_l), math.degrees(delta), origin=G.O2)


def lock_for(r_l, clear, n_phase=2881):
    G.R_L = r_l
    disc = Point(G.O1).buffer(r_l, G.SEG)
    forb = []
    for phi in np.linspace(-G.BETA, G.BETA, n_phase):
        w = affinity.rotate(wheel_at(G.wheel_angle(phi), r_l), -math.degrees(phi), origin=G.O1)
        forb.append(w.intersection(disc))
    u = unary_union(forb)
    return disc.difference(u.buffer(clear, join_style=2) if clear > 0 else u)


def driver_at(phi, lock, r_l):
    parts = [affinity.rotate(lock, math.degrees(phi), origin=G.O1)]
    parts.append(Point(G.RC * math.cos(phi), G.RC * math.sin(phi)).buffer(G.PIN_R, 180))
    return unary_union(parts)


def play(lock, phi, direction, r_l, hi=6.4, it=18):
    """Largest wheel rotation (deg) from the dwell pose that stays collision free, bisected."""
    d = driver_at(phi, lock, r_l)
    base = G.wheel_angle(phi)
    if d.intersection(wheel_at(base + direction * math.radians(hi), r_l)).area <= 0:
        return hi
    lo = 0.0
    for _ in range(it):
        mid = (lo + hi) / 2
        if d.intersection(wheel_at(base + direction * math.radians(mid), r_l)).area > 0:
            hi = mid
        else:
            lo = mid
    return lo


def measure(r_l, clear, n_dwell=361):
    lock = lock_for(r_l, clear)
    rows = []
    for phi in np.linspace(G.BETA + 1e-4, 2 * math.pi - G.BETA - 1e-4, n_dwell):
        rows.append((math.degrees(phi), play(lock, phi, +1, r_l), play(lock, phi, -1, r_l)))
    free = [r for r in rows if r[1] > 1e-9 or r[2] > 1e-9]
    return dict(
        r_lock=r_l, clear=clear, gamma=G.gamma_of(r_l),
        kept=lock.area / (math.pi * r_l ** 2) * 100.0,
        free_fraction=len(free) / len(rows) * 100.0,
        worst=max(max(r[1], r[2]) for r in rows),
        worst_pos=max(r[1] for r in rows), worst_neg=max(r[2] for r in rows),
    )


if __name__ == "__main__":
    print("dwell play vs running clearance, r_L = 20.0 mm")
    print(f"{'clear':>7} {'gamma':>7} {'kept%':>7} {'free%':>7} {'worst+':>8} {'worst-':>8}")
    for cl in (0.0, 0.02, 0.05, 0.10, 0.15):
        m = measure(B.R_L, cl)
        print(f"{m['clear']:7.2f} {m['gamma']:7.2f} {m['kept']:7.1f} {m['free_fraction']:7.1f} "
              f"{m['worst_pos']:8.4f} {m['worst_neg']:8.4f}")

    print("\ndwell play vs locking radius, clearance 0.15 mm")
    print(f"{'r_L':>7} {'gamma':>7} {'kept%':>7} {'free%':>7} {'worst+':>8} {'worst-':>8}")
    for rl in (14.0, 16.0, 18.0, 20.0, 21.3, 23.0):
        m = measure(rl, G.CLEAR)
        print(f"{m['r_lock']:7.1f} {m['gamma']:7.2f} {m['kept']:7.1f} {m['free_fraction']:7.1f} "
              f"{m['worst_pos']:8.4f} {m['worst_neg']:8.4f}")
