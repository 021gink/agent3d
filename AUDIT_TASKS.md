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

Expected on this commit (Amazon Linux 2023, 2 vCPU, Python 3.11.17, Blender 4.2.23, no torch):

| run | cases | passed | failed | skipped | time |
|---|---|---|---|---|---|
| `--quick --core-only` | 107 | **64** | **0** | **43** | ~1.5 min |
| `--quick` | 107 | **106** | **0** | **1** (`relief`: torch) | ~2.5 min |

Both runs end with `PASS determinism ...` and one `PASS repo:<check>` line per repository check. The
62 / 45 recorded for cp01 came from a venv built before `lxml` and `pycollada` were added to
`requirements.txt`; a venv made by `setup.sh` runs `inspect_3mf` and `inspect_dae`. Anything that needs
Blender, three-live, tripo-cli, forma, OSMesa, web or torch is skipped by design when it is missing
(`NEEDS` in `tests/selftest.py`). A failure here is a regression; do not proceed until it is green.

Independent re-check of cp02 (WSL2 Ubuntu 24.04, `git clone` of `159d605` into the Linux filesystem, venv
without `lxml` / `pycollada`): `tests/repo_checks.py` **PASS, PASS**; core-only **62 passed, 0 failed,
45 skipped** (62/45 rather than 64/43 only because those two modules are absent). Copying the same
`repo_checks.py` onto `8a1edd7` reports all 5 pipeline sites and `nproc: command not found` in both
launchers, so the new checks are red on the old commit as required.

Run the suite from an **LF checkout**. A Windows working tree mounted at `/mnt/d` is CRLF, and
`repo:launcher_cpu_count` then fails with `set: pipefail: invalid option name` - a false alarm, not a
regression. Clone into `/tmp` (or a WSL home directory) before verifying.

Rules for the next checkpoint:

- Every fix needs a `tests/selftest.py` case that fails on the previous commit. New cases go in `NEEDS`
  when they need an optional dependency. A fix that no tool call can observe (shell scripts, launchers,
  examples, docs) gets a check in `tests/repo_checks.py` instead; the selftest runs those after the cases
  and a failed check fails the suite.
- After editing `bin/a3d`, `bin/a3d-mcp` or `integrations/install.sh`, run `git diff --summary`: some
  editors and every `zipfile.extractall` rewrite files without the executable bit (it happened during
  cp02 and was caught by that command). `tests/selftest.py` now refuses to start when `bin/a3d` is not
  executable and says so.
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

## Fixed in cp02 - setup / bin portability

| id | fix | where | verified by |
|---|---|---|---|
| B4 | `ldconfig -p` and `ldd` output is captured once and matched in-process instead of being piped into `grep -q`; a note is printed when `ldconfig` is absent or prints nothing; the Chromium warning lists what is still missing after the install attempt, not what was missing before it | `setup.sh` (step 1 and `--with-web`) | `repo:shell_pipelines`; a real `setup.sh --with-web` run; the edited probe block run against a 300k-line fake listing |
| B4b | `find ... \| head -1` replaced by `find ... -print -quit` (same hazard, found by the new check: under `set -e` a `find` killed by SIGPIPE fails the assignment and aborts the script without a message) | `setup.sh` (forma unpack) | `repo:shell_pipelines`; forced forma re-install, identical binary hash |
| B18 | CPU count falls back from `nproc` to `sysctl -n hw.ncpu` to `1`; an inherited empty value is replaced too | `bin/a3d`, `bin/a3d-mcp` | `repo:launcher_cpu_count` |

Measured before the fix, because two of the original descriptions were off:

- B4 is deterministic, not a race, once the listing is longer than the pipe buffer: with `libGL` on the
  first of 300 001 lines the old line 51 reported `libGL` missing five times out of five.
- B18 did **not** abort. A failed command substitution inside `export VAR="$(...)"` does not trip
  `set -e`, so on a machine without `nproc` both launchers kept working, printed
  `nproc: command not found` on stderr at every call and exported `OMP_NUM_THREADS` as an empty string.
  The check asserts the exported value through a stand-in interpreter (`A3D_PYTHON`), not an exit code.

