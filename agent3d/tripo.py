"""Tripo integration: cloud text/image -> 3D through the official `tripo-cli` npm package (pinned 0.11.6).

Credentials stay with the CLI: agent3d only checks whether TRIPO_API_KEY is set and never logs, echoes or stores it.
Every call runs with analytics and update checks disabled. Generation costs credits, so the flow is
plan (free `--dry-run`) -> optional `max_credits` guard -> submit -> journal the task id -> watch -> download;
an interrupted generation is resumed with tripo.task instead of being paid for twice.

Discovery: $A3D_TRIPO -> `tripo` on PATH -> ~/.cache/tripo/node_modules/.bin/tripo (setup.sh --with-tripo).
"""
from __future__ import annotations

import json
import os
import re
import shutil

from .core import SETUP_SH, P, ToolError, exec_cli, tool

TRIPO_CLI_VERSION = "0.11.6"
SCENARIOS = ["game-mobile", "game-pc", "film", "print", "ar-web", "anim", "toy"]
INSTALL_HINT = f"run bash {SETUP_SH} --with-tripo (npm i tripo-cli@{TRIPO_CLI_VERSION}), or set A3D_TRIPO=/path/to/tripo"
KEY_HINT = "export TRIPO_API_KEY=<key from platform.tripo3d.ai> (or run `tripo login` once)"
SECRET_RE = re.compile(r"tsk_[A-Za-z0-9_\-]+|Bearer\s+\S+")
JOURNAL = "tripo_task.json"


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


def read_journal(out: str) -> dict | None:
    path = os.path.join(out, JOURNAL)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise ToolError("INPUT_INVALID", f"{path} is unreadable ({e})", hint="delete it only if you are sure the task is not needed")
    return doc if isinstance(doc, dict) else None


