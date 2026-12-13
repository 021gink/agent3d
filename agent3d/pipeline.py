"""pipe.run: execute a multi-tool recipe in one call (one MCP round-trip for a whole asset pipeline).

steps = [{"id": "geo", "tool": "gen.forma", "args": {...}}, {"tool": "look.apply", "args": {"input": "${geo.outputs.0}", ...}}]

String args may reference earlier results:
  ${<id>.outputs.<n>}   ${<id>.stats.<key>[.<key>...]}   ${prev.outputs.0}   ${workdir}
Outputs resolve inside `workdir`. Relative inputs prefer `workdir`, then the recipe's directory (cwd for inline
steps). Step ids must be unique; only earlier results can be referenced.

`preset="hero_asset"` expands to: look.apply -> qa.check -> render.studio -> render.web -> web.package for `input`.
"""
from __future__ import annotations

import os
import re

from .core import P, ToolError, coerce, get_tool, path_value, run, tool

REF = re.compile(r"\$\{([^}]+)\}")
PATH_TYPES = ("path_out", "dir_out")
RESERVED_IDS = {"prev", "workdir"}


def _lookup(expr, results, workdir):
    if expr == "workdir":
        return workdir
    head, *rest = expr.split(".")
    if head not in results:
        raise ToolError("BAD_ARGS", f"reference ${{{expr}}}: no earlier step with id '{head}'", hint=f"known: {sorted(results)}")
    cur = results[head]
    for k in rest:
        if isinstance(cur, list):
            try:
                cur = cur[int(k)]
            except (ValueError, IndexError):
                raise ToolError("BAD_ARGS", f"reference ${{{expr}}}: index '{k}' out of range (list has {len(cur)} items)")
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


def _references(value):
    if isinstance(value, str):
        if '${' in REF.sub('', value):
            raise ToolError('BAD_ARGS', f'malformed reference: {value!r}')
        yield from REF.findall(value)
    elif isinstance(value, (list, dict)):
        for item in (value.values() if isinstance(value, dict) else value):
            yield from _references(item)


def _json_file(v):
    return isinstance(v, str) and (v.startswith('@') or v.lower().endswith('.json'))


def _preflight(steps):
    seen, plan = set(), []
    for i, step in enumerate(steps):
        if not isinstance(step, dict) or not isinstance(step.get('tool'), str) or set(step) - {'id', 'tool', 'args'}:
            raise ToolError('BAD_ARGS', f'step {i}: expected tool, optional id and args')
        sid, name, args = step.get('id', f'step{i}'), step['tool'], step.get('args', {})
        if not isinstance(sid, str) or not re.fullmatch(r'[\w-]+', sid) or sid in RESERVED_IDS or sid in seen:
            raise ToolError('BAD_ARGS', f'step {i}: invalid, duplicate or reserved id {sid!r}')
        try:
            if name == 'pipe.run' or not isinstance(args, dict):
                raise ToolError('BAD_ARGS', 'no nested pipelines; args must be an object')
            t = get_tool(name)
            params = {p.name: p for p in t.params}
            missing = [p.name for p in t.params if p.required and args.get(p.name) is None]
            extra = sorted(set(args) - params.keys())
            if missing or extra:
                raise ToolError('BAD_ARGS', f'missing: {missing}, unknown: {extra}')
            for key, value in args.items():
                refs = list(_references(value))
                for expr in refs:
                    head, *tail = expr.split('.')
                    if expr == 'workdir':
                        continue
                    if head not in seen and not (head == 'prev' and i > 0):
                        raise ToolError('BAD_ARGS', f'unknown, forward or cyclic reference: {expr}')
                    if tail and (tail[0] not in {'outputs', 'stats', 'ok', 'elapsed_s', 'tool', 'level', 'warnings', 'error'}
                                 or not all(tail) or (tail[0] == 'outputs' and len(tail) > 1 and not tail[1].isdigit())):
                        raise ToolError('BAD_ARGS', f'invalid result reference: {expr}')
                p = params[key]
                if p.type in PATH_TYPES + ('path_in', 'dir_in'):
                    if value is not None and (not isinstance(value, str) or not value.strip() or '\0' in value):
                        raise ToolError('BAD_ARGS', f'{key}: expected a path')
                elif not refs and not (p.type == 'json' and _json_file(value)):
                    coerce(p, value)
        except ToolError as exc:
            raise ToolError('BAD_ARGS', f'step {sid!r}: {exc.message}', hint=exc.hint,
                            details={'failed_steps': [sid]}) from exc
        seen.add(sid)
        plan.append((sid, t, args))
    return plan


