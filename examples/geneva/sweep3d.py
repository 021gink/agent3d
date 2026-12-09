"""3D phase sweep of the Geneva drive: exact boolean interference at every crank phase.

Two independent instruments, and they have to agree:
  * manifold3d on the exported GLB triangles (fast enough for 720 phases)
  * Forma's own critique lint on a regenerated script (authoritative, but one subprocess per phase)
"""
import json
import math
import os
import subprocess
import sys

import numpy as np
import trimesh

import geneva as G
import build as B

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "build")
GLB = os.path.join(OUT, "geneva.glb")

PHI0, DELTA0 = B.PHI0, B.DELTA0
_WARNED = [False]


def load_parts():
    sc = trimesh.load(GLB, process=False)
    parts = {}
    for name, geom in sc.geometry.items():
        m = geom.copy()
        m.merge_vertices()          # GLB splits vertices per normal; manifold3d needs a closed shell
        parts[name] = m
    return parts


def rot_about(mesh, angle, pivot):
    """Rotate about the glTF +Y axis (Forma's Z) through `pivot`, in metres."""
    T = trimesh.transformations.translation_matrix(-pivot)
    R = trimesh.transformations.rotation_matrix(angle, [0, 1, 0])
    Tb = trimesh.transformations.translation_matrix(pivot)
    return mesh.copy().apply_transform(Tb @ R @ T)


def min_gap(a, b, n=4000):
    """Smallest distance between the two surfaces, sampled on the vertices of each."""
    from scipy.spatial import cKDTree
    ta, tb = cKDTree(a.vertices), cKDTree(b.vertices)
    d1, _ = tb.query(a.vertices)
    d2, _ = ta.query(b.vertices)
    return float(min(d1.min(), d2.min()))


def sweep_mesh(parts, n=720):
    drv, whl = parts["driver"], parts["wheel"]
    o1 = np.array([0.0, 0.0, 0.0])
    o2 = np.array([G.A / 1000.0, 0.0, 0.0])
    rows = []
    for phi in np.linspace(-math.pi, math.pi, n, endpoint=False):
        delta = G.wheel_angle(phi)
        d = rot_about(drv, phi - PHI0, o1)
        w = rot_about(whl, delta - DELTA0, o2)
        try:
            inter = trimesh.boolean.intersection([d, w], engine="manifold")
            vol = float(abs(inter.volume)) if len(inter.faces) else 0.0
        except Exception as e:                       # a boolean failure is itself a finding
            if not _WARNED[0]:
                _WARNED[0] = True
                print(f"  boolean failed: {type(e).__name__}: {e}")
            vol = float("nan")
        rows.append(dict(phi=math.degrees(phi), delta=math.degrees(delta), inter=vol))
    return rows


def sweep_forma(phases):
    """Run Forma's critique lint at the given crank phases (deg)."""
    out = []
    for p in phases:
        phi = math.radians(p)
        delta = G.wheel_angle(phi)
        script, _ = B.build_script(phi, delta)
        sp = os.path.join(OUT, f"_phase_{p:07.2f}.forma")
        with open(sp, "w") as f:
            f.write(script)
        res = B.run(sp, os.path.join(OUT, f"_phase_{p:07.2f}.glb"), critique=True)
        os.remove(sp)
        os.remove(os.path.join(OUT, f"_phase_{p:07.2f}.glb"))
        lint = res["stats"].get("lint", {})
        kinds = [c for c in lint.get("contacts", []) if {c["a"], c["b"]} == {"driver", "wheel"}]
        out.append(dict(phi=p, delta=math.degrees(delta), clean=lint.get("clean"),
                        dw=[c["kind"] for c in kinds],
                        findings=[f["code"] for f in lint.get("findings", [])]))
    return out


if __name__ == "__main__":
    parts = load_parts()
    print("parts:", {k: (len(v.faces), [round(float(x), 4) for x in v.extents]) for k, v in parts.items()})

    rows = sweep_mesh(parts, 720)
    tol = 1e-6                       # mm^3; manifold3d returns float noise, not exact zeros
    bad = [r for r in rows if not (r["inter"] <= tol)]
    print(f"\nmanifold3d sweep, 720 phases (0.5 deg): interference in {len(bad)} phases")
    if bad:
        w = max(bad, key=lambda r: (r["inter"] if r["inter"] == r["inter"] else 1e9))
        print(f"  worst phi={w['phi']:.2f} volume={w['inter']:.6f} mm^3")
        print("  first few:", [(round(r['phi'], 2), round(r['inter'], 5)) for r in bad[:8]])
    finite = [r["inter"] for r in rows if r["inter"] == r["inter"]]
    print(f"  interference volume: max {max(finite):.9f} mm^3 over {len(finite)} phases")

    edge = math.degrees(G.BETA)
    # The locking arc starts bearing on the disc a few degrees before the pin leaves the slot,
    # so the pure indexing regime is narrower than the engagement window.
    HANDOVER = 7.0
    inside = [r for r in rows if abs(((r["phi"] + 180) % 360) - 180) < edge - HANDOVER]
    o1 = np.array([0.0, 0.0, 0.0])
    o2 = np.array([G.A / 1000.0, 0.0, 0.0])
    gaps = []
    for r in inside[::8]:
        phi = math.radians(r["phi"])
        d = rot_about(parts["driver"], phi - PHI0, o1)
        w = rot_about(parts["wheel"], G.wheel_angle(phi) - DELTA0, o2)
        gaps.append((r["phi"], min_gap(d, w) * 1000.0))
    print(f"\n3D min vertex distance while indexing (|phi| < {edge-HANDOVER:.0f} deg, {len(gaps)} phases): "
          f"{min(g for _, g in gaps):.4f} .. {max(g for _, g in gaps):.4f} mm "
          f"(designed {G.CLEAR} mm)")
    hand = [r for r in rows if edge - HANDOVER <= abs(((r["phi"] + 180) % 360) - 180) <= edge]
    print(f"handover band {edge-HANDOVER:.0f}..{edge:.0f} deg: {len(hand)} phases, "
          f"interference max {max(r['inter'] for r in hand):.9f} mm^3")

    print("\nForma critique lint cross-check:")
    phases = [-54.0, -45.0, -30.0, -15.0, 0.0, 15.0, 30.0, 45.0, 54.0, 90.0, 180.0, 270.0]
    lint = sweep_forma(phases)
    for r in lint:
        print(f"  phi={r['phi']:7.2f} delta={r['delta']:8.3f} clean={r['clean']} "
              f"driver<->wheel={r['dw'] or 'no contact'} findings={r['findings']}")

    report = dict(
        phases=[round(r["phi"], 3) for r in rows],
        inter_mm3=[None if r["inter"] != r["inter"] else round(r["inter"], 9) for r in rows],
        max_inter_mm3=max(finite),
        interference_phases=len(bad),
        indexing_gap_mm=[[round(p, 3), round(g, 5)] for p, g in gaps],
        handover_deg=[edge - HANDOVER, edge],
        lint=lint,
    )
    with open(os.path.join(OUT, "verify3d.json"), "w") as f:
        json.dump(report, f, indent=1)
    print(f"\nwrote {os.path.join(OUT, 'verify3d.json')}")
