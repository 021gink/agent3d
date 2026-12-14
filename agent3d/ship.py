"""Delivery gate and bundles: decide whether an asset can ship to a target, then package it with a verifiable manifest.

ship.check   one pass/fail verdict per target preset (web / mobile / xr), built on xr.readiness plus file size.
ship.bundle  copy the deliverables into a directory with manifest.json (bytes + SHA-256 per file, gate results);
             refuses to bundle a GLB that fails the gate unless --force.
ship.verify  re-hash a bundle against its manifest (detects truncated, edited, missing or extra files).
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time

from .core import VERSION, P, ToolError, check_workspace, sha256_file, tool, write_atomic

SHIP_PRESETS = {
    "web": {"tri_budget": 300_000, "max_texture_px": 4096, "min_size_m": 0.001, "max_size_m": 1000.0, "max_mb": 20.0},
    "mobile": {"tri_budget": 100_000, "max_texture_px": 2048, "min_size_m": 0.001, "max_size_m": 1000.0, "max_mb": 10.0},
    "xr": {"tri_budget": 150_000, "max_texture_px": 2048, "min_size_m": 0.01, "max_size_m": 50.0, "max_mb": 25.0},
}
MANIFEST = "manifest.json"
MANIFEST_SCHEMA = "agent3d.bundle/1"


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
      summary="Package deliverables into a directory with manifest.json (actual copied bytes + SHA-256, agent3d version, gate "
              "verdict for every GLB). Refuses to replace an invalid bundle or to publish files that fail the gate unless --force.",
      params=[P("files", "json", required=True, container="array", help='JSON array of file paths, e.g. ["gear.glb", "gear.usdz", "sheet.png"]'),
              P("out_dir", "dir_out", required=True, help="bundle directory (must be empty or a verified previous bundle)"),
              P("name", "str", None, help="bundle name recorded in the manifest (default: out_dir basename)"),
              P("preset", "str", "web", choices=sorted(SHIP_PRESETS)),
              P("force", "bool", False, help="bundle even if a GLB fails the gate; the failure is recorded in the manifest"),
              P("require_traits", "bool", False, help="require at least one extras.xr trait on every GLB")],
      limits=["Files are copied flat by basename; duplicate entries and basenames are rejected.",
              "A prior bundle is replaced as a whole only after the staged copy and manifest verify successfully."])
def ship_bundle(files, out_dir, name, preset, force, require_traits):
    if not isinstance(files, list) or not files or not all(isinstance(f, str) and f for f in files):
        raise ToolError("BAD_ARGS", "files must be a non-empty JSON array of paths")
    seen = {}
    for f in files:
        check_workspace(f, "files[]")  # paths inside a JSON value bypass typed-parameter checks
        if not os.path.isfile(f):
            raise ToolError("INPUT_NOT_FOUND", f"file not found: {f}")
        base = os.path.basename(os.path.normpath(f))
        if base in ("", ".", "..") or "\0" in base or base.casefold() == MANIFEST.casefold():
            raise ToolError("BAD_ARGS", f"invalid or reserved bundle filename {base!r}")
        key = base.casefold()  # reject names that collide on case-insensitive filesystems too
        if key in seen:
            raise ToolError("BAD_ARGS", f"duplicate bundle entry {base!r}: {seen[key][1]} and {f}")
        seen[key] = (base, f)

    target = os.path.abspath(out_dir)
    parent = os.path.dirname(target)
    had_previous = os.path.lexists(target)
    if had_previous:
        if os.path.islink(target) or not os.path.isdir(target):
            raise ToolError("BAD_ARGS", f"bundle target {target!r} must be a real directory")
        existing = os.listdir(target)
        if existing and MANIFEST not in existing:
            raise ToolError("BAD_ARGS", f"{target} is not empty and is not a verified previous bundle",
                            hint="use an empty directory or a bundle that passes ship.verify")
        if existing:
            previous = _bundle_report(target)
            if not previous["ok"]:
                raise ToolError("INPUT_INVALID", f"existing bundle {target} is not intact; refusing to replace it",
                                details=previous)

    source_fingerprints = {base: (os.path.getsize(src), sha256_file(src)) for base, src in seen.values()}
    gates, warnings = {}, []
    os.makedirs(parent, exist_ok=True)
    prefix = "." + (os.path.basename(target.rstrip(os.sep)) or "bundle")
    stage = tempfile.mkdtemp(prefix=prefix + ".stage-", dir=parent)
    backup = None
    try:
        entries = []
        for base, src in sorted(seen.values()):
            source_bytes, source_hash = source_fingerprints[base]
            dst = os.path.join(stage, base)
            try:
                shutil.copyfile(src, dst)
            except OSError as exc:
                raise ToolError("PROCESSING_FAILED", f"failed to stage {base!r}: {exc}",
                                details={"source": src, "staged_path": dst}) from exc
            delivered_bytes, delivered_hash = os.path.getsize(dst), sha256_file(dst)
            if delivered_bytes != source_bytes or delivered_hash != source_hash:
                raise ToolError("PROCESSING_FAILED", f"staged bytes for {base!r} do not match the source",
                                details={"source_bytes": source_bytes, "delivered_bytes": delivered_bytes,
                                         "source_sha256": source_hash, "delivered_sha256": delivered_hash})
            entries.append({"path": base, "bytes": delivered_bytes, "sha256": delivered_hash})
            if base.lower().endswith(".glb"):
                g = gate(dst, preset, require_traits=require_traits)
                gates[base] = {"passed": g["passed"], "errors": g["errors"], "checks": g["checks"]}
                if not g["passed"]:
                    if not force:
                        raise ToolError("INPUT_INVALID", f"{base} fails the '{preset}' gate: " + "; ".join(g["errors"][:3]),
                                        hint=("; ".join(g["hints"][:3]) or "fix the asset") + "; or pass --force", details=g)
                    warnings.append(f"forced: {base} fails the '{preset}' gate ({'; '.join(g['errors'][:2])})")

        manifest = {"schema": MANIFEST_SCHEMA, "name": name or os.path.basename(target),
                    "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "agent3d": VERSION,
                    "preset": preset, "forced": bool(force and any(not g["passed"] for g in gates.values())),
                    "files": entries, "gates": gates}
        mpath = os.path.join(stage, MANIFEST)
        write_atomic(mpath, (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
        staged_check = _bundle_report(stage)
        if not staged_check["ok"]:
            raise ToolError("PROCESSING_FAILED", "staged bundle failed its own manifest verification", details=staged_check)

        if os.path.lexists(target):
            backup = tempfile.mkdtemp(prefix=prefix + ".backup-", dir=parent)
            os.rmdir(backup)
            try:
                os.replace(target, backup)
            except OSError as exc:
                raise ToolError("PROCESSING_FAILED", f"could not move the previous bundle to a rollback point: {exc}",
                                details={"target": target, "backup": backup}) from exc
        try:
            os.replace(stage, target)
            stage = None
        except OSError as exc:
            rollback_error = None
            if backup is not None:
                try:
                    os.replace(backup, target)
                    backup = None
                except OSError as restore_exc:
                    rollback_error = str(restore_exc)
            if backup is None:
                recovery = "previous bundle restored" if had_previous and rollback_error is None else "no previous bundle existed; target was not published"
            else:
                recovery = f"rollback failed ({rollback_error}); previous bundle is preserved at {backup}"
            raise ToolError("PROCESSING_FAILED", f"bundle commit failed: {exc}; {recovery}",
                            details={"target": target, "backup": backup, "rollback_error": rollback_error}) from exc
        if backup is not None:
            try:
                shutil.rmtree(backup)
                backup = None
            except OSError as exc:
                warnings.append(f"new bundle committed; previous bundle backup could not be removed: {backup} ({exc})")
    except ToolError:
        raise
    except OSError as exc:
        raise ToolError("PROCESSING_FAILED", f"bundle staging failed: {exc}", details={"target": target}) from exc
    finally:
        if stage is not None and os.path.isdir(stage):
            shutil.rmtree(stage, ignore_errors=True)

    return {"outputs": [os.path.join(target, e["path"]) for e in entries] + [os.path.join(target, MANIFEST)],
            "stats": {"files": len(entries), "bytes": sum(e["bytes"] for e in entries), "gates": gates,
                      "forced": manifest["forced"], "require_traits": bool(require_traits)},
            "warnings": warnings}


def _bundle_report(bundle: str) -> dict:
    """Read and verify a bundle without throwing for ordinary missing / changed / extra file states."""
    if os.path.islink(bundle) or not os.path.isdir(bundle):
        raise ToolError("INPUT_NOT_FOUND", f"bundle directory not found or is a symlink: {bundle}")
    mpath = os.path.join(bundle, MANIFEST)
    if os.path.islink(mpath) or not os.path.isfile(mpath):
        raise ToolError("INPUT_NOT_FOUND", f"no regular {MANIFEST} in {bundle}")
    try:
        with open(mpath, encoding="utf-8") as f:
            manifest = json.load(f)
    except (OSError, ValueError) as exc:
        raise ToolError("INPUT_INVALID", f"{MANIFEST} is malformed ({exc})") from exc
    if not isinstance(manifest, dict):
        raise ToolError("INPUT_INVALID", f"{MANIFEST} must contain an object")
    if manifest.get("schema") != MANIFEST_SCHEMA:
        raise ToolError("INPUT_INVALID", f"unknown manifest schema {manifest.get('schema')!r}",
                        hint=f"expected {MANIFEST_SCHEMA}")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise ToolError("INPUT_INVALID", f"{MANIFEST}.files must be a non-empty array")
    listed = {}
    for index, entry in enumerate(files):
        if not isinstance(entry, dict):
            raise ToolError("INPUT_INVALID", f"{MANIFEST}.files[{index}] must be an object")
        rel, size, digest = entry.get("path"), entry.get("bytes"), entry.get("sha256")
        if (not isinstance(rel, str) or not rel or rel in (".", "..") or "\0" in rel
                or rel.casefold() == MANIFEST.casefold() or os.path.basename(rel) != rel
                or "/" in rel or "\\" in rel):
            raise ToolError("INPUT_INVALID", f"{MANIFEST}.files[{index}].path must be a flat, non-reserved filename")
        if rel.casefold() in listed:
            raise ToolError("INPUT_INVALID", f"{MANIFEST} contains duplicate file entry {rel!r}")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ToolError("INPUT_INVALID", f"{MANIFEST}.files[{index}].bytes must be a non-negative integer")
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest.lower()):
            raise ToolError("INPUT_INVALID", f"{MANIFEST}.files[{index}].sha256 must be a 64-digit hexadecimal digest")
        listed[rel.casefold()] = {"path": rel, "bytes": size, "sha256": digest.lower()}

    missing, changed = [], []
    for entry_key, entry in listed.items():
        rel = entry["path"]
        path = os.path.join(bundle, rel)
        if os.path.islink(path) or not os.path.isfile(path):
            missing.append(rel)
        elif os.path.getsize(path) != entry["bytes"] or sha256_file(path) != entry["sha256"]:
            changed.append(rel)
    listed_names = {entry["path"].casefold() for entry in listed.values()}
    extra = sorted(name for name in os.listdir(bundle)
                   if name.casefold() not in listed_names and name.casefold() != MANIFEST.casefold())
    ok = not (missing or changed or extra)
    return {"ok": ok, "files": len(listed), "missing": missing, "changed": changed, "extra": extra,
            "name": manifest.get("name"), "preset": manifest.get("preset"), "forced": manifest.get("forced")}


@tool("ship.verify", level="usable",
      summary="Verify a bundle against its manifest.json: every listed file present with matching size and SHA-256, and no "
              "unlisted files. --fail makes any mismatch an error.",
      params=[P("bundle", "dir_in", required=True, help="directory produced by ship.bundle"),
              P("fail", "bool", True, help="raise INPUT_INVALID on any mismatch")])
def ship_verify(bundle, fail):
    stats = _bundle_report(bundle)
    if fail and not stats["ok"]:
        raise ToolError("INPUT_INVALID", f"bundle does not match its manifest: {len(stats['missing'])} missing, "
                        f"{len(stats['changed'])} changed, {len(stats['extra'])} extra", details=stats)
    return {"outputs": [], "stats": stats, "warnings": [] if stats["ok"] else [f"mismatch: {stats}"]}
