"""XR traits on GLB assets, in the vocabulary three-live understands.

three-live reads `userData.xr` on Three.js objects and writes it to glTF `nodes[i].extras.xr`; its runtimes
(Filament / Jetpack XR, RealityKit, WebXR) map the keys to grab, billboard, anchors, physics, etc. `xr.traits` writes the
same structure straight into a GLB's JSON chunk (BIN chunk byte-identical), so assets made by any agent3d generator can
carry XR behaviour without a round-trip through a scene script.
"""
from __future__ import annotations

import os

from .core import P, ToolError, tool
from .live import CLI_REQUIRES

# Mirrors CANONICAL_XR_KEYS in google/three-live three-live/src/xr-trait-schema.ts (v1.5.1).
CANONICAL_XR_KEYS = frozenset({
    "grab", "scale", "billboard", "follow", "anchor", "anchorPersist", "physics", "orbit", "handles", "particles",
    "holdToAsk", "worldUnderstanding", "splatUrl", "splatQuality", "spatialSlot", "audio", "audioEmitter", "spatialAudio",
    "dimensions", "snapTo", "snapSocket", "gaze", "explode", "cutaway", "boundsIgnore", "collider", "navigable", "text",
    "bloom", "outline", "ik", "lod", "sync", "pointerEvents", "character", "agent", "integrity", "zone", "spawner",
    "objective", "audioCues", "rigidBody", "joint", "collidable", "material", "traits", "schemaVersion",
})
# Accepted by normalizeXRTraits (web) / XRLiveTraits (iOS, Android) and emitted by three-live's own compiler
# (`grab` -> `grabbable: true`), so they are legitimate in a GLB even though authoring should use the canonical key.
LEGACY_RUNTIME_KEYS = frozenset({"grabbable", "scalable", "draggable", "movable", "interactable", "interactive"})
# Common misspellings -> canonical key (subset of XR_KEY_SYNONYMS in the same file).
XR_KEY_SYNONYMS = {
    "constraint": "joint", "rigidbody": "rigidBody", "grabbable": "grab", "draggable": "grab", "scalable": "scale",
    "lookAt": "billboard", "faceCamera": "billboard", "hover": "gaze", "sound": "audio", "lodLevels": "lod",
    "explodeView": "explode", "label": "text",
}


def resolve_nodes(doc: dict, selector: str) -> list[int]:
    """`name` (every node with that name), `#<index>`, or `*` (every mesh node reachable from the default scene)."""
    from . import glbio

    nodes = doc.get("nodes") or []
    if selector == "*":
        world = glbio.world_matrices(doc)
        visible = glbio.visible_node_indices(doc, world)
        return sorted(i for i in visible if "mesh" in nodes[i])
    if selector.startswith("#"):
        try:
            i = int(selector[1:])
        except ValueError:
            raise ToolError("BAD_ARGS", f"bad node index selector {selector!r}", hint="use #<integer>, e.g. #0")
        if not 0 <= i < len(nodes):
            raise ToolError("BAD_ARGS", f"node index {i} out of range (0..{len(nodes) - 1})")
        return [i]
    hits = [i for i, n in enumerate(nodes) if n.get("name") == selector]
    if not hits:
        names = sorted({n.get("name") for n in nodes if n.get("name")})
        raise ToolError("BAD_ARGS", f"no node named {selector!r}",
                        hint="node names: " + ", ".join(names[:30]) + (" ..." if len(names) > 30 else ""),
                        details={"available": names[:200]})
    return hits


def suggest_key(key: str) -> str | None:
    import difflib

    fix = XR_KEY_SYNONYMS.get(key) or XR_KEY_SYNONYMS.get(key.lower())
    if fix:
        return fix
    near = difflib.get_close_matches(key, sorted(CANONICAL_XR_KEYS), n=1, cutoff=0.6)
    return near[0] if near else None


def check_keys(traits: dict, where: str, strict: bool) -> list[str]:
    warnings = []
    for key in traits:
        if key in CANONICAL_XR_KEYS:
            continue
        fix = suggest_key(key)
        msg = f"{where}: unknown XR trait {key!r}" + (f" (did you mean {fix!r}?)" if fix else "")
        if strict:
            raise ToolError("BAD_ARGS", msg, hint="three-live ignores unknown keys (TL201); pass --strict false to keep it anyway",
                            details={"key": key, "suggestion": fix})
        warnings.append(msg)
    return warnings


