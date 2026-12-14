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

1. `tripo.plan` - free, no key needed: resolved model, payload, processing steps, deliverables and the CLI's
   `generation_credits_estimate`. That field prices generation only; it is not a complete quote for later chain steps.
2. `tripo.generate --out dir/ --max_credits N` - the limit is enforced before creating a submission reservation. It
   accepts a `total_credits_estimate`, or a generation estimate plus an explicit price for every following step;
   otherwise it refuses the paid submit. It does not guess missing prices. Do not use `--max_credits` as a budget guard
   for an unpriced chain.
3. Before the paid CLI call, the output directory receives an exclusive `.tripo-submit.lock` and a
   `tripo_task.json` with status `submitting`. This prevents two concurrent callers from submitting to the same
   directory. Once the CLI returns, the journal stores the primary task ID, source ID, chain / credit-breakdown task
   IDs, and every local output path (candidate models, `model_file`, preview and task metadata).
4. Interrupted or timed out after a task ID is known: `tripo.task --out dir/ --wait true --download true` resumes the
   journaled task. For chain jobs, `--task_id` may select any ID recorded in `chain_task_ids`.
5. If the submit request may have reached Tripo but no usable response came back, the journal becomes
   `submission_unknown` and the reservation is deliberately retained. Do **not** delete the lock or resubmit; check
   task history first, then resume with the recovered task ID. A stale `submitting` journal is treated the same way.
6. A directory containing a journal is never reused for a new generation. Choose a new `--out` for a new paid job.

Journal schema: `agent3d.tripo-task/1`; it records the canonical output directory, CLI version, task IDs, status, quote,
credit usage and relative artifact paths. Corrupt or mismatched journals are errors, not empty state. Legacy journals are
accepted only when their required task fields are valid.

Errors: no key -> `DEPENDENCY_MISSING`; HTTP 402 -> `RESOURCE_LIMIT`; failed task (refunded) -> `PROCESSING_FAILED`;
unknown task id -> `BAD_ARGS`. `TRIPO_API_BASE_URL` must be a host without `/v3`.

## Shipping (`ship.*`)

`ship.check --preset web|mobile|xr [--require_traits true] [--fail true]` gives one verdict. `ship.bundle` uses the same
gate and also accepts `--require_traits true`; it rejects duplicate input entries and refuses to replace a prior bundle
that fails verification or contains unregistered files. It copies into a unique staging directory, compares each delivered
file byte-for-byte by size and SHA-256, writes `manifest.json` last (schema `agent3d.bundle/1`), and verifies the stage.
The complete directory is then renamed into place; if publication fails, the prior package is restored from its rollback
point. `ship.verify` checks missing, changed, duplicate and extra entries. `sample-release/` is a maintained verified fixture.
