import subprocess,os,sys,shutil,collections,time,glob,re,numpy as np
from concurrent.futures import ThreadPoolExecutor as T
src=os.path.dirname(glob.glob('/tmp/race/fea/**/job_static.inp',recursive=True)[0])
inp=open(src+'/job_static.inp').read(); mesh=open(src+'/mesh.inc').read()
nn=mesh.split('*ELEMENT')[0].count('\n')-1; fixed=[int(x) for x in re.findall(r'\d+',mesh.split('NSET=NFIXED')[1])]
L=np.zeros((nn,3))
for l in inp.split('*CLOAD\n')[1].split('*NODE FILE')[0].split('\n'):
    if l.strip(): a,b,c=l.split(',');L[int(a)-1,int(b)-1]+=float(c)
tot=np.linalg.norm(L,axis=1).sum()
def one(a):
    exe,th,i=a;d=f'/tmp/race/{exe}_{th}_{i}';os.makedirs(d,exist_ok=True)
    for f in glob.glob(src+'/*.in[pc]'): shutil.copy(f,d)
    e={k:v for k,v in os.environ.items() if not k.startswith(('OMP','CCX','MKL'))};e.update(OMP_NUM_THREADS=th,CCX_NPROC_STIFFNESS=th,CCX_NPROC_EQUATION_SOLVER=th)
    p=subprocess.run([exe,'-i','job_static'],cwd=d,env=e,capture_output=True)
    if p.returncode: shutil.rmtree(d);return('exit',p.returncode,0,'')
    m=None;D={'STRESS':[],'DISP':[],'FORC':[]}
    for l in open(d+'/job_static.frd',errors='ignore'):
        if l.startswith(' -4'): m=l.split()[1]
        elif l.startswith(' -3'): m=None
        elif l.startswith(' -1') and m in D: D[m].append([float(l[13+12*k:25+12*k]) for k in range(6 if m=='STRESS' else 3)])
    shutil.rmtree(d);x,y,z,a_,b,c=np.array(D['STRESS']).T
    vm=np.sqrt(.5*((x-y)**2+(y-z)**2+(z-x)**2)+3*(a_**2+b**2+c**2));F=np.array(D['FORC'])-L;F[np.array(fixed)-1]=0
    bal=float(np.abs(F).max()/tot);return round(float(vm.max()),2),round(float(vm.sum()),0),round(bal,6),'CAUGHT' if not bal<=1e-3 else 'passed'
exe,th,N=sys.argv[1],sys.argv[2],int(sys.argv[3]);t=time.time()
with T(int(os.environ.get('PAR','1'))) as p: r=collections.Counter(p.map(one,[(exe,th,i) for i in range(N)]))
print(exe,th,'threads, at once',os.environ.get('PAR'),round(time.time()-t),'s',flush=True)
for k,v in r.most_common(20): print('  ',v,k)
