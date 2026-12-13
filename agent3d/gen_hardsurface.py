"""gen.hardsurface: parametric mechanical parts built from exact booleans."""
from __future__ import annotations

import math

import numpy as np

from .core import P, ToolError, coerce, tool
from . import shapes
from .gen_basic import COMMON_OUT, finish

PRESET_PARAMS = {
    "gear": {"teeth": 24, "module": 0.01, "thickness": 0.02, "pressure_angle": 20.0, "bore": 0.01, "hub_radius": 0.0, "hub_height": 0.0, "lightening_holes": 0},
    "pipe": {"path": [[0, 0, 0], [0, 1, 0], [1, 1, 0]], "radius": 0.05, "wall": 0.01, "flanges": True, "flange_radius": 0.09, "flange_thickness": 0.015, "segments": 32},
    "panel": {"size": [1.0, 0.04, 0.6], "bevel": 0.006, "vent_rows": 3, "vent_cols": 6, "vent_depth": 0.02, "bolts": True, "bolt_radius": 0.012},
    "crate": {"size": [1.0, 1.0, 1.0], "frame": 0.08, "inset": 0.02, "braces": True},
    "bracket": {"width": 0.06, "leg_a": 0.12, "leg_b": 0.1, "thickness": 0.008, "hole_radius": 0.004, "gusset": True, "fillet": 0.002},
    "greeble": {"size": [1.0, 0.05, 1.0], "count": 40, "max_height": 0.08, "cell": 0.1},
}


def _merge(defaults: dict, params: dict) -> dict:
    if not isinstance(params, dict):
        raise ToolError('BAD_ARGS', 'preset params must be an object')
    unknown = set(params) - set(defaults)
    if unknown:
        raise ToolError("BAD_ARGS", f"unknown preset params {sorted(unknown)}", hint=f"valid: {sorted(defaults)}")
    out = dict(defaults)
    for key, value in params.items():
        if key == 'size':
            out[key] = shapes._vec3(value, key, defaults[key], positive=True)
        elif key == 'path':
            if not isinstance(value, list):
                raise ToolError('BAD_ARGS', 'path must contain 3D points')
            out[key] = [shapes._vec3(pt, key) for pt in value]
        else:
            typ = type(defaults[key]).__name__
            out[key] = coerce(P(key, typ, required=True, min=0), value)
    return out


def _m3():
    import manifold3d

    return manifold3d


def gear(teeth, module, thickness, pressure_angle, bore, hub_radius, hub_height, lightening_holes, **_):
    m3 = _m3()
    z = int(teeth)
    if not 8 <= z <= 150:
        raise ToolError("BAD_ARGS", "teeth must be in [8, 150]")
    m = shapes._pos(module, "module")
    pa = math.radians(float(pressure_angle))
    r = m * z / 2
    rb = r * math.cos(pa)
    ra = r + m
    rf = max(r - 1.25 * m, 1e-6)

    def inv(a):
        return math.tan(a) - a

    half = math.pi / (2 * z) + inv(pa)  # half tooth angle at base circle
    pts = []
    n_flank = 8
    r0 = max(rf, rb)
    radii = np.linspace(r0, ra, n_flank)
    for k in range(z):
        c = 2 * math.pi * k / z
        right, left = [], []
        for rho in radii:
            a = math.acos(min(1.0, rb / rho))
            th = half - inv(a)
            right.append((rho, c - th))
            left.append((rho, c + th))
        pts.append((rf, c - math.pi / z))
        if rf < rb:
            pts.append((rf, c - half))
        pts += right + left[::-1]
        if rf < rb:
            pts.append((rf, c + half))
    xy = np.array([[rho * math.cos(t), rho * math.sin(t)] for rho, t in pts])
    cs = m3.CrossSection([xy], m3.FillRule.Positive)
    if bore > 0:
        if bore >= rf * 0.9:
            raise ToolError("BAD_ARGS", f"bore {bore} >= root radius {rf:.4f}")
        cs = cs - m3.CrossSection.circle(float(bore), 48)
    holes = int(lightening_holes)
    if holes:
        hr = (rf - max(bore, hub_radius) ) * 0.28
        rc = (rf + max(bore, hub_radius)) / 2
        if hr <= 0:
            raise ToolError("BAD_ARGS", "no room for lightening holes")
        for i in range(holes):
            t = 2 * math.pi * i / holes
            cs = cs - m3.CrossSection.circle(hr, 32).translate((rc * math.cos(t), rc * math.sin(t)))
    th = shapes._pos(thickness, "thickness")
    # Disc centered on the origin like crate/panel; the hub stays one-sided and grows toward +Y.
    man = shapes.Z_TO_Y(cs.extrude(th).translate((0, 0, -th / 2)))
    if hub_radius > 0 and hub_height > 0:
        hub = m3.Manifold.cylinder(float(th + hub_height), float(hub_radius), float(hub_radius), 48)
        if bore > 0:
            hub = hub - m3.Manifold.cylinder(float(th + hub_height) * 1.1, float(bore), float(bore), 48)
        man = man + shapes.Z_TO_Y(hub).translate((0, -th / 2, 0))
    return man, {"pitch_radius": r, "outer_radius": ra, "root_radius": rf}


