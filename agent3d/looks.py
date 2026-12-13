"""Look-development data shared by the Blender (Cycles) and three.js back ends.

Everything here is plain data so both renderers resolve the same names to the same intent:

  MATERIALS  glTF metallic-roughness PBR factors + optional procedural `detail` (Blender only, bakeable).
  PALETTES   art-direction presets: semantic role -> material spec. Parts are assigned roles from their names.
  RIGS       lighting / world / ground / camera presets (studio, product, dramatic, outdoor, ...).

A material spec is either a preset name ("painted_metal") or a dict
{"preset": "painted_metal", "base_color": "#c0392b", "roughness": 0.4, "detail": {"edge_wear": 0.6}}.
"""
from __future__ import annotations

import copy
import fnmatch
import re

from .core import P, ToolError, coerce

# detail keys (all optional, 0 disables):
#   noise          roughness/colour break-up amount 0-1           noise_scale  texture scale relative to object size
#   edge_wear      exposes `edge_color` on convex edges 0-1       cavity_dirt  darkens concave areas (AO) 0-1
#   bump           micro surface bump strength 0-1                pattern      none|brushed|grain|speckle|hex|knurl
MATERIALS: dict[str, dict] = {
    # metals
    "steel_brushed": {"base_color": "#b9bcc0", "metallic": 1.0, "roughness": 0.32,
                      "detail": {"pattern": "brushed", "noise": 0.25, "bump": 0.15, "cavity_dirt": 0.25}},
    "steel_dark": {"base_color": "#4a4d52", "metallic": 1.0, "roughness": 0.38,
                   "detail": {"noise": 0.3, "cavity_dirt": 0.35, "bump": 0.1}},
    "chrome": {"base_color": "#e8e9eb", "metallic": 1.0, "roughness": 0.06, "detail": {"noise": 0.05}},
    "aluminum_raw": {"base_color": "#d4d6d9", "metallic": 1.0, "roughness": 0.28,
                     "detail": {"noise": 0.2, "pattern": "brushed", "bump": 0.08}},
    "aluminum_anodized": {"base_color": "#3a5f8a", "metallic": 1.0, "roughness": 0.3,
                          "detail": {"noise": 0.15, "edge_wear": 0.25, "edge_color": "#d4d6d9"}},
    "brass": {"base_color": "#d4a64a", "metallic": 1.0, "roughness": 0.28, "detail": {"noise": 0.35, "cavity_dirt": 0.4}},
    "copper": {"base_color": "#d08a5c", "metallic": 1.0, "roughness": 0.3, "detail": {"noise": 0.4, "cavity_dirt": 0.45}},
    "gold": {"base_color": "#f1c95a", "metallic": 1.0, "roughness": 0.18, "detail": {"noise": 0.1}},
    "cast_iron": {"base_color": "#3d3b39", "metallic": 0.9, "roughness": 0.7,
                  "detail": {"pattern": "speckle", "noise": 0.5, "bump": 0.35, "cavity_dirt": 0.4}},
    "painted_metal": {"base_color": "#d9a21b", "metallic": 0.0, "roughness": 0.42, "clearcoat": 0.2,
                      "detail": {"edge_wear": 0.55, "edge_color": "#8c8f93", "cavity_dirt": 0.45, "noise": 0.3, "bump": 0.05}},
    "powder_coat": {"base_color": "#2b2e33", "metallic": 0.0, "roughness": 0.55,
                    "detail": {"pattern": "speckle", "noise": 0.2, "bump": 0.12, "edge_wear": 0.15, "edge_color": "#6b6f75"}},
    "rusted_metal": {"base_color": "#7a4a2a", "metallic": 0.3, "roughness": 0.85,
                     "detail": {"noise": 0.9, "bump": 0.5, "cavity_dirt": 0.6, "pattern": "speckle"}},
    # plastics / polymers
    "plastic_matte": {"base_color": "#e6e6e3", "metallic": 0.0, "roughness": 0.6,
                      "detail": {"pattern": "speckle", "noise": 0.1, "bump": 0.05, "cavity_dirt": 0.2}},
    "plastic_glossy": {"base_color": "#f2f2ef", "metallic": 0.0, "roughness": 0.18, "clearcoat": 0.4,
                       "detail": {"noise": 0.05, "cavity_dirt": 0.15}},
    "plastic_soft_touch": {"base_color": "#2a2c30", "metallic": 0.0, "roughness": 0.78, "detail": {"noise": 0.1, "bump": 0.06}},
    "rubber": {"base_color": "#1d1e20", "metallic": 0.0, "roughness": 0.88,
               "detail": {"noise": 0.25, "bump": 0.2, "cavity_dirt": 0.2}},
    "silicone": {"base_color": "#e05a47", "metallic": 0.0, "roughness": 0.5, "subsurface": 0.15, "detail": {"noise": 0.05}},
    # transparent
    "glass_clear": {"base_color": "#ffffff", "metallic": 0.0, "roughness": 0.02, "transmission": 1.0, "ior": 1.5},
    "glass_frosted": {"base_color": "#f4f7f8", "metallic": 0.0, "roughness": 0.35, "transmission": 1.0, "ior": 1.5},
    "glass_tinted": {"base_color": "#3d5a66", "metallic": 0.0, "roughness": 0.04, "transmission": 0.95, "ior": 1.5},
    # emissive
    "emissive_led": {"base_color": "#101010", "metallic": 0.0, "roughness": 0.3, "emissive": "#4fd1ff", "emissive_strength": 6.0},
    "emissive_warm": {"base_color": "#101010", "metallic": 0.0, "roughness": 0.3, "emissive": "#ffb36b", "emissive_strength": 5.0},
    # natural / architectural
    "wood_oak": {"base_color": "#b58553", "metallic": 0.0, "roughness": 0.55,
                 "detail": {"pattern": "grain", "noise": 0.6, "bump": 0.2, "cavity_dirt": 0.2}},
    "wood_walnut": {"base_color": "#5c3b24", "metallic": 0.0, "roughness": 0.45, "clearcoat": 0.15,
                    "detail": {"pattern": "grain", "noise": 0.6, "bump": 0.15}},
    "concrete": {"base_color": "#9a9894", "metallic": 0.0, "roughness": 0.92,
                 "detail": {"pattern": "speckle", "noise": 0.6, "bump": 0.4, "cavity_dirt": 0.35}},
    "stone": {"base_color": "#7d7a74", "metallic": 0.0, "roughness": 0.85,
              "detail": {"noise": 0.8, "bump": 0.6, "cavity_dirt": 0.5}},
    "ceramic_glazed": {"base_color": "#f3f1ec", "metallic": 0.0, "roughness": 0.12, "clearcoat": 0.6, "detail": {"noise": 0.05}},
    "leather": {"base_color": "#6b3f26", "metallic": 0.0, "roughness": 0.6,
                "detail": {"pattern": "speckle", "noise": 0.35, "bump": 0.35, "edge_wear": 0.2, "edge_color": "#8d5a3a"}},
    "fabric": {"base_color": "#59606b", "metallic": 0.0, "roughness": 0.95, "sheen": 0.5,
               "detail": {"pattern": "hex", "noise": 0.2, "bump": 0.25}},
    "knurled_steel": {"base_color": "#a9adb2", "metallic": 1.0, "roughness": 0.35,
                      "detail": {"pattern": "knurl", "bump": 0.6, "cavity_dirt": 0.4}},
    # neutral form-study material
    "clay": {"base_color": "#c9c4bc", "metallic": 0.0, "roughness": 0.7, "detail": {"cavity_dirt": 0.25}},
}