## Checkpoints seen so far

- `agent3d-ckpt-20261211-111330-cp01-baseline.zip`,
  sha256 `8f54ceaf76906362ff1299438ac69ead9780798aa4466abe6e4d0252c162173f`: a pristine clone of
  `25c7c45` taken *before* any cp02 work. It contains **no code change**. Unpacking it and running
  `git status` shows three modified entries - `bin/a3d`, `bin/a3d-mcp`, `integrations/install.sh` - and
  `git diff` is mode-only (`100755 -> 100644`), because zip drops the executable bit. Do not re-apply that
  archive on top of the repository; start from `25c7c45` and re-`chmod +x bin/a3d bin/a3d-mcp` if needed.
- `agent3d-ckpt-20261211-120530-cp00-pristine.zip`, sha256 `0306441e...`: pristine clone of `8a1edd7`,
  reference only, not applied.
- `agent3d-ckpt-20261211-122744-cp02-setup-bin.zip`, sha256 `b1bd0e76...`: commit `159d605`, the cp02 work
  described below. Applied upstream on 2026-12-11. Unpacking it with `Expand-Archive` / `python -m zipfile`
  again drops the executable bit on the three scripts; `git diff --summary` shows mode-only changes, and
  `git checkout -- bin integrations` restores them. Use `unzip` (Info-ZIP) to keep the bits.

## Remaining work

Order: cp03 -> cp04 -> cp05 (new findings) -> the cp01 follow-ups T1-T5. Each group is a separate commit.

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

### cp05 - found during the cp00 read-through, triaged but not fixed

Each item below was re-checked against `159d605` before it was written down; the file and line are where
the problem is. Fixable ones need the usual case/`repo_checks` entry.

- **N1** `tests/selftest.py:54` `NEEDS["turntable_mp4"] = ("osmesa",)`, but the case writes an MP4 and
  therefore also needs `ffmpeg`. On a host with OSMesa and no ffmpeg the case FAILs instead of SKIPping.
  Add `"ffmpeg"` to the tuple and prove the skip.
- **N2** `README.md:111` shows the success envelope as `{ok, tool, outputs, stats, warnings, details}`, but
  `agent3d/core.py:385` always emits `level` and `elapsed_s`, and a successful call carries no `details`.
  Fix the example, or add `details` to the contract on purpose - not by accident.
- **N3** `agent3d/mcp_server.py` lists `qa.check` in `READ_ONLY_TOOLS`, although `qa.check` has an optional
  `report` output - exactly the reason T5 kept `live.validate` out. Decide both the same way.
- **N15** `agent3d/cli.py:126` filters on `--category` without validating the value; `--level` is checked
  against `LEVELS` a few lines earlier. `a3d list --category nosuch` returns `ok: true` and an empty list.
  Validate and raise `BAD_ARGS`, like `--level`.
- **N5** `agent3d/web.py:189` copies the whole `draco/gltf/` directory into `web.package`, including
  `draco_encoder.js` (954 KB) which the viewer never loads. Copy the three decoder files instead
  (`draco_decoder.js`, `draco_decoder.wasm`, `draco_wasm_wrapper.js`). This changes package bytes.
- **N4** `examples/geneva/web/model/geneva.glb` (279 308 bytes) does not match
  `examples/geneva/build/geneva.glb` (384 828 bytes), and no documented step refreshes the first one.
  Either regenerate it in `export_web.py` or say in the example README which file is authoritative.

Report-only (a decision, not a bug to fix quietly):

- **N6** `img.triposr` and `ext.image_to_3d` name their timeout `timeout`; every other tool uses
  `timeout_s`. Renaming changes the public schema.
- **N7** `setup.sh` picks the forma asset from `uname -m` alone, so an x86_64 Mac requests
  `forma-linux-x86_64-musl.tar.gz`; the download fails and the script prints the workaround. Cosmetic
  unless macOS matters.
- **N8** `examples/deepseek/web/main.js` `?free` mode rewrites the camera every frame, so OrbitControls has
  no effect there.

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