def pipe(path, radius, wall, flanges, flange_radius, flange_thickness, segments, **_):
    m3 = _m3()
    M = m3.Manifold
    pts = np.asarray(path, dtype=np.float64)
    if pts.ndim != 2 or pts.shape[1] != 3 or len(pts) < 2:
        raise ToolError("BAD_ARGS", "path must be >= 2 [x,y,z] points")
    if len(pts) > 200:
        raise ToolError("RESOURCE_LIMIT", "path has > 200 points")
    r = shapes._pos(radius, "radius")
    n = shapes.seg(segments)
    w = float(wall)
    if w < 0 or w >= r:
        raise ToolError("BAD_ARGS", "wall must be in [0, radius)")

    def tube(rad, extend=0.0):
        parts = []
        nseg = len(pts) - 1
        for i in range(nseg):
            a, b = pts[i], pts[i + 1]
            d = b - a
            L = float(np.linalg.norm(d))
            if L < 1e-9:
                raise ToolError("BAD_ARGS", "path has duplicate consecutive points")
            u = d / L
            # Extend by segment index, not by coordinate equality: a closed loop revisits pts[0]
            # and would otherwise get the bore pushed out mid-path, through the outer wall.
            first, last = i == 0, i == nseg - 1
            a2 = a - u * extend if first else a
            L2 = L + (extend if first else 0) + (extend if last else 0)
            R = shapes.align_z_to(u)
            T = np.zeros((3, 4))
            T[:, :3] = R
            T[:, 3] = a2
            parts.append(M.cylinder(L2, rad, rad, n).transform(T))
        for p in pts[1:-1]:
            parts.append(M.sphere(rad, n).translate(tuple(p)))
        return M.batch_boolean(parts, m3.OpType.Add)

    outer = tube(r)
    if flanges:
        fr = float(flange_radius)
        ft = float(flange_thickness)
        if fr <= r:
            raise ToolError("BAD_ARGS", "flange_radius must be > radius")
        for end, nxt in ((pts[0], pts[1]), (pts[-1], pts[-2])):
            u = (end - nxt) / np.linalg.norm(end - nxt)
            T = np.zeros((3, 4))
            T[:, :3] = shapes.align_z_to(u)
            T[:, 3] = end - u * ft
            outer = outer + M.cylinder(ft, fr, fr, n).transform(T)
    if w > 0:
        outer = outer - tube(r - w, extend=max(r, float(flange_thickness)) * 2)
    return outer, {"segments_count": len(pts) - 1}


