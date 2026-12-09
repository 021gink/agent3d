"""Geneva drive: parameters, closed-form kinematics, and the swept-volume locking relief.

The mechanism is a set of prisms along Z, so the relief the locking disc needs is a 2D polygon.
Computing it by swept subtraction (instead of the textbook's hand-drawn crescent) is the whole
point: it is exact, it generalises to any N, and the same sweep then proves the result.
"""
import math

import numpy as np
from shapely import affinity
from shapely.geometry import Point, box as sbox
from shapely.ops import unary_union

# ----------------------------------------------------------------------------- parameters (mm)
N = 5                                    # slots
A = 40.0                                 # centre distance O1 (driver) -> O2 (wheel)
STEP = 2 * math.pi / N                   # wheel advance per cycle
BETA = math.pi / 2 - math.pi / N         # half engagement angle of the crank
RC = A * math.sin(math.pi / N)           # pin circle radius  = 23.5114
R = A * math.cos(math.pi / N)            # wheel outer radius = 32.3607
R_L = 20.0                               # locking radius: concave arcs on wheel, convex disc on driver
                                         # (build.py pins the shipped value; see verify2d.py for the range)
PIN_R = 2.0
CLEAR = 0.15                             # pin/slot running clearance
LOCK_CLEAR = 0.10                        # locking disc / arc fit: the arc is a concentric cylinder,
                                         # so it can run tighter than the pin in its slot, and the dwell
                                         # play scales directly with it (see play_scan.py). Below ~0.1 mm
                                         # Forma's critique lint flags the pair as GRAZING_GAP.
SLOT_HW = PIN_R + CLEAR                  # slot half width
SLOT_R_IN = 13.0                         # slot bottom radius from O2
Z_WHEEL = (0.0, 8.0)
Z_DISC = (0.0, 4.0)
Z_ARM = (-4.0, -1.0)
HUB_R = 6.0
SEG = 720                                # circle tessellation: chord error 0.3 um at R

O1 = (0.0, 0.0)
O2 = (A, 0.0)


def gamma_of(r_l):
    """Angle at O1 subtended by the concave locking arc on the rho = r_L circle (deg)."""
    c = (r_l ** 2 + A ** 2 - R ** 2) / (2 * A * r_l)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def arc_half_width(r_l):
    """Half-width of the locking arc as seen from O2 (deg). Must stay clear of the slot."""
    return math.degrees(math.acos(max(-1.0, min(1.0, (R ** 2 + A ** 2 - r_l ** 2) / (2 * R * A)))))


def slot_edge():
    """Angular position of the slot wall as seen from O2 (deg)."""
    return 180.0 / N - math.degrees(math.asin(SLOT_HW / R))


def wheel_angle(phi):
    """Continuous wheel rotation (rad) for crank angle phi (rad).

    delta = 0 means a concave locking arc is centred on O1 (the dwell orientation). An external
    Geneva drive counter-rotates, so delta decreases by STEP per cycle. At entry the pin sits on
    the wheel rim at world angle pi + pi/N from O2, which is where the engaging slot is at rest.
    """
    c = math.floor((phi + math.pi) / (2 * math.pi))
    pw = phi - c * 2 * math.pi
    if pw <= -BETA:
        return -c * STEP
    if pw >= BETA:
        return -(c + 1) * STEP
    pin = np.array([RC * math.cos(pw), RC * math.sin(pw)])
    d = pin - np.array(O2)
    raw = math.atan2(d[1], d[0]) - math.pi - math.pi / N
    dl = raw % (2 * math.pi)
    if dl > 0:
        dl -= 2 * math.pi          # (-2pi, 0]: 0 at entry, -STEP at exit
    return -c * STEP + dl


def wheel2d(delta=0.0):
    """Wheel profile in world coords, rotated by delta about O2."""
    disc = Point(O2).buffer(R, SEG)
    cuts = []
    for k in range(N):
        ang = math.degrees(STEP * k)
        # concave locking arc: a disc of radius R_L that lands on O1 when the wheel is at rest,
        # so build it one centre distance beyond O2 and swing it round
        cuts.append(affinity.rotate(Point(2 * A, 0.0).buffer(R_L, SEG), 180.0 + ang, origin=O2))
        # radial slot, offset half a step from the arcs (O2 is at x = A, so build it at +x first)
        s = sbox(A + SLOT_R_IN, -SLOT_HW, A + R + 1.0, SLOT_HW)
        cuts.append(affinity.rotate(s, ang + 180.0 + 180.0 / N, origin=O2))
    return affinity.rotate(disc.difference(unary_union(cuts)), math.degrees(delta), origin=O2)


