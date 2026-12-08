"""ext.image_to_3d: hosted generative image->3D (TRELLIS / Hunyuan3D class) via fal.ai queue API.

Status in this sandbox: UNAVAILABLE - no FAL_KEY is configured. The adapter fails closed before any
network call. The request/response shapes follow fal's documented queue protocol and the published
fal-ai/trellis schema (input: image_url; output: model_mesh.url), but have NOT been exercised end-to-end here.
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import shutil
import time
import urllib.error
import urllib.request

from .core import P, ToolError, log, tool

QUEUE = "https://queue.fal.run"
MODELS = {
    "trellis": {"endpoint": "fal-ai/trellis", "mesh_key": "model_mesh"},
}


def _req(method, url, key, body=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method,
                               headers={"Authorization": f"Key {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        msg = e.read().decode(errors="replace")[:800]
        code = "EXTERNAL_UNAVAILABLE" if e.code in (401, 403, 429, 500, 502, 503) else "PROCESSING_FAILED"
        raise ToolError(code, f"fal HTTP {e.code}", details={"body": msg})
    except urllib.error.URLError as e:
        raise ToolError("EXTERNAL_UNAVAILABLE", f"cannot reach fal: {e.reason}")


@tool("ext.image_to_3d", level="unavailable", runs_locally=False,
      summary="Hosted image->3D generation (TRELLIS on fal.ai): textured GLB, far better than any CPU option. Requires FAL_KEY; currently NOT configured, so it returns EXTERNAL_UNAVAILABLE.",
      requires=["env FAL_KEY (fal.ai account, paid per request)", "outbound HTTPS to queue.fal.run (reachable from this sandbox)"],
      limits=["UNVERIFIED end-to-end: written against fal's documented queue API but never run with a real key here.",
              "Sends your image to a third party. Non-deterministic unless `seed` is honored by the provider.",
              "Typical latency 20-90 s; billed per call."],
      params=[P("input", "path_in", required=True), P("out", "path_out", required=True, help=".glb"),
              P("model", "str", "trellis", choices=sorted(MODELS)), P("seed", "int", 0),
              P("timeout", "int", 600, min=30, max=3600)])
def image_to_3d(input, out, model, seed, timeout):
    key = os.environ.get("FAL_KEY", "").strip()
    if not key:
        raise ToolError("EXTERNAL_UNAVAILABLE", "FAL_KEY is not set; hosted image->3D is disabled",
                        hint="set FAL_KEY in the environment, or use img.triposr (local CPU, experimental)")
    if not out.lower().endswith(".glb"):
        raise ToolError("BAD_ARGS", "out must be .glb")
    spec = MODELS[model]
    mime = mimetypes.guess_type(input)[0] or "image/png"
    with open(input, "rb") as f:
        data_uri = f"data:{mime};base64," + base64.b64encode(f.read()).decode()
    sub = _req("POST", f"{QUEUE}/{spec['endpoint']}", key, {"image_url": data_uri, "seed": int(seed)})
    status_url, response_url = sub.get("status_url"), sub.get("response_url")
    if not status_url or not response_url:
        raise ToolError("PROCESSING_FAILED", "unexpected fal submit response", details={"response": sub})
    t0 = time.time()
    while True:
        st = _req("GET", status_url, key)
        s = st.get("status")
        if s == "COMPLETED":
            break
        if s not in ("IN_QUEUE", "IN_PROGRESS"):
            raise ToolError("PROCESSING_FAILED", f"fal status {s}", details={"response": st})
        if time.time() - t0 > timeout:
            raise ToolError("TIMEOUT", f"fal job not done after {timeout}s", details={"status_url": status_url})
        time.sleep(3)
    res = _req("GET", response_url, key)
    url = (res.get(spec["mesh_key"]) or {}).get("url")
    if not url:
        raise ToolError("PROCESSING_FAILED", "fal result has no mesh url", details={"response": res})
    log(f"downloading {url}")
    # urlretrieve has no timeout and lets URLError escape to the generic handler as INTERNAL.
    try:
        resp = urllib.request.urlopen(url, timeout=min(timeout, 300))
    except urllib.error.HTTPError as e:
        raise ToolError("EXTERNAL_UNAVAILABLE", f"mesh download failed: HTTP {e.code}", details={"url": url})
    except urllib.error.URLError as e:
        raise ToolError("EXTERNAL_UNAVAILABLE", f"mesh download failed: {e.reason}", details={"url": url})
    with resp, open(out, "wb") as f:
        shutil.copyfileobj(resp, f)
    from . import meshio

    return {"outputs": [out], "stats": {"provider": "fal", "model": spec["endpoint"], **meshio.stats(meshio.load_mesh(out))}}