@tool("xr.traits", level="usable",
      summary="Attach three-live XR traits (grab, billboard, anchor, physics, explode, lod, ...) to GLB nodes as "
              "extras.xr. Edits the JSON chunk only: geometry, skins, animations and extensions stay byte-identical.",
      params=[P("input", "path_in", required=True, help=".glb"),
              P("out", "path_out", required=True, help=".glb (may equal input)"),
              P("traits", "json", required=True, container="object",
                help='{selector: {key: value}}; selector = node name, "#<index>" or "*" (every mesh node); '
                     'a null value deletes that key, e.g. {"lid": {"grab": true, "handles": null}}'),
              P("mode", "str", "merge", choices=["merge", "replace"], help="replace drops a node's existing extras.xr first"),
              P("strict", "bool", True, help="reject keys three-live does not know (with a did-you-mean)")],
      limits=["Values are not schema-checked here; run live.validate on a scene script, or xr.check, for TL2xx diagnostics."],
      requires=[])
def xr_traits(input, out, traits, mode, strict):
    from . import glbio

    if os.path.splitext(out)[1].lower() != ".glb":
        raise ToolError("BAD_ARGS", "out must be .glb")
    if not isinstance(traits, dict) or not traits:
        raise ToolError("BAD_ARGS", "traits must be a non-empty JSON object {selector: {key: value}}")
    container = glbio.read_glb_container(input)
    doc, blob = container.doc, container.blob
    nodes = doc.get("nodes") or []
    labels = glbio.node_labels(doc)
    warnings, touched = [], {}
    for selector, patch in traits.items():
        if not isinstance(patch, dict):
            raise ToolError("BAD_ARGS", f"traits[{selector!r}] must be an object of trait keys")
        warnings += check_keys(patch, selector, strict)
        hits = resolve_nodes(doc, selector)
        if selector != "*" and selector[:1] != "#" and len(hits) > 1:
            warnings.append(f"{selector!r} matched nodes {hits}; all were updated (use #<index> to pick one)")
        for i in hits:
            extras = nodes[i].setdefault("extras", {})
            if not isinstance(extras, dict):
                raise ToolError("INPUT_INVALID", f"node {glbio.node_name(doc, i)!r} has non-object extras")
            existing = extras.get("xr")
            if existing is not None and not isinstance(existing, dict):
                raise ToolError("INPUT_INVALID", f"node {glbio.node_name(doc, i)!r} has non-object extras.xr")
            current = {} if mode == "replace" else dict(existing or {})
            for key, value in patch.items():
                if value is None:
                    current.pop(key, None)
                else:
                    current[key] = value
            if current:
                extras["xr"] = current
            else:
                extras.pop("xr", None)
                if not extras:
                    nodes[i].pop("extras")
            touched[labels[i]] = sorted(current)
    glbio.write_glb(out, doc, blob, container.chunks)
    summ = glbio.summary(doc, blob, include_hidden=True)
    return {"outputs": [out], "stats": {"nodes_updated": touched, "xr_traits": summ["xr_traits"]}, "warnings": warnings}


# Conservative per-target budgets. Phone AR (Scene Viewer / Quick Look) and standalone headsets share a mobile GPU.
XR_PRESETS = {
    "mobile-ar": {"tri_budget": 100_000, "max_texture_px": 2048, "min_size_m": 0.01, "max_size_m": 20.0},
    "headset": {"tri_budget": 150_000, "max_texture_px": 2048, "min_size_m": 0.01, "max_size_m": 50.0},
    "desktop-xr": {"tri_budget": 500_000, "max_texture_px": 4096, "min_size_m": 0.005, "max_size_m": 200.0},
}
# Extensions the three-live runtimes (Filament, RealityKit via USDZ, three.js WebXR) can load when required.
LOADABLE_REQUIRED_EXTENSIONS = frozenset({
    "KHR_mesh_quantization", "KHR_texture_transform", "KHR_materials_unlit", "KHR_materials_emissive_strength",
    "KHR_draco_mesh_compression", "EXT_meshopt_compression", "KHR_texture_basisu",
})
UNIT_GUESSES = ((0.001, "mm"), (0.01, "cm"), (0.0254, "in"))


def external_uris(doc: dict) -> list[str]:
    out = []
    for kind in ("buffers", "images"):
        for i, item in enumerate(doc.get(kind) or []):
            uri = item.get("uri")
            if isinstance(uri, str) and not uri.startswith("data:"):
                out.append(f"{kind}[{i}]: {uri[:120]}")
    return out


