# Changelog

Changes that alter output bytes, results or the agent-facing interface.

## Unreleased

### Output changes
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
