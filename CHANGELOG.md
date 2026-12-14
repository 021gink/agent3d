# Changelog

Changes that alter output bytes, results or the agent-facing interface.

## Unreleased

### Output changes
- GLB JSON-only annotation (`xr.traits`) now preserves unknown chunks and the original BIN payload byte-for-byte.
  GLB readers walk chunk boundaries and reject mismatched container lengths / malformed chunk framing; structural
  checks cover node cycles, transform ranges, sparse accessors, and skin / animation references. Interleaved
  float accessors are exposed as zero-copy views. (12-glb)
- XR visibility is inherited through node hierarchies, so hidden meshes no longer satisfy delivery geometry gates by
  default; `xr.check` and `xr.usdz` accept `include_hidden=true` for deliberate overrides. Duplicate node names remain
  targetable, with indexed warning labels and non-colliding trait-summary keys. Malformed `extras` / `extras.xr` are
  rejected without being coerced or overwritten. KTX2 dimensions come from the container header, quantized POSITION
  bounds are decoded before world transforms, and shared mesh bounds / world matrices are reused. (13-xr)
- three-live GLB / USDZ / PNG / GIF outputs are built in per-call staging directories and only replace an existing
  artifact after validation. USDZ packaging now rejects a non-USD root layer, compression, unaligned file data,
  duplicate entries and CRC failures; render outputs are decoded (including every GIF frame) before publish. Live
  validation and simulation JSON reports use isolated atomic staging as well. (14-live)
- Release bundles now reject repeated input paths / names, duplicate manifest entries, symlinks and unregistered files.
  Each staged copy is checked against the source size and SHA-256, then the complete directory is published by rename;
  an existing verified bundle is retained as a rollback point until the replacement commits. `ship.bundle` now accepts
  `require_traits`, using the same delivery gate as `ship.check`. The bundled `sample-release/` remains valid. (15-shipping)
- Tripo writes an exclusive per-output reservation and a schema-checked `submitting` journal before a paid CLI call.
  Concurrent submits to the same output directory are rejected; ambiguous submit outcomes retain the reservation for
  manual task-history reconciliation rather than risking duplicate charges. Journals validate their output-directory
  binding and task IDs, restore source / chain task IDs plus all candidate and preview files from the 0.11.6 result,
  and reject incomplete `--max_credits` quotes (including unpriced follow-up chain steps). `tripo.task` resumes any
  recorded task ID in the chain. (16-journal)
- GIF turntables (render.turntable, render.studio) use centisecond delays that add up to frames / fps
  (24 frames at 24 fps = 1000 ms, previously 960 ms) and are no longer optimised away into fewer frames.
  render.studio spins the top of each imported hierarchy, so parented models turn instead of repeating one frame.
- render.preview normals mode transforms normals by the inverse transpose (correct under non-uniform scale);
  smooth clay previews no longer fail. render.studio honours transparent=true for any ground.
- Material assignment preserves UVs and instance transforms. Exact names precede globs, role overrides and the
  wildcard. Blender only lists maps baked by this call, with stable indexed part/channel filenames. Draco mesh
  counts come from accessors instead of trying to read compressed attributes as plain geometry.
- The static viewer starts still, renders on demand, retains zoom on resize and exposes keyboard controls.
  Packages require self-contained GLB files and list the complete offline viewer including the Three.js license.
  Snapshot URL handling preserves literal reserved characters.
- QA mirror P90 now uses distances to actual triangles, not nearest sampled points. Degenerate faces count
  against the score (zero allowed by default). Negative expected extents and excessive sample totals are rejected.
- Silhouettes scale to retained contours; relief preserves the image aspect and builds walls directly from
  mask edges. Video frames use actual presentation times relative to the first frame, never duplicated frames.
  Each SfM reconstruction is isolated below its output directory. QA budgets now count mesh instances, tests
  include enclosed pairs and reports expose unique geometry counts as well as optional `fail` / `strict` gates.
- Voxel tools preflight resolution, node count and closed operands, evaluate booleans left to right, serialize
  PicoGK sessions in one process, and keep the old asset on failed topology validation.
- STL triangle soup shares exact vertices; topology operations weld attribute seams on a copy. `volume` now uses
  12 significant digits and `post.inspect` also reports `volume_mm3` for solid meshes (`input_units=m|mm`).
  Flattened PLYs include all transformed instances. Normalization supports negative input axes including `-x`.
- Scene overlap examples stop at 200 pairs; `stats.aabb_overlap_count` reports the complete count.
  Placement uses cached bounds where exact, and preserves the seeded sampling order.
- Generated PBR factors use linear RGB, with unmodified `#rrggbbaa` alpha in both back ends. The trimesh
  fallback no longer invents opacity from transmission. Near-antiparallel pipes and exact decimal grid sizes
  can change geometry. Invalid contours are rejected. Forma paths retain the caller's relative/absolute form.
- Studio sky renders retain `NISHITA` where available and select `MULTIPLE_SCATTERING` on newer Blender builds.
- `look.apply` (trimesh back end): `#rrggbb` palette colours are converted from sRGB to linear before they are
  written as `baseColorFactor`, as the Blender back end always did. Both back ends now write the same linear
  factors, so the same palette looks the same in every viewer. GLBs made by the trimesh back end before this change
  were too light/washed out and have different bytes. (B12)
- `web.package --offline true` vendors only the Draco decoder (`draco_decoder.js`, `draco_decoder.wasm`,
  `draco_wasm_wrapper.js`); the unused 954 KB `draco_encoder.js` is gone. `stats.vendored_files` now counts the
  decoder files too. (N5)
- `.gltf` / `.obj` outputs list their sidecars (`*_buffer_N.bin`, `.mtl`, textures) in the same path form as the
  `out` you passed: a relative `out` gives relative sidecar paths instead of absolute ones. (T1)

### Interface changes
- `xr.check` and `xr.usdz` accept optional `include_hidden` (default `false`) to deliberately include hidden scene
  meshes in readiness geometry, bounds and budgets. (13-xr)
- `ship.bundle` accepts optional `require_traits` (default `false`), matching `ship.check`; when enabled, every GLB in
  the bundle must carry at least one node `extras.xr` trait. (15-shipping)
- `tripo.generate --max_credits` now refuses incomplete generation / chain quotes. `tripo_task.json` uses the
  `agent3d.tripo-task/1` journal schema and records all primary / source / chain task IDs and local artifacts;
  same-directory submits are exclusively reserved before calling the paid CLI. (16-journal)
- `pipe.run` preflights all steps, reports `failed_steps` and resolves file recipes against their directory, with
  workdir inputs taking priority. `sys.doctor --fast` distinguishes discovered modules from tested back ends.
- `a3d schema --json` exposes MCP input schemas. CLI, MCP and Python now reject invalid container, numeric,
  boolean and path values instead of truncating or using defaults. Paths and JSON files expand `~`.
- `a3d list --category <name>` rejects an unknown category with `BAD_ARGS` (exit 2) and lists the valid ones,
  instead of returning an empty tool list. (N15)
- MCP: `qa_check` is no longer annotated `readOnlyHint` (it can write a `--report` file). A tool with any file
  output parameter is never advertised as read-only. (N3)

### Docs
- README envelope example matches the real result (`level`, `elapsed_s`; `details` only inside `error`). (N2)
- `references/pipeline.md` lists every registered tool; README gains the `ext.*` group; SKILL.md states the
  `ship.check --preset web` budget (300k triangles). (B21b)
