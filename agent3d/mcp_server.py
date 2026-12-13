"""Model Context Protocol server (stdio, JSON-RPC 2.0, no SDK dependency).

  bin/a3d-mcp                          all tool groups
  A3D_MCP_GROUPS=gen,look,render,qa    expose only these groups (keeps the client's context small)
  A3D_MCP_IMAGES=0                     do not attach PNG outputs as image content

Every registry tool becomes an MCP tool named with '_' instead of '.' (gen.forma -> gen_forma) because several
clients reject dots. Results carry the normal agent3d envelope as JSON text + structuredContent, and PNG outputs are
attached as image content so a vision model can self-check renders without another tool call.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import traceback

from .core import LEVELS, VERSION, ToolError, list_tools, run

PROTOCOL_VERSIONS = ["2025-06-18", "2025-03-26", "2024-11-05"]
TYPE_SCHEMA = {
    "str": {"type": "string"}, "int": {"type": "integer"}, "float": {"type": "number"}, "bool": {"type": "boolean"},
    "floats": {"type": "array", "items": {"type": "number"}}, "ints": {"type": "array", "items": {"type": "integer"}},
    "json": {}, "path_in": {"type": "string", "description": "absolute path to an existing file"},
    "path_out": {"type": "string", "description": "absolute output file path"},
    "dir_in": {"type": "string", "description": "absolute path to an existing directory"},
    "dir_out": {"type": "string", "description": "absolute output directory"},
}
MAX_IMAGE_BYTES = 1_500_000


def mcp_name(tool: str) -> str:
    return tool.replace(".", "_")


def _schema(params: list[dict]) -> dict:
    props, req = {}, []
    for p in params:
        s = dict(TYPE_SCHEMA.get(p["type"], {}))
        desc = " ".join(x for x in (s.pop("description", ""), p.get("help", "")) if x)
        if desc:
            s["description"] = desc
        if "choices" in p:
            if p["type"] in ("floats", "ints"):
                s["items"] = {**s.get("items", {}), "enum": p["choices"]}
            else:
                s["enum"] = p["choices"]
        if p["type"] == "json":
            s["type"] = p["container"]
        for k_src, k_dst in (("min", "minimum"), ("max", "maximum")):
            if k_src in p:
                if p["type"] in ("ints", "floats"):
                    s["items"] = {**s["items"], k_dst: p[k_src]}
                else:
                    s[k_dst] = p[k_src]
        if "length" in p:
            s["minItems"] = s["maxItems"] = p["length"]
        if not p["required"] and p.get("default") is not None:
            s["default"] = p["default"]
        props[p["name"]] = s
        if p["required"]:
            req.append(p["name"])
    out = {"type": "object", "properties": props, "additionalProperties": False}
    if req:
        out["required"] = req
    return out


# Tools that only read. A tool with any file output parameter (qa.check --report, live.validate --out) is never
# annotated read-only, even when the output is optional: read_only_hint() enforces that for this list too.
READ_ONLY_TOOLS = frozenset({
    "look.library", "post.inspect", "post.features", "gen.forma_spec", "xr.check", "ship.check", "ship.verify",
    "tripo.plan", "tripo.balance",
})


def read_only_hint(t: dict) -> bool:
    writes = any(p["type"] in ("path_out", "dir_out") for p in t["params"])
    return not writes and (t["category"] == "sys" or t["name"] in READ_ONLY_TOOLS)


def tool_specs() -> tuple[list[dict], dict[str, str]]:
    groups = {g.strip() for g in os.environ.get("A3D_MCP_GROUPS", "").split(",") if g.strip()}
    specs, names = [], {}
    for t in list_tools():
        if groups and t["category"] not in groups:
            continue
        desc = t["summary"]
        if t["limits"]:
            desc += "\nLimits: " + " ".join(t["limits"])
        desc += f"\n[level={t['level']}: {LEVELS[t['level']]}]"
        n = mcp_name(t["name"])
        names[n] = t["name"]
        specs.append({"name": n, "title": t["name"], "description": desc, "inputSchema": _schema(t["params"]),
                      "annotations": {"readOnlyHint": read_only_hint(t),
                                      "openWorldHint": not t["runs_locally"]}})
    return specs, names


class Server:
    def __init__(self, out_fd: int):
        self.out_fd = out_fd
        self.specs, self.names = tool_specs()
        self.images = os.environ.get("A3D_MCP_IMAGES", "1") != "0"

    def send(self, msg: dict) -> None:
        # os.write may write fewer bytes than asked (large base64 image payloads on a pipe); loop until done.
        buf = memoryview((json.dumps(msg, ensure_ascii=False, default=str) + "\n").encode())
        while buf:
            buf = buf[os.write(self.out_fd, buf):]

    def result(self, rid, res):
        self.send({"jsonrpc": "2.0", "id": rid, "result": res})

    def error(self, rid, code, message):
        self.send({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})

    def call_tool(self, params: dict) -> dict:
        name = params.get("name", "")
        tool = self.names.get(name) if isinstance(name, str) else None
        if tool is None and name in self.names.values():
            tool = name
        arguments = params.get("arguments", {})
        if tool is None or not isinstance(arguments, dict):
            message = f"unknown tool {name!r}" if tool is None else "arguments must be an object"
            res = {"ok": False, "tool": tool or name, "elapsed_s": 0,
                   "error": ToolError("BAD_ARGS", message).to_dict()}
        else:
            res = run(tool, **arguments)
        content = [{"type": "text", "text": json.dumps(res, ensure_ascii=False, default=str)}]
        if self.images and res.get("ok"):
            for p in res.get("outputs", []):
                if p.lower().endswith(".png") and os.path.isfile(p) and os.path.getsize(p) <= MAX_IMAGE_BYTES:
                    with open(p, "rb") as f:
                        content.append({"type": "image", "mimeType": "image/png", "data": base64.b64encode(f.read()).decode()})
        return {"content": content, "structuredContent": res, "isError": not res.get("ok", False)}

    def handle(self, msg: dict) -> None:
        if not isinstance(msg, dict):
            self.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request: expected an object"}})
            return
        method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if rid is None:  # notification
            return
        if not isinstance(params, dict):
            self.error(rid, -32602, "invalid params: expected an object")
            return
        if method == "initialize":
            want = params.get("protocolVersion")
            self.result(rid, {"protocolVersion": want if want in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                              "capabilities": {"tools": {"listChanged": False}},
                              "serverInfo": {"name": "agent3d", "title": "agent3d 3D asset toolkit", "version": VERSION},
                              "instructions": "Start with sys_doctor. Typical asset loop: gen_* -> qa_check -> look_apply -> "
                                              "render_studio (hero) / render_web (engine check) -> web_package. Read look_library for "
                                              "materials/palettes/rigs and gen_forma_spec before writing Forma scripts. All paths absolute."})
        elif method == "ping":
            self.result(rid, {})
        elif method == "tools/list":
            self.result(rid, {"tools": self.specs})
        elif method == "tools/call":
            try:
                self.result(rid, self.call_tool(params))
            except Exception as e:  # never kill the session
                self.result(rid, {"isError": True, "content": [{"type": "text", "text": f"{e}\n{traceback.format_exc(limit=4)}"}]})
        elif method in ("resources/list", "prompts/list"):
            self.result(rid, {"resources": []} if method.startswith("resources") else {"prompts": []})
        else:
            self.error(rid, -32601, f"method not found: {method}")


def main() -> int:
    sys.stdout.flush()
    out_fd = os.dup(1)
    os.dup2(2, 1)  # tool/library prints must never corrupt the JSON-RPC stream
    srv = Server(out_fd)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            srv.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        if msg == []:
            srv.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request: empty batch"}})
            continue
        for m in (msg if isinstance(msg, list) else [msg]):
            srv.handle(m)
    return 0


if __name__ == "__main__":
    sys.exit(main())
