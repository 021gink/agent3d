# Geneva drive, N = 5 — swept-relief locking disc

A five-slot external Geneva drive whose locking-disc relief is **computed**, not drawn: the relief is
the swept volume of the wheel through the engagement window, subtracted from the locking disc. The
same sweep then proves the result. Built with agent3d + Forma (exact polyhedral booleans), verified
by two independent instruments, delivered as an animated three.js scene.

## Deliverables

| Path | What |
|---|---|
| `geneva.py` | parameters, closed-form kinematics, 2D profiles, swept relief, phase sweep |
| `build.py` | emits the Forma script, builds `build/geneva.glb` + `build/kinematics.json` |
| `verify2d.py` | exact 2D verification → `build/verify2d.json` |
| `sweep3d.py` | 3D exact-boolean phase sweep → `build/verify3d.json` |
| `play_scan.py` | dwell play vs locking fit and vs locking radius |
| `export_web.py` | dumps `web/geneva_data.js` + `web/verify.js`, copies `build/geneva.glb` (authoritative) to `web/model/` |
| `web/geneva.html` | animated scene driven by the law, with the sweep evidence plotted |
| `shot.mjs` | headless screenshots of the scene |

## Geometry

```
N = 5        a = 40 mm        beta = 54 deg       step = 72 deg
R  = a cos(pi/N) = 32.3607    pin circle RC = a sin(pi/N) = 23.5114
r_L = 20.0    pin r = 2.0     slot half-width = 2.15
engagement 108 deg of crank, dwell 252 deg
pin/slot fit 0.15 mm, locking fit 0.10 mm
```

The concave arcs on the wheel are discs of radius `r_L` centred on O1 at rest, so the driver's
locking disc is the same radius. The arc subtends `gamma = 53.45 deg` at O1 (`2*gamma = 106.90 deg`).
Seen from O2 the arc half-width is `29.77 deg` against a slot wall at `32.19 deg`, leaving `2.42 deg`
of margin — above `r_L = 21.4` the arc would cut into the slot, so `r_L = 20` is inside the
admissible range.

## The method

The relief is the set of points the wheel occupies at some crank phase, expressed in the driver's own
frame (each phase rotated back by `-phi` about O1), inflated by the locking fit, subtracted from the
disc. Nothing is hand-drawn and nothing depends on N.

Two details that matter:

* **Sampling.** The raw union converges at a few hundred phases, but the clearance offset does not.
  The wheel's locking arc lies almost exactly on the circle `rho = r_L`, so the swept boundary is
  nearly tangent to it and a sub-millimetre radial error becomes tens of degrees of angular error on
  that circle. `n_phase = 2881` (0.0375 deg of crank) is where the relief stops moving.
* **The relief is not one number.** Measured as a distance field, which needs no polygon union and
  no buffer:

| circle about O1 | raw sweep | with 0.10 mm clearance |
|---|---|---|
| 0.850 r_L = 17.00 mm | 75.75 deg | 76.75 deg |
| 0.900 r_L = 18.00 mm | 73.75 deg | 74.75 deg |
| 0.950 r_L = 19.00 mm | 71.25 deg | 72.25 deg |
| 0.990 r_L = 19.80 mm | 69.25 deg | 70.75 deg |
| 0.999 r_L = 19.98 mm | 85.25 deg | **215.25 deg** |

The last row is the whole story: the arc grazes the rim, so within 0.1 mm of it the relief flares from
70 deg to 215 deg. The locking disc keeps 82.3 % of the full circle (relief 222.27 mm²).

## Verification

**Collision freedom — 3D, exact booleans, 720 phases (0.5 deg).** manifold3d intersection of the
exported driver and wheel meshes at every phase:

```
interference phases      0 / 720
max interference volume  9.35e-11 mm^3   (floating-point noise, tolerance 1e-6)
```

**Cross-check — Forma's own critique lint**, 12 phases, each a regenerated script:

```
phi = -54 -45 -30 -15 0 15 30 45 54   no driver<->wheel contact, clean=True
phi = 90 180 270                      FlushContact (locking arc on the disc), clean=True
```

