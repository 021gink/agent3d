#!/usr/bin/env python3
"""Package the agent3d working tree into public/agent3d-checkpoints/ after every finished task.

usage: python3 agent3d-dev/checkpoint.py <task-id> "<one-line note>"

Writes  public/agent3d-checkpoints/agent3d-ckpt-<UTC>-<task-id>.zip   (worktree + PROGRESS.md + checkpoint.py)
        public/agent3d-checkpoints/LATEST.json                          (pointer to the newest zip + its sha256)
        public/agent3d-checkpoints/HISTORY.jsonl                        (one line per checkpoint, append-only)

Restore:  unzip <zip> -d agent3d-dev   (yields agent3d-dev/agent3d, PROGRESS.md, checkpoint.py)
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
OUT_DIR = os.path.join(PROJECT, "public", "agent3d-checkpoints")
INCLUDE = ["agent3d", "PROGRESS.md", "checkpoint.py"]
SKIP_DIRS = {"__pycache__", ".git", ".pytest_cache", "node_modules", "_out", ".a3d_tmp"}
SKIP_SUFFIX = (".pyc",)
KEEP = 12  # older zips are pruned; HISTORY.jsonl keeps the record


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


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
    files = []
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for item in INCLUDE:
            src = os.path.join(HERE, item)
            if os.path.isfile(src):
                z.write(src, item)
                files.append(item)
                continue
            for d, ds, fs in os.walk(src):
                ds[:] = sorted(x for x in ds if x not in SKIP_DIRS)
                for f in sorted(fs):
                    if f.endswith(SKIP_SUFFIX):
                        continue
                    p = os.path.join(d, f)
                    rel = os.path.relpath(p, HERE)
                    z.write(p, rel)
                    files.append(rel)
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
