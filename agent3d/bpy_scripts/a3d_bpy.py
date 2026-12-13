"""agent3d Blender-side pipeline. Runs INSIDE Blender (bpy, Blender's bundled Python), never imported by the host.

  blender --background --factory-startup --python a3d_bpy.py -- <args.json> <result.json>

args.json = {"input": path, "stages": [...], ...stage options}; every value is already resolved by the host
(materials and rigs come from agent3d.looks), so this file has no dependency on the agent3d package.

Stages, executed in this order when present:
  cleanup    weld split vertices, smooth-by-angle, weighted normals
  bevel      angle-limited bevel modifier with harden normals
  uv         smart-project UVs for meshes without UVs (needed for baking / texturing in engines)
  materials  procedural PBR node trees per part (edge wear, cavity dirt, noise, patterns, bump)
  clay       one neutral material on every part (render.studio mode=clay)
  bake       bake procedural channels to images (base colour, roughness, metallic, normal) -> glTF-safe material
  script     run a user bpy script with A3D_ARGS / A3D_RESULT
  export     write the asset (glb/gltf/fbx/usd/obj/stl/blend) without stage objects
  stage      lighting rig, world, ground (sweep/floor/shadow catcher), auto-framed camera
  render     Cycles still or turntable frames, AgX colour management, OIDN denoise
save_blend (an option, not a stage) writes the full .blend last (asset + stage) for hand-off to a human or a Blender
MCP session.
"""
import bpy
import bmesh
import json
import math
import os
import sys
import time
from mathutils import Vector

argv = sys.argv[sys.argv.index("--") + 1:]
with open(argv[0]) as _f:
    A = json.load(_f)
RESULT_PATH = argv[1]
R = {"warnings": [], "timings": {}}
T0 = time.time()


def warn(msg):
    R["warnings"].append(str(msg))


def timed(name):
    class _T:
        def __enter__(self):
            self.t = time.time()

        def __exit__(self, *exc):
            R["timings"][name] = round(time.time() - self.t, 3)
    return _T()


# --------------------------------------------------------------------------- io

def import_any(p):
    e = os.path.splitext(p)[1].lower()
    if e in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=p, merge_vertices=True)
    elif e == ".obj":
        bpy.ops.wm.obj_import(filepath=p)
    elif e == ".stl":
        bpy.ops.wm.stl_import(filepath=p)
    elif e == ".ply":
        bpy.ops.wm.ply_import(filepath=p)
    elif e == ".fbx":
        bpy.ops.import_scene.fbx(filepath=p)
    elif e in (".usd", ".usda", ".usdc", ".usdz"):
        bpy.ops.wm.usd_import(filepath=p)
    elif e == ".abc":
        bpy.ops.wm.alembic_import(filepath=p)
    elif e == ".blend":
        bpy.ops.wm.open_mainfile(filepath=p)
    else:
        raise SystemExit("unsupported input " + e)


def export_any(p, objs, draco=False):
    e = os.path.splitext(p)[1].lower()
    bpy.ops.object.select_all(action="DESELECT")
    for o in objs:
        o.select_set(True)
    if objs:
        bpy.context.view_layer.objects.active = objs[0]
    if e in (".glb", ".gltf"):
        kw = dict(filepath=p, export_format="GLB" if e == ".glb" else "GLTF_SEPARATE", use_selection=True,
                  export_apply=True, export_yup=True, export_texcoords=True, export_normals=True,
                  export_materials="EXPORT", export_image_format="AUTO")
        if draco:
            kw.update(export_draco_mesh_compression_enable=True, export_draco_mesh_compression_level=6)
        bpy.ops.export_scene.gltf(**kw)
    elif e == ".fbx":
        bpy.ops.export_scene.fbx(filepath=p, use_selection=True, path_mode="COPY", embed_textures=True,
                                 apply_scale_options="FBX_SCALE_ALL", use_mesh_modifiers=True)
    elif e in (".usd", ".usda", ".usdc", ".usdz"):
        bpy.ops.wm.usd_export(filepath=p, selected_objects_only=True, export_textures=True)
    elif e == ".obj":
        bpy.ops.wm.obj_export(filepath=p, export_selected_objects=True, path_mode="COPY")
    elif e == ".stl":
        bpy.ops.wm.stl_export(filepath=p, export_selected_objects=True)
    elif e == ".blend":
        bpy.ops.wm.save_as_mainfile(filepath=p)
    else:
        raise SystemExit("unsupported output " + e)


def part_name(o):
    n = o.name
    if len(n) > 4 and n[-4] == "." and n[-3:].isdigit():
        n = n[:-4]
    return n


def world_bounds(objs):
    lo = Vector((1e30, 1e30, 1e30))
    hi = Vector((-1e30, -1e30, -1e30))
    for o in objs:
        for c in o.bound_box:
            w = o.matrix_world @ Vector(c)
            lo = Vector(map(min, lo, w))
            hi = Vector(map(max, hi, w))
    if lo.x > hi.x:
        lo = hi = Vector((0, 0, 0))
    return lo, hi


