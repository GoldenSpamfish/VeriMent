import os, shutil, stat, trimesh
from pathlib import Path
from solvers.calculix_fea import run_calculix_fea
real=shutil.which("ccx"); b=Path("/tmp/race/bin"); b.mkdir(parents=True,exist_ok=True); Path("/tmp/race/fea/deck").mkdir(parents=True,exist_ok=True)
for n in ("ccx","ccx-pardiso"):
    real=shutil.which(n)
    if real: (b/n).write_text(f"#!/bin/bash\ncp -r . /tmp/race/fea/deck/ 2>/dev/null\nexec {real} \"$@\"\n"); (b/n).chmod(0o755)
os.environ["PATH"]=f"{b}:{os.environ['PATH']}"
m=trimesh.creation.box(extents=[200.,20.,10.]); m.apply_translation([100,0,0])
r=run_calculix_fea(m,Path("/tmp/race/fea"),name="Beam",material="aluminum_6061_t6",mesh_size_mm=5.0,fixed_regions=[{"kind":"plane","axis":"x","side":"min","tol_mm":.5}],load_regions=[{"kind":"plane","axis":"x","side":"max","tol_mm":.5,"force_N":[0,0,-100]}])
print(r["vm_max_MPa"])
