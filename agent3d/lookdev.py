"""Look development and production rendering.

  look.library   list material presets, art-direction palettes and lighting rigs
  look.apply     assign PBR materials (palette roles / glob mapping); Blender path adds procedural wear, UVs and
                 bakes everything to glTF-safe texture maps. trimesh fallback writes PBR factors only.
  render.studio  Blender Cycles beauty render: lighting rig, seamless sweep / floor / shadow catcher, auto-framed
                 camera, AgX colour management, OIDN denoise. Still (.png) or turntable (.mp4/.gif).
  blender.script run an agent-written bpy script headless against an input asset (escape hatch for Blender skills).
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile

from .core import P, ToolError, linear_rgba, tool
from . import looks, meshio, render


def _part_names(path: str, obj=None) -> list[str]:
    ext = os.path.splitext(path)[1].lower()
    if ext not in meshio.READ:
        return []
    import trimesh

    if obj is None:
        obj = meshio.load_any(path)
    if isinstance(obj, trimesh.Scene):
        names = []
        for node in obj.graph.nodes_geometry:
            names.append(str(node))
        return names
    return [os.path.splitext(os.path.basename(path))[0]]


def _material_table(input: str, palette: str | None, materials: dict | None, obj=None) -> dict:
    names = _part_names(input, obj)
    if materials is not None and not isinstance(materials, dict):
        raise ToolError("BAD_ARGS", "materials must be an object {glob_or_part_name: spec}",
                        hint='e.g. {"bolt*": "steel_brushed", "body": {"preset": "painted_metal", "base_color": "#1f6feb"}}')
    stem = os.path.splitext(os.path.basename(input))[0]
    table = looks.assign(names, palette, materials, hint=stem)
    # "*" catches objects whose Blender names do not match the host-side names (non-glTF inputs).
    fallback = None
    if materials and "*" in materials:
        fallback = looks.resolve_material(materials["*"])
    elif palette:
        fallback = looks.resolve_material(looks.PALETTES[palette]["roles"]["body"])
    if fallback:
        fallback.setdefault("name", "default_mat")
        table["*"] = fallback
    return table


def _resolved_rig(name: str, ground: str | None, background: str | None) -> dict:
    r = looks.rig(name)
    for L in r.get("lights", []):
        L["rgb"] = list(looks.kelvin_to_rgb(L.get("color_k", 6500)))
    if ground:
        r["ground"]["type"] = ground
    if background:
        background = looks._norm_hex(background)
        r["ground"]["color"] = background
        if r["world"].get("type") == "gradient":
            r["world"]["top"] = background
    return r


@tool("look.library", level="stable",
      summary="List the look-dev vocabulary: PBR material presets (with procedural detail), art-direction palettes (role -> material) and lighting rigs. Read before look.apply / render.studio / render.web.",
      params=[P("section", "str", "all", choices=["all", "materials", "palettes", "rigs", "roles"])])
def library(section):
    out = {}
    if section in ("all", "materials"):
        out["materials"] = {k: {kk: v[kk] for kk in v if kk != "detail"} | {"detail": v.get("detail", {})}
                            for k, v in looks.MATERIALS.items()}
    if section in ("all", "palettes"):
        out["palettes"] = {k: {"summary": v["summary"], "roles": v["roles"]} for k, v in looks.PALETTES.items()}
    if section in ("all", "rigs"):
        out["rigs"] = {k: v["summary"] for k, v in looks.RIGS.items()}
    if section in ("all", "roles"):
        out["roles"] = {"roles": looks.ROLES, "keywords": looks.ROLE_KEYWORDS,
                        "note": "Name parts after what they are (bolt_*, glass_*, tire_*, led_*) and palettes assign the right material automatically."}
    return {"stats": out}


@tool("look.apply", level="usable",
      summary="Give an asset production materials. Assigns PBR presets per part via a palette (semantic roles from part names) and/or a glob mapping. "
              "Blender backend: smooth-by-angle + weighted normals, optional bevel, smart UVs, procedural edge wear / cavity dirt / patterns baked to "
              "base colour, roughness, metallic and normal maps -> self-contained GLB that looks the same in three.js, Unity, Unreal.",
      requires=["trimesh (factors only)", "blender (procedural + bake, setup.sh --with-blender)"],
      limits=["trimesh backend writes metallic/roughness/colour factors only (no textures, no wear).",
              "Bake time ~1-6 s per part at 1024 px on CPU; bake_size 2048+ on many parts can take minutes.",
              "Part names come from glTF node names; for .stl/.obj everything gets the '*' / palette body material.",
              "Transmission/clearcoat survive in GLB via KHR_materials_* extensions; three.js and Blender read them, some engines ignore them."],
      params=[P("input", "path_in", required=True, help=".glb/.gltf (best: named parts) or .obj/.stl/.ply"),
              P("out", "path_out", required=True, help=".glb (recommended) .gltf .fbx .usd(z) .blend"),
              P("palette", "str", "industrial", choices=sorted(looks.PALETTES) + ["none"],
                help="art direction; 'none' = only the explicit materials mapping"),
              P("materials", "json", None, container="object", help='{"glob": spec}; spec = preset name | "#rrggbb" | {"preset":..., "base_color":..., "detail":{...}}. "role:body" keys override palette roles'),
              P("backend", "str", "auto", choices=["auto", "blender", "trimesh"]),
              P("bake", "bool", True, help="Blender: bake procedural detail to textures (otherwise only factors export)"),
              P("bake_size", "int", 1024, min=128, max=4096),
              P("bevel", "float", 0.0, min=0.0, max=0.05, help="bevel width as a fraction of the bounding radius (0 = off; 0.004-0.01 reads well on CAD parts)"),
              P("smooth_angle", "float", 30.0, min=0, max=180),
              P("textures_dir", "dir_out", None, help="also write baked maps as PNG here"),
              P("draco", "bool", False, help="Draco-compress the GLB mesh data"),
              P("save_blend", "path_out", None, help="also save the look-dev .blend"),
              P("timeout_s", "int", 900, min=10, max=7200)])
def look_apply(input, out, palette, materials, backend, bake, bake_size, bevel, smooth_angle, textures_dir, draco, save_blend, timeout_s):
    from . import blender

    pal = None if palette == "none" else palette
    use_blender = backend == 'blender' or (backend == 'auto' and blender.find_blender())
    obj = None if use_blender else meshio.load_any(input)
    table = _material_table(input, pal, materials, obj)
    if not table:
        raise ToolError('BAD_ARGS', 'no material assigned', hint='set palette or materials')
    if backend == "blender" and not blender.find_blender():
        raise ToolError("DEPENDENCY_MISSING", "Blender not found", hint="setup.sh --with-blender or backend=trimesh")
    warnings: list[str] = []
    if not use_blender:
        return _apply_trimesh(obj, input, out, table, warnings + ["trimesh backend: factors only (no wear, no bake); install Blender for production looks"])

    stages = ["cleanup"] + (["bevel"] if bevel > 0 else []) + ["uv", "materials"] + (["bake"] if bake else []) + ["export"]
    res = blender.run_pipeline({"input": os.path.abspath(input), "out": os.path.abspath(out), "stages": stages,
                                "materials": table, "procedural": bool(bake), "bake_size": bake_size, "bevel": bevel,
                                "smooth_angle": smooth_angle, "textures_dir": os.path.abspath(textures_dir) if textures_dir else None,
                                "draco": draco, "save_blend": os.path.abspath(save_blend) if save_blend else None},
                               timeout=timeout_s)
    warnings += res.get("warnings", [])
    outputs = [out] + ([save_blend] if save_blend else [])
    if textures_dir:
        outputs += [os.path.join(textures_dir, name) for name in sorted(res.get('texture_files', []))]
    unassigned = [p for p in res.get("parts", []) if p not in res.get("materials", {})]
    if unassigned:
        warnings.append(f"parts kept their original material: {unassigned[:10]}")
    stats = {"backend": "blender", "blender_version": res.get("blender_version"), "palette": pal,
             "materials": res.get("materials"), "baked": res.get("baked"), "bake_size": res.get("bake_size"),
             "uv_unwrapped": res.get("uv_unwrapped"), "triangles": res.get("triangles"), "timings": res.get("timings")}
    if out.lower().endswith('.glb') and draco:
        from . import glbio
        summary = glbio.summary(*glbio.read_glb(out))
        stats['triangles'] = summary['triangles']
        stats['mesh'] = {'vertices': summary['vertices'], 'faces': summary['triangles'],
                         'bbox_min': summary['bbox_min'], 'bbox_max': summary['bbox_max'], 'extents': summary['extents']}
    elif out.lower().endswith('.glb'):
        stats['mesh'] = meshio.stats(meshio.load_mesh(out), full=False)
    return {"outputs": outputs, "stats": stats, "warnings": warnings}


def _hex_linear(h: str) -> list[float]:
    """'#rrggbb' -> linear RGB. looks.py colours are sRGB and glTF factors are linear; a3d_bpy.hex_rgba does the same
    conversion, so both back ends write the same factor for the same preset (trimesh keeps factors as 8-bit, so to 1/255)."""
    return linear_rgba(h)[:3]


def _apply_trimesh(obj, input, out, table, warnings):
    import trimesh

    scene = obj if isinstance(obj, trimesh.Scene) else trimesh.Scene({os.path.splitext(os.path.basename(input))[0]: obj})
    done, variants = {}, {}
    nodes = [(node, scene.graph[node][1]) for node in scene.graph.nodes_geometry]
    for node, gname in nodes:
        spec = table.get(str(node)) or table.get('*')
        source = scene.geometry[gname]
        if not isinstance(source, trimesh.Trimesh):
            continue
        # Keep instancing between nodes that resolve to the same factors, including unassigned nodes.
        key = json.dumps({k: v for k, v in (spec or {}).items() if k not in ('name', 'role')}, sort_keys=True)
        group = variants.setdefault(gname, {})
        if key not in group:
            if not group:
                group[key] = gname
            else:
                variant = trimesh.util.unique_name(start=f'{gname}_mat', contains=scene.geometry)
                scene.geometry[variant] = source.copy()
                group[key] = variant
        variant = group[key]
        if variant != gname:
            parent = scene.graph.transforms.parents[node]
            local = dict(scene.graph.transforms.edge_data[parent, node])
            local['geometry'] = variant
            scene.graph.update(frame_to=node, frame_from=parent, **local)
        if spec is not None and variant not in done:
            done[variant] = spec
    for gname, spec in done.items():
        g = scene.geometry[gname]
        rgba = linear_rgba(spec['base_color'])
        kw = dict(name=spec.get("name", "mat"), baseColorFactor=rgba,
                  metallicFactor=float(spec.get("metallic", 0)), roughnessFactor=float(spec.get("roughness", 0.5)))
        if spec.get("emissive"):
            kw["emissiveFactor"] = _hex_linear(spec["emissive"])
        if rgba[3] < 1:
            kw["alphaMode"] = "BLEND"
        g.visual = trimesh.visual.TextureVisuals(uv=getattr(g.visual, 'uv', None),
                                                 material=trimesh.visual.material.PBRMaterial(**kw))
    outputs = meshio.save(scene, out)
    materials = {name: spec.get('preset') for name, spec in done.items()}
    return {"outputs": outputs, "stats": {"backend": "trimesh", "materials": materials}, "warnings": warnings}


def _flatten(path, bg_hex, keep_alpha):
    from PIL import Image

    im = Image.open(path)
    if im.mode != "RGBA" or keep_alpha:
        return
    bg = Image.new("RGBA", im.size, tuple(int(bg_hex[i:i + 2], 16) for i in (1, 3, 5)) + (255,))
    Image.alpha_composite(bg, im).convert("RGB").save(path)


def image_qa(path) -> tuple[dict, list[str]]:
    """Exposure sanity of a rendered image -> (stats, warnings)."""
    import numpy as np
    from PIL import Image

    a = np.asarray(Image.open(path).convert("RGB"), dtype=np.float32) / 255.0
    lum = a @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
    st = {"mean_luminance": round(float(lum.mean()), 4), "clipped_highlights": round(float((lum > 0.985).mean()), 4),
          "crushed_shadows": round(float((lum < 0.015).mean()), 4), "contrast_std": round(float(lum.std()), 4)}
    w = []
    if st["clipped_highlights"] > 0.08:
        w.append(f"{st['clipped_highlights']:.0%} of pixels are clipped white: lower exposure/light_gain")
    if st["mean_luminance"] < 0.08:
        w.append("image is very dark: raise light_gain or exposure, or use a brighter rig")
    if st["contrast_std"] < 0.04:
        w.append("very low contrast: subject may blend into the background; try another rig/background")
    return st, w


@tool("render.studio", level="usable",
      summary="Production beauty render in Blender Cycles: lighting rig (studio/product/dramatic/outdoor/turntable), seamless sweep or floor or shadow catcher, "
              "auto-framed lens camera, AgX colour management, OIDN denoise. Optional in-session palette/material look-dev with full procedural detail. "
              "Still .png or 360-degree turntable .mp4/.gif.",
      requires=["blender (setup.sh --with-blender)", "ffmpeg (for .mp4)"],
      limits=["CPU path tracing: 1280x960 at 96 samples is ~10-60 s depending on materials/cores; turntables multiply by frames.",
              "Camera az/el are relative to the asset front (glTF +Z faces the camera at az=0).",
              "stats.image reports exposure QA (clipping, darkness, contrast) - read the warnings."],
      params=[P("input", "path_in", required=True), P("out", "path_out", required=True, help=".png still, or .mp4/.gif turntable"),
              P("rig", "str", "studio", choices=sorted(looks.RIGS)),
              P("palette", "str", None, choices=sorted(looks.PALETTES), help="apply palette in-session (unbaked, full procedural quality)"),
              P("materials", "json", None, container="object", help="glob -> material spec, same as look.apply"),
              P("mode", "str", "beauty", choices=["beauty", "clay"]),
              P("width", "int", 1280, min=64, max=4096), P("height", "int", 960, min=64, max=4096),
              P("samples", "int", 96, min=4, max=4096),
              P("az", "float", None, help="camera azimuth deg (overrides rig)"), P("el", "float", None, min=-89, max=89),
              P("lens", "float", None, min=8, max=300, help="focal length mm (35 wide, 50 normal, 85 product)"),
              P("framing", "float", 1.18, min=1.0, max=3.0, help="margin around the subject (1 = tight)"),
              P("ground", "str", None, choices=looks.GROUND_TYPES), P("background", "str", None, help="#rrggbb sweep/floor colour"),
              P("transparent", "bool", False, help="keep alpha (shadow_catcher ground)"),
              P("light_gain", "float", 1.0, min=0.05, max=20), P("bevel", "float", 0.0, min=0, max=0.05),
              P("frames", "int", 0, min=0, max=360, help=">1 renders a turntable (out must be .mp4/.gif)"), P("fps", "int", 24, min=1, max=60),
              P("save_blend", "path_out", None, help="save the lit scene for a human / Blender MCP session"),
              P("timeout_s", "int", 1800, min=10, max=14400)])
def render_studio(input, out, rig, palette, materials, mode, width, height, samples, az, el, lens, framing, ground, background,
                  transparent, light_gain, bevel, frames, fps, save_blend, timeout_s):
    from . import blender

    ext = os.path.splitext(out)[1].lower()
    if frames > 1 and ext not in (".mp4", ".gif"):
        raise ToolError("BAD_ARGS", "turntable (frames > 1) needs .mp4 or .gif out")
    if frames <= 1 and ext != ".png":
        raise ToolError("BAD_ARGS", "still render needs .png out (or set frames > 1 for .mp4/.gif)")
    if ext == ".mp4" and not shutil.which("ffmpeg"):  # check before spending minutes path-tracing every frame
        raise ToolError("DEPENDENCY_MISSING", "ffmpeg not found", hint="use .gif output")
    r = _resolved_rig(rig, ground, background)
    stages = ["cleanup"] + (["bevel"] if bevel > 0 else [])
    table = None
    if mode == "clay":
        stages.append("clay")
    elif palette or materials:
        table = _material_table(input, palette, materials)
        stages.append("materials")
    stages += ["stage", "render"]
    td = tempfile.mkdtemp(prefix="a3d_studio_")
    try:
        args = {"input": os.path.abspath(input), "stages": stages, "rig": r, "materials": table, "procedural": True,
                "width": width, "height": height, "samples": samples, "framing": framing, "light_gain": light_gain,
                "bevel": bevel, "camera": {"az": az, "el": el, "lens": lens}, "ground": ground, "transparent": transparent,
                "frames": frames if frames > 1 else 0, "frames_dir": os.path.join(td, "frames"),
                "out_png": os.path.abspath(out) if frames <= 1 else os.path.join(td, "still.png"),
                "save_blend": os.path.abspath(save_blend) if save_blend else None}
        res = blender.run_pipeline(args, timeout=timeout_s)
        bg_hex = r["ground"].get("color", "#ffffff")
        if frames > 1:
            for f in os.listdir(args["frames_dir"]):
                _flatten(os.path.join(args["frames_dir"], f), bg_hex, False)
            first = os.path.join(args["frames_dir"], "f0000.png")
            img_stats, img_w = image_qa(first)
            render.encode_frames(args["frames_dir"], out, fps)
        else:
            _flatten(out, bg_hex, transparent)
            img_stats, img_w = image_qa(out)
    finally:
        shutil.rmtree(td, ignore_errors=True)
    outputs = [out] + ([save_blend] if save_blend else [])
    return {"outputs": outputs, "warnings": res.get("warnings", []) + img_w,
            "stats": {"rig": rig, "mode": mode, "palette": palette, "camera": res.get("camera"), "ground": res.get("ground"),
                      "render": res.get("render"), "render_s": res.get("render_s"), "frames": max(frames, 1),
                      "materials": res.get("materials"), "triangles": res.get("triangles"), "image": img_stats,
                      "blender_version": res.get("blender_version")}}


@tool("blender.script", level="usable",
      summary="Run an agent-written bpy script headless (Blender 4.2 LTS) against an optional input asset, then optionally export. "
              "Globals: bpy, A3D_ARGS (script_args), A3D_OBJECTS (imported meshes), A3D_RESULT (dict returned in stats). "
              "Use for anything the built-in tools do not cover (rigging, modifiers, geometry nodes, animation).",
      requires=["blender (setup.sh --with-blender)"],
      limits=["Runs arbitrary Python inside Blender with your user permissions: only run scripts you wrote or reviewed.",
              "No viewport/GPU: EEVEE and operators that need a 3D view may fail; use Cycles and data-API calls.",
              "Objects whose names start with 'a3d_' are treated as stage objects and excluded from export."],
      params=[P("script_file", "path_in", required=True, help=".py bpy script"),
              P("input", "path_in", None, help="asset imported before the script runs"),
              P("out", "path_out", None, help="export all non-stage meshes after the script (.glb .fbx .usd .obj .stl .blend)"),
              P("script_args", "json", None, container="object"), P("save_blend", "path_out", None),
              P("timeout_s", "int", 600, min=5, max=7200)])
def blender_script(script_file, input, out, script_args, save_blend, timeout_s):
    from . import blender

    stages = ["script"] + (["export"] if out else [])
    res = blender.run_pipeline({"input": os.path.abspath(input) if input else None, "out": os.path.abspath(out) if out else None,
                                "stages": stages, "script_file": os.path.abspath(script_file), "script_args": script_args or {},
                                "save_blend": os.path.abspath(save_blend) if save_blend else None}, timeout=timeout_s)
    outputs = [p for p in (out, save_blend) if p]
    return {"outputs": outputs, "warnings": res.get("warnings", []),
            "stats": {"result": res.get("script_result"), "mesh_objects": res.get("mesh_objects"),
                      "triangles": res.get("triangles"), "blender_version": res.get("blender_version"), "timings": res.get("timings")}}
