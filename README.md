# agent3d

> **Work in progress.** The CLI contract and tool schemas are not frozen yet; expect breaking changes between commits. Nothing here is production-ready.

A scriptable 3D asset toolkit for agents: geometry generation, procedural CAD, voxel work, post-processing, validation and preview rendering, all behind one JSON-in/JSON-out CLI.

The production path follows the setup most coding agents use today (Claude Code, Codex, Cursor, Gemini CLI, Copilot, Antigravity): **shape procedurally -> check physical plausibility -> PBR look-dev and bake in headless Blender -> beauty render in Cycles -> verify in real-time three.js -> ship a web viewer**, exposed both as a CLI and an MCP server, with an agent skill pack.

```
gen.* / gen.forma  ->  qa.check  ->  look.apply  ->  render.studio  ->  render.web  ->  web.package
   geometry          plausibility    PBR + bake      Cycles/AgX        three.js r170     deployable viewer
                     (3DCodeBench-style failures: floating parts, misalignment, tip-over)
```

## Requirements

- Linux or WSL2 (preferred). Windows works for the core geometry tools; some render/ML paths are Linux-only.
- Python 3.11 or 3.12
- `ffmpeg` on `PATH` for the video tools
- Optional: Blender 4.2 LTS (look-dev bake, Cycles studio renders, `blender.script`, bevel/FBX), Node >= 18 + three.js 0.170 + Playwright Chromium (`render.web`), a Forma binary (CAD), a CUDA/CPU torch install (ML relief, TripoSR)

## Install

```bash
bash setup.sh --with-blender --with-web   # or --all; plain `bash setup.sh` installs only the core
bin/a3d sys.doctor
bash integrations/install.sh --all        # copy the skill to Claude Code / Codex and print MCP snippets
```

Existing installs can be reused: `A3D_BLENDER=/path/to/blender`, `A3D_WEB_NODE_MODULES=/path/to/node_modules` (must contain `three` and `playwright`).

`setup.sh` creates `~/.cache/agent3d/venv`, installs the core requirements, and downloads the optional Forma binary when it can. If GitHub is unreachable, point it at a mirror you trust:

```bash
A3D_FORMA_URL=<mirror-url-to-the-forma-archive> bash setup.sh
```

`sys.doctor` returns JSON with `ok`, the resolved cache paths, and `tools_ready`, one entry per registered tool.

## Usage

```bash
bin/a3d list
bin/a3d describe gen.hardsurface
bin/a3d gen.primitive --shape rounded_box --size 0.12,0.08,0.04 --out part.glb
bin/a3d gen.hardsurface --preset gear --out gear.glb
bin/a3d post.inspect --input gear.glb
bin/a3d render.preview --input gear.glb --out sheet.png

# production look + renders
bin/a3d qa.check --input gear.glb                                   # floating parts, stability, scale, budget -> fix hints
bin/a3d look.library                                                # materials, palettes, lighting rigs
bin/a3d look.apply --input gear.glb --palette industrial --bake_size 1024 --out gear_pbr.glb
bin/a3d render.studio --input gear_pbr.glb --rig product --out gear_hero.png
bin/a3d render.studio --input gear_pbr.glb --rig turntable --frames 48 --out gear_tt.mp4
bin/a3d render.web --input gear_pbr.glb --views 4 --out gear_web.png   # what three.js actually loaded
bin/a3d web.package --input gear_pbr.glb --out_dir gear_site          # index.html + viewer.js + model

# or all of the above in one call
bin/a3d pipe.run --preset hero_asset --input gear.glb --palette scifi --rig dramatic --workdir out/
```

Anything the built-in tools don't cover (rigging, geometry nodes, animation) goes through `blender.script` with an agent-written bpy file:

```bash
bin/a3d blender.script --script_file twist.py --input gear.glb --out gear_twist.glb --script_args '{"angle": 0.5}'
```

## Agents and MCP

| Client | How |
|---|---|
| Claude Code | `claude mcp add agent3d -- <repo>/bin/a3d-mcp`; skill: `integrations/install.sh --skills` (reads `CLAUDE.md`) |
| Codex | `integrations/codex.config.toml` -> `~/.codex/config.toml`; reads `AGENTS.md` |
| Cursor / Windsurf | `integrations/mcp.json` -> `.cursor/mcp.json` |
| VS Code Copilot | `integrations/vscode.mcp.json` -> `.vscode/mcp.json` |
| Gemini CLI / Antigravity | `integrations/gemini.settings.json`; reads `GEMINI.md` |