def readiness(doc: dict, blob: bytes | None, limits: dict, include_hidden: bool = False) -> dict:
    """Shared delivery gate; hidden nodes are excluded unless explicitly requested."""
    from . import glbio

    s = glbio.summary(doc, blob, include_hidden=include_hidden)
    checks, errors, warnings, hints = {}, [], [], []

    def fail(name: str, msg: str, hint: str | None = None):
        checks[name] = False
        errors.append(msg)
        if hint:
            hints.append(hint)

    bad = glbio.problems(doc, blob)
    checks["structure"] = not bad
    if bad:
        fail("structure", f"{len(bad)} structural problem(s): {bad[0]}", "post.repair or re-export with post.convert")
    if s["extents"] is None or s["triangles"] == 0:
        fail("geometry", "no renderable triangles in the default scene")
    else:
        checks["geometry"] = True
        size = max(s["extents"])
        lo, hi = limits["min_size_m"], limits["max_size_m"]
        checks["scale"] = lo <= size <= hi
        if size > hi:
            import math

            fits = [(abs(math.log10(size * k)), u) for k, u in UNIT_GUESSES if lo <= size * k <= hi]
            guess = min(fits)[1] if fits else None  # the unit that lands closest to human scale (1 m)
            fail("scale", f"largest extent {size:g} m exceeds {hi:g} m",
                 f"authored in {guess}? post.normalize --input_units {guess}" if guess else "scale the asset down")
        elif size < lo:
            fail("scale", f"largest extent {size:g} m is below {lo:g} m", "authored in km or too small: scale it up")
        ymin = s["bbox_min"][1]
        if abs(ymin) > max(0.01, 0.05 * size):
            warnings.append(f"bottom of the asset is at y={ymin:g} m, not on the floor (y=0); it will float or sink when placed")
    checks["triangles"] = s["triangles"] <= limits["tri_budget"]
    if not checks["triangles"]:
        fail("triangles", f"{s['triangles']} triangles > budget {limits['tri_budget']}",
             f"post.decimate to <= {limits['tri_budget']} triangles")
    checks["textures"] = s["max_texture_px"] <= limits["max_texture_px"]
    if not checks["textures"]:
        fail("textures", f"largest texture {s['max_texture_px']} px > {limits['max_texture_px']} px",
             f"downscale textures to {limits['max_texture_px']} px")
    if s["undecodable_images"]:
        warnings.append(f"{s['undecodable_images']} image(s) could not be measured (KTX2/Basis or external)")
    ext = external_uris(doc)
    checks["self_contained"] = not ext
    if ext:
        fail("self_contained", f"{len(ext)} external resource(s): {ext[0]}", "embed resources: post.convert --out x.glb")
    unsupported = [e for e in s["extensions_required"] if e not in LOADABLE_REQUIRED_EXTENSIONS]
    checks["extensions"] = not unsupported
    if unsupported:
        fail("extensions", f"required extension(s) XR runtimes may not load: {unsupported}",
             "re-export without them, or mark them used-but-not-required")
    if s["non_triangle_primitives"]:
        warnings.append(f"{s['non_triangle_primitives']} non-triangle primitive(s) (points/lines) are not rendered in AR")
    if s["primitives_without_normals"]:
        warnings.append(f"{s['primitives_without_normals']} primitive(s) without normals render faceted/flat-lit")
    nodes = doc.get("nodes") or []
    unknown = {}
    for i, n in enumerate(nodes):
        if not isinstance(n, dict):
            continue
        extras = n.get("extras")
        if extras is None:
            continue
        if not isinstance(extras, dict):
            fail("traits", f"node {glbio.node_name(doc, i)!r}: extras is not an object")
            continue
        xr = extras.get("xr")
        if xr is None:
            continue
        if not isinstance(xr, dict):
            fail("traits", f"node {glbio.node_name(doc, i)!r}: extras.xr is not an object")
            continue
        for k in xr:
            if k not in CANONICAL_XR_KEYS and k not in LEGACY_RUNTIME_KEYS:
                unknown.setdefault(k, []).append(glbio.node_name(doc, i))
    checks.setdefault("traits", True)
    for k, where in sorted(unknown.items()):
        fix = suggest_key(k)
        warnings.append(f"unknown XR trait {k!r} on {where[:5]} is ignored by three-live (TL201)"
                        + (f"; did you mean {fix!r}?" if fix else ""))
    return {"passed": not errors, "checks": checks, "errors": errors, "warnings": warnings, "hints": hints,
            "summary": {k: s[k] for k in ("triangles", "vertices", "materials", "images", "max_texture_px", "extents",
                                         "bbox_min", "bbox_max", "animations", "skins", "extensions_required", "xr_traits")}}


