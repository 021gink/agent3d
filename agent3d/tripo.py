"""Tripo integration: cloud text/image -> 3D through the official `tripo-cli` npm package (pinned 0.11.6).

Credentials stay with the CLI: agent3d only checks whether TRIPO_API_KEY is set and never logs, echoes or stores it.
Every call runs with analytics and update checks disabled. Generation costs credits, so the flow is
plan (free `--dry-run`) -> optional `max_credits` guard -> submit -> journal the task id -> watch -> download;
an interrupted generation is resumed with tripo.task instead of being paid for twice.

Discovery: $A3D_TRIPO -> `tripo` on PATH -> ~/.cache/tripo/node_modules/.bin/tripo (setup.sh --with-tripo).
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import time

from .core import SETUP_SH, P, ToolError, exec_cli, tool, write_atomic, write_exclusive

TRIPO_CLI_VERSION = "0.11.6"
SCENARIOS = ["game-mobile", "game-pc", "film", "print", "ar-web", "anim", "toy"]
INSTALL_HINT = f"run bash {SETUP_SH} --with-tripo (npm i tripo-cli@{TRIPO_CLI_VERSION}), or set A3D_TRIPO=/path/to/tripo"
KEY_HINT = "export TRIPO_API_KEY=<key from platform.tripo3d.ai> (or run `tripo login` once)"
SECRET_RE = re.compile(r"tsk_[A-Za-z0-9_\-]+|Bearer\s+\S+")
JOURNAL = "tripo_task.json"
JOURNAL_SCHEMA = "agent3d.tripo-task/1"
RESERVATION = ".tripo-submit.lock"
TASK_ID_RE = re.compile(r"[A-Za-z0-9@_\-]{1,80}")


def cached_cli_path() -> str:
    exe = "tripo.cmd" if os.name == "nt" else "tripo"
    return os.path.join(os.path.expanduser("~/.cache/tripo"), "node_modules", ".bin", exe)


def find_cli() -> str | None:
    env = os.environ.get("A3D_TRIPO")
    if env:
        return env if os.path.isfile(env) and os.access(env, os.X_OK) else None
    return shutil.which("tripo") or (cached_cli_path() if os.access(cached_cli_path(), os.X_OK) else None)


def key_present() -> bool:
    return bool(os.environ.get("TRIPO_API_KEY", "").strip())


def scrub(text: str) -> str:
    return SECRET_RE.sub("<redacted>", text or "")


def require_cli() -> str:
    path = find_cli()
    if not path:
        raise ToolError("DEPENDENCY_MISSING", "tripo CLI not found", hint=INSTALL_HINT)
    base = os.environ.get("TRIPO_API_BASE_URL", "")
    if base.rstrip("/").endswith("/v3"):
        # The CLI appends /v3/... itself; a base ending in /v3 produces /v3/v3/... and every call 404s.
        raise ToolError("BAD_ARGS", f"TRIPO_API_BASE_URL={base!r} must not include the /v3 API prefix",
                        hint="set it to the host only, e.g. https://api.tripo3d.ai")
    return path


def _env() -> dict:
    return {**os.environ, "TRIPO_ANALYTICS_ENABLED": "0", "TRIPO_NO_UPDATE_CHECK": "1", "NO_COLOR": "1"}


def _error_from(doc: dict, rc: int, what: str) -> ToolError:
    msg = scrub(str(doc.get("error") or f"exit code {rc}"))
    code, http = doc.get("exit_code", rc), doc.get("http_status")
    details = {k: doc.get(k) for k in ("exit_code", "api_code", "http_status") if doc.get(k) is not None}
    if doc.get("task_id"):
        details["task_id"] = doc["task_id"]
    if code == 3 or http == 401:
        return ToolError("DEPENDENCY_MISSING", f"{what}: {msg}", hint=KEY_HINT, details=details)
    if doc.get("task_id") and http is None:
        # The task ran and ended badly (CLI exit 6: "task ... failed (frozen credits have been refunded)").
        return ToolError("PROCESSING_FAILED", f"{what}: {msg}",
                         hint="failed tasks are refunded; adjust the prompt/image and submit again", details=details)
    if http == 402 or "insufficient" in msg.lower():
        return ToolError("RESOURCE_LIMIT", f"{what}: {msg}", hint="top up at platform.tripo3d.ai or lower max_credits usage",
                         details=details)
    if http == 404 or doc.get("api_code") == 2001:
        return ToolError("BAD_ARGS", f"{what}: {msg}", hint="task ids are per API key and region", details=details)
    if http in (429, 500, 502, 503, 504):
        return ToolError("EXTERNAL_UNAVAILABLE", f"{what}: {msg}", hint="retry later", details=details)
    if http == 400 or code == 2:
        return ToolError("BAD_ARGS", f"{what}: {msg}", hint=scrub(str(doc.get("suggestion") or "")) or None, details=details)
    return ToolError("PROCESSING_FAILED", f"{what}: {msg}", hint=scrub(str(doc.get("suggestion") or "")) or None,
                     details=details)


def run_json(args: list[str], timeout_s: float, what: str) -> dict:
    rc, out, err = exec_cli([require_cli(), *args, "--json", "--quiet", "--no-open"], timeout_s, what, env=_env())
    s = out.strip()
    try:
        doc = json.loads(s[s.find("{"):]) if "{" in s else None
    except json.JSONDecodeError:
        doc = None
    if not isinstance(doc, dict):
        raise ToolError("PROCESSING_FAILED", f"{what} did not return JSON (exit {rc})",
                        details={"stdout_tail": scrub(s)[-800:], "stderr_tail": scrub(err)[-800:]})
    if rc != 0 or "error" in doc:
        raise _error_from(doc, rc, what)
    return doc


def make_args(input, scenario, then, model, seed, candidates, params) -> list[str]:
    if not isinstance(input, str) or not input.strip():
        raise ToolError("BAD_ARGS", "input must be a prompt, an image/model path, a URL or a task id")
    args = ["make", input]
    for flag, val in (("--for", scenario), ("--then", then), ("--model", model), ("--seed", seed),
                      ("--candidates", candidates if candidates and candidates > 1 else None)):
        if val is not None:
            args += [flag, str(val)]
    if params is not None:
        if not isinstance(params, dict):
            raise ToolError("BAD_ARGS", 'params must be a JSON object, e.g. {"texture_quality": "detailed"}')
        for k, v in params.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", str(k)):
                raise ToolError("BAD_ARGS", f"bad API parameter name {k!r}")
            args += ["-p", f"{k}={json.dumps(v) if not isinstance(v, str) else v}"]
    return args


COMMON = [P("input", "str", required=True, help="prompt text, image or model file, URL, or task id"),
          P("scenario", "str", None, choices=SCENARIOS, help="tripo --for preset (budgets + post-processing chain)"),
          P("then", "str", None, help='processing chain, e.g. "texture,rig,convert:fbx"'),
          P("model", "str", None, help="force a model version, e.g. tripo-v3.5"),
          P("seed", "int", None, min=0),
          P("candidates", "int", 1, min=1, max=8),
          P("params", "json", None, container="object", help="extra API parameters as a JSON object (-p key=value)")]


def plan(input, scenario, then, model, seed, candidates, params, timeout_s=60.0) -> dict:
    if os.path.isfile(input):
        input = os.path.abspath(input)
    return run_json(make_args(input, scenario, then, model, seed, candidates, params) + ["--dry-run"],
                    timeout_s, "tripo make --dry-run")


@tool("tripo.plan", level="usable", runs_locally=False,
      summary="Free dry run of a Tripo generation: resolved model, completed API payload, processing chain, deliverables "
              "and the credit estimate. No upload, no submit, no credits; works without an API key.",
      params=COMMON + [P("timeout_s", "float", 60.0, min=1, max=600)],
      limits=["The credit estimate is Tripo's official list price; promotions and failed-task refunds are not modelled."],
      requires=[f"tripo-cli {TRIPO_CLI_VERSION} (setup.sh --with-tripo)"])
def tripo_plan(input, scenario, then, model, seed, candidates, params, timeout_s):
    doc = plan(input, scenario, then, model, seed, candidates, params, timeout_s)
    if not doc.get("valid", True) or doc.get("errors"):
        raise ToolError("BAD_ARGS", "tripo rejected the plan: " + "; ".join(map(str, doc.get("errors") or []))[:400],
                        details={"plan": doc})
    stats = {k: doc.get(k) for k in ("model", "model_reason", "deliverables", "candidates", "pending_uploads",
                                     "generation_credits_estimate", "cost_notes")}
    stats["steps"] = [{"name": s.get("name"), "task_type": s.get("task_type"), "payload": s.get("payload")}
                      for s in doc.get("steps") or []]
    stats["api_key_present"] = key_present()
    warnings = [str(w) for w in doc.get("warnings") or []]
    if not stats["api_key_present"]:
        warnings.append("TRIPO_API_KEY is not set: tripo.generate will fail until it is")
    return {"outputs": [], "stats": stats, "warnings": warnings}


@tool("tripo.balance", level="usable", runs_locally=False,
      summary="Tripo account credit balance (available and frozen).",
      params=[P("timeout_s", "float", 30.0, min=1, max=300)],
      requires=[f"tripo-cli {TRIPO_CLI_VERSION}", "TRIPO_API_KEY"])
def tripo_balance(timeout_s):
    doc = run_json(["balance"], timeout_s, "tripo balance")
    return {"outputs": [], "stats": {"balance": doc.get("balance"), "frozen": doc.get("frozen")}, "warnings": []}


TERMINAL_FAIL = {"failed", "banned", "expired", "cancelled", "unknown"}


def _journal_error(path: str, message: str) -> ToolError:
    return ToolError("INPUT_INVALID", f"{path}: {message}",
                     hint="do not delete or overwrite a task journal until its Tripo task state is known")


def _validate_journal(doc: dict, out: str, path: str) -> dict:
    if not isinstance(doc, dict) or not doc:
        raise _journal_error(path, "journal must be a non-empty JSON object")
    schema = doc.get("schema")
    if schema not in (None, JOURNAL_SCHEMA):
        raise _journal_error(path, f"unsupported journal schema {schema!r}")
    recorded_out = doc.get("out_dir")
    if schema == JOURNAL_SCHEMA and not isinstance(recorded_out, str):
        raise _journal_error(path, "schema journal is missing out_dir")
    if recorded_out is not None:
        expected = os.path.normcase(os.path.realpath(out))
        actual = os.path.normcase(os.path.realpath(recorded_out)) if isinstance(recorded_out, str) else None
        if actual != expected:
            raise _journal_error(path, f"out_dir mismatch (recorded {recorded_out!r}, requested {out!r})")

    task_id = doc.get("task_id")
    if task_id is not None and (not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id)):
        raise _journal_error(path, "task_id is malformed")
    status = doc.get("status")
    if not isinstance(status, str) or not status.strip() or len(status) > 64:
        raise _journal_error(path, "status is missing or malformed")
    if task_id is None and status.lower() not in {"submitting", "submission_unknown"}:
        raise _journal_error(path, f"status {status!r} requires a task_id")
    if not isinstance(doc.get("input"), str) or not doc.get("input", "").strip():
        raise _journal_error(path, "input is missing or malformed")
    files = doc.get("files", [])
    if not isinstance(files, list) or any(not isinstance(f, str) or not f for f in files):
        raise _journal_error(path, "files must be an array of non-empty paths")
    chain_ids = doc.get("chain_task_ids", [])
    if not isinstance(chain_ids, list) or any(not isinstance(x, str) or not TASK_ID_RE.fullmatch(x) for x in chain_ids):
        raise _journal_error(path, "chain_task_ids must be an array of valid task IDs")
    source_id = doc.get("source_task_id")
    if source_id is not None and (not isinstance(source_id, str) or not TASK_ID_RE.fullmatch(source_id)):
        raise _journal_error(path, "source_task_id is malformed")
    return doc


def read_journal(out: str) -> dict | None:
    if not out:
        return None
    if os.path.islink(out):
        raise _journal_error(os.path.join(out, JOURNAL), "output directory is a symlink")
    path = os.path.join(out, JOURNAL)
    if not os.path.lexists(path):
        return None
    if os.path.islink(path) or not os.path.isfile(path):
        raise _journal_error(path, "journal is not a regular file")
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
        raise _journal_error(path, f"journal is unreadable ({e})") from e
    if not isinstance(doc, dict):
        raise _journal_error(path, "journal root must be an object")
    return _validate_journal(doc, out, path)


def write_journal(out: str, doc: dict) -> str:
    if os.path.islink(out):
        raise _journal_error(os.path.join(out, JOURNAL), "output directory is a symlink")
    os.makedirs(out, exist_ok=True)
    doc.setdefault("schema", JOURNAL_SCHEMA)
    doc.setdefault("out_dir", os.path.realpath(out))
    path = os.path.join(out, JOURNAL)
    _validate_journal(doc, out, path)
    write_atomic(path, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return path


def _reserve_submission(out: str, journal: dict) -> str:
    if os.path.islink(out):
        raise ToolError("BAD_ARGS", f"output directory {out!r} must not be a symlink")
    os.makedirs(out, exist_ok=True)
    lock_path = os.path.join(out, RESERVATION)
    lock_data = (json.dumps({"pid": os.getpid(), "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}) + "\n").encode()
    try:
        write_exclusive(lock_path, lock_data)
    except FileExistsError as exc:
        raise ToolError("BAD_ARGS", f"{out} is already reserved for a Tripo submission",
                        hint="do not remove the reservation until you have checked whether the submit reached Tripo") from exc
    try:
        prior = read_journal(out)
        if prior is not None:
            raise ToolError("BAD_ARGS", f"{out} already contains Tripo task {prior.get('task_id')} (status {prior.get('status')!r})",
                            hint="resume it with tripo.task or choose a new output directory")
        write_journal(out, journal)
    except BaseException:
        try:
            os.unlink(lock_path)
        except OSError:
            pass
        raise
    return lock_path


def _release_reservation(lock_path: str) -> None:
    try:
        os.unlink(lock_path)
    except FileNotFoundError:
        pass


def _abandon_reservation(out: str, lock_path: str) -> None:
    path = os.path.join(out, JOURNAL)
    try:
        with open(path, encoding="utf-8") as f:
            existing = json.load(f)
        if isinstance(existing, dict) and existing.get("task_id") is None and existing.get("status") == "submitting":
            os.unlink(path)
    except (OSError, ValueError):
        pass
    _release_reservation(lock_path)


def _mark_submission_unknown(out: str, lock_path: str, journal: dict, error: str) -> None:
    journal.update(status="submission_unknown", submit_error=scrub(error))
    write_journal(out, journal)
    # Keep the exclusive reservation: the request may have been accepted even though its reply was lost.


def _task_view(doc: dict) -> dict:
    return {k: doc.get(k) for k in ("task_id", "type", "status", "progress", "credits_consumed")}


def _check_status(doc: dict, what: str) -> None:
    status = str(doc.get("status", "")).lower()
    if status in TERMINAL_FAIL:
        raise ToolError("PROCESSING_FAILED", f"{what}: task {doc.get('task_id')} ended with status {status!r}",
                        details=_task_view(doc))


def _task_ids(doc: dict) -> list[str]:
    """Return all IDs exposed by the tripo-cli 0.11.6 result contract, in response order."""
    values = []

    def add(value):
        if value is None:
            return
        if not isinstance(value, str) or not TASK_ID_RE.fullmatch(value):
            raise ToolError("INPUT_INVALID", f"Tripo result contains malformed task ID {value!r}")
        if value not in values:
            values.append(value)

    add(doc.get("task_id"))
    add(doc.get("source_task_id"))
    for key in ("chain", "credits_breakdown", "candidates", "tasks"):
        rows = doc.get(key) or []
        if not isinstance(rows, list):
            raise ToolError("INPUT_INVALID", f"Tripo result field {key!r} must be an array")
        for row in rows:
            if isinstance(row, str) and key in ("candidates", "tasks"):
                add(row)
            elif isinstance(row, dict):
                add(row.get("task_id"))
    return values


def _inside(root: str, path: str) -> bool:
    try:
        return os.path.commonpath([os.path.realpath(root), os.path.realpath(path)]) == os.path.realpath(root)
    except ValueError:
        return False


def _artifact_paths(doc: dict, out: str) -> list[str]:
    """Resolve all files from the CLI result, including candidate files, model_file and preview."""
    root = os.path.realpath(out)
    output_dir = doc.get("output_dir") or out
    if not isinstance(output_dir, str) or not output_dir:
        raise ToolError("INPUT_INVALID", "Tripo result output_dir must be a non-empty path")
    base_dir = os.path.realpath(output_dir if os.path.isabs(output_dir) else os.path.join(root, output_dir))
    if not _inside(root, base_dir):
        raise ToolError("INPUT_INVALID", f"Tripo output_dir escapes the reserved output directory: {output_dir!r}")

    raw_files = doc.get("files") or []
    if not isinstance(raw_files, list):
        raise ToolError("INPUT_INVALID", "Tripo result files must be an array")
    values = list(raw_files)
    for key in ("model_file", "preview"):
        value = doc.get(key)
        if value:
            values.append(value)

    resolved, seen = [], set()
    for item in values:
        if isinstance(item, dict):
            item = item.get("path") or item.get("file_path") or item.get("local_path") or item.get("filename")
        if not isinstance(item, str) or not item.strip():
            raise ToolError("INPUT_INVALID", f"Tripo result contains an invalid file entry: {item!r}")
        if os.path.isabs(item):
            candidate = item
        else:
            first = os.path.join(base_dir, item)
            second = os.path.join(root, item)
            candidate = first if os.path.isfile(first) or not os.path.isfile(second) else second
        real = os.path.realpath(candidate)
        if not _inside(root, real):
            raise ToolError("INPUT_INVALID", f"Tripo artifact path escapes the reserved output directory: {item!r}")
        if not os.path.isfile(real):
            raise ToolError("PROCESSING_FAILED", f"Tripo reported an artifact that is not present on disk: {candidate}",
                            details={"output_dir": base_dir, "file": candidate})
        key = os.path.normcase(real)
        if key not in seen:
            resolved.append(real)
            seen.add(key)
    if not resolved:
        raise ToolError("PROCESSING_FAILED", "Tripo reported success but returned no local artifact files",
                        hint="resume the same task with tripo.task --out <dir> --wait --download")
    return resolved


def _journal_files(out: str, files: list[str]) -> list[str]:
    return [os.path.relpath(os.path.realpath(f), os.path.realpath(out)).replace(os.sep, "/") for f in files]


def _quote_for_limit(plan_doc: dict, max_credits: float | None) -> float | None:
    estimate = plan_doc.get("generation_credits_estimate")
    steps = plan_doc.get("steps") or []
    if not isinstance(steps, list):
        raise ToolError("INPUT_INVALID", "Tripo dry-run steps must be an array")
    if max_credits is None:
        return estimate if isinstance(estimate, (int, float)) and not isinstance(estimate, bool) else None

    def valid_credit(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0

    total = plan_doc.get("total_credits_estimate")
    if valid_credit(total):
        quoted = float(total)
    else:
        if not valid_credit(estimate):
            raise ToolError("INPUT_INVALID", "--max_credits requires a complete numeric Tripo quote; generation estimate is missing",
                            hint="do not submit when the CLI reports an unpriced or unknown estimate",
                            details={"generation_credits_estimate": estimate, "cost_notes": plan_doc.get("cost_notes")})
        if len(steps) > 1:
            unpriced = []
            add_on = 0.0
            for index, step in enumerate(steps[1:], start=1):
                if not isinstance(step, dict):
                    unpriced.append(index)
                    continue
                price = step.get("credits_estimate", step.get("estimated_credits"))
                if not valid_credit(price):
                    unpriced.append(step.get("name") or index)
                else:
                    add_on += float(price)
            if unpriced:
                raise ToolError("INPUT_INVALID", "--max_credits cannot guard this chain: one or more subsequent steps are unpriced",
                                hint="remove the unpriced --then steps or use a CLI dry-run that quotes the entire chain",
                                details={"unpriced_steps": unpriced, "generation_credits_estimate": estimate,
                                         "cost_notes": plan_doc.get("cost_notes")})
            quoted = float(estimate) + add_on
        else:
            quoted = float(estimate)
    if quoted > max_credits:
        raise ToolError("RESOURCE_LIMIT", f"estimated {quoted:g} credits > max_credits {max_credits:g}; nothing was submitted",
                        hint="raise --max_credits, lower --candidates, or drop unpriced texture/chain steps",
                        details={"quoted_credits": quoted, "max_credits": max_credits, "plan": plan_doc})
    return quoted


def _record_result(journal: dict, doc: dict, status: str | None = None) -> str | None:
    ids = _task_ids(doc)
    primary = doc.get("task_id") or (ids[-1] if ids else None)
    if primary is not None and (not isinstance(primary, str) or not TASK_ID_RE.fullmatch(primary)):
        raise ToolError("INPUT_INVALID", f"Tripo result has malformed primary task ID {primary!r}")
    journal.update(task_id=primary, type=doc.get("type"), source_task_id=doc.get("source_task_id"),
                   chain_task_ids=ids, status=status or str(doc.get("status") or "submitted"),
                   credits_consumed=doc.get("credits_consumed"), credits_breakdown=doc.get("credits_breakdown"),
                   output_dir=doc.get("output_dir"))
    return primary


def _submission_error(out: str, lock_path: str, journal: dict, error: ToolError) -> None:
    task_id = error.details.get("task_id") if isinstance(error.details, dict) else None
    if task_id and isinstance(task_id, str) and TASK_ID_RE.fullmatch(task_id):
        journal.update(task_id=task_id, status="submitted", submit_error=scrub(error.message))
        write_journal(out, journal)
        _release_reservation(lock_path)
    elif error.code in {"BAD_ARGS", "DEPENDENCY_MISSING", "RESOURCE_LIMIT"}:
        # These are definite pre-submit rejections; no task ID means no chargeable task was accepted.
        _abandon_reservation(out, lock_path)
    else:
        _mark_submission_unknown(out, lock_path, journal, error.message)


def fetch_artifacts(task_id: str, out: str, timeout_s: float) -> tuple[list[str], dict, list[str]]:
    doc = run_json(["task", "get", task_id, "--download", "-o", os.path.abspath(out), "--yes"], timeout_s, "tripo task get --download")
    _check_status(doc, "tripo download")
    returned_ids = _task_ids(doc)
    if returned_ids and task_id not in returned_ids:
        raise ToolError("INPUT_INVALID", f"Tripo returned task ID(s) {returned_ids!r} for requested task {task_id!r}")
    files = _artifact_paths(doc, out)
    return (files, *check_models(files))


def check_models(files: list[str]) -> tuple[dict, list[str]]:
    from . import glbio

    stats, warnings, model_summaries = {}, [], []
    models = [f for f in files if f.lower().endswith(".glb")]
    for model in models:
        try:
            gdoc, blob = glbio.read_glb(model)
            bad = glbio.problems(gdoc, blob)
            if bad:
                warnings.append(f"{os.path.basename(model)}: {len(bad)} structural problem(s), first: {bad[0]} (post.repair)")
            summary = {k: v for k, v in glbio.summary(gdoc, blob).items()
                       if k in ("triangles", "vertices", "materials", "textures", "extents")}
            model_summaries.append({"path": model, **summary})
        except Exception as exc:  # retain the candidate list and report each model's individual inspection failure
            warnings.append(f"{os.path.basename(model)}: could not inspect model ({exc})")
    if model_summaries:
        stats = {"model": model_summaries[0]["path"], **{k: v for k, v in model_summaries[0].items() if k != "path"},
                 "model_files": models, "model_summaries": model_summaries}
    elif files:
        warnings.append("no readable .glb among the downloaded files; use --then convert:glb or post.convert")
    return stats, warnings


@tool("tripo.generate", level="usable", runs_locally=False,
      summary="Generate a 3D model with Tripo (text, image(s), model file or task id as input). Plans first (free), "
              "refuses to submit above --max_credits, journals the task id in <out>/tripo_task.json before waiting, then "
              "watches and downloads into <out> and checks the GLB. Interrupted runs resume with tripo.task --out <out>.",
      params=COMMON + [P("out", "dir_out", required=True, help="directory for the model, previews and tripo_task.json"),
                       P("wait", "bool", True, help="false = submit, journal and return the task id immediately"),
                       P("max_credits", "float", None, min=0, help="abort before submitting if the estimate exceeds this"),
                       P("timeout_s", "float", 1800.0, min=10, max=7200)],
      limits=["Costs credits. Chains (--then or a --scenario with several steps) run inside the CLI in one blocking call; "
              "only their first task id is journaled.",
              "Refuses an <out> that already journals a task (finished or not), so a retry never pays twice or overwrites."],
      requires=[f"tripo-cli {TRIPO_CLI_VERSION} (setup.sh --with-tripo)", "TRIPO_API_KEY"])
def tripo_generate(input, scenario, then, model, seed, candidates, params, out, wait, max_credits, timeout_s):
    prior = read_journal(out)
    if prior is not None:
        finished = prior.get("status") == "downloaded"
        raise ToolError("BAD_ARGS", f"{out} already holds Tripo task {prior.get('task_id')} (status {prior.get('status')!r})",
                        hint="pick a new --out" if finished else
                        f"resume or inspect it with tripo.task --out {out}; do not submit again")
    if not key_present():
        raise ToolError("DEPENDENCY_MISSING", "TRIPO_API_KEY is not set", hint=KEY_HINT)
    if os.path.isfile(input):
        input = os.path.abspath(input)
    plan_doc = plan(input, scenario, then, model, seed, candidates, params)
    if not isinstance(plan_doc, dict):
        raise ToolError("PROCESSING_FAILED", "tripo dry-run returned a non-object plan")
    if not plan_doc.get("valid", True) or plan_doc.get("errors"):
        raise ToolError("BAD_ARGS", "tripo rejected the plan: " + "; ".join(map(str, plan_doc.get("errors") or []))[:400],
                        details={"plan": plan_doc})
    quote = _quote_for_limit(plan_doc, max_credits)
    warnings = [str(w) for w in plan_doc.get("warnings") or []]
    base = make_args(input, scenario, then, model, seed, candidates, params) + ["--yes"]
    steps = plan_doc.get("steps") or []
    chained = len(steps) > 1 or (candidates or 1) > 1
    if chained and not wait:
        raise ToolError("BAD_ARGS", "--wait false is not supported for chains / multiple candidates",
                        hint="drop --then/--scenario/--candidates, or let it wait")

    journal = {
        "schema": JOURNAL_SCHEMA, "out_dir": os.path.realpath(out), "task_id": None,
        "source_task_id": None, "chain_task_ids": [], "files": [],
        "input": os.path.basename(input) if os.path.isabs(input) else input,
        "model": plan_doc.get("model"), "credits_estimate": quote,
        "generation_credits_estimate": plan_doc.get("generation_credits_estimate"),
        "submitted_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "status": "submitting", "cli": TRIPO_CLI_VERSION,
    }
    lock_path = _reserve_submission(out, journal)

    if chained:
        try:
            doc = run_json(base + ["-o", os.path.abspath(out), "--timeout", str(int(timeout_s))],
                           timeout_s + 60, "tripo make")
        except ToolError as exc:
            _submission_error(out, lock_path, journal, exc)
            raise
        primary = _record_result(journal, doc)
        if not primary:
            _mark_submission_unknown(out, lock_path, journal, "CLI returned success without a recoverable task ID")
            raise ToolError("PROCESSING_FAILED", "Tripo accepted the command but returned no task ID; reservation retained",
                            hint="check Tripo task history before any retry", details={"response": doc})
        write_journal(out, journal)
        _release_reservation(lock_path)
        _check_status(doc, "tripo make")
        files = _artifact_paths(doc, out)
        mstats, w = check_models(files)
        journal.update(status="downloaded", files=_journal_files(out, files))
        write_journal(out, journal)
        return {"outputs": files + [os.path.join(out, JOURNAL)],
                "stats": {"task_id": primary, "task_ids": journal["chain_task_ids"],
                          "source_task_id": journal.get("source_task_id"), "status": doc.get("status"),
                          "credits_estimate": quote, "credits_consumed": doc.get("credits_consumed"),
                          "credits_breakdown": doc.get("credits_breakdown"), "chained": True,
                          "files": files, **mstats},
                "warnings": warnings + w}

    try:
        submitted = run_json(base + ["--no-wait"], 120.0, "tripo make --no-wait")
    except ToolError as exc:
        _submission_error(out, lock_path, journal, exc)
        raise
    task_id = submitted.get("task_id")
    if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id):
        _mark_submission_unknown(out, lock_path, journal, "CLI accepted the submit command but returned no valid task_id")
        raise ToolError("PROCESSING_FAILED", "Tripo submit outcome is unknown: no valid task ID was returned; reservation retained",
                        hint="check Tripo task history before any retry", details={"response": submitted})
    _record_result(journal, {**submitted, "task_id": task_id, "status": "submitted"}, status="submitted")
    write_journal(out, journal)
    _release_reservation(lock_path)
    if not wait:
        jpath = os.path.join(out, JOURNAL)
        return {"outputs": [jpath],
                "stats": {"task_id": task_id, "task_ids": journal["chain_task_ids"],
                          "status": submitted.get("status"), "credits_estimate": quote},
                "warnings": warnings + [f"submitted only; finish with tripo.task --out {out} --wait --download"]}

    try:
        done = run_json(["task", "watch", task_id, "--timeout", str(int(timeout_s))],
                        timeout_s + 60, "tripo task watch")
        done_ids = _task_ids(done)
        if done_ids and task_id not in done_ids:
            raise ToolError("INPUT_INVALID", f"Tripo status response task ID does not match submitted task {task_id!r}")
        status = str(done.get("status", "")).lower()
        journal.update(status=status or "submitted", credits_consumed=done.get("credits_consumed"))
        write_journal(out, journal)
        _check_status(done, "tripo generate")
    except ToolError as exc:
        if exc.code == "PROCESSING_FAILED":
            journal.update(status="failed", error=exc.message)
            write_journal(out, journal)
        raise

    files, mstats, w = fetch_artifacts(task_id, out, 600.0)
    journal.update(status="downloaded", files=_journal_files(out, files))
    write_journal(out, journal)
    stats = {"task_id": task_id, "task_ids": journal["chain_task_ids"], "status": done.get("status"),
             "credits_estimate": quote, "credits_consumed": done.get("credits_consumed"),
             "chained": False, "files": files, **mstats}
    return {"outputs": files + [os.path.join(out, JOURNAL)], "stats": stats, "warnings": warnings + w}


@tool("tripo.task", level="usable", runs_locally=False,
      summary="Query or resume a Tripo task: by --task_id, or from the journal in --out written by tripo.generate. "
              "--wait blocks until it finishes; --download fetches the artifacts into --out and checks the GLB.",
      params=[P("task_id", "str", None, help="Tripo task id (default: the one journaled in --out)"),
              P("out", "dir_out", None, help="directory with tripo_task.json; download target"),
              P("wait", "bool", False),
              P("download", "bool", False, help="requires --out"),
              P("timeout_s", "float", 1800.0, min=10, max=7200)],
      limits=["Task ids are scoped to the API key and region that created them."],
      requires=[f"tripo-cli {TRIPO_CLI_VERSION}", "TRIPO_API_KEY"])
def tripo_task(task_id, out, wait, download, timeout_s):
    journal = read_journal(out) if out else None
    if journal is not None:
        if not task_id:
            task_id = journal.get("task_id")
            if not task_id:
                raise ToolError("INPUT_INVALID", "journal records a submission with unknown task ID; do not generate again",
                                hint="check Tripo task history for the original submission, then pass its task_id to tripo.task")
        elif journal.get("task_id") and task_id not in set(journal.get("chain_task_ids") or [journal["task_id"]]):
            raise ToolError("INPUT_INVALID", f"task_id {task_id!r} does not match the task(s) recorded in {os.path.join(out, JOURNAL)}",
                            details={"journal_task_id": journal.get("task_id"),
                                     "journal_chain_task_ids": journal.get("chain_task_ids")})
    if not task_id:
        raise ToolError("BAD_ARGS", "no --task_id and no journaled task in --out",
                        hint="pass --task_id, or --out <dir used with tripo.generate>")
    if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id):
        raise ToolError("BAD_ARGS", f"malformed task id {task_id!r}")
    if download and not out:
        raise ToolError("BAD_ARGS", "--download needs --out")
    if wait:
        doc = run_json(["task", "watch", task_id, "--timeout", str(int(timeout_s))], timeout_s + 60, "tripo task watch")
    else:
        doc = run_json(["task", "get", task_id], 60.0, "tripo task get")
    returned_ids = _task_ids(doc)
    if returned_ids and task_id not in returned_ids:
        raise ToolError("INPUT_INVALID", f"Tripo returned task ID(s) {returned_ids!r} for requested task {task_id!r}")
    status = str(doc.get("status", "")).lower()
    outputs, warnings, stats = [], [], {**_task_view(doc), "journaled": bool(journal)}
    if journal is not None:
        journal["last_queried_task_id"] = task_id
        journal.update(status=status or journal.get("status", "submitted"), credits_consumed=doc.get("credits_consumed"))
    if download:
        _check_status(doc, "tripo task")
        if status != "success":
            warnings.append(f"task is {status!r}, nothing to download yet; re-run with --wait")
        else:
            files, mstats, w = fetch_artifacts(task_id, out, 600.0)
            outputs += files
            warnings += w
            stats.update(mstats)
            if journal is not None:
                journal.update(status="downloaded", files=_journal_files(out, files))
    if journal is not None:
        outputs.append(write_journal(out, journal))
    elif status in TERMINAL_FAIL:
        warnings.append(f"task ended with status {status!r}")
    return {"outputs": outputs, "stats": stats, "warnings": warnings}
