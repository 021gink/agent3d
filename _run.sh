#!/bin/bash
# Run a python file in the agent3d venv from the D: copy of the project.
set -e
source "$HOME/.cache/agent3d/env.sh" 2>/dev/null || true
cd /mnt/d/agent3d
"$HOME/.cache/agent3d/venv/bin/python" "$@"