# --------------------------------------------------------------------------- geometry stages

def smooth_by_angle(me, angle):
    """Smooth shading with every edge sharper than `angle` marked sharp; edges that were already sharp stay sharp."""
    if hasattr(me, "set_sharp_from_angle"):  # Blender >= 4.1
        attr = me.attributes.get("sharp_edge")
        keep = [d.value for d in attr.data] if attr is not None else []
        me.shade_smooth()
        me.set_sharp_from_angle(angle=angle)  # resets the attribute, hence the merge below
        if any(keep) and len(keep) == len(me.edges):
            attr = me.attributes.get("sharp_edge") or me.attributes.new("sharp_edge", "BOOLEAN", "EDGE")
            attr.data.foreach_set("value", [a or d.value for a, d in zip(keep, attr.data)])
    else:  # Blender < 4.1: auto-smooth is a mesh setting
        for p in me.polygons:
            p.use_smooth = True
        me.use_auto_smooth = True
        me.auto_smooth_angle = angle


def stage_cleanup(objs, opt):
    angle = math.radians(opt.get("smooth_angle", 30.0))
    for me in dict.fromkeys(o.data for o in objs):
        bm = bmesh.new()
        try:
            bm.from_mesh(me)
            bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=opt.get('weld', 1e-6))
            bm.to_mesh(me)
        finally:
            bm.free()
        smooth_by_angle(me, angle)
    for o in objs:
        if opt.get("weighted_normals", True):
            m = o.modifiers.new("a3d_weighted_normal", "WEIGHTED_NORMAL")
            m.keep_sharp = True
            m.weight = 50


def stage_bevel(objs, opt, radius):
    width = float(opt["bevel"]) * radius
    if width <= 0:
        return
    for o in objs:
        m = o.modifiers.new("a3d_bevel", "BEVEL")
        m.width = width
        m.segments = int(opt.get("bevel_segments", 3))
        m.limit_method = "ANGLE"
        m.angle_limit = math.radians(opt.get("bevel_angle", 35.0))
        m.harden_normals = True
        m.use_clamp_overlap = True
        m.miter_outer = "MITER_ARC"
        # Weighted normal must evaluate after the bevel.
        wn = o.modifiers.get("a3d_weighted_normal")
        if wn:
            o.modifiers.remove(wn)
            w2 = o.modifiers.new("a3d_weighted_normal", "WEIGHTED_NORMAL")
            w2.keep_sharp = True
            w2.weight = 50


def stage_uv(objs, opt):
    made = []
    for o in objs:
        if o.data.uv_layers and not opt.get("force_uv"):
            continue
        bpy.ops.object.select_all(action="DESELECT")
        o.select_set(True)
        bpy.context.view_layer.objects.active = o
        if not o.data.uv_layers:
            o.data.uv_layers.new(name="UVMap")
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.003 * 4, area_weight=0.0,
                                 correct_aspect=True, scale_to_bounds=False)
        bpy.ops.object.mode_set(mode="OBJECT")
        made.append(part_name(o))
    R["uv_unwrapped"] = made


# --------------------------------------------------------------------------- materials

