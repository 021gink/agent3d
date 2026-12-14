"""three-live integration: compile, validate, render and simulate Three.js scenes with google/three-live's headless CLI.

three-live turns a Three.js scene script (.js), an HTML page or a GLB into GLB / USDZ, and lints it for compiler,
schema, spatial, lighting and accessibility problems (diagnostic codes TL100-TL6xx). agent3d drives the official
prebuilt CLI as a subprocess; nothing is linked in-process.

Discovery order: $A3D_THREE_LIVE -> `three-live-cli` on PATH -> ~/.cache/three-live/v<THREE_LIVE_VERSION>/three-live-cli
(where `setup.sh --with-live` puts it). The CLI has no --version flag, so the pinned version is reported from the
install location only when it came from the cache.
"""
from __future__ import annotations

import json
import os
import shutil
import struct
from contextlib import ExitStack

from .core import SETUP_SH, P, ToolError, exec_cli, staged_output, tool

THREE_LIVE_VERSION = "1.5.1"
SCRIPT_EXT = (".js", ".mjs", ".html", ".htm")
MODEL_EXT = (".glb",)
SEVERITIES = ("error", "warning", "info")
MAX_DIAGNOSTICS = 200
INSTALL_HINT = f"run bash {SETUP_SH} --with-live, or set A3D_THREE_LIVE=/path/to/three-live-cli"
CLI_REQUIRES = f"three-live CLI v{THREE_LIVE_VERSION} (setup.sh --with-live)"


def cached_cli_path() -> str:
    exe = "three-live-cli.exe" if os.name == "nt" else "three-live-cli"
    return os.path.join(os.path.expanduser("~/.cache/three-live"), f"v{THREE_LIVE_VERSION}", exe)


def find_cli() -> str | None:
    env = os.environ.get("A3D_THREE_LIVE")
    if env:
        return env if os.path.isfile(env) and os.access(env, os.X_OK) else None
    on_path = shutil.which("three-live-cli")
    if on_path:
        return on_path
    cached = cached_cli_path()
    return cached if os.path.isfile(cached) and os.access(cached, os.X_OK) else None


def cli_info() -> dict:
    path = find_cli()
    return {"path": path, "pinned": THREE_LIVE_VERSION,
            "version": THREE_LIVE_VERSION if path and os.path.realpath(path) == os.path.realpath(cached_cli_path()) else None}


def require_cli() -> str:
    path = find_cli()
    if not path:
        if os.environ.get("A3D_THREE_LIVE"):
            raise ToolError("DEPENDENCY_MISSING", f"A3D_THREE_LIVE={os.environ['A3D_THREE_LIVE']!r} is not an executable file",
                            hint=INSTALL_HINT)
        raise ToolError("DEPENDENCY_MISSING", "three-live CLI not found", hint=INSTALL_HINT)
    return path


