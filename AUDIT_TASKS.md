# Audit status and remaining work

Baseline: `a1f624b` (v0.4.0, 51 tools). Checkpoint 1 (`cp01`) is applied on top of it in the commit that
introduced this file. The working notes behind the findings are not in the repository; this file is the
hand-off: what is done, how it was verified, and exactly what is left.

## How to verify before and after a change

```bash
bash setup.sh --with-live --with-tripo --with-blender --with-web   # ~2 min, ~4 GB in ~/.cache
~/.cache/agent3d/venv/bin/python tests/selftest.py --quick --core-only --out /tmp/a3d_runs/core
~/.cache/agent3d/venv/bin/python tests/selftest.py --quick --out /tmp/a3d_runs/full
```

Expected on this commit, core-only, no Blender / web / tripo key: **62 passed, 0 failed, 45 skipped**.
Anything that needs `lxml`, `pycollada`, Blender, three-live or a Tripo key is skipped by design
(`NEEDS` in `tests/selftest.py`). A failure here is a regression; do not proceed until it is green.

Rules for the next checkpoint:

- Every fix needs a `tests/selftest.py` case that fails on the previous commit. New cases go in `NEEDS`
  when they need an optional dependency.
- Do not change bytes of existing outputs (colour, geometry, JSON schema) without a line in
  `PROGRESS.md` and a note here: downstream assets are hash-checked.
- Keep diffs small and reversible; one checkpoint per group, each committed on its own.

## Fixed in cp01 (verify by re-running the suite)

| id | fix | where | verified by |
|---|---|---|---|
| B1 | `smooth_by_angle` uses `set_sharp_from_angle` (Blender >= 4.1) and keeps already-sharp edges | `agent3d/bpy_scripts/a3d_bpy.py` | `look_blender_flat` (needs Blender) |
| B2 | JSON-spec mesh leaves honour `A3D_WORKSPACE` | `agent3d/shapes.py` (`build_node`) | `csg_mesh_jail`, `csg_mesh_jail_ok` |
| B3a | `.gltf` returns the main file first, sidecars after | `agent3d/meshio.py` (`save`) | `primitive_gltf` |
| B5 | `.3mf` / `.dae` report `DEPENDENCY_MISSING`; `lxml`, `pycollada` added to requirements and doctor | `agent3d/meshio.py`, `requirements.txt`, `agent3d/doctor.py` | `inspect_3mf`, `inspect_dae` (skip without the modules) |
| B6 | `sys.doctor render_check=false` reports unprobed tools as `null`, not missing | `agent3d/doctor.py` | `doctor_unprobed` |
| B11 | `render.studio` checks ffmpeg before path-tracing frames | `agent3d/lookdev.py` | manual (no case yet, see T5) |
| B12 | trimesh backend converts sRGB hex to linear like the Blender backend | `agent3d/lookdev.py` (`_hex_linear`) | `look_trimesh_linear`, `look_blender_flat` |
| B14 | dead `glbio.with_root_scale` removed, docstring corrected | `agent3d/glbio.py` | import + suite |
| B15 | integration modules imported directly, no file-existence scaffold | `agent3d/core.py` (`_load_all`) | suite |
| B16 | `ship` reuses `core.sha256_file` | `agent3d/ship.py` | `ship_bundle`, `ship_verify` |
| B17 | `cmd` bound before the generic handler; `details` present | `agent3d/cli.py` | manual |
| B19 | `post.features` marked read-only in MCP | `agent3d/mcp_server.py` | manual |
| B21a | `post.watertight` memory limit text, `live.CLI_REQUIRES`, `a3d_bpy` stage docstring | several | suite |
| B23 | `edges_info` uses 1-D int64 keys (same results, faster) | `agent3d/meshio.py` | suite (`inspect`, `qa.check`) |
| B24 | selftest runs CLI children with `cwd=<out>`, absolute `--out`; `.tripo/` ignored | `tests/selftest.py`, `.gitignore` | suite (no `.tripo/` in the tree afterwards) |

Note: B12 changes the colour bytes of `look.apply` output on the trimesh backend. This is intended
(both backends now agree) but is a visible change for anything that cached old assets.

## Checkpoints seen so far

- `agent3d-ckpt-20261211-111330-cp01-baseline.zip`,
  sha256 `8f54ceaf76906362ff1299438ac69ead9780798aa4466abe6e4d0252c162173f`: a pristine clone of
  `25c7c45` taken *before* any cp02 work. It contains **no code change**. Unpacking it and running
  `git status` shows three modified entries - `bin/a3d`, `bin/a3d-mcp`, `integrations/install.sh` - and
  `git diff` is mode-only (`100755 -> 100644`), because zip drops the executable bit. Do not re-apply that
  archive on top of the repository; start from `25c7c45` and re-`chmod +x bin/a3d bin/a3d-mcp` if needed.

## Remaining work

### cp02 - setup / bin portability

