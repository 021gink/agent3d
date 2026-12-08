#!/usr/bin/env bash
# Wire agent3d into coding agents.
#   bash integrations/install.sh --skills     copy skills/agent3d into ~/.claude/skills and ~/.codex/skills (if present)
#   bash integrations/install.sh --print      print the MCP registration command/config for every supported client
#   bash integrations/install.sh --all
# It never edits client config files; it prints the exact snippet so you can review it first.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MCP="$ROOT/bin/a3d-mcp"
DO_SKILLS=0; DO_PRINT=0
for a in "$@"; do
  case "$a" in
    --skills) DO_SKILLS=1 ;;
    --print) DO_PRINT=1 ;;
    --all) DO_SKILLS=1; DO_PRINT=1 ;;
    *) echo "unknown option $a" >&2; exit 2 ;;
  esac
done
[[ $DO_SKILLS == 0 && $DO_PRINT == 0 ]] && DO_PRINT=1

if [[ $DO_SKILLS == 1 ]]; then
  for d in "$HOME/.claude/skills" "$HOME/.codex/skills"; do
    if [[ -d "$(dirname "$d")" ]]; then
      mkdir -p "$d"
      rm -rf "$d/agent3d"
      cp -R "$ROOT/skills/agent3d" "$d/agent3d"
      # Skills refer to bin/a3d relative to the repo; record where the repo is.
      printf '\n\nToolkit location on this machine: `%s` (use `%s/bin/a3d`).\n' "$ROOT" "$ROOT" >> "$d/agent3d/SKILL.md"
      echo "[install] skill -> $d/agent3d"
    fi
  done
  mkdir -p "$ROOT/.cursor/rules"
  {
    echo "---"; echo "description: agent3d 3D asset workflow"; echo "alwaysApply: false"; echo "---"
    awk 'n < 2 && /^---$/ { n++; next } n >= 2' "$ROOT/skills/agent3d/SKILL.md"
  } > "$ROOT/.cursor/rules/agent3d.mdc"
  echo "[install] cursor rule -> $ROOT/.cursor/rules/agent3d.mdc"
fi

if [[ $DO_PRINT == 1 ]]; then
  cat <<EOF

MCP server: $MCP   (stdio; optional env A3D_MCP_GROUPS=gen,look,render,qa,web,pipe)

Claude Code      claude mcp add agent3d -- "$MCP"
Codex CLI        codex mcp add agent3d -- "$MCP"
                 or ~/.codex/config.toml:
                   [mcp_servers.agent3d]
                   command = "$MCP"
                   startup_timeout_sec = 30
                   tool_timeout_sec = 1800
Gemini CLI       gemini mcp add agent3d "$MCP"
Cursor           ~/.cursor/mcp.json        {"mcpServers": {"agent3d": {"command": "$MCP"}}}
Windsurf         ~/.codeium/windsurf/mcp_config.json   {"mcpServers": {"agent3d": {"command": "$MCP"}}}
VS Code Copilot  .vscode/mcp.json          {"servers": {"agent3d": {"type": "stdio", "command": "$MCP"}}}
Antigravity      MCP settings -> raw config {"mcpServers": {"agent3d": {"command": "$MCP"}}}

Templates with placeholders: $ROOT/integrations/*.json|*.toml
Long renders: raise the client's tool timeout (render.studio turntables can take minutes on CPU).
EOF
fi