def write_journal(out: str, doc: dict) -> str:
    from .core import write_atomic

    path = os.path.join(out, JOURNAL)
    write_atomic(path, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return path


def _task_view(doc: dict) -> dict:
    return {k: doc.get(k) for k in ("task_id", "type", "status", "progress", "credits_consumed")}


def _check_status(doc: dict, what: str) -> None:
    status = str(doc.get("status", "")).lower()
    if status in TERMINAL_FAIL:
        raise ToolError("PROCESSING_FAILED", f"{what}: task {doc.get('task_id')} ended with status {status!r}",
                        hint="failed tasks are normally refunded; adjust the prompt/image and submit again",
                        details=_task_view(doc))


def fetch_artifacts(task_id: str, out: str, timeout_s: float) -> tuple[list[str], dict, list[str]]:
    doc = run_json(["task", "get", task_id, "--download", "-o", os.path.abspath(out), "--yes"], timeout_s, "tripo task get --download")
    _check_status(doc, "tripo download")
    files = [f if os.path.isabs(f) else os.path.join(out, f) for f in doc.get("files") or []]
    return (files, *check_models(files))


def check_models(files: list[str]) -> tuple[dict, list[str]]:
    stats, warnings = {}, []
    models = [f for f in files if f.lower().endswith(".glb")]
    if models:
        from . import glbio

        gdoc, blob = glbio.read_glb(models[0])
        bad = glbio.problems(gdoc, blob)
        if bad:
            warnings.append(f"{os.path.basename(models[0])}: {len(bad)} structural problem(s), first: {bad[0]} (post.repair)")
        stats = {"model": models[0], **{k: v for k, v in glbio.summary(gdoc, blob).items()
                                        if k in ("triangles", "vertices", "materials", "textures", "extents")}}
    elif files:
        warnings.append("no .glb among the downloaded files; use --then convert:glb or post.convert")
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
    import time

    prior = read_journal(out)
    if prior:
        # A second paid generation must never overwrite (or race) the first one's artifacts.
        finished = prior.get("status") == "downloaded"
        raise ToolError("BAD_ARGS", f"{out} already holds Tripo task {prior.get('task_id')} (status {prior.get('status')!r})",
                        hint="pick a new --out" if finished else
                        f"resume it with tripo.task --out {out} --wait --download, or pick a new --out")
    if not key_present():
        raise ToolError("DEPENDENCY_MISSING", "TRIPO_API_KEY is not set", hint=KEY_HINT)
    if os.path.isfile(input):
        input = os.path.abspath(input)
    p = plan(input, scenario, then, model, seed, candidates, params)
    if not p.get("valid", True) or p.get("errors"):
        raise ToolError("BAD_ARGS", "tripo rejected the plan: " + "; ".join(map(str, p.get("errors") or []))[:400])
    estimate = p.get("generation_credits_estimate")
    if max_credits is not None and isinstance(estimate, (int, float)) and estimate > max_credits:
        raise ToolError("RESOURCE_LIMIT", f"estimated {estimate:g} credits > max_credits {max_credits:g}; nothing was submitted",
                        hint="raise --max_credits, lower --candidates, or drop texture/chain steps", details={"plan": p})
    warnings = [str(w) for w in p.get("warnings") or []]
    base = make_args(input, scenario, then, model, seed, candidates, params) + ["--yes"]
    journal = {"task_id": None, "input": input if not os.path.isabs(input) else os.path.basename(input),
               "model": p.get("model"), "credits_estimate": estimate, "submitted_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "status": "submitting", "cli": TRIPO_CLI_VERSION}
    chained = len(p.get("steps") or []) > 1 or (candidates or 1) > 1
    if chained:
        if not wait:
            raise ToolError("BAD_ARGS", "--wait false is not supported for chains / multiple candidates",
                            hint="drop --then/--scenario/--candidates, or let it wait")
        write_journal(out, journal)
        doc = run_json(base + ["-o", os.path.abspath(out), "--timeout", str(int(timeout_s))], timeout_s + 60, "tripo make")
        _check_status(doc, "tripo make")
        journal.update(task_id=doc.get("task_id"), status="downloaded", credits_consumed=doc.get("credits_consumed"),
                       files=doc.get("files"), output_dir=doc.get("output_dir"))
        write_journal(out, journal)
        files = [os.path.join(doc.get("output_dir") or out, f) if not os.path.isabs(f) else f for f in doc.get("files") or []]
        mstats, w = check_models(files)
        return {"outputs": files + [os.path.join(out, JOURNAL)],
                "stats": {"task_id": doc.get("task_id"), "status": doc.get("status"), "credits_estimate": estimate,
                          "credits_consumed": doc.get("credits_consumed"), "chained": True, **mstats},
                "warnings": warnings + w}
    sub = run_json(base + ["--no-wait"], 120.0, "tripo make --no-wait")
    task_id = sub.get("task_id")
    if not task_id:
        raise ToolError("PROCESSING_FAILED", "tripo accepted the request but returned no task id", details={"response": sub})
    journal.update(task_id=task_id, status="submitted")
    jpath = write_journal(out, journal)
    if not wait:
        return {"outputs": [jpath], "stats": {"task_id": task_id, "status": sub.get("status"), "credits_estimate": estimate},
                "warnings": warnings + [f"submitted only; finish with tripo.task --out {out} --wait --download"]}
    try:
        done = run_json(["task", "watch", task_id, "--timeout", str(int(timeout_s))], timeout_s + 60, "tripo task watch")
        _check_status(done, "tripo generate")
    except ToolError as e:
        if e.code == "PROCESSING_FAILED":  # terminal: record it so tripo.task / a human sees why
            journal.update(status="failed", error=e.message)
            write_journal(out, journal)
        raise  # TIMEOUT etc. keep status "submitted": the task may still finish and be resumed
    journal.update(status=str(done.get("status")), credits_consumed=done.get("credits_consumed"))
    write_journal(out, journal)
    files, mstats, w = fetch_artifacts(task_id, out, 600.0)
    journal.update(status="downloaded", files=[os.path.basename(f) for f in files])
    write_journal(out, journal)
    stats = {"task_id": task_id, "status": done.get("status"), "credits_estimate": estimate,
             "credits_consumed": done.get("credits_consumed"), "chained": False, **mstats}
    return {"outputs": files + [jpath], "stats": stats, "warnings": warnings + w}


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
    if not task_id:
        if not journal or not journal.get("task_id"):
            raise ToolError("BAD_ARGS", "no --task_id and no journaled task in --out",
                            hint="pass --task_id, or --out <dir used with tripo.generate>")
        task_id = journal["task_id"]
    if not re.fullmatch(r"[A-Za-z0-9@_\-]{1,80}", task_id):
        raise ToolError("BAD_ARGS", f"malformed task id {task_id!r}")
    if download and not out:
        raise ToolError("BAD_ARGS", "--download needs --out")
    if wait:
        doc = run_json(["task", "watch", task_id, "--timeout", str(int(timeout_s))], timeout_s + 60, "tripo task watch")
    else:
        doc = run_json(["task", "get", task_id], 60.0, "tripo task get")
    status = str(doc.get("status", "")).lower()
    outputs, warnings, stats = [], [], {**_task_view(doc), "journaled": bool(journal)}
    if journal is not None:
        journal.update(status=status, credits_consumed=doc.get("credits_consumed"))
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
                journal.update(status="downloaded", files=[os.path.basename(f) for f in files])
    if journal is not None:
        outputs.append(write_journal(out, journal))
    elif status in TERMINAL_FAIL:
        warnings.append(f"task ended with status {status!r}")
    return {"outputs": outputs, "stats": stats, "warnings": warnings}
