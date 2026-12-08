"""pipe.run: execute a multi-tool recipe in one call (one MCP round-trip for a whole asset pipeline).

steps = [{"id": "geo", "tool": "gen.forma", "args": {...}}, {"tool": "look.apply", "args": {"input": "${geo.outputs.0}", ...}}]

String args may reference earlier results:
  ${<id>.outputs.<n>}   ${<id>.stats.<key>[.<key>...]}   ${prev.outputs.0}   ${workdir}
Relative output paths are resolved inside `workdir`.

`preset="hero_asset"` expands to: look.apply -> qa.check -> render.studio -> render.web -> web.package for `input`.
"""
from __future__ import annotations

import os
import re

from .core import P, ToolError, get_tool, run, tool

REF = re.compile(r"\$\{([^}]+)\}")
PATH_TYPES = ("path_out", "dir_out")


def _lookup(expr, results, workdir):
    if expr == "workdir":
        return workdir
    head, *rest = expr.split(".")
    if head not in results:
        raise ToolError("BAD_ARGS", f"reference ${{{expr}}}: no earlier step with id '{head}'", hint=f"known: {sorted(results)}")
    cur = results[head]
    for k in rest:
        if isinstance(cur, list):
            cur = cur[int(k)]
        elif isinstance(cur, dict) and k in cur:
            cur = cur[k]
        else:
            raise ToolError("BAD_ARGS", f"reference ${{{expr}}}: '{k}' not found")
    return cur


def _subst(v, results, workdir):
    if isinstance(v, str):
        m = REF.fullmatch(v)
        if m:
            return _lookup(m.group(1), results, workdir)
        return REF.sub(lambda mm: str(_lookup(mm.group(1), results, workdir)), v)
    if isinstance(v, list):
        return [_subst(x, results, workdir) for x in v]
    if isinstance(v, dict):
        return {k: _subst(x, results, workdir) for k, x in v.items()}
    return v


def hero_steps(input, palette, rig):
    stem = os.path.splitext(os.path.basename(input))[0]
    return [
        {"id": "look", "tool": "look.apply", "args": {"input": input, "out": f"{stem}_look.glb", "palette": palette, "bevel": 0.006}},
        {"id": "qa", "tool": "qa.check", "args": {"input": "${look.outputs.0}", "report": f"{stem}_qa.json"}},
        {"id": "hero", "tool": "render.studio", "args": {"input": "${look.outputs.0}", "out": f"{stem}_hero.png", "rig": rig,
                                                         "samples": 64}},
        {"id": "web", "tool": "render.web", "args": {"input": "${look.outputs.0}", "out": f"{stem}_web.png", "rig": rig, "views": 4,
                                                     "width": 640, "height": 480}},
        {"id": "site", "tool": "web.package", "args": {"input": "${look.outputs.0}", "out_dir": f"{stem}_viewer", "rig": rig}},
    ]


@tool("pipe.run", level="usable",
      summary="Run a recipe of tool steps in one call with ${id.outputs.0}-style references between steps, or preset=hero_asset "
              "(look.apply -> qa.check -> render.studio -> render.web -> web.package). Stops at the first failure unless continue_on_error.",
      limits=["Steps run sequentially in-process; total time is the sum of the steps.", "pipe.run cannot be nested."],
      params=[P("steps", "json", None, help='[{"id": "a", "tool": "gen.primitive", "args": {...}}, ...]'),
              P("preset", "str", None, choices=["hero_asset"]), P("input", "path_in", None, help="input for the preset"),
              P("palette", "str", "industrial"), P("rig", "str", "studio"),
              P("workdir", "dir_out", None, help="relative output paths resolve here (default: cwd)"),
              P("continue_on_error", "bool", False)])
def pipe_run(steps, preset, input, palette, rig, workdir, continue_on_error):
    if preset:
        if not input:
            raise ToolError("BAD_ARGS", "preset needs input")
        steps = hero_steps(os.path.abspath(input), palette, rig)
    if not isinstance(steps, list) or not steps:
        raise ToolError("BAD_ARGS", "steps must be a non-empty list (or use preset)")
    wd = os.path.abspath(workdir or os.getcwd())
    results, log, outputs, warnings = {}, [], [], []
    prev = None
    for i, st in enumerate(steps):
        if not isinstance(st, dict) or "tool" not in st:
            raise ToolError("BAD_ARGS", f"step {i} must be an object with 'tool'")
        name = st["tool"]
        if name == "pipe.run":
            raise ToolError("BAD_ARGS", "pipe.run cannot be nested")
        sid = st.get("id", f"step{i}")
        if prev is not None:
            results["prev"] = prev
        args = _subst(st.get("args", {}), results, wd)
        t = get_tool(name)
        for p in t.params:
            v = args.get(p.name)
            if p.type in PATH_TYPES and isinstance(v, str) and v and not os.path.isabs(v):
                args[p.name] = os.path.join(wd, v)
        res = run(name, **args)
        results[sid] = res
        prev = res
        log.append({"id": sid, "tool": name, "ok": res["ok"], "elapsed_s": res.get("elapsed_s"),
                    "outputs": res.get("outputs", []), "warnings": res.get("warnings", []),
                    "error": res.get("error"), "stats": res.get("stats")})
        if res["ok"]:
            outputs += res.get("outputs", [])
            warnings += [f"{sid}: {w}" for w in res.get("warnings", [])]
        elif not continue_on_error:
            raise ToolError("PROCESSING_FAILED", f"step '{sid}' ({name}) failed: {res['error']['message']}",
                            hint=res["error"].get("hint", ""), details={"steps": log})
        else:
            warnings.append(f"{sid}: FAILED {res['error']['code']}")
    return {"outputs": outputs, "warnings": warnings,
            "stats": {"steps": log, "ok_steps": sum(s["ok"] for s in log), "total_steps": len(log), "workdir": wd}}
