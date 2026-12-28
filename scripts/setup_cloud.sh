#!/usr/bin/env bash
# Sets up a Claude cloud session (or any Ubuntu 24.04 machine) for Veriment: CAD, stress, circuits, boards and the workbench. No desktop app.
#   bash scripts/setup_cloud.sh          # about three minutes, 3 GB
#   bash scripts/setup_cloud.sh --cfd    # also OpenFOAM for airflow
# Safe to run again: it skips what is already there.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."; REPO="$PWD"
CFD=0; case "${1:-}" in --cfd) CFD=1;; "") ;; *) sed -n '2,5s/^# //p' "scripts/setup_cloud.sh"; exit 0;; esac
OPT=/opt/veriment; LOG="$(mktemp -d)"; bad=0
trap 'rm -rf "$LOG"' EXIT
[[ "$(uname -sm)" == "Linux x86_64" ]] || { echo "This script is for Linux on x86-64. On Windows or a Mac use scripts/setup.ps1 or scripts/setup.sh."; exit 1; }
SUDO=""; [[ $EUID -eq 0 ]] || SUDO=sudo
$SUDO mkdir -p "$OPT" "$OPT/job" && $SUDO chown "$(id -u)" "$OPT" "$OPT/job" || { echo "Failed to prepare $OPT"; exit 1; }
say() { printf '%s\n' "$*"; }

system() { # stress solver, circuit simulator, and the libraries the mesher needs
  if command -v ccx >/dev/null && command -v ngspice >/dev/null; then return 0; fi
  export DEBIAN_FRONTEND=noninteractive
  $SUDO apt-get update -qq && $SUDO apt-get install -y -qq --no-install-recommends calculix-ccx ngspice libngspice0 python3-venv git curl ca-certificates tar gzip bzip2 \
    libglu1-mesa libgl1 libegl1 libxrender1 libxcursor1 libxft2 libxinerama1 libxi6 libxkbcommon0 libgomp1
}

cad() { # SolidCraft's command-line build, from its own releases, checked against the published hash
  local base=https://github.com/tangency-labs/solidcraft/releases sums name ver hash
  sums="$(curl -fsSL "$base/latest/download/SHA256SUMS.txt")" || return 1
  read -r hash name < <(grep -E ' solidcraft-cli-[0-9.]+-linux-x86_64\.tar\.gz$' <<<"$sums")
  ver="$(sed -E 's/^solidcraft-cli-([0-9.]+)-linux-x86_64\.tar\.gz$/\1/' <<<"$name")"
  [[ "$ver" =~ ^[0-9]+(\.[0-9]+)+$ ]] || return 1
  if [[ ! -x "$OPT/solidcraft-$ver/solidcraft-cli" ]]; then
    curl -fsSL -o "$LOG/cad.tgz" "$base/download/v$ver/$name" && echo "$hash  $LOG/cad.tgz" | sha256sum -c --quiet - || return 1
    mkdir -p "$OPT/solidcraft-$ver" && tar -xzf "$LOG/cad.tgz" -C "$OPT/solidcraft-$ver" --strip-components=1 || return 1
  fi
  $SUDO ln -sfn "$OPT/solidcraft-$ver/solidcraft-cli" /usr/local/bin/solidcraft-cli
}

python_side() { # Veriment and what it computes with, in its own environment
  [[ -x "$OPT/venv/bin/python" ]] || python3 -m venv "$OPT/venv" || return 1
  "$OPT/venv/bin/pip" install -q --disable-pip-version-check -e "$REPO[dev,physics]" gmsh manifold3d pypardiso shapely mapbox_earcut rtree || return 1
  local f
  for f in "$OPT"/venv/bin/env-* "$OPT"/venv/bin/agcad-*; do
    [[ -e "$f" ]] || continue
    $SUDO ln -sfn "$f" "/usr/local/bin/$(basename "$f")" || return 1
  done
}

airflow() { # OpenFOAM from conda-forge, on its own so it can't disturb anything
  [[ -x "$OPT/foam/bin/simpleFoam" ]] && return 0
  mkdir -p "$OPT/mamba" || return 1
  local pkg=linux-64/micromamba-2.3.2-0.tar.bz2
  local expected_sha="5512233cdd8564a671626081026dc861537a963baa06706baab08fac6f3bb9d2"
  curl -fsSL -o "$LOG/micromamba.tar.bz2" "https://conda.anaconda.org/conda-forge/$pkg" || return 1
  echo "$expected_sha  $LOG/micromamba.tar.bz2" | sha256sum -c --quiet - || return 1
  tar -xjf "$LOG/micromamba.tar.bz2" -C "$OPT/mamba" bin/micromamba || return 1
  "$OPT/mamba/bin/micromamba" create -y -q -r "$OPT/mamba" -p "$OPT/foam" -c conda-forge --override-channels openfoam
}

fast_ccx() { VERIMENT_OPT="$OPT" bash "$REPO/scripts/build_fast_ccx.sh"; } # stress on every core. Optional: without it, stress runs on one

try() { # name, function
  local t=$SECONDS
  if "$2" >"$LOG/$2.log" 2>&1; then say "  ready    $1 ($((SECONDS - t)) s)"; else say "  MISSING  $1"; tail -4 "$LOG/$2.log" | sed 's/^/           /'; return 1; fi
}

say "Setting up Veriment"
try "Stress solver and circuit simulator" system || bad=1   # first: the rest needs curl and venv
try "CAD (SolidCraft, no window)" cad & A=$!
try "Veriment, mesher and checks" python_side & B=$!
C=""; if (( CFD )); then try "Airflow (OpenFOAM)" airflow & C=$!; fi
wait "$A" || bad=1; wait "$B" || bad=1
[[ -z "$C" ]] || wait "$C" || bad=1
try "Faster stress solver (optional)" fast_ccx || say "           Stress still works, on one core."

# The solver scripts expect their files at /workspace. Making that name needs root once, so it's done here
mkdir -p "$OPT/job" || bad=1
if [[ ! -e /workspace || -L /workspace ]]; then
  $SUDO ln -sfn "$OPT/job" /workspace || bad=1
fi

# Use the solvers on this machine, since a cloud session has no Docker image of them
printf 'solvers=here\nfoam=%s\n' "$([[ -x "$OPT/foam/bin/simpleFoam" ]] && echo "$OPT/foam")" > "$OPT/machine" || bad=1

# Lets Git leave the drawn shapes in CAD files on this computer (env_core/sc_git_filter.py). Projects choose it with `env-cad setup`
"$OPT/venv/bin/python" -c 'from env_core.cad_repo import install_filter; install_filter()' 2>/dev/null || say "  note     Git isn't set up for CAD files yet. Later: env-cad setup"

if (( ! bad )); then
  "$OPT/venv/bin/python" "$REPO/scripts/check_setup.py" || bad=1
fi
if (( bad )); then say "Something is missing. The lines above say what."; else say "Done. Ask Claude to open a project, or run: env-workbench"; fi
exit $bad
