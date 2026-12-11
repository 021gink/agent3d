#!/bin/bash
# Run a python file in the agent3d venv from the repository root (wherever this checkout lives).
#   bash _run.sh examples/geneva/build.py [args...]
set -e
source "$HOME/.cache/agent3d/env.sh" 2>/dev/null || true
cd "$(dirname "$0")"
"${A3D_PYTHON:-$HOME/.cache/agent3d/venv/bin/python}" "$@"