def srgb_to_lin(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def hex_rgba(h):
    h = h.lstrip("#")
    alpha = int(h[6:8], 16) / 255.0 if len(h) == 8 else 1.0
    return tuple(srgb_to_lin(int(h[i:i + 2], 16) / 255.0) for i in (0, 2, 4)) + (alpha,)


def sock(node, name, kind=None, out=False):
    coll = node.outputs if out else node.inputs
    for s in coll:
        if s.name == name and (kind is None or s.type == kind):
            return s
    raise KeyError(f"{node.bl_idname} has no {'output' if out else 'input'} {name!r} ({kind})")


def set_in(node, name, value):
    try:
        node.inputs[name].default_value = value
    except (KeyError, TypeError):
        pass


class NB:
    """Tiny node-graph builder with auto layout."""

    def __init__(self, mat):
        self.nt = mat.node_tree
        self.x = -1400

    def n(self, kind, **props):
        node = self.nt.nodes.new(kind)
        node.location = (self.x, (len(self.nt.nodes) % 8) * -180)
        self.x += 30
        for k, v in props.items():
            setattr(node, k, v)
        return node

    def link(self, a, b):
        self.nt.links.new(a, b)

    def mix_rgb(self, fac, a, b, blend="MIX"):
        m = self.n("ShaderNodeMix", data_type="RGBA", blend_type=blend)
        self._feed(sock(m, "Factor", "VALUE"), fac)
        self._feed(sock(m, "A", "RGBA"), a)
        self._feed(sock(m, "B", "RGBA"), b)
        return sock(m, "Result", "RGBA", out=True)

    def mix_f(self, fac, a, b):
        m = self.n("ShaderNodeMix", data_type="FLOAT")
        self._feed(sock(m, "Factor", "VALUE"), fac)
        self._feed(sock(m, "A", "VALUE"), a)
        self._feed(sock(m, "B", "VALUE"), b)
        return sock(m, "Result", "VALUE", out=True)

    def math(self, op, a, b=0.0, clamp=False):
        m = self.n("ShaderNodeMath", operation=op, use_clamp=clamp)
        self._feed(m.inputs[0], a)
        self._feed(m.inputs[1], b)
        return m.outputs[0]

    def map_range(self, v, fmin, fmax, tmin=0.0, tmax=1.0):
        m = self.n("ShaderNodeMapRange", clamp=True)
        self._feed(m.inputs["Value"], v)
        m.inputs["From Min"].default_value = fmin
        m.inputs["From Max"].default_value = fmax
        m.inputs["To Min"].default_value = tmin
        m.inputs["To Max"].default_value = tmax
        return m.outputs["Result"]

    def _feed(self, s, v):
        if hasattr(v, "is_output") or (hasattr(v, "node") and hasattr(v, "links")):
            self.link(v, s)
        else:
            s.default_value = v


def build_material(spec, radius, procedural=True):
    mat = bpy.data.materials.new(spec.get("name", "a3d_mat"))
    mat.use_nodes = True
    nt = mat.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    b = NB(mat)
    out = b.n("ShaderNodeOutputMaterial")
    out.location = (400, 0)
    bsdf = b.n("ShaderNodeBsdfPrincipled")
    bsdf.location = (100, 0)
    b.link(bsdf.outputs["BSDF"], out.inputs["Surface"])

    base = hex_rgba(spec.get("base_color", "#cccccc"))
    if base[3] < 1:
        set_in(bsdf, 'Alpha', base[3])
        if hasattr(mat, 'surface_render_method'):
            mat.surface_render_method = 'BLENDED'
        else:
            mat.blend_method = 'BLEND'
    metallic = float(spec.get("metallic", 0.0))
    rough = float(spec.get("roughness", 0.5))
    set_in(bsdf, "IOR", float(spec.get("ior", 1.5)))
    set_in(bsdf, "Coat Weight", float(spec.get("clearcoat", 0.0)))
    set_in(bsdf, "Coat Roughness", 0.08)
    set_in(bsdf, "Transmission Weight", float(spec.get("transmission", 0.0)))
    set_in(bsdf, "Subsurface Weight", float(spec.get("subsurface", 0.0)))
    set_in(bsdf, "Sheen Weight", float(spec.get("sheen", 0.0)))
    if spec.get("emissive"):
        set_in(bsdf, "Emission Color", hex_rgba(spec["emissive"]))
        set_in(bsdf, "Emission Strength", float(spec.get("emissive_strength", 3.0)))

    d = spec.get("detail") or {}
    if not procedural or not any(float(d.get(k, 0) or 0) > 0 for k in ("noise", "edge_wear", "cavity_dirt", "bump")) \
            and d.get("pattern", "none") in ("none", None):
        bsdf.inputs["Base Color"].default_value = base
        bsdf.inputs["Metallic"].default_value = metallic
        bsdf.inputs["Roughness"].default_value = rough
        mat["a3d_procedural"] = False
        return mat

    # Object-space coordinates scaled to the subject so patterns read at the same size on any asset scale.
    tc = b.n("ShaderNodeTexCoord")
    mp = b.n("ShaderNodeMapping")
    b.link(tc.outputs["Object"], mp.inputs["Vector"])
    k = float(d.get("noise_scale", 1.0)) / max(radius, 1e-6)
    mp.inputs["Scale"].default_value = (k, k, k)
    vec = mp.outputs["Vector"]

    color = base
    rough_s = rough
    metal_s = metallic
    height = None

    noise_amt = float(d.get("noise", 0.0))
    if noise_amt > 0:
        nz = b.n("ShaderNodeTexNoise")
        b.link(vec, nz.inputs["Vector"])
        nz.inputs["Scale"].default_value = 6.0
        nz.inputs["Detail"].default_value = 8.0
        nz.inputs["Roughness"].default_value = 0.6
        fac = b.map_range(nz.outputs["Fac"], 0.3, 0.7)
        rough_s = b.mix_f(fac, max(0.0, rough - 0.18 * noise_amt), min(1.0, rough + 0.18 * noise_amt))
        dark = tuple(c * (1 - 0.22 * noise_amt) for c in base[:3]) + (1.0,)
        color = b.mix_rgb(b.math("MULTIPLY", fac, 1.0), dark, base)
        large = b.n("ShaderNodeTexNoise")
        b.link(vec, large.inputs["Vector"])
        large.inputs["Scale"].default_value = 1.2
        large.inputs["Detail"].default_value = 2.0
        color = b.mix_rgb(b.math("MULTIPLY", b.map_range(large.outputs["Fac"], 0.35, 0.65), 0.35 * noise_amt),
                          color, tuple(min(1, c * 1.15) for c in base[:3]) + (1.0,))

    pattern = d.get("pattern", "none")
    pat_h = None
    if pattern == "brushed":
        st = b.n("ShaderNodeMapping")
        b.link(vec, st.inputs["Vector"])
        st.inputs["Scale"].default_value = (1.0, 1.0, 90.0)
        nz = b.n("ShaderNodeTexNoise")
        b.link(st.outputs["Vector"], nz.inputs["Vector"])
        nz.inputs["Scale"].default_value = 40.0
        nz.inputs["Detail"].default_value = 4.0
        pat_h = nz.outputs["Fac"]
        rough_s = b.math("ADD", rough_s, b.math("MULTIPLY", b.math("SUBTRACT", pat_h, 0.5), 0.3), clamp=True)
    elif pattern == "grain":
        wv = b.n("ShaderNodeTexWave", wave_type="RINGS")
        b.link(vec, wv.inputs["Vector"])
        wv.inputs["Scale"].default_value = 3.0
        wv.inputs["Distortion"].default_value = 6.0
        wv.inputs["Detail"].default_value = 3.0
        pat_h = wv.outputs["Fac"]
        darker = tuple(c * 0.55 for c in base[:3]) + (1.0,)
        color = b.mix_rgb(b.map_range(pat_h, 0.2, 0.9), color, darker)
    elif pattern == "speckle":
        vo = b.n("ShaderNodeTexVoronoi")
        b.link(vec, vo.inputs["Vector"])
        vo.inputs["Scale"].default_value = 180.0
        pat_h = vo.outputs["Distance"]
    elif pattern == "hex":
        vo = b.n("ShaderNodeTexVoronoi", feature="DISTANCE_TO_EDGE")
        b.link(vec, vo.inputs["Vector"])
        vo.inputs["Scale"].default_value = 120.0
        pat_h = b.map_range(vo.outputs["Distance"], 0.0, 0.08)
    elif pattern == "knurl":
        w1 = b.n("ShaderNodeTexWave", wave_type="BANDS", bands_direction="DIAGONAL")
        b.link(vec, w1.inputs["Vector"])
        w1.inputs["Scale"].default_value = 60.0
        mp2 = b.n("ShaderNodeMapping")
        b.link(vec, mp2.inputs["Vector"])
        mp2.inputs["Scale"].default_value = (-1.0, 1.0, 1.0)
        w2 = b.n("ShaderNodeTexWave", wave_type="BANDS", bands_direction="DIAGONAL")
        b.link(mp2.outputs["Vector"], w2.inputs["Vector"])
        w2.inputs["Scale"].default_value = 60.0
        pat_h = b.math("MULTIPLY", w1.outputs["Fac"], w2.outputs["Fac"])
    if pat_h is not None:
        height = pat_h

    cav = float(d.get("cavity_dirt", 0.0))
    if cav > 0:
        ao = b.n("ShaderNodeAmbientOcclusion", only_local=True, samples=8)
        ao.inputs["Distance"].default_value = radius * 0.08
        dirt = b.math("MULTIPLY", b.map_range(ao.outputs["AO"], 0.95, 0.35), cav)
        grime = hex_rgba("#2a251f")
        color = b.mix_rgb(dirt, color, grime)
        rough_s = b.mix_f(dirt, rough_s, min(1.0, rough + 0.35))

    wear = float(d.get("edge_wear", 0.0))
    if wear > 0:
        bev = b.n("ShaderNodeBevel", samples=8)
        bev.inputs["Radius"].default_value = radius * 0.012
        geo = b.n("ShaderNodeNewGeometry")
        dot = b.n("ShaderNodeVectorMath", operation="DOT_PRODUCT")
        b.link(bev.outputs["Normal"], dot.inputs[0])
        b.link(geo.outputs["Normal"], dot.inputs[1])
        edge = b.map_range(sock(dot, "Value", out=True), 0.995, 0.93)
        nz = b.n("ShaderNodeTexNoise")
        b.link(vec, nz.inputs["Vector"])
        nz.inputs["Scale"].default_value = 18.0
        nz.inputs["Detail"].default_value = 10.0
        mask = b.math("MULTIPLY", edge, b.map_range(nz.outputs["Fac"], 0.62 - 0.25 * wear, 0.68 - 0.25 * wear))
        mask = b.math("MULTIPLY", mask, min(1.0, wear * 1.6), clamp=True)
        ec = hex_rgba(d.get("edge_color", "#9a9da1"))
        color = b.mix_rgb(mask, color, ec)
        metal_s = b.mix_f(mask, metal_s, 1.0)
        rough_s = b.mix_f(mask, rough_s, 0.3)

    bump = float(d.get("bump", 0.0))
    if bump > 0:
        if height is None:
            nz = b.n("ShaderNodeTexNoise")
            b.link(vec, nz.inputs["Vector"])
            nz.inputs["Scale"].default_value = 40.0
            nz.inputs["Detail"].default_value = 6.0
            height = nz.outputs["Fac"]
        bp = b.n("ShaderNodeBump")
        bp.inputs["Strength"].default_value = min(1.0, 0.35 * bump)
        bp.inputs["Distance"].default_value = radius * 0.002
        b.link(height, bp.inputs["Height"])
        b.link(bp.outputs["Normal"], bsdf.inputs["Normal"])

    b._feed(bsdf.inputs["Base Color"], color)
    b._feed(bsdf.inputs["Roughness"], rough_s)
    b._feed(bsdf.inputs["Metallic"], metal_s)
    mat["a3d_procedural"] = True
    return mat


def assign_material(o, mat):
    if o.data.users > 1:
        o.data = o.data.copy()
    o.data.materials.clear()
    o.data.materials.append(mat)
    for p in o.data.polygons:
        p.material_index = 0


def stage_materials(objs, opt, radius):
    table = opt.get("materials") or {}
    procedural = opt.get("procedural", True)
    assigned = {}
    for o in objs:
        key = o.name
        spec = table.get(key) or table.get(part_name(o))
        if spec is None:
            if opt.get("keep_unassigned", True) and o.data.materials:
                continue
            spec = table.get("*")
        if spec is None:
            continue
        m = build_material(dict(spec, name=f"{key}_{spec.get('preset', 'mat')}"), radius, procedural)
        assign_material(o, m)
        assigned[key] = {"preset": spec.get("preset"), "role": spec.get("role"), "procedural": bool(m.get("a3d_procedural"))}
    R["materials"] = assigned


# --------------------------------------------------------------------------- bake

def setup_cycles(samples, device="CPU"):
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.device = device
    sc.cycles.samples = int(samples)
    sc.cycles.use_adaptive_sampling = True
    sc.cycles.adaptive_threshold = 0.02
    sc.cycles.max_bounces = 8
    sc.cycles.diffuse_bounces = 3
    sc.cycles.glossy_bounces = 4
    sc.cycles.transmission_bounces = 8
    sc.cycles.transparent_max_bounces = 8
    sc.cycles.caustics_reflective = False
    sc.cycles.caustics_refractive = False
    sc.cycles.sample_clamp_indirect = 10.0
    sc.render.threads_mode = "AUTO"


def _channel_source(bsdf, name):
    s = bsdf.inputs[name]
    return s.links[0].from_socket if s.is_linked else None


def stage_bake(objs, opt):
    size = int(opt.get("bake_size", 1024))
    tex_dir = opt.get("textures_dir")
    setup_cycles(opt.get("bake_samples", 12))
    sc = bpy.context.scene
    sc.render.bake.margin = 8
    baked, files = {}, []
    for index, o in enumerate(sorted(objs, key=lambda item: item.name)):
        if not o.data.materials or not o.data.materials[0] or not o.data.materials[0].get("a3d_procedural"):
            continue
        if not o.data.uv_layers:
            warn(f"{o.name}: no UVs, bake skipped")
            continue
        mat = o.data.materials[0]
        nt = mat.node_tree
        bsdf = next(n for n in nt.nodes if n.bl_idname == "ShaderNodeBsdfPrincipled")
        out = next(n for n in nt.nodes if n.bl_idname == "ShaderNodeOutputMaterial")
        bpy.ops.object.select_all(action="DESELECT")
        o.select_set(True)
        bpy.context.view_layer.objects.active = o
        key = o.name
        stem = ''.join(c if c.isalnum() or c in '-_' else '_' for c in key)[:40].strip('_') or 'part'
        stem = f'{index:04d}_{stem}'
        imgs = {}
        emit = nt.nodes.new("ShaderNodeEmission")
        surf_link_from = bsdf.outputs["BSDF"]
        for ch, colorspace in (("Base Color", "sRGB"), ("Roughness", "Non-Color"), ("Metallic", "Non-Color")):
            src = _channel_source(bsdf, ch)
            if src is None:
                continue
            img = bpy.data.images.new(f"{key}_{ch.replace(' ', '').lower()}", size, size, alpha=False)
            img.colorspace_settings.name = colorspace
            tn = nt.nodes.new("ShaderNodeTexImage")
            tn.image = img
            nt.nodes.active = tn
            nt.links.new(src, emit.inputs["Color"])
            nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
            bpy.ops.object.bake(type="EMIT", use_clear=True, margin=8)
            imgs[ch] = (img, tn)
        nt.links.new(surf_link_from, out.inputs["Surface"])
        nt.nodes.remove(emit)
        if bsdf.inputs["Normal"].is_linked:
            img = bpy.data.images.new(f"{key}_normal", size, size, alpha=False)
            img.colorspace_settings.name = "Non-Color"
            tn = nt.nodes.new("ShaderNodeTexImage")
            tn.image = img
            nt.nodes.active = tn
            bpy.ops.object.bake(type="NORMAL", normal_space="TANGENT", use_clear=True, margin=8)
            imgs["Normal"] = (img, tn)
        # Rewire: images straight into the BSDF (the glTF exporter only understands direct image links).
        for ch, (img, tn) in imgs.items():
            img.pack()
            if tex_dir:
                os.makedirs(tex_dir, exist_ok=True)
                name = f"{stem}_{ch.lower().replace(' ', '_')}.png"
                files.append(name)
                fp = os.path.join(tex_dir, name)
                img.filepath_raw = fp
                img.file_format = "PNG"
                img.save()
            if ch == "Normal":
                nm = nt.nodes.new("ShaderNodeNormalMap")
                nt.links.new(tn.outputs["Color"], nm.inputs["Color"])
                nt.links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])
            else:
                nt.links.new(tn.outputs["Color"], bsdf.inputs[ch])
        # Drop now-unused procedural nodes.
        keep = {bsdf, out} | {tn for _, tn in imgs.values()} | {n for n in nt.nodes if n.bl_idname == "ShaderNodeNormalMap"}
        for n in list(nt.nodes):
            if n not in keep:
                nt.nodes.remove(n)
        mat["a3d_procedural"] = False
        baked[key] = sorted(imgs)
    R['texture_files'] = files
    R["baked"] = baked
    R["bake_size"] = size