def check_ext(path: str, allowed: tuple[str, ...], what: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext not in allowed:
        raise ToolError("BAD_ARGS", f"{what}: unsupported file type {ext or '(none)'!r}", hint=f"expected one of {list(allowed)}")
    return ext


def run_cli(args: list[str], timeout_s: float, what: str) -> tuple[int, str, str]:
    # NO_COLOR keeps ANSI escapes out of messages that are surfaced in JSON results.
    env = {**os.environ, "NO_COLOR": "1"}
    return exec_cli([require_cli(), *args], timeout_s, what, env=env)


def parse_json_stdout(out: str, what: str) -> dict:
    """three-live prints its JSON report on stdout; anything else there means the CLI crashed before reporting."""
    s = out.strip()
    start = s.find("{")
    try:
        doc = json.loads(s[start:]) if start >= 0 else None
    except json.JSONDecodeError:
        doc = None
    if not isinstance(doc, dict):
        raise ToolError("PROCESSING_FAILED", f"{what} did not return a JSON report", details={"stdout_tail": s[-1500:]})
    return doc


def summarize_diagnostics(diags: list) -> dict:
    counts = {s: 0 for s in SEVERITIES}
    codes: dict[str, int] = {}
    for d in diags:
        sev = str(d.get("severity", "info")).lower()
        counts[sev if sev in counts else "info"] += 1
        code = str(d.get("code", "TL?"))
        codes[code] = codes.get(code, 0) + 1
    return {"counts": counts, "codes": dict(sorted(codes.items()))}


def validate_script(path: str, timeout_s: float = 120.0) -> dict:
    """-> the CLI's raw `validate --json` report. Usable by other tools (xr.check, ship.check)."""
    _rc, out, _err = run_cli(["validate", "--json", os.path.abspath(path)], timeout_s, "three-live validate")
    # rc is 1 whenever the report says valid=false; the report itself is the source of truth.
    return parse_json_stdout(out, "three-live validate")


@tool("live.validate", level="usable",
      summary="Lint a Three.js scene script / HTML page with three-live: compile errors (TL1xx), userData.xr schema (TL2xx), "
              "lighting and spatial issues (TL3xx-4xx), XR/accessibility (TL6xx). Returns counts, scene summary and diagnostics.",
      params=[P("input", "path_in", required=True, help=".js / .mjs / .html scene script"),
              P("fail_on", "str", "error", choices=["error", "warning", "never"],
                help="severity that turns the call into an INPUT_INVALID error (never = always ok, inspect stats)"),
              P("out", "path_out", None, help="optional: write the full three-live JSON report here"),
              P("timeout_s", "float", 120.0, min=1, max=3600)],
      limits=["Input must be a scene script, not a GLB: three-live validates the source it compiles.",
              "Diagnostics are capped at 200 in the result; write --out for the complete report."],
      requires=[CLI_REQUIRES])
def live_validate(input, fail_on, out, timeout_s):
    check_ext(input, SCRIPT_EXT, "input")
    report = validate_script(input, timeout_s)
    diags = report.get("diagnostics") or []
    summ = summarize_diagnostics(diags)
    outputs = []
    if out:
        if os.path.abspath(out) == os.path.abspath(input):
            raise ToolError("BAD_ARGS", "report output must not overwrite the input")
        with staged_output(out) as candidate:
            with open(candidate, "w", encoding="utf-8") as f:
                json.dump(report, f, indent=2, ensure_ascii=False)
        outputs.append(out)
    stats = {"valid": bool(report.get("valid")), **summ, "scene": report.get("summary"),
             "nodes": [{k: n.get(k) for k in ("name", "worldBounds", "xrTraits", "interactivityEvents", "inFrustum")}
                       for n in (report.get("nodes") or [])[:MAX_DIAGNOSTICS]],
             "diagnostics": diags[:MAX_DIAGNOSTICS], "truncated": len(diags) > MAX_DIAGNOSTICS,
             "three_live_ms": report.get("executionTimeMs")}
    failed = (not stats["valid"] and fail_on != "never") or \
             (fail_on == "warning" and summ["counts"]["warning"] > 0)
    if failed:
        first = next((d for d in diags if str(d.get("severity")).lower() == "error"), diags[0] if diags else {})
        raise ToolError("INPUT_INVALID",
                        f"three-live: {summ['counts']['error']} error(s), {summ['counts']['warning']} warning(s)"
                        + (f"; first {first.get('code')}: {str(first.get('message', '')).splitlines()[0][:200]}" if first else ""),
                        hint=str(first.get("hint") or "fix the diagnostics and re-run live.validate"),
                        details={"counts": summ["counts"], "codes": summ["codes"], "diagnostics": diags[:50]})
    return {"outputs": outputs, "stats": stats, "warnings": warning_lines(diags)}


def warning_lines(diags: list, limit: int = 20) -> list[str]:
    return [f"{d.get('code')} {d.get('node') or ''}: {str(d.get('message', '')).splitlines()[0][:160]}".replace("  ", " ")
            for d in diags if str(d.get("severity")).lower() == "warning"][:limit]


def _first_error_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("at "):
            return line[:300]
    return "no message"


def convert(input: str, out: str, fmt: str, timeout_s: float) -> dict:
    """Convert into an isolated sibling staging directory; publish only after format validation succeeds."""
    with staged_output(out) as candidate:
        rc, stdout, stderr = run_cli(["convert", os.path.abspath(input), "-o", os.path.abspath(candidate), "-f", fmt],
                                     timeout_s, "three-live convert")
        if rc != 0 or not os.path.isfile(candidate) or os.path.getsize(candidate) == 0:
            msg = _first_error_line(stderr or stdout)
            code = "INPUT_INVALID" if "script error" in msg.lower() or "syntaxerror" in msg.lower() else "PROCESSING_FAILED"
            raise ToolError(code, f"three-live convert failed: {msg}",
                            hint="run live.validate on the script for line/column diagnostics" if input.endswith(SCRIPT_EXT)
                            else "check the input with post.inspect",
                            details={"returncode": rc, "stderr_tail": (stderr or "")[-1500:]})
        if fmt == "glb":
            from . import glbio

            container = glbio.read_glb_container(candidate)
            bad = glbio.problems(container.doc, container.blob)
            if bad:
                raise ToolError("PROCESSING_FAILED", f"three-live produced a GLB with {len(bad)} structural problem(s): {bad[0]}",
                                details={"problems": bad[:50], "path": candidate})
            artifact_stats = {"format": "glb", "bytes": os.path.getsize(candidate),
                              **glbio.summary(container.doc, container.blob)}
        elif fmt == "usdz":
            # usdz_stats enforces root layer, uncompressed entries, 64-byte data alignment and CRC integrity.
            artifact_stats = usdz_stats(candidate)
        else:
            raise ToolError("BAD_ARGS", f"unsupported three-live output format {fmt!r}")
    return artifact_stats


def usdz_stats(path: str) -> dict:
    """Validate USDZ's root layer, stored entries, 64-byte data alignment and CRCs."""
    import zipfile

    def invalid(message: str, **details):
        raise ToolError("PROCESSING_FAILED", message, details={"path": path, **details})

    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if not infos:
                invalid("USDZ archive is empty")
            from collections import Counter

            duplicates = sorted(name for name, count in Counter(item.filename for item in infos).items() if count > 1)
            if duplicates:
                invalid("USDZ contains duplicate entry names", duplicates=duplicates[:20])
            root = infos[0].filename
            root_is_usd = bool(root and root.lower().endswith((".usda", ".usdc", ".usd")))
            if not root_is_usd:
                invalid(f"USDZ first entry {root!r} is not a USD root layer", root_layer=root)
            compressed = [item.filename for item in infos if item.compress_type != zipfile.ZIP_STORED]
            if compressed:
                invalid("USDZ contains compressed entries; USDZ payloads must be stored", compressed_entries=compressed[:20])

            unaligned = []
            with open(path, "rb") as stream:
                for item in infos:
                    stream.seek(item.header_offset)
                    local = stream.read(30)
                    if len(local) != 30:
                        invalid("USDZ contains a truncated local file header", entry=item.filename)
                    fields = struct.unpack("<IHHHHHIIIHH", local)
                    signature, flags, method = fields[0], fields[2], fields[3]
                    name_length, extra_length = fields[-2], fields[-1]
                    if signature != 0x04034B50:
                        invalid("USDZ contains an invalid local file header", entry=item.filename)
                    local_name = stream.read(name_length)
                    local_extra = stream.read(extra_length)
                    if len(local_name) != name_length or len(local_extra) != extra_length:
                        invalid("USDZ contains a truncated local filename or extra field", entry=item.filename)
                    try:
                        decoded_name = local_name.decode("utf-8" if flags & 0x800 else "cp437")
                    except UnicodeDecodeError:
                        invalid("USDZ local entry name is not decodable", entry=item.filename)
                    if flags & 0x1:
                        invalid("USDZ encrypted entries are not supported", entry=item.filename)
                    if decoded_name != item.filename or method != zipfile.ZIP_STORED:
                        invalid("USDZ local and central directory headers disagree", entry=item.filename)
                    if not flags & 0x8 and (fields[6], fields[7], fields[8]) != (item.CRC, item.compress_size, item.file_size):
                        invalid("USDZ local CRC / sizes disagree with the central directory", entry=item.filename)
                    data_offset = item.header_offset + 30 + name_length + extra_length
                    if data_offset % 64:
                        unaligned.append({"entry": item.filename, "data_offset": data_offset})
            if unaligned:
                invalid("USDZ file data is not 64-byte aligned", unaligned_entries=unaligned[:20])
            bad_crc = archive.testzip()
            if bad_crc is not None:
                invalid("USDZ CRC verification failed", entry=bad_crc)
    except ToolError:
        raise
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile, struct.error) as exc:
        invalid(f"USDZ is not a valid ZIP package: {exc}")

    return {"format": "usdz", "bytes": os.path.getsize(path), "entries": len(infos), "root_layer": root,
            "root_is_usd": root_is_usd, "compressed_entries": [], "aligned_entries": len(infos),
            "alignment_bytes": 64, "crc_verified": True}


