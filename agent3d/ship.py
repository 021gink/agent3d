"""Delivery gate and bundles: decide whether an asset can ship to a target, then package it with a verifiable manifest.

ship.check   one pass/fail verdict per target preset (web / mobile / xr), built on xr.readiness plus file size.
ship.bundle  copy the deliverables into a directory with manifest.json (bytes + SHA-256 per file, gate results);
             refuses to bundle a GLB that fails the gate unless --force.
ship.verify  re-hash a bundle against its manifest (detects truncated, edited, missing or extra files).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time

from .core import VERSION, P, ToolError, check_workspace, tool, write_atomic

SHIP_PRESETS = {
    "web": {"tri_budget": 300_000, "max_texture_px": 4096, "min_size_m": 0.001, "max_size_m": 1000.0, "max_mb": 20.0},
    "mobile": {"tri_budget": 100_000, "max_texture_px": 2048, "min_size_m": 0.001, "max_size_m": 1000.0, "max_mb": 10.0},
    "xr": {"tri_budget": 150_000, "max_texture_px": 2048, "min_size_m": 0.01, "max_size_m": 50.0, "max_mb": 25.0},
}
MANIFEST = "manifest.json"
MANIFEST_SCHEMA = "agent3d.bundle/1"


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def gate(path: str, preset: str, require_traits: bool = False) -> dict:
    from . import glbio, xr

    limits = dict(SHIP_PRESETS[preset])
    max_mb = limits.pop("max_mb")
    doc, blob = glbio.read_glb(path)
    r = xr.readiness(doc, blob, limits)
    size_mb = os.path.getsize(path) / 1e6
    r["checks"]["file_size"] = size_mb <= max_mb
    if size_mb > max_mb:
        r["errors"].append(f"file is {size_mb:.1f} MB > {max_mb:g} MB")
        r["hints"].append("post.decimate and/or downscale textures")
    if require_traits:
        r["checks"]["xr_traits"] = bool(r["summary"]["xr_traits"])
        if not r["summary"]["xr_traits"]:
            r["errors"].append("no node carries extras.xr traits")
            r["hints"].append('xr.traits --traits \'{"*": {"grab": true}}\'')
    if preset != "xr":
        # Floor contact matters when the asset is placed in the world, not on a web page.
        r["warnings"] = [w for w in r["warnings"] if "not on the floor" not in w]
    r["passed"] = not r["errors"]
    r.update(preset=preset, limits={**limits, "max_mb": max_mb}, bytes=os.path.getsize(path))
    return r


@tool("ship.check", level="usable",
      summary="Delivery gate for a GLB: one verdict for a target preset (web / mobile / xr) covering structure, scale, "
              "triangle + texture budgets, file size, self-contained resources and required extensions.",
      params=[P("input", "path_in", required=True, help=".glb"),
              P("preset", "str", "web", choices=sorted(SHIP_PRESETS)),
              P("require_traits", "bool", False, help="also require at least one node with extras.xr"),
              P("fail", "bool", False, help="raise INPUT_INVALID when the gate fails (for pipe.run)")],
      limits=["Geometry quality (floating parts, interpenetration, manifoldness) is qa.check's job; run it before shipping."])
def ship_check(input, preset, require_traits, fail):
    if os.path.splitext(input)[1].lower() != ".glb":
        raise ToolError("BAD_ARGS", "input must be .glb", hint="post.convert to .glb first")
    r = gate(input, preset, require_traits)
    if fail and not r["passed"]:
        raise ToolError("INPUT_INVALID", f"ship gate '{preset}' failed: " + "; ".join(r["errors"][:3]),
                        hint="; ".join(r["hints"][:3]) or None, details=r)
    stats = {k: r[k] for k in ("passed", "preset", "limits", "checks", "errors", "hints", "bytes")}
    stats.update(r["summary"])
    return {"outputs": [], "stats": stats, "warnings": r["warnings"]}


@tool("ship.bundle", level="usable",
      summary="Package deliverables into a directory with manifest.json (bytes + SHA-256 per file, agent3d version, gate "
              "verdict for every GLB). Refuses to bundle a GLB that fails the --preset gate unless --force.",
      params=[P("files", "json", required=True, help='JSON array of file paths, e.g. ["gear.glb", "gear.usdz", "sheet.png"]'),
              P("out_dir", "dir_out", required=True, help="bundle directory (must be empty or a previous bundle)"),
              P("name", "str", None, help="bundle name recorded in the manifest (default: out_dir basename)"),
              P("preset", "str", "web", choices=sorted(SHIP_PRESETS)),
              P("force", "bool", False, help="bundle even if a GLB fails the gate; the failure is recorded in the manifest")],
      limits=["Files are copied flat by basename; two inputs with the same basename are rejected."])
def ship_bundle(files, out_dir, name, preset, force):
    if not isinstance(files, list) or not files or not all(isinstance(f, str) and f for f in files):
        raise ToolError("BAD_ARGS", "files must be a non-empty JSON array of paths")
    seen = {}
    for f in files:
        check_workspace(f, "files[]")  # paths inside a JSON value bypass typed-parameter checks
        if not os.path.isfile(f):
            raise ToolError("INPUT_NOT_FOUND", f"file not found: {f}")
        base = os.path.basename(f)
        if base == MANIFEST:
            raise ToolError("BAD_ARGS", f"{MANIFEST} is reserved for the bundle manifest")
        if base in seen and os.path.realpath(seen[base]) != os.path.realpath(f):
            raise ToolError("BAD_ARGS", f"two inputs share the basename {base!r}: {seen[base]} and {f}")
        seen[base] = f
    existing = set(os.listdir(out_dir))
    if existing and MANIFEST not in existing:
        raise ToolError("BAD_ARGS", f"{out_dir} is not empty and is not a previous bundle",
                        hint="use an empty directory; a previous bundle (with manifest.json) is replaced in place")
    gates, warnings = {}, []
    for base, src in seen.items():
        if base.lower().endswith(".glb"):
            g = gate(src, preset)
            gates[base] = {"passed": g["passed"], "errors": g["errors"], "checks": g["checks"]}
            if not g["passed"]:
                if not force:
                    raise ToolError("INPUT_INVALID", f"{base} fails the '{preset}' gate: " + "; ".join(g["errors"][:3]),
                                    hint=("; ".join(g["hints"][:3]) or "fix the asset") + "; or pass --force", details=g)
                warnings.append(f"forced: {base} fails the '{preset}' gate ({'; '.join(g['errors'][:2])})")
    if MANIFEST in existing:  # replacing a previous bundle: drop files it listed that are no longer part of it
        try:
            with open(os.path.join(out_dir, MANIFEST), encoding="utf-8") as fh:
                old = {e["path"] for e in json.load(fh).get("files", [])}
        except (OSError, ValueError, KeyError, TypeError):
            raise ToolError("INPUT_INVALID", f"{out_dir}/{MANIFEST} is unreadable; refusing to touch the directory")
        for stale in old - set(seen):
            p = os.path.join(out_dir, os.path.basename(stale))
            if os.path.isfile(p):
                os.remove(p)
    entries = []
    for base, src in sorted(seen.items()):
        dst = os.path.join(out_dir, base)
        if os.path.realpath(src) != os.path.realpath(dst):
            tmp = f"{dst}.tmp{os.getpid()}"
            shutil.copyfile(src, tmp)
            os.replace(tmp, dst)
        entries.append({"path": base, "bytes": os.path.getsize(dst), "sha256": sha256_file(dst)})
    manifest = {"schema": MANIFEST_SCHEMA, "name": name or os.path.basename(os.path.abspath(out_dir)),
                "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "agent3d": VERSION,
                "preset": preset, "forced": bool(force and any(not g["passed"] for g in gates.values())),
                "files": entries, "gates": gates}
    mpath = os.path.join(out_dir, MANIFEST)
    write_atomic(mpath, (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))  # written last
    return {"outputs": [os.path.join(out_dir, e["path"]) for e in entries] + [mpath],
            "stats": {"files": len(entries), "bytes": sum(e["bytes"] for e in entries), "gates": gates,
                      "forced": manifest["forced"]},
            "warnings": warnings}


@tool("ship.verify", level="usable",
      summary="Verify a bundle against its manifest.json: every listed file present with matching size and SHA-256, and no "
              "unlisted files. --fail makes any mismatch an error.",
      params=[P("bundle", "dir_in", required=True, help="directory produced by ship.bundle"),
              P("fail", "bool", True, help="raise INPUT_INVALID on any mismatch")])
def ship_verify(bundle, fail):
    mpath = os.path.join(bundle, MANIFEST)
    if not os.path.isfile(mpath):
        raise ToolError("INPUT_NOT_FOUND", f"no {MANIFEST} in {bundle}")
    try:
        with open(mpath, encoding="utf-8") as f:
            m = json.load(f)
        listed = {e["path"]: e for e in m["files"]}
    except (ValueError, KeyError, TypeError) as e:
        raise ToolError("INPUT_INVALID", f"{MANIFEST} is malformed ({e})")
    if m.get("schema") != MANIFEST_SCHEMA:
        raise ToolError("INPUT_INVALID", f"unknown manifest schema {m.get('schema')!r}", hint=f"expected {MANIFEST_SCHEMA}")
    missing, changed = [], []
    for rel, e in listed.items():
        p = os.path.join(bundle, os.path.basename(rel))
        if not os.path.isfile(p):
            missing.append(rel)
        elif os.path.getsize(p) != e.get("bytes") or sha256_file(p) != e.get("sha256"):
            changed.append(rel)
    extra = sorted(set(os.listdir(bundle)) - set(listed) - {MANIFEST})
    ok = not (missing or changed or extra)
    stats = {"ok": ok, "files": len(listed), "missing": missing, "changed": changed, "extra": extra,
             "name": m.get("name"), "preset": m.get("preset"), "forced": m.get("forced")}
    if fail and not ok:
        raise ToolError("INPUT_INVALID", f"bundle does not match its manifest: {len(missing)} missing, {len(changed)} changed, "
                        f"{len(extra)} extra", details=stats)
    return {"outputs": [], "stats": stats, "warnings": [] if ok else [f"mismatch: {stats}"]}
