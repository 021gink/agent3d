# agent3d tool map

`bin/a3d describe <tool>` is authoritative (params, defaults, limits). Timings measured on a 2 vCPU sandbox.

| Stage | Tool | Use for | Typical time |
|---|---|---|---|
| setup | `sys.doctor` | what is installed (modules, GL, ffmpeg, Blender, weights, API keys by presence) | 1-5 s |
| shape | `gen.forma_spec` | Forma-Pipe language reference / topic page / GBNF grammar; read before `gen.forma` | instant |
| shape | `gen.forma` | mechanical / hard-surface CAD, exact booleans, bevels, threads, gears, STEP | ms - s |
| shape | `gen.hardsurface` | presets: gear, pipe, panel, crate, bracket, greeble | < 1 s |
| shape | `gen.primitive`, `gen.csg`, `gen.extrude` | quick parts and boolean trees | < 1 s |
| shape | `gen.scene` | layout: arrays, scatter, named nodes, ground | < 2 s |
| shape | `gen.voxel` | organic / lattice / infill (PicoGK) | s - min |
| shape | `img.silhouette`, `img.relief`, `img.triposr` | from images | s - min |
| shape | `ext.image_to_3d` | hosted image -> textured GLB (TRELLIS on fal.ai, needs `FAL_KEY`) | 1-3 min |
| shape | `video.frames`, `video.sfm` | sharp frames from a video; camera poses + sparse point cloud (COLMAP) | s - min |
| fix | `post.repair`, `post.watertight`, `post.decimate`, `post.normalize`, `post.bevel` | mesh hygiene | s |
| fix | `post.pc2mesh` | point cloud -> surface (screened Poisson / ball pivoting) | s |
| fix | `post.voxel_remesh`, `post.hollow`, `post.thicken` | PicoGK: clean watertight remesh, hollow to a wall (+ gyroid infill), open surface -> printable solid | s - min |
| check | `post.inspect`, `post.features` | stats, CAD features (bores, planes) | < 1 s |
| check | `qa.check` | physics + readiness gate (floating, contact, penetration, stability, symmetry, size, budget) | 1-10 s |
| look | `look.library` | materials / palettes / rigs vocabulary | instant |
| look | `look.apply` | PBR materials, wear, UVs, bake -> GLB | 5-90 s |
| render | `render.preview` | OSMesa contact sheet, clay / normals | < 1 s |
| render | `render.turntable` | OSMesa 360-degree turntable (.mp4 via ffmpeg, or .gif) | 1-5 s |
| render | `render.web` | three.js r170 in headless Chromium + engine stats | 3-10 s |
| render | `render.studio` | Cycles hero still / turntable | 10 s - min |
| ship | `web.package` | static three.js viewer folder | < 1 s |
| ship | `post.convert` | FBX / USD / OBJ / STL / blend | s |
| shape | `tripo.plan` / `tripo.generate` / `tripo.task` | cloud text/image -> 3D (credits; plan is free), resume by journal | plan < 1 s, generate 1-5 min |
| shape | `tripo.balance` | Tripo credit balance (available / frozen) before a paid run | ~1 s |
| xr | `xr.traits` | grab / anchor / billboard / explode / lod ... into `extras.xr` (JSON chunk only) | < 1 s |
| check | `xr.check` | XR readiness: scale + unit guess, visible geometry, KTX2 dimensions, budgets, self-contained, trait keys (`include_hidden=true` opts into hidden meshes) | < 1 s |
| check | `live.validate` | three-live TLxxx diagnostics for Three.js scene scripts | ~1 s |
| render | `live.render` | three-live quad sheet / GIF turntable / reference diff (decoded before publish) | 1-5 s |
| check | `live.sim` | deterministic interaction run, `expect_events` assertions | ~1 s |
| ship | `live.compile`, `xr.usdz` | scene script -> GLB/USDZ; GLB -> USDZ (gated) | ~1 s |
| ship | `ship.check` | single delivery verdict for web / mobile / xr | < 1 s |
| ship | `ship.bundle`, `ship.verify` | staged release folder + byte-verified `manifest.json`, atomic replacement / rollback | < 1 s |
| escape | `blender.script` | any bpy code headless | - |
| orchestrate | `pipe.run` | multi-step recipes, `preset=hero_asset` | sum of steps |

`xr.check` and the readiness gate in `xr.usdz` exclude hidden nodes and their descendants from geometry, scale and
triangle budgets by default. Set `include_hidden=true` only when those meshes are deliberately part of the delivery
scope. `xr.traits` selector `*` also skips hidden mesh nodes; an explicit name or `#<index>` can still target one.

`pipe.run` can gate a recipe on XR or delivery: put `{"tool": "xr.check", "args": {"input": "...", "fail": true}}` or
`{"tool": "ship.check", "args": {"input": "...", "preset": "xr", "fail": true}}` before the export step.
`ship.bundle` uses the same gate for every staged GLB and accepts `require_traits=true` to require `extras.xr`; repeated
entries, unregistered files in an existing bundle and copied-byte hash mismatches are rejected. A replacement is staged
and verified as a whole before directory rename; if publish fails, the previous bundle is restored.

## Render quality knobs (render.studio)

- `samples`: 32 draft, 96 default, 256+ for glass / dark scenes. OIDN denoise is always on.
- `width/height`: 960x720 for review, 1920x1440 for delivery.
- `lens`: 35 (wide, dramatic), 50 (neutral), 70-85 (product, minimal distortion).
- `az/el`: hero angle is around az 30-45, el 10-20. Low el (5-10) makes objects look larger and heroic.
- `ground`: `sweep` (seamless studio), `floor` (reflective dark), `shadow_catcher` (+ `transparent=true` for compositing), `none`.
- `light_gain`: global exposure trim when `stats.image` reports clipping or darkness.

## three.js integration (render.web, web.package)

- Same rig names as Blender: the `web` block of each rig drives background, IBL intensity and exposure.
- Viewer: RoomEnvironment PMREM IBL, AgX tone mapping, PCF soft shadows, orbit controls, Draco + Meshopt decoders.
- `stats.three` is what a real engine sees: if `meshes_without_uv > 0` or `textures == 0` after look.apply, baking failed.
- Packaged viewer is plain static files; serve with any HTTP server. `offline=false` uses the jsDelivr CDN for three.

`live.compile` validates staged GLB structure or USDZ root / storage / 64-byte alignment / CRC before replacing an
existing artifact. Render outputs and JSON reports use per-call staging paths, so concurrent calls do not share temporary
filenames or expose partially written files.


## Tripo paid-task safety

`tripo.generate` creates an exclusive reservation and a `submitting` journal in the target output directory before the
paid CLI call. Same-directory concurrent submissions are rejected. A `tripo_task.json` is never treated as empty if
its JSON, schema, task IDs or recorded output directory are corrupt or mismatched. After a successful CLI response, the
journal stores all task IDs reported by the result / chain / credit breakdown and every candidate / preview / metadata
file. `tripo.task` can resume the primary or another journaled chain task ID.

`--max_credits` is a hard pre-submit guard, not a best-effort warning: it requires a total quote or a generation quote
plus explicit prices for all subsequent chain steps. The CLI's `generation_credits_estimate` alone does not price a
chain. When a submit may have reached Tripo but the response is lost, the journal is marked `submission_unknown` and
the reservation is retained; inspect task history before manually recovering the task ID. Never remove that lock and
retry blindly. Use a fresh output directory for a new paid task.