def panel(size, bevel, vent_rows, vent_cols, vent_depth, bolts, bolt_radius, **_):
    M = _m3().Manifold
    sx, sy, sz = shapes._vec3(size, "size", positive=True)
    base = shapes.primitive("chamfer_box", size=[sx, sy, sz], bevel=bevel)
    cuts = []
    rows, cols = int(vent_rows), int(vent_cols)
    if rows > 0 and cols > 0:
        if rows * cols > 400:
            raise ToolError("RESOURCE_LIMIT", "vent_rows*vent_cols > 400")
        area_x, area_z = sx * 0.6, sz * 0.6
        px, pz = area_x / cols, area_z / rows
        slot_w = min(px, pz) * 0.25
        slot_l = px * 0.7
        d = min(float(vent_depth), sy * 0.9)
        for i in range(rows):
            for j in range(cols):
                cx = -area_x / 2 + px * (j + 0.5)
                cz = -area_z / 2 + pz * (i + 0.5)
                a = M.cylinder(d * 2, slot_w / 2, slot_w / 2, 16, True).rotate((-90, 0, 0)).translate((cx - slot_l / 2 + slot_w / 2, sy / 2, cz))
                b = M.cylinder(d * 2, slot_w / 2, slot_w / 2, 16, True).rotate((-90, 0, 0)).translate((cx + slot_l / 2 - slot_w / 2, sy / 2, cz))
                cuts.append(M.batch_hull([a, b]))
    out = base - M.batch_boolean(cuts, _m3().OpType.Add) if cuts else base
    if bolts:
        br = float(bolt_radius)
        heads = []
        for dx in (-1, 1):
            for dz in (-1, 1):
                p = (dx * (sx / 2 - br * 3), sy / 2, dz * (sz / 2 - br * 3))
                head = M.cylinder(br * 0.8, br, br * 0.85, 6).rotate((-90, 0, 0)).translate(p)
                heads.append(head)
        out = out + M.batch_boolean(heads, _m3().OpType.Add)
    return out, {}


def crate(size, frame, inset, braces, **_):
    M = _m3().Manifold
    sx, sy, sz = shapes._vec3(size, "size", positive=True)
    f = shapes._pos(frame, "frame")
    if f * 2 >= min(sx, sy, sz):
        raise ToolError("BAD_ARGS", "frame too thick for size")
    i = float(inset)
    body = M.cube((sx - 2 * i, sy - 2 * i, sz - 2 * i), True)
    beams = []
    for ax in range(3):
        dims = [sx, sy, sz]
        L = dims[ax]
        o = [a for a in range(3) if a != ax]
        for s1 in (-1, 1):
            for s2 in (-1, 1):
                sz3 = [f, f, f]
                sz3[ax] = L
                pos = [0.0, 0.0, 0.0]
                pos[o[0]] = s1 * (dims[o[0]] / 2 - f / 2)
                pos[o[1]] = s2 * (dims[o[1]] / 2 - f / 2)
                beams.append(M.cube(tuple(sz3), True).translate(tuple(pos)))
    if braces:
        for axis_face, (w, h) in ((2, (sx, sy)), (0, (sz, sy))):
            diag = math.hypot(w - 2 * f, h - 2 * f)
            ang = math.degrees(math.atan2(h - 2 * f, w - 2 * f))
            for side in (-1, 1):
                b = M.cube((diag, f * 0.8, f * 0.5), True).rotate((0, 0, ang))
                if axis_face == 2:
                    b = b.translate((0, 0, side * (sz / 2 - f * 0.25)))
                else:
                    b = b.rotate((0, 90, 0)).translate((side * (sx / 2 - f * 0.25), 0, 0))
                beams.append(b)
    out = body + M.batch_boolean(beams, _m3().OpType.Add)
    out = out ^ M.cube((sx, sy, sz), True)
    return out, {}


def bracket(width, leg_a, leg_b, thickness, hole_radius, gusset, fillet, **_):
    m3 = _m3()
    M = m3.Manifold
    w, a, b, t = (shapes._pos(x, n) for x, n in ((width, "width"), (leg_a, "leg_a"), (leg_b, "leg_b"), (thickness, "thickness")))
    prof = np.array([[0, 0], [a, 0], [a, t], [t, t], [t, b], [0, b]])
    cs = m3.CrossSection([prof])
    if fillet > 0:
        cs = cs.offset(-fillet, m3.JoinType.Round).offset(fillet, m3.JoinType.Round)
    body = cs.extrude(w).translate((0, 0, -w / 2))
    if gusset:
        g = m3.CrossSection([np.array([[t, t], [t + min(a, b) * 0.5, t], [t, t + min(a, b) * 0.5]])])
        body = body + g.extrude(t).translate((0, 0, -t / 2))
    hr = float(hole_radius)
    if hr > 0:
        for z in (-w / 4, w / 4):
            body = body - M.cylinder(t * 4, hr, hr, 32, True).rotate((90, 0, 0)).translate((t + (a - t) * 0.6, t / 2, z))
            body = body - M.cylinder(t * 4, hr, hr, 32, True).rotate((0, 90, 0)).translate((t / 2, t + (b - t) * 0.6, z))
    return body, {}


