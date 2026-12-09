"""Build the Geneva drive as Forma parts at a real mechanism pose, and export the kinematics.

The locking disc is not drawn by hand: its relief is the swept wheel subtracted from a full disc
(geneva.lock_disc_profile), so the only free parameter is the locking radius.

Reference pose is phi = 0 (crank pointing at the wheel) with the wheel at delta = wheel_angle(0),
so the exported GLB is a valid mechanism pose. The animator only needs to add (phi, delta - delta0).
"""
import json
import math
import os
import subprocess
import sys

import geneva as G

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
OUT = os.path.join(HERE, "build")
A3D = [sys.executable, "-m", "agent3d"]

R_L = 20.0
TOL = 0.004            # polygon simplification tolerance, mm
PHI0 = 0.0
DELTA0 = G.wheel_angle(PHI0)


def poly_points(geom, tol=TOL):
    g = geom.simplify(tol, preserve_topology=True)
    if g.geom_type != "Polygon":
        raise SystemExit(f"expected a single polygon, got {g.geom_type}")
    return list(g.exterior.coords)[:-1], g


def fmt(pts):
    return "[" + ",".join(f"({x:.5f},{y:.5f})" for x, y in pts) + "]"


_POLYS = {}


def polys():
    """Locking disc and wheel outlines, computed once (the sweep is the expensive part)."""
    if not _POLYS:
        G.SEG, G.R_L = 720, R_L
        lock, _ = G.lock_disc_profile()
        wheel = G.wheel2d(0.0)
        lock_pts, lock_s = poly_points(lock)
        wheel_pts, wheel_s = poly_points(wheel)
        _POLYS.update(lock_pts=lock_pts, wheel_pts=wheel_pts, lock=lock_s, wheel=wheel_s,
                      lock_exact=lock, wheel_exact=wheel)
    return _POLYS


def build_script(phi=PHI0, delta=DELTA0):
    """Emit a Forma script with the two parts rotated into the given pose."""
    P = polys()
    lock_pts, wheel_pts = P["lock_pts"], P["wheel_pts"]
    wheel = G.wheel2d(0.0)

    arm_len = G.RC + 4.0
    d2 = math.degrees(delta)
    p2 = math.degrees(phi)
    lines = [
        'units("mm")',
        f'wheel = extrude2d({fmt(wheel_pts)}, {G.Z_WHEEL[0]}, {G.Z_WHEEL[1]})'
        f' | move({-G.A}, 0, 0) | rot(0, 0, {d2:.6f}) | move({G.A}, 0, 0)',
        f'lock = extrude2d({fmt(lock_pts)}, {G.Z_DISC[0]}, {G.Z_DISC[1]})',
        f'hub = cyl({G.HUB_R}, {G.Z_DISC[1] - G.Z_ARM[0]}, segs=96, z0={G.Z_ARM[0]})',
        f'arm = box({arm_len}, 8, {G.Z_ARM[1] - G.Z_ARM[0]}, at=({arm_len / 2}, 0, '
        f'{(G.Z_ARM[0] + G.Z_ARM[1]) / 2}))',
        f'pin = cyl({G.PIN_R}, {G.Z_WHEEL[1] - G.Z_ARM[0]}, segs=96, at=({G.RC}, 0, '
        f'{(G.Z_ARM[0] + G.Z_WHEEL[1]) / 2}))',
        'driver = lock | add(hub) | add(arm) | add(pin) | rot(0, 0, '
        f'{p2:.6f})',
        'plate = box(120, 90, 4, at=(22, 0, -10))',
        'post1 = cyl(4, 4, segs=48, at=(0, 0, -6))',
        'post2 = cyl(3, 8, segs=48, at=(40, 0, -4))',
        'base = plate | add(post1) | add(post2)',
        'del("lock"); del("hub"); del("arm"); del("pin"); del("plate"); del("post1"); del("post2")',
    ]
    return "\n".join(lines) + "\n", dict(
        lock_vertices=len(lock_pts), wheel_vertices=len(wheel_pts),
        lock_area=P["lock"].area, wheel_area=P["wheel"].area,
        lock_area_exact=P["lock_exact"].area, wheel_area_exact=P["wheel_exact"].area,
    )


def run(script_path, out_glb, critique=True):
    cmd = A3D + ["gen.forma", "--script_file", script_path, "--out", out_glb, "--scene", "true"]
    if critique:
        cmd += ["--critique", "true"]
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT)
    if p.returncode != 0:
        raise SystemExit(f"gen.forma failed ({p.returncode}):\n{p.stdout[-3000:]}\n{p.stderr[-2000:]}")
    return json.loads(p.stdout)


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    script, info = build_script()
    sp = os.path.join(OUT, "geneva.forma")
    with open(sp, "w") as f:
        f.write(script)
    print(f"script {len(script)/1024:.1f} KB  wheel {info['wheel_vertices']} v  lock {info['lock_vertices']} v")
    print(f"area error: wheel {abs(info['wheel_area']-info['wheel_area_exact'])/info['wheel_area_exact']*100:.4f}%"
          f"  lock {abs(info['lock_area']-info['lock_area_exact'])/info['lock_area_exact']*100:.4f}%")
    print(f"reference pose: phi0={PHI0} rad  delta0={DELTA0:.6f} rad ({math.degrees(DELTA0):.2f} deg)")

    res = run(sp, os.path.join(OUT, "geneva.glb"))
    st = res["stats"]
    print(f"\nok={res['ok']}  outputs={res['outputs']}")
    for name, v in sorted(st.get("parts", {}).items()):
        print(f"  {name:8s} vol={v['volume']:9.2f} tris={v['tris']:6d} watertight={v['watertight']} "
              f"genus={v['genus']} size={[round(s, 2) for s in v['size']]}")
    lint = st.get("lint", {})
    print(f"lint clean={lint.get('clean')}")
    for c in lint.get("contacts", []):
        print(f"  contact {c['a']}<->{c['b']} {c['kind']} d={c['min_distance']}")
    for f in lint.get("findings", []):
        print(f"  finding {f['code']} {f['part']}: {f['message']}")

    with open(os.path.join(OUT, "kinematics.json"), "w") as f:
        json.dump(dict(
            N=G.N, a=G.A, R=G.R, rc=G.RC, r_lock=R_L, pin_r=G.PIN_R, clear=G.CLEAR,
            beta=G.BETA, step=G.STEP, phi0=PHI0, delta0=DELTA0,
            o1=[0.0, 0.0], o2=[G.A, 0.0],
            z_wheel=G.Z_WHEEL, z_disc=G.Z_DISC, z_arm=G.Z_ARM,
        ), f, indent=1)
    print(f"\nwrote {OUT}/kinematics.json")