# --------------------------------------------------------------------------- stage (lights, world, ground, camera)

# Rig powers in agent3d.looks are authored for a 1 m subject; this maps them to Blender Watts under AgX.
LIGHT_CALIBRATION = 0.28


def dir_from(az_deg, el_deg):
    """Blender Z-up. az=0 is the front (-Y) side, positive az rotates toward +X."""
    a, e = math.radians(az_deg), math.radians(el_deg)
    return Vector((math.sin(a) * math.cos(e), -math.cos(a) * math.cos(e), math.sin(e)))


def look_at(obj, target):
    d = target - obj.location
    obj.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()


def select_sky(sky):
    # Blender 5 renamed the Nishita model. Keep the factory default on unknown builds.
    available = sky.bl_rna.properties["sky_type"].enum_items.keys()
    for model in ("NISHITA", "MULTIPLE_SCATTERING"):
        if model in available:
            sky.sky_type = model
            break


def make_world(w):
    world = bpy.data.worlds.new("a3d_world")
    bpy.context.scene.world = world
    world.use_nodes = True
    nt = world.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    out = nt.nodes.new("ShaderNodeOutputWorld")
    bg = nt.nodes.new("ShaderNodeBackground")
    nt.links.new(bg.outputs["Background"], out.inputs["Surface"])
    bg.inputs["Strength"].default_value = float(w.get("strength", 1.0))
    if w.get("type") == "sky":
        sky = nt.nodes.new("ShaderNodeTexSky")
        select_sky(sky)
        sky.sun_elevation = math.radians(w.get("sun_elevation", 30))
        sky.sun_rotation = math.radians(w.get("sun_rotation", 0))
        sky.sun_disc = False
        nt.links.new(sky.outputs["Color"], bg.inputs["Color"])
        sun = bpy.data.lights.new("a3d_sun", "SUN")
        sun.energy = 4.0
        sun.angle = math.radians(1.5)
        so = bpy.data.objects.new("a3d_sun", sun)
        bpy.context.scene.collection.objects.link(so)
        so.rotation_euler = (math.radians(90 - w.get("sun_elevation", 30)), 0, math.radians(w.get("sun_rotation", 0) + 90))
        return [so]
    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tc.outputs["Generated"], sep.inputs["Vector"])
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    nt.links.new(sep.outputs["Z"], ramp.inputs["Fac"])
    ramp.color_ramp.elements[0].position = 0.35
    ramp.color_ramp.elements[0].color = hex_rgba(w.get("bottom", "#444444"))
    ramp.color_ramp.elements[1].position = 0.8
    ramp.color_ramp.elements[1].color = hex_rgba(w.get("top", "#dddddd"))
    nt.links.new(ramp.outputs["Color"], bg.inputs["Color"])
    return []


