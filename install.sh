#!/usr/bin/env bash
set -euo pipefail

rebuild=false
install_bin=true
refresh_mcp=true

for arg in "$@"; do
  case "$arg" in
    --rebuild) rebuild=true ;;
    --no-bin) install_bin=false ;;
    --no-refresh) refresh_mcp=false ;;
    --help|-h)
      cat <<'EOF'
Usage: ./install.sh [--rebuild] [--no-bin] [--no-refresh]

Options:
  --rebuild     Force rebuilding ui/dist/board.html via npm ci && npm run build
  --no-bin      Skip symlinking the `pi-exec` CLI shortcut into ~/.local/bin
  --no-refresh  Skip calling Antigravity RefreshMcpServers after installing

Environment variables:
  AGY_PI_FLOW_INSTALL_DIR  Override plugin install directory (default: ~/.gemini/config/plugins/agy-pi-flow)
  PI_EXEC_BIN_DIR          Override CLI symlink directory (default: ~/.local/bin)
EOF
      exit 0
      ;;
    *)
      printf 'Unknown argument: %s\n' "$arg" >&2
      exit 2
      ;;
  esac
done

source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
target_dir="${AGY_PI_FLOW_INSTALL_DIR:-$HOME/.gemini/config/plugins/agy-pi-flow}"
bin_dir="${PI_EXEC_BIN_DIR:-$HOME/.local/bin}"

command -v python3 >/dev/null || { printf 'Python 3.10+ is required.\n' >&2; exit 1; }
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else "Python 3.10+ is required.")'

if [ "$rebuild" = true ] || [ ! -f "$source_dir/ui/dist/board.html" ]; then
  command -v node >/dev/null || { printf 'Node.js 18+ is required to build the UI.\n' >&2; exit 1; }
  command -v npm >/dev/null || { printf 'npm is required to build the UI.\n' >&2; exit 1; }
  node -e 'if (Number(process.versions.node.split(".")[0]) < 18) { console.error("Node.js 18+ is required."); process.exit(1); }'
  (cd "$source_dir/ui" && npm ci && npm run build)
fi

# Explicit file allowlist excludes Git metadata, task data, node_modules, and local secrets.
files=(
  plugin.json
  assets/logo.svg
  mcp_config.json
  server.py
  board_core.py
  updater.py
  README.md
  LICENSE
  install.sh
  skills/pi-exec/SKILL.md
  skills/pi-exec/scripts/pi_exec.py
  skills/pi-exec/references/brief-template.md
  ui/package.json
  ui/package-lock.json
  ui/build.mjs
  ui/src/main.ts
  ui/src/template.html
  ui/dist/board.html
)

for file in "${files[@]}"; do
  [ -f "$source_dir/$file" ] || { printf 'Missing required file: %s\n' "$file" >&2; exit 1; }
done

mkdir -p "$target_dir"
target_dir="$(cd "$target_dir" && pwd -P)"
if [ "$source_dir" != "$target_dir" ]; then
  for file in "${files[@]}"; do
    mkdir -p "$target_dir/$(dirname "$file")"
    tmp_dst="$target_dir/$file.updating.$$"
    cp "$source_dir/$file" "$tmp_dst"
    mv -f "$tmp_dst" "$target_dir/$file"
  done
fi

chmod +x "$target_dir/install.sh" "$target_dir/server.py" "$target_dir/updater.py" "$target_dir/skills/pi-exec/scripts/pi_exec.py"

if [ "$install_bin" = true ]; then
  mkdir -p "$bin_dir"
  ln -sf "$target_dir/skills/pi-exec/scripts/pi_exec.py" "$bin_dir/pi-exec"
  printf 'Linked CLI shortcut: %s/pi-exec\n' "$bin_dir"
fi

refreshed_mcp=false
if [ "$refresh_mcp" = true ] && [ -n "${ANTIGRAVITY_CSRF_TOKEN:-}" ] && command -v curl >/dev/null 2>&1; then
  ls_addr="${ANTIGRAVITY_LS_ADDRESS:-localhost:5387}"
  if curl -sf --max-time 5 \
    -H "Content-Type: application/json" \
    -H "x-codeium-csrf-token: ${ANTIGRAVITY_CSRF_TOKEN}" \
    -d '{"serverName":"agy-pi-flow_board"}' \
    "http://${ls_addr}/exa.language_server_pb.LanguageServerService/RefreshMcpServers" >/dev/null 2>&1; then
    refreshed_mcp=true
  fi
fi

printf 'Installed Agy Pi Flow plugin to %s\n' "$target_dir"
printf 'Includes:\n'
printf '  - /pi-exec workflow skill (%s/skills/pi-exec/SKILL.md)\n' "$target_dir"
printf '  - Agy Pi Flow side-pane task board (%s/server.py + board_core.py)\n' "$target_dir"
if [ "$refreshed_mcp" = true ]; then
  printf 'Refreshed live MCP server (agy-pi-flow_board) — reopen the side panel if UI changed (no client restart needed).\n'
else
  printf 'Running board server hot-reloads automatically on next poll — reopen the side panel if UI changed (no client restart needed).\n'
fi