`bin/a3d-mcp` is a dependency-free stdio MCP server (JSON-RPC 2.0). Tool names use `_` instead of `.` (`look_apply`); PNG outputs come back as image content so the model can see its own renders. Load fewer tools with `A3D_MCP_GROUPS=gen,look,render,qa,web,pipe`. It complements interactive bridges such as blender-mcp: see `skills/agent3d/references/blender-mcp.md`. No MCP? Agents can call `bin/a3d` directly; Blender always runs headless in the background.

Every tool takes the same envelope and returns the same envelope:

```json
{"ok": true, "tool": "gen.primitive", "outputs": ["part.glb"], "stats": {}, "warnings": [], "details": {}}
```

Failures return `{"ok": false, "tool": "...", "error": {"code": "...", "message": "...", "hint": "...", "details": {}}}` with a process exit code derived from the code. Codes are stable (`agent3d/core.py` `EXIT_CODES`): `INTERNAL` (1), `BAD_ARGS` (2), `INPUT_NOT_FOUND` (3), `INPUT_INVALID` (4), `DEPENDENCY_MISSING` (5), `EXTERNAL_UNAVAILABLE` (6), `RESOURCE_LIMIT` (7), `PROCESSING_FAILED` (8), `TIMEOUT` (9).

## Tool groups

| Group | What it does |
|---|---|
| `gen.*` | primitives, CSG/booleans, extrusions, hard-surface presets (gear/panel/crate/greeble/pipe/bracket), scene assembly, voxel lattices, Forma CAD scripts |
| `post.*` | inspect, repair, watertight, hollow, thicken, decimate, voxel remesh, normalize, convert, point-cloud to mesh, feature checks |
| `qa.*` | physical plausibility and asset readiness: floating/detached parts (with gap to nearest part), interpenetration, tip-over stability, symmetry, real-world size, triangle budget, UVs/materials; 0-100 score + fix hints |
| `look.*` | 31 PBR material presets, 6 palettes (industrial, scifi, product, toy, heritage, clay) that map part names to roles, procedural edge wear / cavity dirt / patterns baked to texture maps in Blender |
| `render.*` | fixed-view preview sheets and turntables; `render.studio` (Blender Cycles, 5 lighting rigs, AgX, OIDN, seamless sweep, png/mp4/gif turntables); `render.web` (three.js r170 in headless Chromium) |
| `web.*` | deployable three.js viewer (orbit, beauty/clay/normals/wire, same rig names), offline-vendored or CDN |
| `blender.*` | run agent-written bpy scripts headless |
| `pipe.*` | multi-step recipes with `${id.outputs.0}` references; `hero_asset` preset |
| `img.*` | silhouette extrusion, relief, image-to-3D |
| `video.*` | sharp frame extraction, structure-from-motion |
| `sys.*` | environment doctor |

Run `bin/a3d list` for the authoritative set, and `bin/a3d describe <tool>` for parameters, defaults and per-tool limits.

## Design notes

- `.glb` outputs are **meters, +Y up**; `.stl`/`.obj` keep the script's units and CAD's **+Z up** convention.
- Outputs are deterministic: the same arguments produce byte-identical meshes.
- Every tool declares its limits in `describe`; read them before composing a pipeline.
- `gen.*` / `post.*` outputs are single material per mesh with no UVs. `look.apply` adds UVs, per-part PBR materials and baked maps; its GLBs look the same in Blender, three.js, Unity and Unreal.
- Material, palette and rig names live in one place (`agent3d/looks.py`) and are shared by Blender and three.js, so `--rig dramatic` means the same light in both renderers.
- Run `qa.check` after every step that composes parts: disconnected and misaligned parts are the most common failure of code-generated 3D.

## Status

Early development. The geometry/post/validation core is the most mature part. The look-dev, Blender studio, three.js and MCP layers are new: tested end to end on Blender 4.2.23 LTS and three.js 0.170.0, but their parameters may still change. Run `python tests/selftest.py --quick` after upgrading.

## License

No license has been granted yet. The source is public for review; do not redistribute or use it commercially until a license is added.