def make_sweep(center, zmin, radius, az, color, rough):
    """Cyclorama: floor that curves up into a back wall, opposite the camera."""
    W, D, H, rr = radius * 14, radius * 9, radius * 7, radius * 3.0
    back = radius * 2.6
    prof = [(-D, 0.0), (back - 0.001, 0.0)]
    for i in range(1, 13):
        t = i / 12 * math.pi / 2
        prof.append((back + rr * math.sin(t), rr * (1 - math.cos(t))))
    prof.append((back + rr, H))
    me = bpy.data.meshes.new("a3d_sweep")
    verts, faces = [], []
    for (y, z) in prof:
        verts += [(-W / 2, y, z), (W / 2, y, z)]
    for i in range(len(prof) - 1):
        a = 2 * i
        faces.append((a, a + 1, a + 3, a + 2))
    me.from_pydata(verts, [], faces)
    me.update()
    me.shade_smooth() if hasattr(me, "shade_smooth") else None
    ob = bpy.data.objects.new("a3d_sweep", me)
    bpy.context.scene.collection.objects.link(ob)
    ob.location = (center.x, center.y, zmin)
    ob.rotation_euler = (0, 0, math.radians(az))
    ob.data.materials.append(build_material({"name": "a3d_sweep_mat", "base_color": color, "roughness": rough}, radius, False))
    return ob