@tool("live.compile", level="usable",
      summary="Compile a Three.js scene script / HTML page (or a GLB) to GLB or USDZ with three-live. Format follows --out's "
              "extension. GLB outputs are structurally checked; USDZ outputs are checked for a valid uncompressed package.",
      params=[P("input", "path_in", required=True, help=".js / .mjs / .html scene script, or .glb (USDZ target only)"),
              P("out", "path_out", required=True, help="output .glb or .usdz"),
              P("validate", "bool", True, help="scripts only: run live.validate first and fail on errors with line/column diagnostics"),
              P("timeout_s", "float", 300.0, min=1, max=3600)],
      limits=["GLB -> GLB is rejected (nothing to compile); use post.convert to re-export.",
              "userData.xr / userData.interactivity become glTF extras / KHR_interactivity; Quick Look ignores most of them in USDZ."],
      requires=[CLI_REQUIRES])
def live_compile(input, out, validate, timeout_s):
    in_ext = check_ext(input, SCRIPT_EXT + MODEL_EXT, "input")
    fmt = check_ext(out, (".glb", ".usdz"), "out")[1:]
    if in_ext == ".glb" and fmt == "glb":
        raise ToolError("BAD_ARGS", "input is already GLB", hint="use --out x.usdz, or post.convert to re-export a GLB")
    warnings, stats = [], {}
    if validate and in_ext in SCRIPT_EXT:
        report = validate_script(input, timeout_s)
        diags = report.get("diagnostics") or []
        summ = summarize_diagnostics(diags)
        if not report.get("valid"):
            first = next((d for d in diags if str(d.get("severity")).lower() == "error"), {})
            raise ToolError("INPUT_INVALID", f"script does not validate: {first.get('code')} "
                            f"{str(first.get('message', '')).splitlines()[0][:200] if first else ''}".strip(),
                            hint=str(first.get("hint") or "fix the diagnostics"),
                            details={"counts": summ["counts"], "diagnostics": diags[:50]})
        stats["validation"] = summ
        warnings += warning_lines(diags, 10)
    stats.update(convert(input, out, fmt, timeout_s))
    return {"outputs": [out], "stats": stats, "warnings": warnings}