def _resolve_paths(t, args, wd, base):
    def source(value):
        if not isinstance(value, str) or not value:
            return value
        value = os.path.expanduser(value)
        candidate = path_value(os.path.join(wd, value))
        return candidate if os.path.exists(candidate) else os.path.join(base, value)

    def nested(obj):
        if isinstance(obj, list):
            return [nested(x) for x in obj]
        if isinstance(obj, dict):
            return {k: source(v) if k == 'mesh' or (k == 'path' and obj.get('kind') == 'file') else nested(v)
                    for k, v in obj.items()}
        return obj

    for p in t.params:
        v = args.get(p.name)
        if v is None:
            continue
        if p.type in PATH_TYPES and isinstance(v, str) and v:
            args[p.name] = os.path.join(wd, os.path.expanduser(v))
        elif p.type in ('path_in', 'dir_in'):
            args[p.name] = source(v)
        elif p.type == 'json':
            if _json_file(v):
                v = '@' + source(v.removeprefix('@'))
            value = coerce(p, v)
            if p.name == 'files':
                value = [source(x) for x in value]
            elif p.name in ('tree', 'spec'):
                value = nested(value)
            args[p.name] = value
    return args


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
      params=[P("steps", "json", None, container="array", help='[{"id": "a", "tool": "gen.primitive", "args": {...}}, ...]'),
              P("preset", "str", None, choices=["hero_asset"]), P("input", "path_in", None, help="input for the preset"),
              P("palette", "str", "industrial"), P("rig", "str", "studio"),
              P("workdir", "dir_out", None, help="relative output paths resolve here (default: cwd)"),
              P("continue_on_error", "bool", False)])
def pipe_run(steps, preset, input, palette, rig, workdir, continue_on_error):
    if preset:
        if steps is not None:
            raise ToolError('BAD_ARGS', 'specify steps or preset, not both')
        if not input:
            raise ToolError("BAD_ARGS", "preset needs input")
        steps = hero_steps(os.path.abspath(input), palette, rig)
    if not isinstance(steps, list) or not steps:
        raise ToolError("BAD_ARGS", "steps must be a non-empty list (or use preset)")
    plan = _preflight(steps)
    base = getattr(steps, 'directory', os.getcwd())
    wd = path_value(os.path.abspath(workdir or base))
    try:
        os.makedirs(wd, exist_ok=True)
    except OSError as e:
        raise ToolError('BAD_ARGS', f'cannot create workdir: {e}') from e
    results, log, outputs, warnings, failed = {}, [], [], [], []
    for sid, t, raw_args in plan:
        name = t.name
        try:
            args = _resolve_paths(t, _subst(raw_args, results, wd), wd, base)
            res = run(name, **args)
        except ToolError as e:
            res = {"ok": False, "tool": name, "error": e.to_dict()}
        results[sid] = results['prev'] = res
        if not res['ok']:
            failed.append(sid)
        log.append({"id": sid, "tool": name, "ok": res["ok"], "elapsed_s": res.get("elapsed_s"),
                    "outputs": res.get("outputs", []), "warnings": res.get("warnings", []),
                    "error": res.get("error"), "stats": res.get("stats")})
        if res["ok"]:
            outputs += res.get("outputs", [])
            warnings += [f"{sid}: {w}" for w in res.get("warnings", [])]
        elif not continue_on_error:
            raise ToolError("PROCESSING_FAILED", f"step '{sid}' ({name}) failed: {res['error']['message']}",
                            hint=res["error"].get("hint", ""), details={"steps": log, "failed_steps": failed})
        else:
            warnings.append(f"{sid}: FAILED {res['error']['code']}")
    return {"outputs": outputs, "warnings": warnings,
            "stats": {"steps": log, "failed_steps": failed, "ok_steps": sum(s["ok"] for s in log), "total_steps": len(log), "workdir": wd}}
