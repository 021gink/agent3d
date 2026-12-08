"""Core contracts shared by every tool: errors, parameter specs, registry, runner.

Contract (stable, relied on by agents):
  * Every tool is called as run(name, **params) or `a3d <name> --param value`.
  * Result is a JSON-serialisable dict:
      {"ok": true,  "tool", "level", "outputs": [paths], "stats": {...}, "warnings": [...], "elapsed_s"}
      {"ok": false, "tool", "error": {"code", "message", "hint", "details"}, "elapsed_s"}
  * The CLI prints exactly one JSON object on stdout; all logs go to stderr.
  * Exit code is derived from error.code (see EXIT_CODES).
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable

VERSION = "0.3.0"
SETUP_SH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "setup.sh")

LEVELS = {
    "stable": "Deterministic, covered by selftest, safe in unattended pipelines.",
    "usable": "Works reliably on valid input; output quality depends on input. Check stats/warnings.",
    "experimental": "Produces a file, but quality is rough or input-sensitive. Visually verify (render.preview) before use.",
    "unavailable": "Cannot run in this sandbox (missing credentials/hardware). Call returns a structured error.",
}

EXIT_CODES = {
    "INTERNAL": 1,
    "BAD_ARGS": 2,
    "INPUT_NOT_FOUND": 3,
    "INPUT_INVALID": 4,
    "DEPENDENCY_MISSING": 5,
    "EXTERNAL_UNAVAILABLE": 6,
    "RESOURCE_LIMIT": 7,
    "PROCESSING_FAILED": 8,
    "TIMEOUT": 9,
}


class ToolError(Exception):
    def __init__(self, code: str, message: str, hint: str = "", details: dict | None = None):
        if code not in EXIT_CODES:
            code = "INTERNAL"
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details or {}

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "hint": self.hint, "details": self.details}


def log(*args: Any) -> None:
    print("[a3d]", *args, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- params

PARAM_TYPES = ("str", "int", "float", "bool", "floats", "ints", "json", "path_in", "path_out", "dir_in", "dir_out")


@dataclass
class P:
    name: str
    type: str = "str"
    default: Any = None
    required: bool = False
    help: str = ""
    choices: list | None = None
    min: float | None = None
    max: float | None = None
    length: int | None = None  # exact length for floats/ints

    def __post_init__(self):
        if self.type not in PARAM_TYPES:
            raise ValueError(f"param '{self.name}': unknown type {self.type!r}, expected one of {PARAM_TYPES}")

    def schema(self) -> dict:
        d = {"name": self.name, "type": self.type, "required": self.required, "help": self.help}
        if not self.required:
            d["default"] = self.default
        for k in ("choices", "min", "max", "length"):
            v = getattr(self, k)
            if v is not None:
                d[k] = v
        return d


def _bad(p: P, msg: str) -> ToolError:
    return ToolError("BAD_ARGS", f"param '{p.name}': {msg}", hint=f"expected {p.type}" + (f" in {p.choices}" if p.choices else ""))


def coerce(p: P, value: Any) -> Any:
    if value is None:
        return None
    t = p.type
    try:
        if t in ("str", "path_in", "path_out", "dir_in", "dir_out"):
            v = str(value)
        elif t == "int":
            if isinstance(value, bool):
                raise ValueError
            v = int(value)
            if isinstance(value, float) and value != v:
                raise ValueError
        elif t == "float":
            v = float(value)
            if not math.isfinite(v):
                raise ValueError
        elif t == "bool":
            if isinstance(value, bool):
                v = value
            elif str(value).lower() in ("1", "true", "yes", "on"):
                v = True
            elif str(value).lower() in ("0", "false", "no", "off"):
                v = False
            else:
                raise ValueError
        elif t in ("floats", "ints"):
            conv = float if t == "floats" else int
            if isinstance(value, str):
                s = value.strip()
                items = json.loads(s) if s.startswith("[") else [x for x in s.split(",") if x.strip()]
            elif isinstance(value, (int, float)):
                items = [value]
            else:
                items = list(value)
            v = [conv(x) for x in items]
            if t == "floats" and not all(math.isfinite(x) for x in v):
                raise ValueError
            # Same rule as scalar "int": reject bools and fractional values instead of silently truncating.
            if t == "ints" and any(isinstance(x, bool) or (isinstance(x, float) and x != int(x)) for x in items):
                raise ValueError
            if p.length is not None and len(v) != p.length:
                raise _bad(p, f"expected {p.length} values, got {len(v)}")
        elif t == "json":
            if isinstance(value, (dict, list)):
                v = value
            else:
                s = str(value).strip()
                if s.startswith("@"):
                    path = s[1:]
                    if not os.path.isfile(path):
                        raise ToolError("INPUT_NOT_FOUND", f"param '{p.name}': json file not found: {path}")
                    with open(path, encoding="utf-8") as f:
                        v = json.load(f)
                elif os.path.isfile(s) and s.endswith(".json"):
                    with open(s, encoding="utf-8") as f:
                        v = json.load(f)
                else:
                    v = json.loads(s)
        else:
            raise ToolError("INTERNAL", f"unknown param type {t}")
    except ToolError:
        raise
    except (ValueError, TypeError, json.JSONDecodeError) as e:
        raise _bad(p, f"cannot parse {value!r} ({e.__class__.__name__})")

    if p.choices is not None:
        vals = v if isinstance(v, list) else [v]
        for x in vals:
            if x not in p.choices:
                raise _bad(p, f"{x!r} not in {p.choices}")
    for x in (v if isinstance(v, list) else [v]):
        if isinstance(x, (int, float)) and not isinstance(x, bool):
            if p.min is not None and x < p.min:
                raise _bad(p, f"{x} < min {p.min}")
            if p.max is not None and x > p.max:
                raise _bad(p, f"{x} > max {p.max}")
    if t == "path_in" and not os.path.isfile(v):
        raise ToolError("INPUT_NOT_FOUND", f"param '{p.name}': file not found: {v}")
    if t == "dir_in" and not os.path.isdir(v):
        raise ToolError("INPUT_NOT_FOUND", f"param '{p.name}': directory not found: {v}")
    return v


# --------------------------------------------------------------------------- registry


@dataclass
class Tool:
    name: str
    fn: Callable[..., dict]
    level: str
    summary: str
    params: list[P]
    limits: list[str] = field(default_factory=list)
    requires: list[str] = field(default_factory=list)
    category: str = ""
    runs_locally: bool = True

    def describe(self) -> dict:
        return {
            "name": self.name,
            "category": self.category,
            "level": self.level,
            "level_meaning": LEVELS[self.level],
            "runs_locally": self.runs_locally,
            "summary": self.summary,
            "limits": self.limits,
            "requires": self.requires,
            "params": [p.schema() for p in self.params],
        }


REGISTRY: dict[str, Tool] = {}


def tool(name: str, *, level: str, summary: str, params: list[P], limits: list[str] | None = None,
         requires: list[str] | None = None, runs_locally: bool = True):
    assert level in LEVELS, level

    def deco(fn):
        REGISTRY[name] = Tool(name=name, fn=fn, level=level, summary=summary, params=params,
                              limits=limits or [], requires=requires or [], category=name.split(".")[0],
                              runs_locally=runs_locally)
        return fn

    return deco


def _load_all() -> None:
    # Import for registration side-effects. Heavy deps are imported lazily inside tools.
    from . import (gen_basic, gen_hardsurface, gen_scene, gen_forma, gen_voxel, post, render, img2d, img_triposr,  # noqa: F401
                   video, external, doctor, lookdev, web, qa, pipeline)


def get_tool(name: str) -> Tool:
    _load_all()
    if name not in REGISTRY:
        raise ToolError("BAD_ARGS", f"unknown tool '{name}'", hint="run `a3d list` to see tools",
                        details={"available": sorted(REGISTRY)})
    return REGISTRY[name]


def list_tools() -> list[dict]:
    _load_all()
    return [REGISTRY[k].describe() for k in sorted(REGISTRY)]


def validate(t: Tool, kwargs: dict) -> dict:
    known = {p.name for p in t.params}
    unknown = sorted(set(kwargs) - known)
    if unknown:
        raise ToolError("BAD_ARGS", f"unknown params {unknown} for {t.name}", hint=f"valid params: {sorted(known)}")
    out = {}
    for p in t.params:
        if p.name in kwargs and kwargs[p.name] is not None:
            out[p.name] = coerce(p, kwargs[p.name])
        elif p.required:
            raise ToolError("BAD_ARGS", f"missing required param '{p.name}' for {t.name}", hint=p.help)
        else:
            out[p.name] = p.default
    for p in t.params:
        if p.type in ("path_out",) and out.get(p.name):
            d = os.path.dirname(os.path.abspath(out[p.name]))
            os.makedirs(d, exist_ok=True)
        if p.type == "dir_out" and out.get(p.name):
            os.makedirs(out[p.name], exist_ok=True)
    return out


def call(name: str, **kwargs) -> dict:
    """Run a tool and raise ToolError on failure. Returns the tool's payload merged with metadata."""
    t = get_tool(name)
    args = validate(t, kwargs)
    t0 = time.time()
    payload = t.fn(**args) or {}
    payload.setdefault("outputs", [])
    payload.setdefault("stats", {})
    payload.setdefault("warnings", [])
    missing = [o for o in payload["outputs"] if not os.path.exists(o)]
    if missing:
        raise ToolError("INTERNAL", "tool reported outputs that were not written", details={"missing": missing})
    return {"ok": True, "tool": name, "level": t.level, **payload, "elapsed_s": round(time.time() - t0, 3)}