def _validate_render_artifact(path: str, ext: str, expected_frames: int | None = None) -> list[int]:
    """Decode every frame before replacing an existing render."""
    try:
        from PIL import Image, ImageSequence

        with Image.open(path) as im:
            width, height = im.size
            frames = int(getattr(im, "n_frames", 1))
            if width <= 0 or height <= 0:
                raise ValueError("render has zero dimensions")
            if ext == ".gif" and frames < 2:
                raise ValueError("GIF turntable must contain at least two frames")
            if ext == ".png" and frames != 1:
                raise ValueError("PNG render must contain exactly one frame")
            if expected_frames is not None and frames != expected_frames:
                raise ValueError(f"render has {frames} frames; expected {expected_frames}")
            for frame in ImageSequence.Iterator(im):
                frame.load()
            return [int(width), int(height), *([frames] if ext == ".gif" else [])]
    except Exception as exc:
        raise ToolError("PROCESSING_FAILED", f"three-live wrote an invalid {ext[1:].upper()} render: {exc}") from exc


@tool("live.render", level="usable",
      summary="Headless three-live render of a scene script / HTML / GLB: PNG contact sheet (quad or single view, optional "
              "grid + AABB annotations), GIF turntable, or a REFERENCE|RENDER|OVERLAY|DIFF sheet with silhouette metrics.",
      params=[P("input", "path_in", required=True, help=".js / .mjs / .html / .glb"),
              P("out", "path_out", required=True, help=".png (sheet) or .gif (turntable / filmstrip)"),
              P("view", "str", "quad", choices=["camera", "front", "top", "right", "iso", "quad"]),
              P("width", "int", None, min=64, max=4096, help="default 1024 for quad, 512 for one view"),
              P("height", "int", None, min=64, max=4096),
              P("grid", "bool", False, help="1 m / 0.25 m ground grid and origin axes"),
              P("annotations", "bool", False, help="AABB wireframes + node name callouts"),
              P("turntable", "bool", False, help="360-degree orbit; implied for .gif outputs without --frames"),
              P("frames", "int", None, min=1, max=240),
              P("duration", "float", None, min=0.05, max=120),
              P("trigger_select", "str", None, help="interactive node name to select at t=0"),
              P("reference", "path_in", None, help="reference PNG/JPEG: adds overlay/diff panels and silhouette metrics"),
              P("timeout_s", "float", 300.0, min=1, max=3600)],
      limits=["Observed: trimesh-exported textures / vertex colours render white; base-colour factors are honoured.",
              "--reference forces a single camera view; silhouette metrics are unreliable for line-art references (see guidance)."],
      requires=[CLI_REQUIRES])