# Role keywords: a part whose name contains one of these words gets that role.
ROLE_KEYWORDS: dict[str, list[str]] = {
    "fastener": ["bolt", "screw", "nut", "rivet", "washer", "pin", "stud", "fastener"],
    "rubber": ["tire", "tyre", "grip", "gasket", "seal", "foot", "feet", "bumper", "oring", "o_ring", "hose", "cable"],
    "glass": ["glass", "lens", "window", "visor", "screen", "dome", "bulb"],
    "emissive": ["light", "headlight", "taillight", "led", "lamp", "glow", "indicator", "display"],
    "trim": ["trim", "frame", "rail", "bracket", "hinge", "rim", "bezel", "edge", "handle"],
    "accent": ["accent", "button", "knob", "cap", "logo", "badge", "stripe", "dial"],
    "mechanical": ["gear", "shaft", "axle", "spring", "bearing", "piston", "pipe", "valve", "flange", "hub"],
    "wood": ["wood", "plank", "board", "table_top", "tabletop", "shelf"],
    "ground": ["ground", "floor", "terrain", "base_plane"],
}
ROLES = ["body", "secondary", "trim", "accent", "fastener", "mechanical", "rubber", "glass", "emissive", "wood", "ground"]

PALETTES: dict[str, dict] = {
    "industrial": {
        "summary": "Safety-yellow painted machinery with dark steel trim, worn edges, rubber and bright fasteners.",
        "roles": {"body": "painted_metal", "secondary": {"preset": "powder_coat"}, "trim": "steel_dark",
                  "accent": {"preset": "painted_metal", "base_color": "#c0392b"}, "fastener": "steel_brushed",
                  "mechanical": "steel_dark", "rubber": "rubber", "glass": "glass_tinted", "emissive": "emissive_warm",
                  "wood": "wood_oak", "ground": "concrete"}},
    "scifi": {
        "summary": "Hero sci-fi hardware: white glossy panels, gunmetal under-structure, cyan emissive accents.",
        "roles": {"body": "plastic_glossy", "secondary": {"preset": "plastic_matte", "base_color": "#c9ccd1"},
                  "trim": "steel_dark", "accent": {"preset": "plastic_glossy", "base_color": "#ff6a2b"},
                  "fastener": "chrome", "mechanical": "steel_dark", "rubber": "plastic_soft_touch",
                  "glass": "glass_tinted", "emissive": "emissive_led", "wood": "plastic_matte", "ground": "concrete"}},
    "product": {
        "summary": "Consumer-electronics product shot: anodized aluminum, soft-touch polymer, glass, restrained accent.",
        "roles": {"body": {"preset": "aluminum_anodized", "base_color": "#8e9399"}, "secondary": "plastic_soft_touch",
                  "trim": "aluminum_raw", "accent": {"preset": "aluminum_anodized", "base_color": "#c8553d"},
                  "fastener": "steel_brushed", "mechanical": "aluminum_raw", "rubber": "silicone",
                  "glass": "glass_clear", "emissive": "emissive_led", "wood": "wood_walnut", "ground": "plastic_matte"}},
    "toy": {
        "summary": "Saturated glossy toy plastics (primary colours), rounded and clean.",
        "roles": {"body": {"preset": "plastic_glossy", "base_color": "#e63946"},
                  "secondary": {"preset": "plastic_glossy", "base_color": "#1d6fd8"},
                  "trim": {"preset": "plastic_glossy", "base_color": "#f4c430"},
                  "accent": {"preset": "plastic_glossy", "base_color": "#2a9d8f"},
                  "fastener": {"preset": "plastic_glossy", "base_color": "#f1faee"}, "mechanical": {"preset": "plastic_glossy", "base_color": "#f4c430"},
                  "rubber": "rubber", "glass": "glass_clear", "emissive": "emissive_warm", "wood": "wood_oak", "ground": "plastic_matte"}},
    "heritage": {
        "summary": "Vintage instrument: brass, walnut, leather, black enamel.",
        "roles": {"body": "wood_walnut", "secondary": "leather", "trim": "brass",
                  "accent": {"preset": "plastic_glossy", "base_color": "#141414"}, "fastener": "brass",
                  "mechanical": "brass", "rubber": "leather", "glass": "glass_clear", "emissive": "emissive_warm",
                  "wood": "wood_walnut", "ground": "wood_oak"}},
    "clay": {
        "summary": "Neutral clay for form review (no colour decisions).",
        "roles": {r: "clay" for r in ROLES}},
}

