"""Core contracts shared by every tool: errors, parameter specs, registry, runner.

Contract (stable, relied on by agents):
  * Every tool is called as run(name, **params) or `a3d <name> --param value`.
  * Result is a JSON-serialisable dict:
      {"ok": true,  "tool", "level", "outputs": [paths], "stats": {...}, "warnings": [...], "elapsed_s"}
      {"ok": false, "tool", "error": {"code", "message", "hint", "details"}, "elapsed_s"}
  * The CLI prints exactly one JSON object on stdout; all logs go to stderr.
  * Exit code is derived from error.code (see EXIT_CODES).

Deployment controls (both off by default, both apply to the CLI, the MCP server and pipe.run steps alike):
  A3D_WORKSPACE   os.pathsep-separated roots. Every path parameter (and every @file / .json argument) must resolve
                  inside one of them, symlinks included. Not an OS sandbox: blender.script still runs arbitrary code.
  A3D_AUDIT_LOG   append one JSON line per tool call (tool, redacted args, result code, output hashes) to this file.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable

VERSION = "0.4.0"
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


# --------------------------------------------------------------------------- workspace jail


def workspace_roots() -> list[str]:
    return [os.path.realpath(r) for r in os.environ.get("A3D_WORKSPACE", "").split(os.pathsep) if r.strip()]


def check_workspace(path: str, what: str = "path") -> None:
    """Refuse a path that resolves (symlinks followed) outside A3D_WORKSPACE. No-op when the variable is unset.

    Typed path parameters are checked by coerce(). A tool that reads a path out of a JSON spec instead (gen.csg and
    gen.voxel mesh leaves, gen.scene file sources, ship.bundle files, video.sfm input) must call this itself before
    touching the file.
    """
    roots = workspace_roots()
    if not roots:
        return
    real = os.path.realpath(path)
    for root in roots:
        try:
            if os.path.commonpath([real, root]) == root:
                return
        except ValueError:  # different drives on Windows
            continue
    raise ToolError("BAD_ARGS", f"{what}: {path!r} is outside the allowed workspace",
                    hint="A3D_WORKSPACE restricts every file argument; use a path under " + os.pathsep.join(roots))


# --------------------------------------------------------------------------- audit log

_SECRET_KEY = re.compile(r"key|token|secret|password|authorization", re.I)
_AUDIT_MAX_HASH_BYTES = 512 * 1024 * 1024


def sha256_file(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def _redact(value: Any, key: str = "") -> Any:
    if _SECRET_KEY.search(key):
        return "<redacted>"
    if isinstance(value, dict):
        return {k: _redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(v) for v in value]
    if isinstance(value, str) and len(value) > 256:  # inline scripts and data URIs: keep the log line small but traceable
        return {"sha256": hashlib.sha256(value.encode("utf-8", "replace")).hexdigest(), "chars": len(value)}
    return value


def _audit(name: str, kwargs: dict, res: dict) -> None:
    path = os.environ.get("A3D_AUDIT_LOG")
    if not path:
        return
    try:
        outs = []
        for o in res.get("outputs", [])[:64]:
            if os.path.isfile(o):
                size = os.path.getsize(o)
                outs.append({"path": os.path.abspath(o), "bytes": size,
                             "sha256": sha256_file(o) if size <= _AUDIT_MAX_HASH_BYTES else None})
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "agent3d": VERSION, "pid": os.getpid(), "tool": name,
               "ok": bool(res.get("ok")), "code": None if res.get("ok") else (res.get("error") or {}).get("code"),
               "elapsed_s": res.get("elapsed_s"), "args": _redact(kwargs), "outputs": outs,
               "warnings": len(res.get("warnings", []))}
        line = (json.dumps(rec, ensure_ascii=False, default=str) + "\n").encode()
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line)  # a single write() on an O_APPEND fd: lines from concurrent processes do not interleave
        finally:
            os.close(fd)
    except Exception as e:  # the audit trail must never change a tool's result
        log(f"audit log write failed: {e}")


# --------------------------------------------------------------------------- params

PATH_TYPES = ("path_in", "path_out", "dir_in", "dir_out")
PARAM_TYPES = ("str", "int", "float", "bool", "floats", "ints", "json", *PATH_TYPES)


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
    container: str | None = None  # object / array for json

    def __post_init__(self):
        if self.type not in PARAM_TYPES:
            raise ValueError(f"param '{self.name}': unknown type {self.type!r}, expected one of {PARAM_TYPES}")

    def schema(self) -> dict:
        d = {"name": self.name, "type": self.type, "required": self.required, "help": self.help}
        if not self.required:
            d["default"] = self.default
        for k in ("choices", "min", "max", "length", "container"):
            v = getattr(self, k)
            if v is not None:
                d[k] = v
        return d


def _bad(p: P, msg: str) -> ToolError:
    return ToolError("BAD_ARGS", f"param '{p.name}': {msg}", hint=f"expected {p.type}" + (f" in {p.choices}" if p.choices else ""))


def path_value(value, what="path") -> str:
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ToolError("BAD_ARGS", f"{what}: expected a non-empty path")
    path = os.path.expanduser(value)
    check_workspace(path, what)
    return path


def _number(value, integer):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError
    if integer:
        if isinstance(value, float) and not value.is_integer():
            raise ValueError
        return int(value)
    v = float(value)
    if not math.isfinite(v):
        raise ValueError
    return v


class FileArray(list):
    """Preserve the origin of a recipe without changing cwd or its JSON representation."""
    def __init__(self, values, path):
        super().__init__(values)
        self.directory = os.path.dirname(os.path.abspath(path))


def _json_value(p, value):
    if isinstance(value, (str, os.PathLike)):
        text = os.fspath(value).strip()
        if text.startswith("@") or text.lower().endswith(".json"):
            path = path_value(text.removeprefix("@"), p.name)
            if not os.path.isfile(path):
                raise ToolError("INPUT_NOT_FOUND", f"param '{p.name}': json file not found: {path}")
            with open(path, encoding="utf-8-sig") as f:
                value = json.load(f)
            if isinstance(value, list):
                value = FileArray(value, path)
        else:
            value = json.loads(text)
    if isinstance(value, tuple):
        value = list(value)
    expected = {"object": dict, "array": list}.get(p.container, (dict, list))
    if not isinstance(value, expected):
        raise _bad(p, f"expected JSON {p.container or 'object or array'}")
    # Python callers can pass cyclic structures, non-string keys or non-finite numbers.
    def check(item):
        if isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str):
                    raise ValueError
                check(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                check(child)
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError
        elif item is not None and not isinstance(item, (str, int)):
            raise ValueError
    check(value)
    return value


def coerce(p: P, value: Any) -> Any:
    if value is None:
        if p.required or p.default is not None:
            raise _bad(p, "null is not a value")
        return None
    t = p.type
    try:
        if t in PATH_TYPES:
            v = path_value(value, p.name)
        elif t == "str":
            if not isinstance(value, str) or "\0" in value:
                raise ValueError
            v = value
        elif t in ("int", "float"):
            v = _number(value, t == "int")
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
            if isinstance(value, str):
                s = value.strip()
                items = json.loads(s) if s.startswith("[") else s.split(",")
            elif p.name == 'size' and p.length == 3 and isinstance(value, dict) and value and set(value) <= set('xyz'):
                items = [value.get(k, p.default[i]) for i, k in enumerate('xyz')]
            elif isinstance(value, (list, tuple)):
                items = value
            else:
                items = [value]
            v = [_number(x, t == "ints") for x in items]
            if p.length is not None and len(v) != p.length:
                raise _bad(p, f"expected {p.length} values, got {len(v)}")
        elif t == "json":
            v = _json_value(p, value)
        else:
            raise ToolError("INTERNAL", f"unknown param type {t}")
    except (ValueError, TypeError, OverflowError, RecursionError, OSError) as e:
        raise _bad(p, f"cannot parse {t} ({e.__class__.__name__})") from e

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
    if t in PATH_TYPES and os.path.exists(v):
        if not (os.path.isdir(v) if t.startswith("dir_") else os.path.isfile(v)):
            raise _bad(p, f"wrong path type: {v}")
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


_loaded = False


def _load_all() -> None:
    # Import for registration side-effects. Heavy deps are imported lazily inside tools.
    global _loaded
    if _loaded:
        return
    from . import (gen_basic, gen_hardsurface, gen_scene, gen_forma, gen_voxel, post, render, img2d, img_triposr,  # noqa: F401
                   video, external, doctor, lookdev, web, qa, pipeline, live, xr, tripo, ship)
    _loaded = True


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
        if p.name in kwargs:
            value = kwargs[p.name]
            if p.name == "workdir" and isinstance(out.get("steps"), FileArray) and isinstance(value, (str, os.PathLike)) and value:
                value = os.path.join(out["steps"].directory, os.path.expanduser(value))
            out[p.name] = coerce(p, value)
        elif p.required:
            raise ToolError("BAD_ARGS", f"missing required param '{p.name}' for {t.name}", hint=p.help)
        else:
            out[p.name] = coerce(p, p.default)
    if t.name == "pipe.run":  # only create the work directory once the entire recipe passes preflight
        return out
    for p in t.params:
        if p.type in ("path_out", "dir_out") and out[p.name]:
            d = out[p.name] if p.type == "dir_out" else os.path.dirname(os.path.abspath(out[p.name]))
            try:
                os.makedirs(d, exist_ok=True)
            except OSError as e:
                raise _bad(p, f"cannot create directory {d}: {e.strerror}") from e
    return out


# `name` is positional-only in call/run/_run so a tool parameter that is itself called `name` (ship.bundle --name)
# reaches the tool instead of colliding with the tool name.
def call(name: str, /, **kwargs) -> dict:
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


def run(name: str, /, **kwargs) -> dict:
    """Run a tool; never raises. Always returns the result envelope."""
    res = _run(name, **kwargs)
    _audit(name, kwargs, res)
    return res


def _run(name: str, /, **kwargs) -> dict:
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


def exec_cli(cmd: list[str], timeout_s: float, what: str, *, input: str | None = None, env: dict | None = None,
             cwd: str | None = None) -> tuple[int, str, str]:
    """Run an external back-end CLI (three-live, tripo) -> (returncode, stdout, stderr). stderr is echoed to the log."""
    try:
        p = subprocess.run(cmd, input=input, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout_s, env=env, cwd=cwd)
    except subprocess.TimeoutExpired:
        raise ToolError("TIMEOUT", f"{what} exceeded {timeout_s:g}s", hint="raise timeout_s")
    except OSError as e:  # removed between discovery and exec, wrong architecture, not executable
        raise ToolError("DEPENDENCY_MISSING", f"{what} cannot be executed: {e.strerror or e}", hint="run `a3d sys.doctor`")
    if p.stderr.strip():
        log(f"{what}:", p.stderr.strip()[-2000:])
    return p.returncode, p.stdout, p.stderr


@contextmanager
def staged_output(path):
    """Publish only after the writer and its validation both succeed, on the same filesystem."""
    directory = os.path.dirname(os.path.abspath(path))
    with tempfile.TemporaryDirectory(prefix='.a3d-', dir=directory) as tmp:
        candidate = os.path.join(tmp, os.path.basename(path))
        yield candidate
        if not os.path.isfile(candidate):
            raise ToolError('PROCESSING_FAILED', f'no output written for {path}')
        os.replace(candidate, path)


def write_atomic(path: str, data: bytes) -> None:
    """Write through a sibling temp file + rename: a crash or a concurrent reader never sees a half-written output."""
    with staged_output(path) as tmp:
        with open(tmp, 'wb') as f:
            f.write(data)


def write_exclusive(path: str, data: bytes, mode: int = 0o600) -> None:
    """Create a file exactly once; raise FileExistsError if another process reserved the same path."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(path, flags, mode)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise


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
    if not all(math.isfinite(c) and 0 <= c <= 255 for c in parts):
        raise bad
    if max(parts) <= 1.0:
        parts = [x * 255 for x in parts]
    parts = [int(round(min(255, max(0, x)))) for x in parts]
    if len(parts) == 3:
        parts.append(255)
    return tuple(parts)  # type: ignore


def linear_rgba(value):
    *rgb, a = parse_color(value)
    components = (x / 255 for x in rgb)
    return [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in components] + [a / 255]


def cache_dir(*sub: str) -> str:
    base = os.environ.get("A3D_CACHE", os.path.expanduser("~/.cache/agent3d"))
    d = os.path.join(base, *sub)
    os.makedirs(d, exist_ok=True)
    return d