No `PART_INTERSECTION` findings anywhere. During engagement the mechanism is genuinely clear; at the
dwell poses the arc bears on the disc, which is the lock doing its job.

**Clearances — 2D, exact, 433 engagement phases:**

```
pin/slot gap    0.150000 .. 0.151200 mm   (design 0.15)
locking gap     0.099985 .. 1.155079 mm   (design 0.10)
interference    0.000000000 mm^2
```

**3D minimum vertex distance while indexing** (`|phi| < 47 deg`, 24 phases): `0.1038 .. 1.1160 mm`.

**The browser re-implements the law and checks itself.** `web/geneva_scene.js` recomputes
`wheelAngle()` and compares against the table exported from Python: max deviation
**5.0e-7 deg over 3601 samples**. The animation cannot silently drift away from the verified
kinematics.

## What the clearance costs

During the dwell the arc can sink into the flared relief band before it lands on solid disc, so the
wheel has free play. Measured by bisection at 361 dwell phases:

| locking fit | dwell with free play | worst play |
|---|---|---|
| 0.00 mm | 0.0 % | 0.0000 deg |
| 0.02 mm | 42.7 % | 0.2655 deg |
| 0.05 mm | 43.2 % | 0.4443 deg |
| **0.10 mm (shipped)** | **43.8 %** | **0.6845 deg** |
| 0.15 mm | 44.3 % | 0.9076 deg |
| 0.25 mm | 45.4 % | 1.2850 deg |

**A zero-clearance drive locks completely; any running clearance costs play, roughly 6 deg per mm of
fit.** The fraction of dwell affected jumps from 0 to ~43 % at the first 0.02 mm and then barely
moves — what scales is the magnitude. The locking radius hardly matters (0.91–1.16 deg across
`r_L = 14..21.3` at a 0.15 mm fit), so the lever is the fit, not the geometry.

This is why the locking fit is 0.10 mm while the pin/slot fit stays 0.15 mm: the arc is a concentric
cylinder and can run much tighter than a pin in a slot. Going below ~0.1 mm trips Forma's critique
lint, which reports the pair as `GRAZING_GAP` ("unintended micro-gap") — at 0.05 mm the design still
had zero interference, but the lint is no longer clean.

## Corrections to earlier claims

Three numbers in the previous write-up were wrong, and one conclusion with them:

1. **"relief width W ≈ 120–132 deg."** Under-converged. The raw sweep on the rim is 85.25 deg, and
   with the locking fit it flares to 215.25 deg. A union of sampled polygons buffered by the
   clearance over-estimates the relief unless `n_phase >= 2881`; brute-force point sampling and the
   distance field agree with each other and not with the under-sampled union.
2. **"No single locking disc can fully lock an N=5 Geneva drive."** Not true as stated. At zero
   clearance the arc is always backed and the wheel is locked for the entire dwell. The correct
   statement is the table above: play is a function of the locking fit.
3. **"worst play 0.80 deg."** An artefact of a step-list cap. Bisected, it is 0.9076 deg at a 0.15 mm
   fit and 0.6845 deg at the shipped 0.10 mm.

## Reproduce

Inside WSL, where the venv lives (`_run.sh` at the repo root is the bridge used throughout):

```bash
bash _run.sh examples/geneva/geneva.py      # self-check: law, profiles, 2D sweep
bash _run.sh examples/geneva/build.py       # -> build/geneva.glb, build/kinematics.json
bash _run.sh examples/geneva/verify2d.py    # -> build/verify2d.json   (slow: 6 play scans)
bash _run.sh examples/geneva/sweep3d.py     # -> build/verify3d.json
bash _run.sh examples/geneva/export_web.py  # -> web/geneva_data.js, web/verify.js
cd examples/geneva/web && python -m http.server 8000   # then open geneva.html
node examples/geneva/shot.mjs "$HOME/.cache/agent3d/web/node_modules" \
     examples/geneva/web examples/geneva/build/shots   # headless screenshots
```

## Model

`base` 398 tris, `driver` 8270 tris, `wheel` 1416 tris — all watertight, genus 0. Profile area error
after polygon export: wheel 0.0171 %, locking disc 0.0105 %.