# Light positions are relative to the subject: azimuth/elevation in degrees from the camera axis, distance and size as
# multiples of the subject radius, power in Watts per square radius unit (scaled by subject size at runtime).
RIGS: dict[str, dict] = {
    "studio": {
        "summary": "Soft three-point studio: large key softbox, fill, rim strip; light-grey seamless sweep.",
        "world": {"type": "gradient", "top": "#d9dbde", "bottom": "#55585c", "strength": 0.35},
        "lights": [{"name": "key", "az": 45, "el": 40, "dist": 4.0, "size": 3.0, "power": 900, "color_k": 5600},
                   {"name": "fill", "az": -60, "el": 15, "dist": 4.5, "size": 4.0, "power": 260, "color_k": 6200},
                   {"name": "rim", "az": 165, "el": 35, "dist": 4.0, "size": 1.2, "power": 700, "color_k": 6500},
                   {"name": "top", "az": 0, "el": 85, "dist": 4.0, "size": 4.0, "power": 220, "color_k": 6000}],
        "ground": {"type": "sweep", "color": "#cfd1d4", "roughness": 0.6},
        "camera": {"az": 35, "el": 18, "lens": 70},
        "view": {"look": "AgX - Medium High Contrast", "exposure": 0.0},
        "web": {"env": "room", "env_intensity": 1.0, "background": "#cfd1d4", "exposure": 1.0}},
    "product": {
        "summary": "High-key white product shot, very soft shadows, crisp reflections.",
        "world": {"type": "gradient", "top": "#ffffff", "bottom": "#d8d8d8", "strength": 0.6},
        "lights": [{"name": "key", "az": 30, "el": 55, "dist": 3.5, "size": 4.5, "power": 800, "color_k": 6000},
                   {"name": "fill", "az": -50, "el": 25, "dist": 3.5, "size": 4.5, "power": 450, "color_k": 6200},
                   {"name": "strip_l", "az": -120, "el": 20, "dist": 3.0, "size": 0.8, "power": 420, "color_k": 6500, "shape": "strip"},
                   {"name": "strip_r", "az": 120, "el": 20, "dist": 3.0, "size": 0.8, "power": 420, "color_k": 6500, "shape": "strip"}],
        "ground": {"type": "sweep", "color": "#f2f2f2", "roughness": 0.4},
        "camera": {"az": 30, "el": 15, "lens": 85},
        "view": {"look": "AgX - Base Contrast", "exposure": 0.3},
        "web": {"env": "room", "env_intensity": 1.2, "background": "#f2f2f2", "exposure": 1.15}},
    "dramatic": {
        "summary": "Low-key hero shot: hard warm key, cool rim, dark floor with reflections.",
        "world": {"type": "gradient", "top": "#1b1e24", "bottom": "#050608", "strength": 0.25},
        "lights": [{"name": "key", "az": 70, "el": 30, "dist": 3.5, "size": 0.9, "power": 1400, "color_k": 4300},
                   {"name": "rim", "az": -150, "el": 25, "dist": 3.5, "size": 0.6, "power": 1600, "color_k": 9000},
                   {"name": "kicker", "az": -80, "el": 5, "dist": 4.0, "size": 2.5, "power": 120, "color_k": 7500}],
        "ground": {"type": "floor", "color": "#15171b", "roughness": 0.25},
        "camera": {"az": 40, "el": 10, "lens": 50},
        "view": {"look": "AgX - Punchy", "exposure": 0.0},
        "web": {"env": "room", "env_intensity": 0.55, "background": "#0d0f12", "exposure": 1.0}},
    "outdoor": {
        "summary": "Physical sky + sun (Nishita), warm late-afternoon, ground plane.",
        "world": {"type": "sky", "sun_elevation": 28, "sun_rotation": 40, "strength": 0.35},
        "lights": [],
        "ground": {"type": "floor", "color": "#7b7468", "roughness": 0.9},
        "camera": {"az": 35, "el": 14, "lens": 50},
        "view": {"look": "AgX - Medium High Contrast", "exposure": 0.0},
        "web": {"env": "room", "env_intensity": 0.9, "background": "#a9c1d9", "exposure": 1.0, "sun": True}},
    "turntable": {
        "summary": "Neutral, even lighting for turntables and review; shadow catcher on transparent background.",
        "world": {"type": "gradient", "top": "#e6e7e9", "bottom": "#9ea1a6", "strength": 0.5},
        "lights": [{"name": "key", "az": 40, "el": 45, "dist": 4.0, "size": 4.0, "power": 650, "color_k": 6000},
                   {"name": "fill", "az": -70, "el": 20, "dist": 4.0, "size": 4.0, "power": 300, "color_k": 6200}],
        "ground": {"type": "shadow_catcher", "color": "#e9eaec"},
        "camera": {"az": 35, "el": 20, "lens": 60},
        "view": {"look": "AgX - Base Contrast", "exposure": 0.0},
        "web": {"env": "room", "env_intensity": 1.0, "background": "#e9eaec", "exposure": 1.0}},
}

