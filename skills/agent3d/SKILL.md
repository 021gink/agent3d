---
name: agent3d
description: Generate, art-direct, validate and ship 3D assets with the agent3d toolkit (Forma CAD / manifold / voxel geometry, Blender Cycles look-dev and rendering, three.js web check and viewer, physical-plausibility QA). Use when the user asks for a 3D model, prop, part, product shot, turntable, GLB for the web/game engine, or wants an existing mesh made to look production quality.
---

# agent3d

One JSON-in/JSON-out CLI (`bin/a3d <tool> --param value`) or MCP server (`bin/a3d-mcp`, tools named `gen_forma`, `look_apply`, ...).
Every call returns `{"ok": true, "outputs": [...], "stats": {...}, "warnings": [...]}` or `{"ok": false, "error": {"code", "message", "hint"}}`.
Read `warnings` and `stats` after every call: they are the feedback loop.

## First call in a new session

```bash
bin/a3d sys.doctor            # what is installed: forma, blender, web (three + playwright), osmesa, ffmpeg
bin/a3d look.library          # material presets, palettes, lighting rigs
bin/a3d gen.forma_spec        # Forma-Pipe language reference before writing CAD scripts
```

If `blender` or `web` is missing: `bash setup.sh --with-blender --with-web`.

## The asset loop (do not skip steps 3 and 5)

1. **Shape** - `gen.forma` (mechanical / hard-surface, best quality), `gen.hardsurface` (presets), `gen.csg`, `gen.scene` (layout),
   `gen.voxel` (organic / lattice), `img.*` (from images). Use `scene=true` and **name parts semantically** (`body`, `bolt_1`,
   `lens`, `tire_fl`, `led_strip`) so palettes can assign materials. See [references/art-direction.md](references/art-direction.md).
2. **Fast form check** - `render.preview --mode clay` (sub-second) or `render.web --mode clay`.
3. **Physics gate** - `qa.check`. Fix every hint before look-dev: floating parts, disconnected assemblies, interpenetration,
   tipping over, wrong real-world size (`expect_extents`). See [references/qa.md](references/qa.md).
4. **Look-dev** - `look.apply --palette industrial|scifi|product|toy|heritage --bevel 0.006` -> GLB with baked PBR maps
   (base colour, roughness, metallic, normal), UVs, weighted normals. Override per part with `--materials '{"bolt*": "chrome"}'`.
5. **Verify outside Blender** - `render.web --views 4`: proves the GLB loads in three.js r170 and looks right; read
   `stats.three` (triangles, textures, extensions) and console errors.
6. **Hero output** - `render.studio --rig studio|product|dramatic|outdoor` (Cycles, AgX, OIDN). Turntable: `--frames 72 --out x.mp4`.
   Check `stats.image` warnings (clipping / too dark / low contrast) and adjust `light_gain`, `rig`, `background`.
7. **Ship** - `web.package --out_dir site/` (deployable three.js viewer), `post.convert` to FBX/USD, `save_blend` for a human.
   Gate first: `ship.check --preset web|mobile|xr`, then `ship.bundle --files '[...]' --out_dir release/` (manifest with
   SHA-256 per file) and `ship.verify --bundle release/`.

For AR / headsets: `xr.traits` (grab, anchor, billboard, explode, lod, ... in three-live's vocabulary) -> `xr.check` ->
`xr.usdz` for Quick Look / visionOS. For Three.js scene scripts: `live.validate` -> `live.compile` -> `live.sim
--expect_events` to test behaviour. Cloud generation: `tripo.plan` (free) before `tripo.generate --max_credits N`.
See [references/xr-live-tripo.md](references/xr-live-tripo.md).

`pipe.run --preset hero_asset --input part.glb --workdir out/` runs steps 4-7 in one call; custom recipes use
`--steps '[{"id":"g","tool":"gen.forma","args":{...}},{"tool":"look.apply","args":{"input":"${g.outputs.0}", ...}}]'`.

## Rules that prevent the common failures

- Units: `.glb` is metres, +Y up. Forma scripts are Z-up; `gen.forma` converts GLB output. Real objects: a mug is ~0.1 m, a chair ~0.9 m.
- Never claim an asset is done from code alone. Look at the PNG (`render.web` / `render.studio` outputs; MCP attaches them as images).
- Beveled edges catch light; razor-sharp CAD edges read as cheap. Use Forma `bevel(...)` in the script or `look.apply --bevel 0.004-0.01`.
- One material per semantic part. Keep the palette to 3-5 materials; one accent colour.
- Everything touching the ground must actually touch it (`qa.check` `lift_m` tells you how far to move).
- Web budget: <= 300k triangles (the `ship.check --preset web` gate), textures <= 2048 px (`bake_size`; the gate
  rejects > 4096 px), Draco optional (`--draco true`).
- Tripo costs credits: always `tripo.plan` first, pass `--max_credits`, and never retry `tripo.generate` into the same `--out`;
  resume with `tripo.task --out <dir> --wait true --download true`. Never print or write `TRIPO_API_KEY`.
- Blender-only ideas (rigging, geometry nodes, animation, sculpt modifiers): write a bpy script and run `blender.script`.
  For live interactive editing with a human, hand off `save_blend` to a Blender MCP session ([references/blender-mcp.md](references/blender-mcp.md)).

## References

- [references/pipeline.md](references/pipeline.md) - every tool, when to use it, timing on CPU
- [references/art-direction.md](references/art-direction.md) - Forma modelling style guide, palettes, rigs, camera
- [references/qa.md](references/qa.md) - reading qa.check and fixing each failure
- [references/blender-mcp.md](references/blender-mcp.md) - combining with blender-mcp / Blender skills
- [references/xr-live-tripo.md](references/xr-live-tripo.md) - XR traits, three-live, Tripo, ship gates and bundles
