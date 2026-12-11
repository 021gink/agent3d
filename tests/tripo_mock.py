"""Local stand-in for the Tripo v3 API, enough for the real tripo-cli to plan, submit, poll and download.

    srv = start(model_glb_bytes, preview_png_bytes)   # -> MockTripo; srv.base_url, srv.log, srv.stop()

Point the CLI at it with TRIPO_API_BASE_URL=srv.base_url (host only: the CLI adds /v3). Behaviour switches, keyed on
the prompt text: "FAIL" -> the task ends with status "failed"; "BROKE" -> submission answers HTTP 402 (no credits).
A task reports "running" on its first poll and "success" afterwards. Never forwards anything to the real service.
"""
from __future__ import annotations

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class MockTripo:
    def __init__(self, files: dict[str, bytes]):
        self.files, self.tasks, self.log = files, {}, []
        self.lock = threading.Lock()
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                with mock.lock:
                    mock.log.append(("GET", self.path, bool(self.headers.get("Authorization"))))
                if self.path == "/v3/account/balance":
                    return self._json(200, {"code": 0, "data": {"balance": 1000, "frozen": 0}})
                if self.path.startswith("/v3/tasks/"):
                    tid = self.path.split("/")[3].split("?")[0]
                    with mock.lock:
                        t = mock.tasks.get(tid)
                        if t:
                            t["polls"] += 1
                    if not t:
                        return self._json(404, {"code": 2001, "message": "task not found"})
                    base = {"task_id": tid, "type": t["type"]}
                    if t["polls"] < 2:
                        return self._json(200, {"code": 0, "data": {**base, "status": "running", "progress": 50}})
                    if "FAIL" in str(t["payload"].get("prompt", "")):
                        return self._json(200, {"code": 0, "data": {**base, "status": "failed", "progress": 100}})
                    url = mock.base_url
                    return self._json(200, {"code": 0, "data": {
                        **base, "status": "success", "progress": 100, "credits_consumed": 110.0, "input": t["payload"],
                        "output": {"model_url": f"{url}/dl/model.glb", "rendered_image_url": f"{url}/dl/preview.png"}}})
                if self.path.startswith("/dl/"):
                    data = mock.files.get(self.path.split("/")[-1])
                    if data is None:
                        return self._json(404, {"code": 1004, "message": "no file"})
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self._json(404, {"code": 1004, "message": "no route " + self.path})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                with mock.lock:
                    mock.log.append(("POST", self.path, bool(self.headers.get("Authorization"))))
                if self.path == "/v3/files":
                    return self._json(200, {"code": 0, "data": {"file_token": "file_" + uuid.uuid4().hex}})
                if self.path.startswith(("/v3/generation/", "/v3/models/")):
                    try:
                        payload = json.loads(body or b"{}")
                    except json.JSONDecodeError:
                        return self._json(400, {"code": 1001, "message": "bad json"})
                    if "BROKE" in str(payload.get("prompt", "")):
                        return self._json(402, {"code": 2010, "message": "insufficient credits"})
                    tid = str(uuid.uuid4())
                    with mock.lock:
                        mock.tasks[tid] = {"type": self.path.split("/")[-1].replace("-", "_"), "payload": payload, "polls": 0}
                    return self._json(200, {"code": 0, "data": {"task_id": tid}})
                self._json(404, {"code": 1004, "message": "no route " + self.path})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def submissions(self) -> int:
        with self.lock:
            return sum(1 for m, p, _ in self.log if m == "POST" and p.startswith(("/v3/generation/", "/v3/models/")))

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def start(model_glb: bytes, preview_png: bytes) -> MockTripo:
    return MockTripo({"model.glb": model_glb, "preview.png": preview_png})


if __name__ == "__main__":  # manual use: serve ./model.glb and ./preview.png until Enter
    import sys

    with open("model.glb", "rb") as f1, open("preview.png", "rb") as f2:
        srv = start(f1.read(), f2.read())
    print(srv.base_url, flush=True)
    sys.stdin.readline()
    srv.stop()
