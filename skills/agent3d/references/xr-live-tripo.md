# XR traits, three-live, Tripo and shipping

## XR traits (`xr.traits`)

Traits use google/three-live's `userData.xr` vocabulary; in a GLB they live in `nodes[i].extras.xr`, which three-live's
runtimes (Filament / Jetpack XR, RealityKit, WebXR) read. `xr.traits` patches only the JSON chunk, so skins, animations
and extensions survive untouched.

Selectors: a node name (all nodes with that name), `#<index>`, or `*` (every mesh node). A `null` value deletes a key.

| Want | Trait |
|---|---|
| pick up / move | `"grab": "1-hand"` or `"2-hand"` (or `true`) |
| pinch to scale | `"scale": {"min": 0.5, "max": 3}` |
| always face the user | `"billboard": true` |
| stick to a surface | `"anchor": "floor"` / `"wall"` / `"table"` |
| show measurements | `"dimensions": true` |
| exploded view | `"explode": {"direction": [0, 1, 0], "distance": 0.1}` |
| physics | `"rigidBody": {"body": "dynamic", "mass": 1}` |

Unknown keys are rejected with a did-you-mean (`rigidbody` -> `rigidBody`). Compiled three-live GLBs also carry legacy
runtime keys such as `grabbable`; `xr.check` accepts those.

## XR readiness (`xr.check`, `xr.usdz`)

Presets: `mobile-ar` (100k tris, 2048 px), `headset` (150k, 2048 px), `desktop-xr` (500k, 4096 px). Checks: structure,
largest extent within the preset range (an oversized asset gets a unit guess, e.g. `post.normalize --input_units cm`),
floor contact (warning), budgets, no external files, loadable required extensions, unknown trait keys (warning).
`xr.usdz` runs the same check before converting; `--force` turns errors into warnings.

## three-live (`live.*`)

Scene scripts are plain Three.js with a pre-defined `scene` and `THREE` (including `THREE.Mechanical` generators).

- `live.validate` - TL1xx compile, TL2xx `userData.xr` schema, TL3xx/4xx lighting and spatial, TL6xx XR/a11y.
  `--fail_on warning` for strict pipelines.
- `live.compile` - `.js/.html` -> `.glb/.usdz` (validates first for line/column errors), `.glb` -> `.usdz`.
- `live.render` - `quad` sheet with `--grid`/`--annotations`, `.gif` turntable, `--reference img.png` for overlay/diff
  panels and silhouette IoU (unreliable on line art: look at the OVERLAY panel).
- `live.sim` - 60 Hz deterministic run with timed actions; `--expect_events '["select:lid"]'` fails when an event does
  not fire. Running it on a GLB proves that traits written by `xr.traits` are seen (`xrTrait:grab:<node>`).

## Tripo (`tripo.*`)

1. `tripo.plan` - free, no key needed: model, payload, chain steps, deliverables, `generation_credits_estimate`.
2. `tripo.generate --out dir/ --max_credits N` - refuses above the estimate, submits, writes `dir/tripo_task.json`
   **before** waiting, then watches, downloads and checks the GLB. `--wait false` returns right after journaling.
3. Interrupted or timed out: `tripo.task --out dir/ --wait true --download true` resumes the same task.
4. `tripo.generate` refuses any `--out` that already has a journal: retries can never pay twice.

Errors: no key -> `DEPENDENCY_MISSING`; HTTP 402 -> `RESOURCE_LIMIT`; failed task (refunded) -> `PROCESSING_FAILED`;
unknown task id -> `BAD_ARGS`. `TRIPO_API_BASE_URL` must be a host without `/v3`.

## Shipping (`ship.*`)

`ship.check --preset web|mobile|xr [--require_traits true] [--fail true]` gives one verdict. `ship.bundle` copies files
flat into an empty directory (or replaces a previous bundle), gates every GLB, and writes `manifest.json` last
(schema `agent3d.bundle/1`, bytes + SHA-256 per file). `ship.verify` reports missing, changed and extra files.