def greeble(size, count, max_height, cell, seed=0, **_):
    M = _m3().Manifold
    rng = np.random.default_rng(int(seed))
    sx, sy, sz = shapes._vec3(size, "size", positive=True)
    c = shapes._pos(cell, "cell")
    # 0.3 / 0.1 can be one ULP below 3. Do not round genuinely partial cells up.
    if max(sx, sz) / c > 4001:
        raise ToolError('RESOURCE_LIMIT', 'too many greeble cells')
    nx, nz = (math.floor(math.nextafter(length / c, math.inf)) for length in (sx, sz))
    if min(nx, nz) < 1:
        raise ToolError('BAD_ARGS', 'cell does not fit the plate')
    if nx * nz > 4000:
        raise ToolError("RESOURCE_LIMIT", "too many greeble cells (size/cell)^2 > 4000")
    k = min(int(count), nx * nz)
    base = M.cube((sx, sy, sz), True)
    cells = rng.choice(nx * nz, size=k, replace=False)
    parts = [base]
    for idx in cells:
        i, j = divmod(int(idx), nz)
        cx = -sx / 2 + c * (i + 0.5)
        cz = -sz / 2 + c * (j + 0.5)
        h = float(rng.uniform(0.15, 1.0) * max_height)
        kind = rng.integers(0, 3)
        fw = c * rng.uniform(0.4, 0.9)
        if kind == 0:
            p = M.cube((fw, h, c * rng.uniform(0.4, 0.9)), True)
        elif kind == 1:
            p = M.cylinder(h, fw / 2, fw / 2, 16, True).rotate((-90, 0, 0))
        else:
            p = M.cube((fw, h, fw), True) - M.cube((fw * 0.6, h, fw * 0.6), True).translate((0, h * 0.5, 0))
        parts.append(p.translate((cx, sy / 2 + h / 2, cz)))
    return M.batch_boolean(parts, _m3().OpType.Add), {"greebles": k}


BUILDERS = {"gear": gear, "pipe": pipe, "panel": panel, "crate": crate, "bracket": bracket, "greeble": greeble}


def build(preset: str, params: dict | None, seed: int = 0):
    if not isinstance(preset, str) or preset not in BUILDERS:
        raise ToolError("BAD_ARGS", f"unknown preset {preset!r}", hint=f"one of {sorted(BUILDERS)}")
    p = _merge(PRESET_PARAMS[preset], {} if params is None else params)
    if p.get('pressure_angle', 0) >= 90 or p.get('lightening_holes', 0) > 400 or seed < 0:
        raise ToolError('BAD_ARGS', 'invalid gear parameters or negative seed')
    return BUILDERS[preset](seed=seed, **p)


@tool("gen.hardsurface", level="usable",
      summary="Parametric hard-surface parts: gear (involute), pipe (polyline, hollow, flanged), panel (chamfered, vents, bolts), crate, L-bracket, greeble plate. Watertight, exact booleans.",
      requires=["manifold3d", "trimesh"],
      limits=["Fixed preset vocabulary; not a general CAD kernel (no fillets between arbitrary faces).",
              "Pipe bends are sphere-jointed (no swept bend radius).",
              "Single material per part; no UVs.",
              "gear: the toothed disc is centered on the origin; hub_radius/hub_height raise a one-sided hub toward +Y.",
              "Preset defaults: " + "; ".join(f"{k}={v}" for k, v in PRESET_PARAMS.items())],
      params=[
          P("preset", "str", required=True, choices=sorted(BUILDERS)),
          P("params", "json", None, container="object", help="preset parameters as JSON object; see limits for defaults"),
          P("seed", "int", 0, help="used by greeble"),
          *COMMON_OUT,
      ])
def gen_hardsurface(preset, params, seed, out, color, metallic, roughness):
    man, extra = build(preset, params, seed)
    return finish(man, out, color, metallic, roughness, {"preset": preset, **extra})