def make_floor(center, zmin, radius, color, rough, catcher=False):
    bpy.ops.mesh.primitive_plane_add(size=radius * 60, location=(center.x, center.y, zmin))
    ob = bpy.context.active_object
    ob.name = "a3d_ground"
    if catcher:
        ob.is_shadow_catcher = True
        bpy.context.scene.render.film_transparent = True
    else:
        ob.data.materials.append(build_material({"name": "a3d_floor_mat", "base_color": color, "roughness": rough}, radius, False))
    return ob


def stage_stage(objs, opt):
    rig = opt["rig"]
    lo, hi = world_bounds(objs)
    center = (lo + hi) / 2
    radius = max((hi - lo).length / 2, 1e-4)
    cam_cfg = dict(rig.get("camera", {}))
    cam_cfg.update({k: v for k, v in (opt.get("camera") or {}).items() if v is not None})
    az, el = float(cam_cfg.get("az", 35)), float(cam_cfg.get("el", 18))
    stage_objs = []
    stage_objs += make_world(rig.get("world", {}))
    g = dict(rig.get("ground", {}))
    if opt.get("ground"):
        g["type"] = opt["ground"]
    gt = g.get("type", "sweep")
    if gt == "sweep":
        stage_objs.append(make_sweep(center, lo.z, radius, az, g.get("color", "#cccccc"), g.get("roughness", 0.6)))
    elif gt in ("floor", "shadow_catcher"):
        stage_objs.append(make_floor(center, lo.z, radius, g.get("color", "#888888"), g.get("roughness", 0.6), gt == "shadow_catcher"))
    for L in rig.get("lights", []):
        ld = bpy.data.lights.new(f"a3d_{L['name']}", "AREA")
        size = radius * float(L.get("size", 2.0))
        if L.get("shape") == "strip":
            ld.shape = "RECTANGLE"
            ld.size, ld.size_y = size * 0.35, size * 4.0
        else:
            ld.shape = "RECTANGLE"
            ld.size, ld.size_y = size, size * 0.75
        dist = radius * float(L.get("dist", 4.0))
        # Power scales with distance^2 so exposure is invariant to asset scale.
        ld.energy = float(L.get("power", 500)) * (dist / 4.0) ** 2 * float(opt.get("light_gain", 1.0)) * LIGHT_CALIBRATION
        ld.color = tuple(L.get("rgb", (1, 1, 1)))
        ld.spread = math.radians(L.get("spread", 120))
        lo_ = bpy.data.objects.new(f"a3d_{L['name']}", ld)
        bpy.context.scene.collection.objects.link(lo_)
        lo_.location = center + dir_from(az + L.get("az", 0), L.get("el", 30)) * dist
        look_at(lo_, center)
        stage_objs.append(lo_)
    cd = bpy.data.cameras.new("a3d_cam")
    cd.lens = float(cam_cfg.get("lens", 50))
    cd.sensor_width = 36
    cd.clip_start = radius * 0.01
    cd.clip_end = radius * 200
    cam = bpy.data.objects.new("a3d_cam", cd)
    bpy.context.scene.collection.objects.link(cam)
    bpy.context.scene.camera = cam
    sc = bpy.context.scene
    sc.render.resolution_x = int(opt.get("width", 1280))
    sc.render.resolution_y = int(opt.get("height", 960))
    sc.render.resolution_percentage = 100
    target = center + Vector((0, 0, -0.04 * radius))
    cam.location = target + dir_from(az, el) * radius * 6
    look_at(cam, target)
    bpy.context.view_layer.update()
    corners = []
    for o in objs:
        for c in o.bound_box:
            corners.extend(o.matrix_world @ Vector(c))
    dg = bpy.context.evaluated_depsgraph_get()
    loc, _scale = cam.camera_fit_coords(dg, corners)
    margin = float(opt.get("framing", 1.18))
    cam.location = target + (Vector(loc) - target) * margin
    look_at(cam, target)
    R["camera"] = {"az": az, "el": el, "lens": cd.lens, "distance": round((cam.location - target).length, 6)}
    R["subject"] = {"center": list(center), "radius": radius, "zmin": lo.z}
    R["ground"] = gt
    stage_objs.append(cam)
    return stage_objs