- **B4** `setup.sh` line 51 (`ldconfig -p 2>/dev/null | grep -qE ...`), lines 219 and 227
  (`ldd "$HS" 2>/dev/null | grep -q "not found"`), line 220 (`ldd "$HS" | awk ...`), all under
  `set -euo pipefail` on line 13. When the producer's output exceeds the pipe buffer, `grep -q` exits early,
  SIGPIPE kills the producer and the pipeline is reported as a missing library (line 51) or the warning
  branch is skipped (219/227). Capture the listing into a variable first
  (`LIBS_ALL="$(ldconfig -p 2>/dev/null || true)"`, then match with `[[ $LIBS_ALL == *"$lib.so"* ]]`), and do
  the same for `ldd`. Add a note in the setup output when the fallback path is used.
- **B18** `bin/a3d` and `bin/a3d-mcp`, both line 16:
  `export OMP_NUM_THREADS="${OMP_NUM_THREADS:-$(nproc)}"`. `nproc` does not exist on macOS, and `set -e`
  makes the script abort there. Use `$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 1)`.

### cp03 - examples and leftovers

- **B7** `examples/deepseek/web/index.html` imports `./vendor/three.module.js` and
  `./vendor/OrbitControls.js`; `vendor/` is not in the repository. Either add the two files (about 1.3 MB)
  or switch the import map to a pinned CDN URL and say so in the example README.
- **B8** `examples/deepseek/web/_args*.json` contain absolute paths from the author's machine
  (`/home/bob/...`, `/mnt/f/...`). Rewrite them as paths relative to the example directory or as
  placeholders filled by the runner.
- **B9** `_run.sh` hard-codes `cd /mnt/d/agent3d` and is cited by `examples/geneva/REPORT.md`. Derive the
  directory from the script location (`cd "$(dirname "$0")"`).
- **B10** `examples/deepseek/experiment.py` sets `LD_LIBRARY_PATH=/tmp/_deb/root/...:` (machine specific,
  trailing colon adds the current directory). Take it from an environment variable and document it.
- **B13** `checkpoint.py` computes `PROJECT = dirname(HERE)`, so running it at the repository root writes
  `<parent>/public/agent3d-checkpoints`; `INCLUDE` packs `agent3d/`, `PROGRESS.md`, `checkpoint.py`.
  Decide: either remove the file from the published tree, or point `OUT_DIR` at `.checkpoints/` inside the
  repo (and ignore that directory). Do not leave it half-working.
- **B20** `examples/geneva/build.py` recomputes an unused `wheel = G.wheel2d(0.0)` per call;
  `examples/geneva/sweep3d.py` has unused imports. Remove.
- **B22** `.gitignore`: `examples/deepseek/scripts/` (default output of that example's `build.py`) is not
  ignored.

### cp04 - documentation

- **B21b** `README.md` tool-group table has no `ext.*` row; `skills/agent3d/references/pipeline.md` says
  "every tool" but misses 11; `SKILL.md` web triangle budget (500k) disagrees with `ship.check` (300k).
  Add a small script that compares the registry with the docs and fails on drift.

### Follow-ups created by cp01

- **T1 (B3b)** `meshio.save` still mixes the path as given for the main file with absolute sidecar paths.
  Pick one form (relative to the caller's path) and add a case.
- **T2 (B11)** No test covers "ffmpeg missing": the check exists but nothing proves it fires before
  rendering. Add a case that hides ffmpeg from `PATH`.
- **T3 (B12)** Add a changelog line for the colour change, and state in `README.md` that `look.apply`
  writes linear factors on both back ends.
- **T4 (B5)** `inspect_3mf` / `inspect_dae` are skipped in `--core-only` because they need `lxml` /
  `pycollada`; CI must install `requirements.txt` fully, otherwise the new dependency path is never tested.
- **T5** `live.validate` was left out of `READ_ONLY_TOOLS` on purpose (it has an optional report output).
  If that changes, revisit the annotation.

## Report-only (decided, but not to be "fixed" silently)

These change behaviour or are design choices; discuss before touching:

- `gen.*` colour hex is written as a linear factor without sRGB conversion (`shapes.material`). Fixing it
  changes every existing asset byte.
- `SKILL.md` web budget (500k triangles) vs `ship.check` web gate (300k).
- `qa.check` counts unique-geometry triangles; `xr` / `ship` count per instance.
- `blender.py` still carries an inline Blender script for `post.convert` / `post.bevel`, duplicating
  `a3d_bpy.py` import/export.
- `setup.sh` repeats the torch pins from `requirements-ml.txt`; the userland GL fallback hard-codes
  `x86_64-linux-gnu`.
- `gen_voxel` loads a mesh leaf twice; `lookdev._part_names` loads the whole mesh just for names;
  `qa` pair loop is `O(n^2)` in Python.
- `integrations/install.sh --skills` writes `.cursor/rules/agent3d.mdc` into the repository (untracked, not
  ignored).
- `img.triposr` limits mention "this 4 GB sandbox"; `ext.image_to_3d` summary hard-codes
  "currently NOT configured".
- `snap.mjs` / `shot.mjs` / `capture.mjs` decode URIs after URL normalisation (localhost only).
- `bin/a3d` missing-venv JSON has no `tool` field and does not JSON-escape paths.