def live_render(input, out, view, width, height, grid, annotations, turntable, frames, duration, trigger_select,
                reference, timeout_s):
    check_ext(input, SCRIPT_EXT + MODEL_EXT, "input")
    ext = check_ext(out, (".png", ".gif"), "out")
    warnings = []
    if ext == ".gif" and not turntable and frames is None:
        turntable = True
    if reference and ext == ".gif":
        raise ToolError("BAD_ARGS", "--reference writes a PNG comparison sheet", hint="use --out x.png with --reference")
    if os.path.abspath(out) == os.path.abspath(input):
        raise ToolError("BAD_ARGS", "render output must not overwrite the input")
    extra_args = []
    for flag, val in (("--width", width), ("--height", height), ("--frames", frames), ("--duration", duration),
                      ("--trigger-select", trigger_select), ("--reference", reference and os.path.abspath(reference))):
        if val is not None:
            extra_args += [flag, str(val)]
    extra_args += [f for f, on in (("--grid", grid), ("--annotations", annotations), ("--turntable", turntable)) if on]
    metrics = None
    with staged_output(out) as tmp:
        args = ["render", os.path.abspath(input), "-o", os.path.abspath(tmp), "--view", view, *extra_args]
        rc, stdout, stderr = run_cli(args, timeout_s, "three-live render")
        if rc != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
            raise ToolError("PROCESSING_FAILED", f"three-live render failed: {_first_error_line(stderr or stdout)}",
                            details={"returncode": rc, "stderr_tail": (stderr or "")[-1500:]})
        render_size = _validate_render_artifact(tmp, ext, frames if ext == ".gif" and frames is not None else None)
        render_bytes = os.path.getsize(tmp)
        if reference:
            metrics = parse_json_stdout(stdout, "three-live render --reference")
    stats = {"format": ext[1:], "bytes": render_bytes, "size": render_size, "view": view,
             "turntable": bool(turntable)}
    if reference:
        stats["reference"] = metrics
        warnings += [str(g) for g in metrics.get("guidance") or []][:10]
        if metrics.get("silhouetteReliable") is False:
            warnings.append("silhouetteIou is unreliable for this reference: compare the OVERLAY panel visually")
    return {"outputs": [out], "stats": stats, "warnings": warnings}


def _check_actions(actions) -> list:
    if actions is None:
        return []
    if not isinstance(actions, list):
        raise ToolError("BAD_ARGS", "actions must be a JSON array", hint='e.g. [{"at": 0.2, "type": "select", "target": "lid"}]')
    for i, a in enumerate(actions):
        if not isinstance(a, dict) or not isinstance(a.get("type"), str) or \
                not isinstance(a.get("at"), (int, float)) or isinstance(a.get("at"), bool) or a["at"] < 0:
            raise ToolError("BAD_ARGS", f"actions[{i}] needs a numeric 'at' >= 0 (seconds) and a string 'type'",
                            details={"action": a})
    return actions


@tool("live.sim", level="usable",
      summary="Run a scene's interactivity (KHR_interactivity, userData.xr traits, orbit/explode) for N seconds at 60 Hz with "
              "scripted actions; returns triggered events, per-body final transforms and an optional keyframe strip. "
              "--expect_events turns it into a behavioural test.",
      params=[P("input", "path_in", required=True, help=".js / .mjs / .html / .glb"),
              P("duration", "float", 2.0, min=0.05, max=600),
              P("actions", "json", None, container="array", help='timed actions, e.g. [{"at":0.2,"type":"select","target":"lid"}]'),
              P("snapshot_frames", "ints", None, help="60 Hz tick indices to render into --out_strip, e.g. 0,12,60"),
              P("out_strip", "path_out", None, help="optional .png filmstrip or .gif of the snapshot frames"),
              P("out", "path_out", None, help="optional: write the full simulation report JSON here"),
              P("expect_events", "json", None, container="array", help='events that must fire, e.g. ["select:lid", "onSelect:toggleTransform:lid"]'),
              P("timeout_s", "float", 300.0, min=1, max=3600)],
      limits=["Deterministic 60 Hz stepping; no physics engine beyond three-live's built-in grounding/explode model."],
      requires=[CLI_REQUIRES])