# --------------------------------------------------------------------------- render

def color_management(view):
    sc = bpy.context.scene
    try:
        sc.view_settings.view_transform = "AgX"
        sc.view_settings.look = view.get("look", "None")
    except TypeError:
        try:
            sc.view_settings.view_transform = "Filmic"
            sc.view_settings.look = "Medium High Contrast"
        except TypeError:
            pass
    sc.view_settings.exposure = float(view.get("exposure", 0.0))


def stage_render(objs, opt):
    sc = bpy.context.scene
    setup_cycles(opt.get("samples", 96))
    sc.cycles.use_denoising = True
    try:
        sc.cycles.denoiser = "OPENIMAGEDENOISE"
    except TypeError:
        pass
    color_management(opt["rig"].get("view", {}))
    if opt.get("transparent"):
        sc.render.film_transparent = True
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGBA" if sc.render.film_transparent else "RGB"
    sc.render.image_settings.color_depth = "8"
    frames = int(opt.get("frames", 0))
    t = time.time()
    if frames <= 1:
        sc.render.filepath = opt["out_png"]
        bpy.ops.render.render(write_still=True)
        R["frames_written"] = [opt["out_png"]]
    else:
        lo, hi = world_bounds(objs)
        center = (lo + hi) / 2
        pivot = bpy.data.objects.new("a3d_pivot", None)
        bpy.context.scene.collection.objects.link(pivot)
        pivot.location = (center.x, center.y, lo.z)
        # Spin the top of each hierarchy: glTF imports often put the meshes under a parent empty.
        roots = {}
        for o in objs:
            while o.parent is not None:
                o = o.parent
            roots[o.name] = o
        for o in roots.values():
            mw = o.matrix_world.copy()
            o.parent = pivot
            o.matrix_world = mw
        written = []
        d = opt["frames_dir"]
        os.makedirs(d, exist_ok=True)
        for i in range(frames):
            pivot.rotation_euler = (0, 0, 2 * math.pi * i / frames)
            bpy.context.view_layer.update()
            fp = os.path.join(d, f"f{i:04d}.png")
            sc.render.filepath = fp
            bpy.ops.render.render(write_still=True)
            written.append(fp)
        R["frames_written"] = written
    R["render_s"] = round(time.time() - t, 3)
    R["render"] = {"engine": "CYCLES", "samples": sc.cycles.samples, "denoiser": "OIDN",
                   "view_transform": sc.view_settings.view_transform, "look": sc.view_settings.look,
                   "resolution": [sc.render.resolution_x, sc.render.resolution_y],
                   "transparent": bool(sc.render.film_transparent)}


