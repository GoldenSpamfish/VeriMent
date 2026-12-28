#!/usr/bin/env bash
# Veriment One-Command Collaborator Setup (macOS / Linux / WSL2)
# Usage:
#   ./scripts/setup.sh                   # Install .venv + Veriment + probe backends
#   ./scripts/setup.sh --install-plugin  # Also sync skills & install the Antigravity user plugin
#   ./scripts/setup.sh --with-physics    # Include optional physics solver dependencies
#   ./scripts/setup.sh --no-wizard       # Skip interactive first-run setup prompt
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

usage() {
  echo "Usage: $0 [--install-plugin] [--with-physics] [--no-wizard] [-h|--help]"
}

INSTALL_PLUGIN=0
NO_WIZARD=0
EXTRAS="dev"
for arg in "$@"; do
  case "$arg" in
    --install-plugin) INSTALL_PLUGIN=1 ;;
    --with-physics)   EXTRAS="dev,physics" ;;
    --no-wizard)      NO_WIZARD=1 ;;
    -h|--help)        usage; exit 0 ;;
    *)                echo "Error: unknown argument: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

echo ""
echo "=== Veriment Setup ($REPO_ROOT) ==="

UV_BIN=""
if command -v uv >/dev/null 2>&1; then
  UV_BIN="$(command -v uv)"
elif [[ -x "${HOME}/.local/bin/uv" ]]; then
  UV_BIN="${HOME}/.local/bin/uv"
fi

if [[ -n "$UV_BIN" ]]; then
  echo "[1/3] Creating .venv & installing Veriment (.[$EXTRAS]) via uv..."
  [[ -d .venv ]] || "$UV_BIN" venv .venv
  "$UV_BIN" pip install --python .venv/bin/python -e ".[$EXTRAS]"
else
  echo "[1/3] Creating .venv & installing Veriment (.[$EXTRAS]) via python3/pip..."
  [[ -d .venv ]] || python3 -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -e ".[$EXTRAS]"
fi

if [[ "$INSTALL_PLUGIN" -eq 1 ]]; then
  PLUGIN_DST="${HOME}/.gemini/config/plugins/veriment"
  echo "[2/3] Syncing skills & installing Antigravity plugin -> $PLUGIN_DST"
  mkdir -p "$(dirname "$PLUGIN_DST")"
  .venv/bin/python scripts/sync_skills.py --install-plugin
  echo "      Installed! Claude Code automatically loads CLAUDE.md + .claude/skills/."
else
  echo "[2/3] Tip: Re-run with --install-plugin to install the global Antigravity plugin."
  echo "      Claude Code users automatically load CLAUDE.md and .claude/skills/ from this repo."
fi

echo "[3/3] Probing local verification backends & CAD platform adapters..."
.venv/bin/env-backends

echo ""
echo "Done! Next steps:"
echo "  source .venv/bin/activate"
echo "  .venv/bin/env-setup                    # Optional: Feature tour & personal preferences"
echo "  .venv/bin/env-inventory init ../MyShopInventory"
echo "  env-init ../MyNewProject --name \"My Hardware Project\""
echo "  env-reqs ../MyNewProject/system.yaml"
echo "  env-grade ../MyNewProject/system.yaml --force --open"
echo ""

CFG_FILE="${VERIMENT_HOME:-${HOME}/.veriment}/config.yaml"
if [[ "$NO_WIZARD" -eq 0 && ! -f "$CFG_FILE" && -t 0 ]]; then
  read -r -p "First launch detected. Open Veriment Feature Tour & Configurator now? [y/N] " ans
  if [[ "$ans" =~ ^([yY]|[yY][eE][sS])$ ]]; then
    .venv/bin/env-setup
  fi
fi