def lock_disc_profile(n_phase=2881, clear=LOCK_CLEAR):
    """Largest locking disc that never touches the wheel while the wheel indexes.

    The forbidden material is the wheel swept through the engagement window, expressed in the
    driver's own frame (each phase rotated back by -phi about O1) and inflated by `clear`.

    n_phase has to be large. The raw union converges at a few hundred phases, but the clearance
    offset does not: the wheel's locking arc lies almost exactly on the circle rho = r_L, so the
    swept boundary is nearly tangent to it and a sub-millimetre radial error turns into tens of
    degrees of angular error on that circle. 2881 phases (0.0375 deg of crank) is where the
    relief width stops moving.
    """
    disc = Point(O1).buffer(R_L, SEG)
    forbidden = []
    for phi in np.linspace(-BETA, BETA, n_phase):
        w = affinity.rotate(wheel2d(wheel_angle(phi)), -math.degrees(phi), origin=O1)
        forbidden.append(w.intersection(disc))
    forb = unary_union(forbidden).buffer(clear, join_style=2)
    return disc.difference(forb), forb


def sweep(n=1440, lock=None):
    """Phase sweep of the 2D profile.

    Returns per-phase interference area, the combined gap, and the two gaps separately: the pin
    against the wheel (the drive fit) and the locking disc against the wheel (the lock fit).
    They are different numbers and they behave differently, so they are not collapsed.
    """
    if lock is None:
        lock, _ = lock_disc_profile()
    rows = []
    for phi in np.linspace(-math.pi, math.pi, n, endpoint=False):
        w = wheel2d(wheel_angle(phi))
        pin = Point(RC * math.cos(phi), RC * math.sin(phi)).buffer(PIN_R, 180)
        dl = affinity.rotate(lock, math.degrees(phi), origin=O1)
        d = unary_union([dl, pin])
        inter = d.intersection(w).area
        rows.append(dict(phi=math.degrees(phi), delta=math.degrees(wheel_angle(phi)),
                         inter=inter, gap=0.0 if inter > 0 else d.distance(w),
                         pin_gap=pin.distance(w), lock_gap=dl.distance(w),
                         pin_r2=pin.distance(Point(O2))))
    return rows, lock


if __name__ == "__main__":
    """Self-check of the kinematics and the profiles. The verification proper is verify2d.py."""
    print(f"N={N}  a={A}  beta={math.degrees(BETA):.3f}  engagement={2*math.degrees(BETA):.1f} deg"
          f"  dwell={360-2*math.degrees(BETA):.1f} deg")
    print(f"pin circle r={RC:.4f}  wheel R={R:.4f}  locking r_L={R_L}  a-R={A-R:.4f}")
    print(f"fits: pin/slot {CLEAR} mm, locking {LOCK_CLEAR} mm")
    ds = [wheel_angle(p) for p in np.linspace(-math.pi, math.pi, 721)]
    print(f"delta at entry/mid/exit: {math.degrees(wheel_angle(-BETA)):.4f} "
          f"{math.degrees(wheel_angle(0)):.4f} {math.degrees(wheel_angle(BETA)):.4f}"
          f"  (expect 0 / {-180.0/N:.0f} / {-360.0/N:.0f})")
    print(f"delta monotone over one turn: {all(b <= a + 1e-12 for a, b in zip(ds, ds[1:]))}"
          f"  total advance {math.degrees(ds[-1]-ds[0]):.2f} deg")

    lock, forb = lock_disc_profile()
    full = math.pi * R_L ** 2
    print(f"locking disc: area {lock.area:.2f} / {full:.2f} = {lock.area/full*100:.1f}% kept, "
          f"valid={lock.is_valid}, parts={len(getattr(lock, 'geoms', [lock]))}")

    rows, _ = sweep(720, lock=lock)
    bad = [r for r in rows if r["inter"] > 1e-9]
    edge = math.degrees(BETA)
    inside = [r for r in rows if abs(((r["phi"] + 180) % 360) - 180) < edge - 0.5]
    print(f"\nsweep 720 phases (0.5 deg): interference in {len(bad)} phases")
    if bad:
        w = max(bad, key=lambda r: r["inter"])
        print(f"  worst: phi={w['phi']:.2f} area={w['inter']:.4f}")
    print(f"engagement: pin/slot gap {min(r['pin_gap'] for r in inside):.6f} .. "
          f"{max(r['pin_gap'] for r in inside):.6f} mm (design {CLEAR})")
    print(f"            locking gap  {min(r['lock_gap'] for r in inside):.6f} .. "
          f"{max(r['lock_gap'] for r in inside):.6f} mm (design {LOCK_CLEAR})")
    engaged = [r for r in inside if r["pin_r2"] < R]
    print(f"pin inside the wheel rim while indexing: {len(engaged)}/{len(inside)} phases "
          f"(deepest {R - min(r['pin_r2'] for r in inside):.3f} mm inside the rim)")