def run(name: str, **kwargs) -> dict:
    """Run a tool; never raises. Always returns the result envelope."""
    t0 = time.time()
    try:
        return call(name, **kwargs)
    except ToolError as e:
        return {"ok": False, "tool": name, "error": e.to_dict(), "elapsed_s": round(time.time() - t0, 3)}
    except MemoryError:
        return {"ok": False, "tool": name, "elapsed_s": round(time.time() - t0, 3),
                "error": ToolError("RESOURCE_LIMIT", "out of memory", hint="lower resolution / face count").to_dict()}
    except ModuleNotFoundError as e:
        return {"ok": False, "tool": name, "elapsed_s": round(time.time() - t0, 3),
                "error": ToolError("DEPENDENCY_MISSING", f"python module '{e.name}' unavailable: {e}",
                                   hint=f"run bash {SETUP_SH} (or `a3d sys.doctor` to see what is missing)").to_dict()}
    except Exception as e:  # unexpected bug: surface it, do not hide it
        tb = traceback.format_exc(limit=6)
        log(tb)
        return {"ok": False, "tool": name, "elapsed_s": round(time.time() - t0, 3),
                "error": ToolError("INTERNAL", f"{e.__class__.__name__}: {e}", details={"traceback": tb}).to_dict()}


# --------------------------------------------------------------------------- helpers used by tools


