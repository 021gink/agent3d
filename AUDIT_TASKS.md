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

Expected after the T1-T5 commit (113 cases; Amazon Linux 2023, 2 vCPU, Python 3.11, no torch). The last
row was measured **without Blender** (not installed in that sandbox); with Blender 4.2 the 8 Blender
skips run as well, which leaves only `relief` skipped, as on cp01.

| run | cases | passed | failed | skipped |
|---|---|---|---|---|
| `--quick --core-only` | 113 | **69** | **0** | **44** |
| `--quick`, no Blender | 113 | **104** | **0** | **9** (7 Blender, `qa_baked` / `web_render` via `look_blender`, `relief`: torch) |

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

Independent re-check of `5bb2ffb` (WSL2 Ubuntu 24.04, `git clone` of the checkpoint zip into the Linux
filesystem, same venv without `lxml` / `pycollada`): all **11** `repo:*` checks PASS and core-only is
**67 passed, 0 failed, 46 skipped** (67/46 instead of 69/44 only because `inspect_3mf` and `inspect_dae`
skip without those two modules). The `foreign-wip-142113.patch` that came with the same checkpoint is
already contained in this commit: `git apply --reverse --check` succeeds on it, so it must not be applied
again.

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
  `CHANGELOG.md` and a note here: downstream assets are hash-checked.
- Keep diffs small and reversible; one checkpoint per group, each committed on its own.

## Fixed in cp01 (verify by re-running the suite)

| id | fix | where | verified by |
|---|---|---|---|
| B1 | `smooth_by_angle` uses `set_sharp_from_angle` (Blender >= 4.1) and keeps already-sharp edges | `agent3d/bpy_scripts/a3d_bpy.py` | `look_blender_flat` (needs Blender) |
| B2 | JSON-spec mesh leaves honour `A3D_WORKSPACE` | `agent3d/shapes.py` (`build_node`) | `csg_mesh_jail`, `csg_mesh_jail_ok` |
| B3a | `.gltf` returns the main file first, sidecars after | `agent3d/meshio.py` (`save`) | `primitive_gltf` |
| B5 | `.3mf` / `.dae` report `DEPENDENCY_MISSING`; `lxml`, `pycollada` added to requirements and doctor | `agent3d/meshio.py`, `requirements.txt`, `agent3d/doctor.py` | `inspect_3mf`, `inspect_dae` (skip without the modules) |
| B6 | `sys.doctor render_check=false` reports unprobed tools as `null`, not missing | `agent3d/doctor.py` | `doctor_unprobed` |
| B11 | `render.studio` checks ffmpeg before path-tracing frames | `agent3d/lookdev.py` | `studio_mp4_no_ffmpeg` (T2) |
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

## Fixed in cp03 - examples and leftovers (`6f40509`)

| id | fix | where | verified by |
|---|---|---|---|
| B7 | `vendor/` never existed: the import map is pinned to `three@0.170.0` on jsDelivr; `capture.mjs` serves those URLs from the local `node_modules/three` so captures stay offline | `examples/deepseek/web/index.html`, `capture.mjs` | `repo:html_importmaps` |
| B8 | `_args*.json` paths are relative to the args file; author-machine paths removed | `examples/deepseek/web/_args*.json`, `capture.mjs` | `repo:machine_paths` |
| B9 | `_run.sh` changes to its own directory, not `/mnt/d/agent3d` | `_run.sh` | `repo:machine_paths` |
| B10 | `LD_LIBRARY_PATH` prefix comes from `A3D_EXTRA_LD_LIBRARY_PATH`; no empty entry (current directory) | `examples/deepseek/experiment.py` | `repo:machine_paths` |
| B13 | `checkpoint.py` packs this repository into `.checkpoints/` (ignored) and keeps file modes | `checkpoint.py`, `.gitignore` | `repo:checkpoint_layout` |
| B20 | unused `wheel2d` recompute and imports removed | `examples/geneva/build.py`, `sweep3d.py` | `repo:unused_imports` |
| B22 | `examples/deepseek/scripts/`, `_probe*/`, `.checkpoints/`, `.cursor/` ignored | `.gitignore` | `repo:gitignore_outputs` |