def stage_clay(objs, radius):
    m = build_material({"name": "a3d_clay", "base_color": "#c9c4bc", "roughness": 0.7, "detail": {"cavity_dirt": 0.3}}, radius, True)
    for o in objs:
        assign_material(o, m)


def stage_script(objs, opt):
    path = opt["script_file"]
    g = {"bpy": bpy, "A3D_ARGS": opt.get("script_args") or {}, "A3D_RESULT": {}, "A3D_OBJECTS": objs,
         "__name__": "__a3d_user__", "__file__": path}
    with open(path, encoding="utf-8") as f:
        code = compile(f.read(), path, "exec")
    exec(code, g)
    R["script_result"] = g.get("A3D_RESULT", {})


# --------------------------------------------------------------------------- main

def main():
    stages = A.get("stages", [])
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if A.get("input"):
        with timed("import"):
            import_any(A["input"])
    objs = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if A.get("input") and not objs and "script" not in stages:
        raise SystemExit("input contains no mesh objects")
    lo, hi = world_bounds(objs)
    radius = max((hi - lo).length / 2, 1e-4)
    R['parts'] = [o.name for o in objs]
    if "cleanup" in stages:
        with timed("cleanup"):
            stage_cleanup(objs, A)
    if "bevel" in stages:
        with timed("bevel"):
            stage_bevel(objs, A, radius)
    if "uv" in stages:
        with timed("uv"):
            stage_uv(objs, A)
    if "materials" in stages:
        with timed("materials"):
            stage_materials(objs, A, radius)
    if "clay" in stages:
        stage_clay(objs, radius)
    if "bake" in stages:
        with timed("bake"):
            stage_bake(objs, A)
    if "script" in stages:
        with timed("script"):
            stage_script(objs, A)
            objs = [o for o in bpy.context.scene.objects if o.type == "MESH" and not o.name.startswith("a3d_")]
    if "export" in stages:
        with timed("export"):
            export_any(A["out"], objs, A.get("draco", False))
    if "stage" in stages:
        with timed("stage"):
            stage_stage(objs, A)
    if "render" in stages:
        stage_render(objs, A)
    if A.get("save_blend"):
        bpy.ops.file.pack_all()
        bpy.ops.wm.save_as_mainfile(filepath=A["save_blend"])
    R["blender_version"] = bpy.app.version_string
    R["mesh_objects"] = len(objs)
    deps = bpy.context.evaluated_depsgraph_get()
    tris = 0
    for o in objs:
        try:
            me = o.evaluated_get(deps).to_mesh()
            me.calc_loop_triangles()
            tris += len(me.loop_triangles)
            o.evaluated_get(deps).to_mesh_clear()
        except Exception:
            pass
    R["triangles"] = tris
    R["elapsed_s"] = round(time.time() - T0, 3)
    with open(RESULT_PATH, "w") as f:
        json.dump(R, f)


main()
