# Working with Blender MCP and Blender skills

agent3d drives Blender **headless** (`blender --background`), which is what unattended agents and CI need. A Blender MCP
server (e.g. ahujasid/blender-mcp) drives a **running** Blender with a UI, which is what a human-in-the-loop session needs.
They complement each other:

| need | use |
|---|---|
| deterministic batch generation, look-dev, renders, QA | agent3d CLI / MCP |
| live tweaking with a human watching the viewport | Blender MCP |
| one-off bpy logic without a UI | `blender.script` |

## Hand-off: agent3d -> interactive Blender

```bash
bin/a3d render.studio --input asset_look.glb --out hero.png --rig studio --save_blend /abs/path/hero_scene.blend
```

The `.blend` contains the asset with procedural (unbaked) or baked materials, the light rig, the sweep and the camera.
Open it in the Blender instance connected to Blender MCP and continue (`execute_blender_code`, viewport screenshots).

## Hand-off: Blender -> agent3d

Export a GLB from Blender (or via MCP) and run `qa.check`, `render.web` and `web.package` on it: the same gate applies
no matter who modelled it.

## Writing scripts for blender.script

Globals available: `bpy`, `A3D_ARGS` (from `--script_args`), `A3D_OBJECTS` (imported mesh objects), `A3D_RESULT` (dict
returned in `stats.result`). Prefer the data API over `bpy.ops` (no viewport context in background mode). Objects named
`a3d_*` are treated as stage objects and are not exported.

```python
# twist.py
for o in A3D_OBJECTS:
    m = o.modifiers.new("twist", "SIMPLE_DEFORM")
    m.deform_method = "TWIST"
    m.angle = A3D_ARGS.get("angle", 0.5)
A3D_RESULT["twisted"] = [o.name for o in A3D_OBJECTS]
```

```bash
bin/a3d blender.script --script_file twist.py --input part.glb --out part_twisted.glb --script_args '{"angle": 0.8}'
```
