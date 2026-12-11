# Changelog

Changes that alter output bytes, results or the agent-facing interface. Internal fixes are in `AUDIT_TASKS.md`.

## Unreleased

### Output changes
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
- `a3d list --category <name>` rejects an unknown category with `BAD_ARGS` (exit 2) and lists the valid ones,
  instead of returning an empty tool list. (N15)
- MCP: `qa_check` is no longer annotated `readOnlyHint` (it can write a `--report` file). A tool with any file
  output parameter is never advertised as read-only. (N3)

### Docs
- README envelope example matches the real result (`level`, `elapsed_s`; `details` only inside `error`). (N2)
- `references/pipeline.md` lists every registered tool; README gains the `ext.*` group; SKILL.md states the
  `ship.check --preset web` budget (300k triangles). (B21b)
