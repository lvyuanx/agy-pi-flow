#!/usr/bin/env bash
set -euo pipefail

rebuild=false
case "${1:-}" in
  --rebuild) rebuild=true ;;
  --help|-h) printf 'Usage: ./install.sh [--rebuild]\nOptional: PI_EXEC_MONITOR_INSTALL_DIR overrides the installation directory.\n'; exit 0 ;;
  '') ;;
  *) printf 'Unknown argument: %s\n' "$1" >&2; exit 2 ;;
esac
if [ "$#" -gt 1 ]; then
  printf 'Usage: ./install.sh [--rebuild]\n' >&2
  exit 2
fi

source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
target_dir="${PI_EXEC_MONITOR_INSTALL_DIR:-$HOME/.gemini/config/plugins/pi-exec-monitor}"
command -v python3 >/dev/null || { printf 'Python 3.10+ is required.\n' >&2; exit 1; }
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else "Python 3.10+ is required.")'

if [ "$rebuild" = true ] || [ ! -f "$source_dir/ui/dist/monitor.html" ]; then
  command -v node >/dev/null || { printf 'Node.js 18+ is required to build the UI.\n' >&2; exit 1; }
  command -v npm >/dev/null || { printf 'npm is required to build the UI.\n' >&2; exit 1; }
  node -e 'if (Number(process.versions.node.split(".")[0]) < 18) { console.error("Node.js 18+ is required."); process.exit(1); }'
  (cd "$source_dir/ui" && npm ci && npm run build)
fi

# Explicit file list excludes Git metadata, task data, dependencies and local secrets.
files=(plugin.json mcp_config.json server.py README.md LICENSE install.sh
       ui/package.json ui/package-lock.json ui/build.mjs
       ui/src/main.ts ui/src/template.html ui/dist/monitor.html)
for file in "${files[@]}"; do
  [ -f "$source_dir/$file" ] || { printf 'Missing required file: %s\n' "$file" >&2; exit 1; }
done
mkdir -p "$target_dir"
target_dir="$(cd "$target_dir" && pwd -P)"
if [ "$source_dir" != "$target_dir" ]; then
  for file in "${files[@]}"; do
    mkdir -p "$target_dir/$(dirname "$file")"
    cp "$source_dir/$file" "$target_dir/$file"
  done
fi
chmod +x "$target_dir/install.sh"
printf 'Installed Pi Exec Monitor to %s\nReload Antigravity plugins, then invoke open_pi_monitor.\n' "$target_dir"