def require(module: str, install_hint: str = ""):
    import importlib

    try:
        return importlib.import_module(module)
    except Exception as e:  # ImportError or a broken native lib (OSError)
        raise ToolError("DEPENDENCY_MISSING", f"python module '{module}' unavailable: {e}",
                        hint=install_hint or f"run bash {SETUP_SH}")


def available_ram_mb() -> int:
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return -1


def parse_color(value: Any, default=(180, 180, 180, 255)) -> tuple[int, int, int, int]:
    if value is None or value == "":
        return default
    bad = ToolError("BAD_ARGS", f"cannot parse color {value!r}", hint="use '#rrggbb', '#rrggbbaa' or 'r,g,b' (0-1 or 0-255)")
    try:
        if isinstance(value, str):
            s = value.strip()
            if s.startswith("#"):
                if len(s) not in (7, 9):
                    raise bad
                vals = [int(s[i:i + 2], 16) for i in range(1, len(s), 2)]
                return tuple(vals + [255] * (4 - len(vals)))  # type: ignore
            parts = [float(x) for x in s.split(",")]
        else:
            parts = [float(x) for x in value]
    except (ValueError, TypeError):
        raise bad
    if len(parts) not in (3, 4):
        raise ToolError("BAD_ARGS", f"color must have 3 or 4 components: {value!r}", hint="use '#rrggbb' or 'r,g,b' (0-1 or 0-255)")
    if max(parts) <= 1.0:
        parts = [x * 255 for x in parts]
    parts = [int(round(min(255, max(0, x)))) for x in parts]
    if len(parts) == 3:
        parts.append(255)
    return tuple(parts)  # type: ignore


def cache_dir(*sub: str) -> str:
    base = os.environ.get("A3D_CACHE", os.path.expanduser("~/.cache/agent3d"))
    d = os.path.join(base, *sub)
    os.makedirs(d, exist_ok=True)
    return d
