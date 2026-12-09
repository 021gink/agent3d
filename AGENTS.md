# AGENTS.md - agent3d

Instructions for coding agents (Codex, Cursor, Copilot, Windsurf, Antigravity, Gemini CLI, Claude Code) working with or on this repo.

## Using the toolkit

The full workflow lives in [skills/agent3d/SKILL.md](skills/agent3d/SKILL.md); read it before generating assets. Summary:

1. `bin/a3d sys.doctor` - check which back ends are ready.
2. Shape with `gen.forma` (name parts, `scene=true`) -> `qa.check` -> `look.apply --palette ...` -> `render.web` -> `render.studio` -> `web.package`.
3. Always inspect the PNG outputs before reporting success. Read every `warnings` entry.

MCP: `bin/a3d-mcp` (stdio). Tool names use `_` instead of `.` (`look_apply`). Set `A3D_MCP_GROUPS=gen,look,render,qa,web,pipe`
to expose fewer tools.

## Developing the toolkit

- Python 3.11, venv at `~/.cache/agent3d/venv` (created by `setup.sh`). Run tools through `bin/a3d`, never `python -m` directly in docs.
- Contract (do not break): one JSON document on stdout, logs on stderr, stable error codes in `core.EXIT_CODES`, outputs must exist.
- New tool = `@tool(...)` in a module imported by `core._load_all`, a `TOOL_NEEDS` entry in `doctor.py`, and a case in `tests/selftest.py`
  (the selftest fails on uncovered tools).
- Blender-side code lives in `agent3d/bpy_scripts/a3d_bpy.py` and receives fully resolved data (materials, rigs) as JSON; it must not import `agent3d`.
- Look-dev vocabulary (materials, palettes, rigs) lives in `agent3d/looks.py` and is shared by Blender and three.js. Add names there, not in the renderers.
- three.js assets: `agent3d/web_assets/` (viewer.js targets three r170; keep the `window.__a3d` API stable - render.web depends on it).
- Verify: `~/.cache/agent3d/venv/bin/python tests/selftest.py --quick`. Add `--core-only` to skip every case that needs an
  optional dependency (forma, Blender, torch, OSMesa, FAL_KEY); those cases report SKIP, not FAIL.