All five new checks are red on `2e9a7c7`.

## Fixed in cp04 - documentation (`6d6d915`)

| id | fix | where | verified by |
|---|---|---|---|
| B21b | README tool groups gain the `ext.*` row; `references/pipeline.md` lists the 11 tools it missed; `SKILL.md` states the `ship.check` web gate (300k triangles, > 4096 px rejected) | `README.md`, `skills/agent3d/...` | `repo:docs_registry` (registry and ship presets vs the docs) |

## Fixed in cp05 - read-through findings (`2da3591`)

| id | fix | where | verified by |
|---|---|---|---|
| N1 | `turntable_mp4` needs `ffmpeg`; a harness rule makes any case writing `.mp4` list it in `NEEDS` | `tests/selftest.py` (`SUFFIX_NEEDS`, `harness_problems`) | harness check (red on the old table); SKIP proven with ffmpeg off `PATH` |
| N2 | README envelope shows `level` and `elapsed_s`; `details` only inside `error` | `README.md` | `repo:docs_envelope` |
| N3 | a tool with a `path_out` / `dir_out` parameter is never `readOnlyHint`; `qa.check` (optional `--report`) is decided like `live.validate` (T5) | `agent3d/mcp_server.py` | `repo:mcp_read_only` |
| N4 | `export_web.py` copies `build/geneva.glb` (authoritative) to `web/model/`; the stale 279 308-byte copy is replaced | `examples/geneva/export_web.py`, `REPORT.md` | `repo:example_assets`; re-running the export reproduces `geneva_data.js`, `verify.js` and the model byte for byte |
| N5 | `web.package` vendors only the three Draco decoder files; offline package 3.2 MB -> 2.3 MB; `stats.vendored_files` counts them | `agent3d/web.py` | `web_package_offline` |
| N15 | `a3d list --category` is validated like `--level` (`BAD_ARGS`, valid names listed) | `agent3d/cli.py` | `list_category`, `list_bad_category` |

## Fixed in the cp01 follow-ups (T1-T5)

| id | fix | where | verified by |
|---|---|---|---|
| T1 (B3b) | `.gltf` / `.obj` sidecars use the same path form as `out` (relative stays relative); the harness resolves relative outputs against the case cwd | `agent3d/meshio.py` (`save`), `tests/selftest.py` (`judge`) | `rel_gltf_sidecars`, `rel_obj_sidecars` (red with the previous `meshio.py`, unchanged since `2e9a7c7`) |
| T2 (B11) | case with ffmpeg removed from `PATH` (`path_without`: a folder of symlinks to every other executable, so bash and python stay reachable when ffmpeg sits in `/usr/bin`); asserts the error names ffmpeg, i.e. it fires before the Blender lookup | `tests/selftest.py` | `studio_mp4_no_ffmpeg` (0.2 s, needs no Blender) |
| T3 (B12) | `CHANGELOG.md` created (output and interface changes of cp01-cp05, T1); README states that `look.apply` writes linear factors on both back ends | `CHANGELOG.md`, `README.md` | review |
| T4 (B5) | `selftest.py --require a,b` fails the run when a listed case does not run (SKIP counts as failure); both CI jobs require `inspect_3mf,inspect_dae`, the integrations job also the ffmpeg cases | `tests/selftest.py`, `.github/workflows/selftest.yml` | `--require nosuch` exits 1; a required SKIP exits 1 |
| T5 | no change needed: N3 turned the annotation into a rule (any file output -> not read-only), so `live.validate` and `qa.check` are covered by `repo:mcp_read_only` | - | `repo:mcp_read_only` |

`--core-only` does **not** skip `inspect_3mf` / `inspect_dae` by itself: `lxml` and `pycollada` are core
requirements (not in `OPTIONAL`), so the cases run whenever `setup.sh` installed them. The earlier note
that they were skipped described a venv built before B5.

## Open (report-only, a decision rather than a bug)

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
