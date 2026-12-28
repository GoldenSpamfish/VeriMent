#!/usr/bin/env bash
# Builds CalculiX with Intel's PARDISO solver as `ccx-pardiso`, so stress runs can use every core. About a minute.
#   bash scripts/build_fast_ccx.sh
# Ubuntu's own `ccx` has only the SPOOLES solver, which sometimes gives a wrong stress on several cores, so Veriment runs it on one.
# It's built on each computer, not handed out: CalculiX is GPL and Intel's library has its own license, so the pair can't be shared as one program.
set -euo pipefail
shopt -s nullglob
OPT="${VERIMENT_OPT:-/opt/veriment}"; PY="${VERIMENT_PYTHON:-$OPT/venv/bin/python}"; OUT="$OPT/ccx-pardiso"; V=2.21
SUDO=""; [[ $EUID -eq 0 ]] || SUDO=sudo
[[ "$(uname -sm)" == "Linux x86_64" ]] || { echo "PARDISO needs Linux on x86-64. Stress still runs here, on one core."; exit 1; }
works() { [[ "$("$1" -v 2>/dev/null || true)" == *"Version $V"* ]]; }
if works "$OUT"; then $SUDO ln -sfn "$OUT" /usr/local/bin/ccx-pardiso; echo "Already built."; exit 0; fi
mkdir -p "$OPT"
export DEBIAN_FRONTEND=noninteractive
$SUDO apt-get update -qq
$SUDO apt-get install -y -qq --no-install-recommends gcc gfortran make curl ca-certificates bzip2 libarpack2-dev liblapack-dev
"$PY" -m pip install -q --disable-pip-version-check mkl mkl-include
P="$("$PY" -c 'import sys; print(sys.prefix)')"
gfl_arr=("$P"/lib/libmkl_gf_lp64.so.*); gfl="${gfl_arr[0]:?Missing libmkl_gf_lp64.so}"
thr_arr=("$P"/lib/libmkl_gnu_thread.so.*); thr="${thr_arr[0]:?Missing libmkl_gnu_thread.so}"
core_arr=("$P"/lib/libmkl_core.so.*); core="${core_arr[0]:?Missing libmkl_core.so}"
D="$(mktemp -d)"; trap 'rm -rf "$D"' EXIT
curl -fsSL --retry 3 -o "$D/ccx.tar.bz2" "https://archive.ubuntu.com/ubuntu/pool/universe/c/calculix-ccx/calculix-ccx_$V.orig.tar.bz2"
echo "51d229aee320cf685216d360f7c04f9a57af0148fbe840483a964c86c315da82  $D/ccx.tar.bz2" | sha256sum -c --quiet -
mkdir "$D/s"; tar -xjf "$D/ccx.tar.bz2" -C "$D/s"
read -r ccx_c < <(find "$D/s" -name "ccx_${V}.c" -print -quit)
[[ -n "${ccx_c:-}" ]] || { echo "Missing ccx_${V}.c in source tarball."; exit 1; }
cd "$(dirname "$ccx_c")"
sed -i 's/^\(\s\)\.\/date\.pl.*/\1true/' Makefile
# No SPOOLES in this one: every run uses PARDISO, with nothing to fall back to by accident
make -s -j"$(nproc)" "ccx_$V.a" "ccx_$V.o" CFLAGS="-w -O2 -fopenmp -I\"$P/include\" -DARCH=\"Linux\" -DARPACK -DMATRIXSTORAGE -DUSE_MT=1 -DPARDISO" FFLAGS="-w -O2 -fopenmp -fallow-argument-mismatch" >/dev/null
gfortran -O2 -fopenmp -o "$OUT.new" "ccx_$V.o" "ccx_$V.a" -larpack -Wl,--no-as-needed "$gfl" "$thr" "$core" -Wl,-rpath,"$P/lib" -llapack -lblas -lgomp -lpthread -lm
works "$OUT.new" || { echo "The build doesn't start."; exit 1; }
mv "$OUT.new" "$OUT"; $SUDO ln -sfn "$OUT" /usr/local/bin/ccx-pardiso
echo "Built $OUT"
