#!/usr/bin/env python3
"""Repository checks that a tool case cannot express: shell scripts, launchers, examples, docs.

    python tests/repo_checks.py [--only SUBSTR]        exit 1 when a check fails

tests/selftest.py runs them after the tool cases (not with --only). Each check returns a list of problems; an
empty list passes. Standard library only, so the file runs on a bare interpreter, before setup.sh. A check that
needs something optional (bash, git, the toolkit's own modules) raises Skip with the reason.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WALK_SKIP_DIRS = {".git", "__pycache__", "node_modules", ".pytest_cache", ".venv", "venv"}


class Skip(Exception):
    """Raised by a check that cannot run here; the message says what is missing."""


def read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def tracked_files() -> list[str]:
    """Repository files as POSIX relative paths: `git ls-files` in a checkout, a directory walk otherwise."""
    if os.path.exists(os.path.join(ROOT, ".git")) and shutil.which("git"):
        p = subprocess.run(["git", "-C", ROOT, "ls-files", "-z"], capture_output=True, timeout=60)
        if p.returncode == 0:
            # A file deleted in the working tree but not yet committed is still listed; it is not there to check.
            return sorted(f for f in p.stdout.decode("utf-8").split("\0") if f and os.path.isfile(os.path.join(ROOT, f)))
    out = []
    for d, dirs, files in os.walk(ROOT):
        dirs[:] = [x for x in dirs if x not in WALK_SKIP_DIRS]
        out += [os.path.relpath(os.path.join(d, f), ROOT).replace(os.sep, "/") for f in files]
    return sorted(out)


def shell_scripts() -> list[str]:
    out = []
    for rel in tracked_files():
        try:
            with open(os.path.join(ROOT, rel), "rb") as f:
                first = f.readline(200)
        except OSError:
            continue
        if re.match(rb"#!.*\b(ba)?sh\b", first):
            out.append(rel)
    return out


# --------------------------------------------------------------------------- shell scripts

# A reader that stops before its input ends. Under `set -o pipefail` the writer then dies of SIGPIPE and the
# pipeline fails although the reader succeeded: `ldconfig -p | grep -q libGL` reports an installed library as
# missing on a long listing, and `x="$(find ... | head -1)"` aborts a `set -e` script.
EARLY_EXIT_READER = re.compile(r"\|\s*(grep\s+(-[A-Za-z]*q[A-Za-z]*|--quiet|--silent)(\s|$)|head(\s|$))")


def check_shell_pipelines() -> list[str]:
    problems = []
    for rel in shell_scripts():
        text = read(rel)
        if "pipefail" not in text:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if not line.lstrip().startswith("#") and EARLY_EXIT_READER.search(line):
                problems.append(f"{rel}:{n}: pipeline into an early-exit reader under pipefail: {line.strip()[:110]}")
    return problems


def check_launcher_cpu_count() -> list[str]:
    """bin/a3d and bin/a3d-mcp export a usable OMP_NUM_THREADS where `nproc` does not exist (macOS, BusyBox)."""
    bash, dirname = shutil.which("bash"), shutil.which("dirname")
    if not bash or not dirname:
        raise Skip("needs bash and dirname on PATH")
    problems = []
    with tempfile.TemporaryDirectory(prefix="a3d_repo_") as td:
        bindir = os.path.join(td, "bin")  # a PATH with only what the launchers themselves call: no nproc, no sysctl
        os.mkdir(bindir)
        os.symlink(bash, os.path.join(bindir, "bash"))
        os.symlink(dirname, os.path.join(bindir, "dirname"))
        stub = os.path.join(td, "python_stub")  # stands in for the venv interpreter and reports what it was given
        with open(stub, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\nprintf "OMP_NUM_THREADS=[%s]\\n" "${OMP_NUM_THREADS-unset}"\n')
        os.chmod(stub, 0o755)
        base = {k: v for k, v in os.environ.items() if k != "OMP_NUM_THREADS"}
        base.update(PATH=bindir, A3D_PYTHON=stub, A3D_CACHE=td)
        for rel in ("bin/a3d", "bin/a3d-mcp"):
            for preset, want in ((None, r"[1-9][0-9]*"), ("", r"[1-9][0-9]*"), ("3", "3")):
                env = dict(base) if preset is None else {**base, "OMP_NUM_THREADS": preset}
                p = subprocess.run([bash, os.path.join(ROOT, rel)], capture_output=True, text=True, env=env, timeout=30)
                where = f"{rel} (OMP_NUM_THREADS {'unset' if preset is None else repr(preset)}, no nproc on PATH)"
                if p.returncode != 0:
                    problems.append(f"{where}: exit {p.returncode}: {p.stderr.strip()[:200]}")
                elif "not found" in p.stderr:
                    problems.append(f"{where}: shell error on stderr: {p.stderr.strip()[:200]}")
                elif not re.fullmatch(rf"OMP_NUM_THREADS=\[{want}\]", p.stdout.strip()):
                    problems.append(f"{where}: exported {p.stdout.strip()!r}, expected a positive integer")
    return problems


# --------------------------------------------------------------------------- examples and leftovers

TEXT_SUFFIXES = (".py", ".sh", ".js", ".mjs", ".html", ".json", ".toml", ".txt", ".yml", ".yaml", ".md")
# Files that quote the old paths on purpose: the audit log that describes the fixes, and this file's own pattern.
MACHINE_PATH_EXEMPT = {"AUDIT_TASKS.md", "tests/repo_checks.py"}
MACHINE_PATH = re.compile(r"/home/[a-z_][A-Za-z0-9_-]*/|/mnt/[a-z]/|/Users/[A-Za-z0-9._-]+/|/tmp/_deb\b|\b[A-Za-z]:\\\\")


def text_files() -> list[str]:
    return [f for f in tracked_files() if f.endswith(TEXT_SUFFIXES) and "/three/" not in f]  # vendored three.js


def check_machine_paths() -> list[str]:
    """No author-machine absolute paths (/home/<user>/, /mnt/<drive>/, C:\\) in scripts, args files or docs."""
    problems = []
    for rel in text_files():
        if rel in MACHINE_PATH_EXEMPT:
            continue
        for n, line in enumerate(read(rel).splitlines(), 1):
            m = MACHINE_PATH.search(line)
            if m:
                problems.append(f"{rel}:{n}: machine-specific path {m.group(0)!r}: {line.strip()[:110]}")
    return problems


IMPORTMAP = re.compile(r'<script\s+type="importmap"\s*>(.*?)</script>', re.S)
PINNED_CDN = re.compile(r"^https://[^/]+/npm/[^/@]+@\d+\.\d+\.\d+/")
# Templates whose ./three/ is written (vendored) or rewritten to the CDN when web.package builds a folder.
IMPORTMAP_TEMPLATES = {"agent3d/web_assets/index.html"}


def check_html_importmaps() -> list[str]:
    """Every import-map target of a tracked page exists in the repository or is a version-pinned CDN URL."""
    import json

    problems = []
    for rel in tracked_files():
        if not rel.endswith(".html") or rel in IMPORTMAP_TEMPLATES:
            continue
        for block in IMPORTMAP.findall(read(rel)):
            try:
                imports = json.loads(block).get("imports", {})
            except ValueError as e:
                problems.append(f"{rel}: import map is not JSON: {e}")
                continue
            for spec, target in imports.items():
                if target.startswith(("http://", "https://")):
                    if not PINNED_CDN.match(target):
                        problems.append(f"{rel}: {spec!r} -> {target}: CDN URL without an exact version")
                    continue
                path = os.path.normpath(os.path.join(ROOT, os.path.dirname(rel), target))
                if not (os.path.isdir(path) if target.endswith("/") else os.path.isfile(path)):
                    problems.append(f"{rel}: {spec!r} -> {target}: not in the repository")
    return problems


def check_gitignore_outputs() -> list[str]:
    """Default output folders of the examples, checkpoint.py and install.sh are ignored, the sources are not."""
    if not (os.path.exists(os.path.join(ROOT, ".git")) and shutil.which("git")):
        raise Skip("needs a git checkout")
    ignored = ["out/x.glb", "examples/deepseek/out/x.glb", "examples/deepseek/scripts/tower.forma",
               "examples/deepseek/exp/x.png", "examples/deepseek/web/_probe/t2.png",
               "examples/deepseek/web/_probe1080/t2.png", ".checkpoints/LATEST.json", ".tripo/last.json",
               ".cursor/rules/agent3d.mdc"]
    kept = ["examples/deepseek/build.py", "examples/deepseek/web/_args.json", "examples/geneva/build/geneva.glb",
            "checkpoint.py", "tests/repo_checks.py"]
    problems = []
    p = subprocess.run(["git", "-C", ROOT, "check-ignore", "--no-index", *ignored, *kept],
                       capture_output=True, text=True, timeout=30)
    hit = set(p.stdout.split())
    problems += [f"{x}: should be ignored by .gitignore" for x in ignored if x not in hit]
    problems += [f"{x}: is ignored but is a source file" for x in kept if x in hit]
    return problems


def check_checkpoint_layout() -> list[str]:
    """checkpoint.py packs this repository (relative paths, executable bits kept) into a folder it skips itself."""
    import zipfile

    problems = []
    with tempfile.TemporaryDirectory(prefix="a3d_ckpt_") as td:
        env = {**os.environ, "A3D_CHECKPOINT_DIR": td}
        p = subprocess.run([sys.executable, os.path.join(ROOT, "checkpoint.py"), "repo-check", "probe"],
                           capture_output=True, text=True, env=env, timeout=300)
        if p.returncode != 0:
            return [f"checkpoint.py exit {p.returncode}: {p.stderr.strip()[-300:]}"]
        zips = [f for f in os.listdir(td) if f.endswith(".zip")]
        if len(zips) != 1 or not os.path.isfile(os.path.join(td, "LATEST.json")):
            return [f"expected one zip + LATEST.json in A3D_CHECKPOINT_DIR, got {sorted(os.listdir(td))}"]
        with zipfile.ZipFile(os.path.join(td, zips[0])) as z:
            info = {i.filename: i for i in z.infolist()}
        for need in ("agent3d/core.py", "bin/a3d", "tests/selftest.py", "checkpoint.py"):
            if need not in info:
                problems.append(f"{need} missing from the checkpoint (paths must be relative to the repository root)")
        for exe in ("bin/a3d", "bin/a3d-mcp"):
            if exe in info and not (info[exe].external_attr >> 16) & 0o100:
                problems.append(f"{exe}: executable bit not recorded in the zip")
        bad = [n for n in info if n.startswith((".checkpoints/", "..")) or "/__pycache__/" in n]
        if bad:
            problems.append(f"checkpoint packs its own output or caches: {bad[:3]}")
    src = read("checkpoint.py")
    if 'os.path.join(ROOT, ".checkpoints")' not in src:
        problems.append("checkpoint.py: default output is no longer <repo>/.checkpoints")
    return problems


# (copy served by a page, authoritative build output) pairs that the example's own export step keeps identical.
EXAMPLE_COPIES = [("examples/geneva/web/model/geneva.glb", "examples/geneva/build/geneva.glb")]


def check_example_assets() -> list[str]:
    """Checked-in copies of example builds match the build output they were copied from."""
    import filecmp

    return [f"{copy} differs from {src}: rerun the example's export step"
            for copy, src in EXAMPLE_COPIES
            if not filecmp.cmp(os.path.join(ROOT, copy), os.path.join(ROOT, src), shallow=False)]


def _module_unused_imports(tree) -> list[tuple[int, str]]:
    import ast

    imported: dict[str, int] = {}
    for node in tree.body:  # module level only: function-local imports are rare here and read in place
        if isinstance(node, ast.Import):
            for a in node.names:
                imported[a.asname or a.name.split(".")[0]] = node.lineno
        elif isinstance(node, ast.ImportFrom) and node.module != "__future__":
            for a in node.names:
                if a.name != "*":
                    imported[a.asname or a.name] = node.lineno
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    exported = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "__all__" for t in node.targets):
            exported |= {getattr(e, "value", None) for e in getattr(node.value, "elts", [])}
    return sorted((ln, name) for name, ln in imported.items() if name not in used and name not in exported)


def check_unused_imports() -> list[str]:
    """Module-level imports that nothing uses (a `# noqa` on the line keeps an intentional side-effect import)."""
    import ast

    problems = []
    for rel in tracked_files():
        if not rel.endswith(".py") or rel.endswith("__init__.py"):
            continue
        text = read(rel)
        lines = text.splitlines()
        for ln, name in _module_unused_imports(ast.parse(text, rel)):
            if "noqa" not in lines[ln - 1]:
                problems.append(f"{rel}:{ln}: '{name}' imported but unused")
    return problems


# --------------------------------------------------------------------------- documentation

def _registry():
    """(tools from agent3d.core.list_tools(), agent3d.ship) or Skip on an interpreter without the toolkit deps."""
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    try:
        from agent3d import ship
        from agent3d.core import list_tools

        return list_tools(), ship  # list_tools() imports every tool module (numpy, trimesh, ...)
    except ImportError as e:
        raise Skip(f"needs the toolkit venv ({e})") from None


def check_docs_registry() -> list[str]:
    """README groups, references/pipeline.md and SKILL.md budgets agree with the tool registry and ship gates."""
    tools, ship = _registry()
    problems = []
    readme, pipeline, skill = read("README.md"), read("skills/agent3d/references/pipeline.md"), read("skills/agent3d/SKILL.md")
    groups = re.search(r"^## Tool groups\n(.*?)^## ", readme, re.S | re.M)
    rows = set(re.findall(r"^\| `([a-z0-9]+)\.\*` \|", groups.group(1) if groups else "", re.M))
    for cat in sorted({t["name"].split(".")[0] for t in tools}):
        if cat not in rows:
            problems.append(f"README.md: tool group `{cat}.*` has no row in '## Tool groups'")
    for cat in sorted(rows - {t["name"].split(".")[0] for t in tools}):
        problems.append(f"README.md: row `{cat}.*` names a group with no registered tool")
    listed = set(re.findall(r"`([a-z0-9]+\.[a-z0-9_]+)`", pipeline))
    for t in tools:
        if t["name"] not in listed:
            problems.append(f"skills/agent3d/references/pipeline.md: {t['name']} missing from the tool map")
    known = {t["name"] for t in tools}
    for name in sorted(n for n in listed if n.split(".")[0] in {t["name"].split(".")[0] for t in tools} and n not in known):
        problems.append(f"skills/agent3d/references/pipeline.md: `{name}` is not a registered tool")
    web = ship.SHIP_PRESETS["web"]
    m = re.search(r"Web budget: <=? ?(\d+)k triangles", skill)
    if not m:
        problems.append("skills/agent3d/SKILL.md: no 'Web budget: <= Nk triangles' line")
    elif int(m.group(1)) * 1000 != web["tri_budget"]:
        problems.append(f"skills/agent3d/SKILL.md: web budget {m.group(1)}k != ship.check web gate {web['tri_budget']}")
    return problems


def check_docs_envelope() -> list[str]:
    """The README success / failure envelopes have exactly the keys a real call returns."""
    import json

    _registry()
    from agent3d.core import run

    readme = read("README.md")
    m = re.search(r"same envelope:\s*```json\n(\{.*?\})\n```\s*Failures return `(\{.*?\})`", readme, re.S)
    if not m:
        return ["README.md: envelope example block not found after 'returns the same envelope:'"]
    doc_ok, doc_err = json.loads(m.group(1)), json.loads(m.group(2))
    with tempfile.TemporaryDirectory(prefix="a3d_env_") as td:
        real_ok = run("gen.primitive", shape="box", out=os.path.join(td, "part.glb"))
        real_err = run("post.inspect", input=os.path.join(td, "missing.glb"))
    problems = []
    for what, doc, real in (("success", doc_ok, real_ok), ("failure", doc_err, real_err)):
        if set(doc) != set(real):
            problems.append(f"README.md {what} envelope keys {sorted(doc)} != real {sorted(real)}")
    if set(doc_err.get("error", {})) != set(real_err.get("error", {})):
        problems.append(f"README.md error keys {sorted(doc_err.get('error', {}))} != real {sorted(real_err.get('error', {}))}")
    return problems


def check_mcp_read_only() -> list[str]:
    """No tool that can write a file is advertised to MCP clients with readOnlyHint (qa.check --report, live.validate --out)."""
    tools, _ship = _registry()
    from agent3d import mcp_server

    by_name = {t["name"]: t for t in tools}
    problems = [f"READ_ONLY_TOOLS names unknown tool {n}" for n in sorted(mcp_server.READ_ONLY_TOOLS - set(by_name))]
    specs, _names = mcp_server.tool_specs()
    for s in specs:
        t = by_name[s["title"]]
        outs = [p["name"] for p in t["params"] if p["type"] in ("path_out", "dir_out")]
        if s["annotations"]["readOnlyHint"] and outs:
            problems.append(f"{t['name']}: readOnlyHint but writes {outs}")
    return problems


# --------------------------------------------------------------------------- runner

CHECKS = {
    "shell_pipelines": check_shell_pipelines,
    "launcher_cpu_count": check_launcher_cpu_count,
    "machine_paths": check_machine_paths,
    "html_importmaps": check_html_importmaps,
    "gitignore_outputs": check_gitignore_outputs,
    "checkpoint_layout": check_checkpoint_layout,
    "unused_imports": check_unused_imports,
    "docs_registry": check_docs_registry,
    "docs_envelope": check_docs_envelope,
    "mcp_read_only": check_mcp_read_only,
    "example_assets": check_example_assets,
}


def run_all(only: str = "") -> dict[str, dict]:
    """-> {name: {"status": PASS | FAIL | SKIP, "problems": [...], "skipped_because": str}} in declaration order."""
    out = {}
    for name, fn in CHECKS.items():
        if only and only not in name:
            continue
        try:
            problems = fn()
            out[name] = {"status": "FAIL" if problems else "PASS", "problems": problems}
        except Skip as e:
            out[name] = {"status": "SKIP", "problems": [], "skipped_because": str(e)}
        except Exception as e:  # noqa: BLE001  (a crashing check is a failing check, not a crashing suite)
            out[name] = {"status": "FAIL", "problems": [f"check crashed: {e.__class__.__name__}: {e}"]}
    return out


def report(results: dict[str, dict]) -> int:
    """Print one line per check (plus its problems) and return the number of failed checks."""
    for name, r in results.items():
        note = f"  {r['skipped_because']}" if r["status"] == "SKIP" else ""
        print(f"{r['status']} repo:{name}{note}", flush=True)
        for p in r["problems"]:
            print(f"     {p}", flush=True)
    return sum(r["status"] == "FAIL" for r in results.values())


def main() -> int:
    only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv[1:-1] else ""
    return 1 if report(run_all(only)) else 0


if __name__ == "__main__":
    sys.exit(main())
