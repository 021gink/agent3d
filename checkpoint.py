#!/usr/bin/env python3
"""Package this working tree into a checkpoint zip after a finished task.

usage: python3 checkpoint.py <task-id> "<one-line note>"

Writes  <out>/agent3d-ckpt-<UTC>-<task-id>.zip   (every file of the repository, paths relative to its root)
        <out>/LATEST.json                          (pointer to the newest zip + its sha256)
        <out>/HISTORY.jsonl                        (one line per checkpoint, append-only)
<out> is $A3D_CHECKPOINT_DIR, default .checkpoints/ in the repository (ignored by git, never packed itself).

File modes are stored, so `unzip` (Info-ZIP) restores the executable bit of bin/a3d, bin/a3d-mcp and the shell
scripts. `python -m zipfile -e` and Windows Expand-Archive drop it: run `chmod +x bin/* integrations/install.sh
setup.sh _run.sh` afterwards, or `git checkout -- .` in a clone.

Restore:  unzip <zip> -d agent3d
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.abspath(os.environ.get("A3D_CHECKPOINT_DIR") or os.path.join(ROOT, ".checkpoints"))
SKIP_DIRS = {"__pycache__", ".pytest_cache", "node_modules", ".checkpoints", ".tripo", ".venv", "venv"}
SKIP_SUFFIX = (".pyc",)
KEEP = 12  # older zips are pruned; HISTORY.jsonl keeps the record


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def tree_files() -> list[str]:
    """Every file under ROOT (including .git, so a restored checkpoint is a working clone), minus caches."""
    out = []
    for d, ds, fs in os.walk(ROOT):
        ds[:] = sorted(x for x in ds if x not in SKIP_DIRS and os.path.join(d, x) != OUT_DIR)
        out += [os.path.relpath(os.path.join(d, f), ROOT) for f in sorted(fs) if not f.endswith(SKIP_SUFFIX)]
    return out


def main() -> int:
    if len(sys.argv) < 2 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}", sys.argv[1]):
        print(__doc__, file=sys.stderr)
        return 2
    task, note = sys.argv[1], " ".join(sys.argv[2:])
    os.makedirs(OUT_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    name = f"agent3d-ckpt-{stamp}-{task}.zip"
    dest = os.path.join(OUT_DIR, name)
    tmp = dest + ".part"
    files = tree_files()
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for rel in files:
            z.write(os.path.join(ROOT, rel), rel.replace(os.sep, "/"))  # write() records st_mode in external_attr
    os.replace(tmp, dest)  # a half-written zip never carries the final name
    digest = sha256(dest)
    rec = {"zip": name, "task": task, "note": note, "utc": stamp, "files": len(files),
           "bytes": os.path.getsize(dest), "sha256": digest}
    with open(os.path.join(OUT_DIR, "HISTORY.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    latest = os.path.join(OUT_DIR, "LATEST.json")
    with open(latest + ".part", "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=2)
    os.replace(latest + ".part", latest)
    zips = sorted(x for x in os.listdir(OUT_DIR) if x.startswith("agent3d-ckpt-") and x.endswith(".zip"))
    for old in zips[:-KEEP]:
        os.remove(os.path.join(OUT_DIR, old))
    print(json.dumps(rec, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
