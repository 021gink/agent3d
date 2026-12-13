"""gen.primitive / gen.csg / gen.extrude"""
from __future__ import annotations

import os

from .core import P, tool
from . import meshio, shapes

COMMON_OUT = [
    P("out", "path_out", required=True, help="output file; format from extension (.glb .gltf .obj .stl .ply .off)"),
    P("color", "str", "#b4b4b4", help="'#rrggbb' or 'r,g,b' (0-1 or 0-255)"),
    P("metallic", "float", 0.0, min=0, max=1),
    P("roughness", "float", 0.6, min=0, max=1),
]


def finish(man_or_mesh, out, color, metallic, roughness, extra_stats=None, warnings=None):
    mesh = shapes.to_trimesh(man_or_mesh) if not hasattr(man_or_mesh, "faces") else man_or_mesh
    shapes.material(mesh, color, metallic, roughness)
    files = meshio.save(mesh, out)
    st = meshio.stats(mesh)
    if extra_stats:
        st.update(extra_stats)
    w = list(warnings or [])
    if not st.get("watertight"):
        w.append("output is not watertight")
    return {"outputs": files, "stats": st, "warnings": w}


@tool("gen.primitive", level="stable",
      summary="Single watertight primitive centered at origin (Y-up, meters).",
      requires=["manifold3d", "trimesh"],
      limits=["No UVs: material is a flat PBR color.", "Curved surfaces are faceted by `segments`."],
      params=[
          P("shape", "str", required=True, choices=shapes.PRIMITIVES),
          P("size", "floats", [1.0, 1.0, 1.0], length=3, help="x,y,z extents (box/rounded_box/chamfer_box/ellipsoid/wedge); default radius/height derive from it"),
          P("radius", "float", None, min=1e-6, help="sphere/cylinder/cone/capsule/tube outer/torus major radius"),
          P("height", "float", None, min=1e-6, help="cylinder/cone/capsule/tube/prism height along Y"),
          P("inner_radius", "float", None, min=1e-6, help="tube inner radius / torus tube radius"),
          P("bevel", "float", 0.0, min=0, help="rounded_box / chamfer_box edge size"),
          P("sides", "int", 6, min=3, max=64, help="prism sides"),
          P("segments", "int", 48, min=3, max=256),
          *COMMON_OUT,
      ])
def gen_primitive(shape, size, radius, height, inner_radius, bevel, sides, segments, out, color, metallic, roughness):
    man = shapes.primitive(shape, size=size, radius=radius, height=height, inner_radius=inner_radius,
                           bevel=bevel, segments=segments, sides=sides)
    return finish(man, out, color, metallic, roughness)


@tool("gen.csg", level="stable",
      summary="Constructive solid geometry from a JSON tree (union/difference/intersection/hull of primitives, extrusions, manifold meshes). Output is watertight by construction.",
      requires=["manifold3d", "trimesh"],
      limits=["Single material for the whole result.", f"Max {shapes.MAX_NODES} nodes, depth 64.",
              "Imported 'mesh' leaves must already be manifold (run post.watertight first)."],
      params=[
          P("tree", "json", required=True, container="object", help='CSG node, inline JSON or @file.json. e.g. {"op":"difference","children":[{"prim":"box","size":[1,1,1]},{"prim":"cylinder","radius":0.3,"height":2}]}'),
          *COMMON_OUT,
      ])
def gen_csg(tree, out, color, metallic, roughness):
    man = shapes.build_node(tree, base_dir=os.getcwd())
    return finish(man, out, color, metallic, roughness, {"genus": int(man.genus())})


@tool("gen.extrude", level="stable",
      summary="Extrude a 2D polygon (with holes) along +Y, optionally with true rounded/chamfered edges via Minkowski sum, twist or taper.",
      requires=["manifold3d", "trimesh"],
      limits=["Profile (x, y) maps to world (x, -z); base sits at y=0.",
              "Rounded/chamfer edges cost O(profile verts); capped at 4000 verts.",
              "edge and twist/scale_top are mutually exclusive (edge wins)."],
      params=[
          P("polygon", "json", required=True, container="array", help="[[x,y],...] outer ring (any winding)"),
          P("holes", "json", None, container="array", help="[[[x,y],...], ...] inner rings"),
          P("height", "float", 0.1, min=1e-6),
          P("edge", "str", "none", choices=["none", "round", "chamfer"]),
          P("edge_size", "float", 0.0, min=0),
          P("twist", "float", 0.0, help="degrees of twist over height"),
          P("scale_top", "float", 1.0, min=0, help="taper: top profile scale"),
          *COMMON_OUT,
      ])
def gen_extrude(polygon, holes, height, edge, edge_size, twist, scale_top, out, color, metallic, roughness):
    cs = shapes.polygon_cs(polygon, holes)
    man = shapes.extrude_cs(cs, height, edge, edge_size, twist, scale_top)
    return finish(man, out, color, metallic, roughness)