GROUND_TYPES = ["sweep", "floor", "shadow_catcher", "none"]


def _norm_hex(s: str) -> str:
    if not isinstance(s, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?', s.strip()):
        raise ToolError('BAD_ARGS', f'expected #rrggbb or #rrggbbaa, got {s!r}')
    return s.strip().lower()


def resolve_material(spec) -> dict:
    """Material spec (name or dict) -> fully populated material dict (copy)."""
    if isinstance(spec, str):
        if spec.startswith("#"):
            return {**copy.deepcopy(MATERIALS["plastic_matte"]), "base_color": _norm_hex(spec), "preset": "plastic_matte"}
        if spec not in MATERIALS:
            raise ToolError("BAD_ARGS", f"unknown material preset '{spec}'", hint="call look.library for the list",
                            details={"available": sorted(MATERIALS)})
        return {**copy.deepcopy(MATERIALS[spec]), "preset": spec}
    if isinstance(spec, dict):
        base_name = spec.get("preset", "plastic_matte")
        if not isinstance(base_name, str):
            raise ToolError('BAD_ARGS', 'material preset must be a name')
        base = resolve_material(base_name)
        allowed = {"preset", "base_color", "metallic", "roughness", "clearcoat", "transmission", "ior", "emissive",
                   "emissive_strength", "subsurface", "sheen", "detail", "name"}
        unknown = sorted(set(spec) - allowed)
        if unknown:
            raise ToolError("BAD_ARGS", f"unknown material keys {unknown}", hint=f"allowed: {sorted(allowed)}")
        out = base
        for k, v in spec.items():
            if k == "detail":
                if not isinstance(v, dict):
                    raise ToolError('BAD_ARGS', 'detail must be an object')
                detail = dict(out.get('detail', {}))
                for field, val in v.items():
                    if field == 'edge_color':
                        detail[field] = _norm_hex(val)
                    elif field == 'pattern':
                        detail[field] = coerce(P(field, required=True, choices=['none', 'brushed', 'grain', 'speckle', 'hex', 'knurl']), val)
                    elif field in ('noise', 'noise_scale', 'edge_wear', 'cavity_dirt', 'bump'):
                        detail[field] = coerce(P(field, 'float', required=True, min=0), val)
                    else:
                        raise ToolError('BAD_ARGS', f'unknown detail key {field!r}')
                out['detail'] = detail
            elif k in ('base_color', 'emissive'):
                out[k] = _norm_hex(v)
            elif k in ('preset', 'name'):
                out[k] = coerce(P(k, 'str', required=True), v)
            else:
                maximum = None if k in ('ior', 'emissive_strength') else 1
                out[k] = coerce(P(k, 'float', required=True, min=0, max=maximum), v)
        return out
    raise ToolError("BAD_ARGS", f"material spec must be a preset name, '#rrggbb' or object, got {type(spec).__name__}")


def _keyword_hit(tokens: list[str], joined: str, w: str) -> bool:
    if "_" in w:
        return f"_{w}_" in joined
    # Short keywords (pin, nut, led, cap, rim, hub) only match whole words: as substrings they hit
    # "spinner", "donut", "angled_bracket", "capsule". Longer ones may prefix compounds ("gearbox").
    return any(t == w or t in (w + "s", w + "es") or (len(w) >= 4 and t.startswith(w)) for t in tokens)


def role_for(name: str) -> str:
    tokens = re.findall(r"[a-z]+", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower())
    joined = "_" + "_".join(tokens) + "_"
    for role, words in ROLE_KEYWORDS.items():
        if any(_keyword_hit(tokens, joined, w) for w in words):
            return role
    return "body"


GENERIC_NAME = re.compile(r"^(geometry|mesh|node|object|part|solid)?[_\-. ]?\d*$", re.I)


def assign(part_names: list[str], palette: str | None, mapping: dict | None, default=None, hint: str = "") -> dict[str, dict]:
    """part name -> resolved material. Explicit glob mapping wins over palette roles.

    hint (usually the file stem) supplies the role for generically named single parts, e.g. gear.glb -> geometry_0.
    """
    if palette and palette not in PALETTES:
        raise ToolError("BAD_ARGS", f"unknown palette '{palette}'", details={"available": sorted(PALETTES)})
    mapping = mapping or {}
    roles = PALETTES[palette]["roles"] if palette else None
    result: dict[str, dict] = {}
    for i, name in enumerate(part_names):
        generic = bool(GENERIC_NAME.match(name))
        role = role_for(f'{name} {hint}' if hint and (generic or len(part_names) == 1) else name)
        spec = next((v for k, v in mapping.items() if k.lower() == name.lower()), None)
        if spec is None:
            spec = next((v for k, v in mapping.items() if not k.startswith('role:') and k != '*'
                         and fnmatch.fnmatchcase(name.lower(), k.lower())), None)
        # Explicit role overrides also work without a palette. The wildcard is a fallback, not a first match.
        if spec is None:
            spec = mapping.get(f'role:{role}', mapping.get('*'))
        if spec is None and roles is not None:
            if generic and role == 'body' and len(part_names) > 1 and i % 3 == 2:
                role = 'secondary'
            spec = mapping.get(f'role:{role}', roles.get(role, roles['body']))
        if spec is None:
            spec = default
        if spec is not None:
            m = resolve_material(spec)
            m.setdefault("name", f"{name}_mat")
            m['role'] = role
            result[name] = m
    return result


def rig(name: str, overrides: dict | None = None) -> dict:
    if name not in RIGS:
        raise ToolError("BAD_ARGS", f"unknown rig '{name}'", details={"available": sorted(RIGS)})
    r = copy.deepcopy(RIGS[name])
    for k, v in (overrides or {}).items():
        if isinstance(v, dict) and isinstance(r.get(k), dict):
            r[k].update(v)
        else:
            r[k] = v
    return r


def kelvin_to_rgb(k: float) -> tuple[float, float, float]:
    """Approximate black-body colour (Tanner Helland fit), linear-ish 0-1."""
    import math

    t = k / 100.0
    r = 255 if t <= 66 else 329.698727446 * ((t - 60) ** -0.1332047592)
    g = 99.4708025861 * math.log(t) - 161.1195681661 if t <= 66 else 288.1221695283 * ((t - 60) ** -0.0755148492)
    b = 255 if t >= 66 else (0 if t <= 19 else 138.5177312231 * math.log(t - 10) - 305.0447927307)
    return tuple(max(0.0, min(1.0, c / 255.0)) for c in (r, g, b))  # type: ignore
