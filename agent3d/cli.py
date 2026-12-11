"""CLI: `a3d <tool> --param value ...` | `a3d list` | `a3d describe <tool>`.

stdout carries exactly one JSON document. Anything third-party libraries print to stdout
is redirected to stderr at the file-descriptor level so the JSON stays parseable.
"""
from __future__ import annotations

import json
import os
import sys

from .core import EXIT_CODES, LEVELS, VERSION, ToolError, check_workspace, get_tool, list_tools, run

USAGE = """agent3d {v}
usage:
  a3d list [--level stable|usable|experimental|unavailable]
           [--category gen|post|look|render|qa|xr|live|web|ship|pipe|blender|img|video|tripo|ext|sys]
  a3d describe <tool>
  a3d <tool> --param value [--flag] ...
  a3d <tool> --args-json '{{"param": value}}'      (or --args-json @file.json)
Output: one JSON object on stdout. Exit code 0 on success, see `a3d describe` / README for error codes.
"""


def _looks_like_value(tok: str) -> bool:
    if not tok.startswith("-"):
        return True
    try:
        float(tok)
        return True
    except ValueError:
        return "," in tok and all(_is_num(x) for x in tok.split(","))


def _is_num(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def parse_args(tool_name: str, argv: list[str]) -> dict:
    t = get_tool(tool_name)
    types = {p.name: p.type for p in t.params}
    kwargs: dict = {}
    i = 0
    while i < len(argv):
        tok = argv[i]
        if not tok.startswith("--"):
            raise ToolError("BAD_ARGS", f"unexpected positional argument {tok!r}", hint="all params are --name value")
        key, _, inline = tok[2:].partition("=")
        key = key.replace("-", "_")
        if key == "args_json":
            val = inline if inline else (argv[i + 1] if i + 1 < len(argv) else "")
            i += 1 if inline else 2
            if val.startswith("@"):
                check_workspace(val[1:], "--args-json")
                try:
                    with open(val[1:], encoding="utf-8") as f:
                        val = f.read()
                except OSError as e:
                    raise ToolError("INPUT_NOT_FOUND", f"--args-json file cannot be read: {val[1:]} ({e.strerror or e})")
            try:
                obj = json.loads(val)
            except json.JSONDecodeError as e:
                raise ToolError("BAD_ARGS", f"--args-json is not valid JSON: {e}")
            if not isinstance(obj, dict):
                raise ToolError("BAD_ARGS", f"--args-json must be a JSON object, got {type(obj).__name__}",
                                hint='e.g. --args-json \'{"param": value}\'')
            kwargs.update(obj)
            continue
        if inline:
            kwargs[key] = inline
            i += 1
        elif i + 1 < len(argv) and _looks_like_value(argv[i + 1]):
            kwargs[key] = argv[i + 1]
            i += 2
        elif types.get(key) == "bool":
            kwargs[key] = True
            i += 1
        else:
            raise ToolError("BAD_ARGS", f"param --{key} needs a value")
    return kwargs


def _emit(obj: dict, real_stdout_fd: int) -> None:
    data = memoryview((json.dumps(obj, indent=2, ensure_ascii=False, default=str) + "\n").encode())
    while data:  # os.write may be partial on pipes; a truncated document breaks the one-JSON contract
        data = data[os.write(real_stdout_fd, data):]


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else None  # bound before the try: the generic handler below reports it
    sys.stdout.flush()
    real_stdout = os.dup(1)
    os.dup2(2, 1)  # everything printed during execution goes to stderr
    try:
        if not argv or argv[0] in ("-h", "--help", "help"):
            sys.stderr.write(USAGE.format(v=VERSION))
            _emit({"ok": True, "version": VERSION, "usage": USAGE.format(v=VERSION), "levels": LEVELS}, real_stdout)
            return 0
        cmd, rest = argv[0], argv[1:]
        if cmd == "--version":
            _emit({"ok": True, "version": VERSION}, real_stdout)
            return 0
        if cmd == "list":
            # Previously pairs were read blindly: `--level=stable` or a dangling `--level` was silently ignored.
            opts, i = {}, 0
            while i < len(rest):
                k, _, inline = rest[i].lstrip("-").partition("=")
                if k not in ("level", "category"):
                    raise ToolError("BAD_ARGS", f"unknown list option {rest[i]!r}", hint="use --level and/or --category")
                if inline:
                    opts[k], i = inline, i + 1
                elif i + 1 < len(rest):
                    opts[k], i = rest[i + 1], i + 2
                else:
                    raise ToolError("BAD_ARGS", f"--{k} needs a value")
            if "level" in opts and opts["level"] not in LEVELS:
                raise ToolError("BAD_ARGS", f"unknown level {opts['level']!r}", hint=f"one of {list(LEVELS)}")
            tools = list_tools()
            categories = sorted({t["category"] for t in tools})
            if "category" in opts and opts["category"] not in categories:
                raise ToolError("BAD_ARGS", f"unknown category {opts['category']!r}", hint=f"one of {categories}")
            if "level" in opts:
                tools = [t for t in tools if t["level"] == opts["level"]]
            if "category" in opts:
                tools = [t for t in tools if t["category"] == opts["category"]]
            _emit({"ok": True, "version": VERSION, "levels": LEVELS,
                   "tools": [{k: t[k] for k in ("name", "level", "runs_locally", "summary")} for t in tools]}, real_stdout)
            return 0
        if cmd == "describe":
            if not rest:
                raise ToolError("BAD_ARGS", "usage: a3d describe <tool>")
            _emit({"ok": True, **get_tool(rest[0]).describe()}, real_stdout)
            return 0
        try:
            kwargs = parse_args(cmd, rest)
        except ToolError as e:
            res = {"ok": False, "tool": cmd, "error": e.to_dict()}
            _emit(res, real_stdout)
            return EXIT_CODES[e.code]
        res = run(cmd, **kwargs)
        sys.stdout.flush()
        sys.stderr.flush()
        _emit(res, real_stdout)
        return 0 if res["ok"] else EXIT_CODES.get(res["error"]["code"], 1)
    except ToolError as e:
        _emit({"ok": False, "error": e.to_dict()}, real_stdout)
        return EXIT_CODES[e.code]
    except Exception as e:  # importing a tool module can fail on a missing dependency: keep the JSON contract
        _emit({"ok": False, "tool": cmd, "error": {"code": "INTERNAL", "message": f"{type(e).__name__}: {e}",
                                                   "hint": "run `a3d sys.doctor` to see which dependencies are missing",
                                                   "details": {}}},
              real_stdout)
        return EXIT_CODES["INTERNAL"]
    finally:
        sys.stdout.flush()
        os.dup2(real_stdout, 1)
        os.close(real_stdout)
