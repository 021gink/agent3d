"""agent3d: a 3D asset toolkit designed to be called by agents.

Python API:
    from agent3d import run, call, list_tools
    res = run("gen.primitive", shape="box", size=[1, 2, 1], out="/tmp/box.glb")
    if not res["ok"]: print(res["error"]["code"])
"""
import os as _os

# Headless rendering: OSMesa (Mesa llvmpipe) is the only working GL path in a GPU-less sandbox.
_os.environ.setdefault("PYOPENGL_PLATFORM", "osmesa")

from .core import VERSION, ToolError, call, list_tools, run  # noqa: E402

__all__ = ["VERSION", "ToolError", "call", "list_tools", "run"]
