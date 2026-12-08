# agent3d

> **Work in progress.** The CLI contract and tool schemas are not frozen yet; expect breaking changes between commits. Nothing here is production-ready.

A scriptable 3D asset toolkit for agents: geometry generation, procedural CAD, voxel work, post-processing, validation and preview rendering, all behind one JSON-in/JSON-out CLI.

## Requirements

- Linux or WSL2 (preferred). Windows works for the core geometry tools; some render/ML paths are Linux-only.
- Python 3.11 or 3.12
- `ffmpeg` on `PATH` for the video tools
- Optional: Blender (bevel/FBX), a Forma binary (CAD), a CUDA/CPU torch install (ML relief, TripoSR)

## Install

```bash
bash setup.sh
bin/a3d sys.doctor
```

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
```

Every tool takes the same envelope and returns the same envelope:

```json
{"ok": true, "tool": "gen.primitive", "outputs": ["part.glb"], "stats": {}, "warnings": [], "details": {}}
```

Failures return `{"ok": false, "code": "...", "message": "...", "hint": "..."}` with a process exit code. Codes are stable: `BAD_ARGS`, `INPUT_NOT_FOUND`, `INPUT_INVALID`, `DEPENDENCY_MISSING`, `RESOURCE_LIMIT`, `EXTERNAL_UNAVAILABLE`, `INTERNAL`.

## Tool groups

| Group | What it does |
|---|---|
| `gen.*` | primitives, CSG/booleans, extrusions, hard-surface presets (gear/panel/crate/greeble/pipe/bracket), scene assembly, voxel lattices, Forma CAD scripts |
| `post.*` | inspect, repair, watertight, hollow, thicken, decimate, voxel remesh, normalize, convert, point-cloud to mesh, feature checks |
| `render.*` | fixed-view preview sheets and turntables |
| `img.*` | silhouette extrusion, relief, image-to-3D |
| `video.*` | sharp frame extraction, structure-from-motion |
| `sys.*` | environment doctor |

Run `bin/a3d list` for the authoritative set, and `bin/a3d describe <tool>` for parameters, defaults and per-tool limits.

## Design notes

- `.glb` outputs are **meters, +Y up**; `.stl`/`.obj` keep the script's units and CAD's **+Z up** convention.
- Outputs are deterministic: the same arguments produce byte-identical meshes.
- Every tool declares its limits in `describe`; read them before composing a pipeline.
- Single material per mesh, no UVs. Colour and lighting belong to the render/compositing stage.

## Status

Early development. The current focus is the geometry/post/validation core; camera control, materials and animation are explicitly out of scope for the built-in renderer. A separate Blender/MCP pipeline is the intended path for cinematography.

## License

No license has been granted yet. The source is public for review; do not redistribute or use it commercially until a license is added.
