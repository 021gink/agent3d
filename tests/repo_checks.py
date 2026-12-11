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


# --------------------------------------------------------------------------- runner

CHECKS = {
    "shell_pipelines": check_shell_pipelines,
    "launcher_cpu_count": check_launcher_cpu_count,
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