def preset_limits(preset: str, tri_budget, max_texture_px, min_size_m, max_size_m) -> dict:
    limits = dict(XR_PRESETS[preset])
    for k, v in (("tri_budget", tri_budget), ("max_texture_px", max_texture_px), ("min_size_m", min_size_m),
                 ("max_size_m", max_size_m)):
        if v is not None:
            limits[k] = v
    if limits["min_size_m"] >= limits["max_size_m"]:
        raise ToolError("BAD_ARGS", "min_size_m must be < max_size_m")
    return limits


@tool("xr.check", level="usable",
      summary="XR readiness of a GLB for phone AR / headsets: structure, real-world scale (with unit guess), floor contact, "
              "triangle and texture budgets, self-contained resources, required extensions, extras.xr trait keys. "
              "Returns stats.passed plus fix hints; --fail makes a failed check an error.",
      params=[P("input", "path_in", required=True, help=".glb"),
              P("preset", "str", "mobile-ar", choices=sorted(XR_PRESETS)),
              P("tri_budget", "int", None, min=1, help="override the preset"),
              P("max_texture_px", "int", None, min=1),
              P("min_size_m", "float", None, min=0),
              P("max_size_m", "float", None, min=0),
              P("include_hidden", "bool", False, help="include hidden nodes in geometry budgets and bounds"),
              P("fail", "bool", False, help="raise INPUT_INVALID when any check fails (for pipe.run gates)")],
      limits=["Reads the JSON chunk and image headers only; geometry quality (holes, overlaps) is qa.check's job.",
              "Trait values are not range-checked; three-live clamps them at load (TL202)."])
def xr_check(input, preset, tri_budget, max_texture_px, min_size_m, max_size_m, include_hidden, fail):
    from . import glbio

    limits = preset_limits(preset, tri_budget, max_texture_px, min_size_m, max_size_m)
    doc, blob = glbio.read_glb(input)
    r = readiness(doc, blob, limits, include_hidden=include_hidden)
    if fail and not r["passed"]:
        raise ToolError("INPUT_INVALID", f"not XR-ready ({preset}): " + "; ".join(r["errors"][:3]),
                        hint="; ".join(r["hints"][:3]) or None, details=r)
    stats = {"passed": r["passed"], "preset": preset, "limits": limits, "checks": r["checks"], "errors": r["errors"],
             "hints": r["hints"], **r["summary"]}
    return {"outputs": [], "stats": stats, "warnings": r["warnings"]}


@tool("xr.usdz", level="usable",
      summary="Package a GLB as USDZ for AR Quick Look / visionOS via three-live, gated by xr.check: an asset that is not "
              "XR-ready (wrong scale, over budget, external files) is rejected before conversion unless --force.",
      params=[P("input", "path_in", required=True, help=".glb"),
              P("out", "path_out", required=True, help=".usdz"),
              P("preset", "str", "mobile-ar", choices=sorted(XR_PRESETS)),
              P("force", "bool", False, help="convert even when the readiness check fails (errors become warnings)"),
              P("include_hidden", "bool", False, help="include hidden nodes in the readiness gate"),
              P("timeout_s", "float", 300.0, min=1, max=3600)],
      limits=["Quick Look honours geometry, PBR materials and skeletal/transform animation; extras.xr traits are carried "
              "for three-live's RealityKit runtime only."],
      requires=[CLI_REQUIRES])
def xr_usdz(input, out, preset, force, include_hidden, timeout_s):
    from . import glbio, live

    if os.path.splitext(input)[1].lower() != ".glb":
        raise ToolError("BAD_ARGS", "input must be .glb", hint="post.convert to .glb first, or live.compile for scene scripts")
    if os.path.splitext(out)[1].lower() != ".usdz":
        raise ToolError("BAD_ARGS", "out must be .usdz")
    doc, blob = glbio.read_glb(input)
    r = readiness(doc, blob, dict(XR_PRESETS[preset]), include_hidden=include_hidden)
    warnings = list(r["warnings"])
    if not r["passed"]:
        if not force:
            raise ToolError("INPUT_INVALID", f"not XR-ready ({preset}): " + "; ".join(r["errors"][:3]),
                            hint=("; ".join(r["hints"][:3]) or "fix the asset") + "; or pass --force", details=r)
        warnings = [f"forced past: {e}" for e in r["errors"]] + warnings
    stats = live.convert(input, out, "usdz", timeout_s)
    if stats["compressed_entries"]:
        warnings.append(f"USDZ has compressed entries {stats['compressed_entries'][:5]}: AR Quick Look requires stored entries")
    stats.update({"preset": preset, "readiness_passed": r["passed"], "source_triangles": r["summary"]["triangles"]})
    return {"outputs": [out], "stats": stats, "warnings": warnings}