def live_sim(input, duration, actions, snapshot_frames, out_strip, out, expect_events, timeout_s):
    check_ext(input, SCRIPT_EXT + MODEL_EXT, "input")
    actions = _check_actions(actions)
    if expect_events is not None and not (isinstance(expect_events, list) and all(isinstance(e, str) for e in expect_events)):
        raise ToolError("BAD_ARGS", "expect_events must be a JSON array of strings")
    if out_strip:
        check_ext(out_strip, (".png", ".gif"), "out_strip")
        if not snapshot_frames:
            raise ToolError("BAD_ARGS", "--out_strip needs --snapshot_frames", hint="e.g. --snapshot_frames 0,30,60")
    if out and os.path.abspath(out) == os.path.abspath(input):
        raise ToolError("BAD_ARGS", "simulation report must not overwrite the input")
    if out_strip and out and os.path.abspath(out_strip) == os.path.abspath(out):
        raise ToolError("BAD_ARGS", "snapshot strip and JSON report must use different output paths")
    ticks = int(round(duration * 60))
    if snapshot_frames and (min(snapshot_frames) < 0 or max(snapshot_frames) > ticks):
        raise ToolError("BAD_ARGS", f"snapshot_frames must lie in 0..{ticks} for duration {duration:g}s")
    outputs = []
    with ExitStack() as staged:
        tmp_strip = staged.enter_context(staged_output(out_strip)) if out_strip else None
        tmp_report = staged.enter_context(staged_output(out)) if out else None
        args = ["sim", os.path.abspath(input), "--json", "--duration", f"{duration:g}", "--actions", json.dumps(actions)]
        if snapshot_frames:
            args += ["--snapshot-frames", ",".join(str(x) for x in snapshot_frames)]
        if tmp_strip:
            args += ["--output-strip", os.path.abspath(tmp_strip)]
        rc, stdout, stderr = run_cli(args, timeout_s, "three-live sim")
        if rc != 0:
            raise ToolError("PROCESSING_FAILED", f"three-live sim failed: {_first_error_line(stderr or stdout)}",
                            details={"returncode": rc, "stderr_tail": (stderr or "")[-1500:]})
        report = parse_json_stdout(stdout, "three-live sim")
        if tmp_strip:
            if not os.path.isfile(tmp_strip):
                raise ToolError("PROCESSING_FAILED", "three-live sim did not write the snapshot strip")
            strip_ext = os.path.splitext(out_strip)[1].lower()
            _validate_render_artifact(tmp_strip, strip_ext)
            outputs.append(out_strip)
        if tmp_report:
            with open(tmp_report, "w", encoding="utf-8") as f:
                json.dump(report, f, indent=2, ensure_ascii=False)
            outputs.append(out)
    events = [str(e) for e in report.get("triggeredEvents") or []]
    moved = []
    for b in report.get("bodies") or []:
        if any(b.get(f"initial{k}") != b.get(f"final{k}") for k in ("Translation", "Rotation", "Scale")):
            moved.append(b.get("name"))
    stats = {k: report.get(k) for k in ("durationSec", "ticksSimulated", "explodeFactor", "score", "scenarioState",
                                        "completedObjectives", "audioCuesFired")}
    stats.update({"triggered_events": events, "moved_bodies": moved, "bodies": len(report.get("bodies") or []),
                  "ungrounded": [b.get("name") for b in report.get("bodies") or [] if b.get("grounded") is False],
                  "destroyed": [b.get("name") for b in report.get("bodies") or [] if b.get("destroyed")]})
    if expect_events:
        missing = [e for e in expect_events if e not in events]
        stats["missing_events"] = missing
        if missing:
            raise ToolError("INPUT_INVALID", f"{len(missing)} expected event(s) did not fire: {missing[:5]}",
                            hint="check node names / userData.interactivity, or raise --duration",
                            details={"missing": missing, "triggered": events})
    warnings = []
    for a in actions:
        target = a.get("target")
        if target and not any(e.endswith(f":{target}") for e in events):
            warnings.append(f"action {a['type']} on {target!r} at {a['at']}s triggered no event")
    return {"outputs": outputs, "stats": stats, "warnings": warnings}
