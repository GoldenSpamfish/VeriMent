import subprocess,os,sys,shutil,collections,time
from concurrent.futures import ThreadPoolExecutor as T
import glob,numpy as np
src=os.path.dirname(glob.glob('/tmp/race/fea/**/job_static.inp',recursive=True)[0])
def one(a):
    tag,env,i=a;d=f'/tmp/race/{tag}_{i}';os.makedirs(d,exist_ok=True)
    for f in [q for q in glob.glob(src+'/*') if q.endswith(('.inp','.inc'))]: shutil.copy(f,d)
    e={k:v for k,v in os.environ.items() if not k.startswith(('OMP','CCX'))};e.update(env)
    subprocess.run(['ccx','-i','job_static'],cwd=d,env=e,capture_output=True)
    m=None;D=[];S=[]
    for l in open(d+'/job_static.frd',errors='ignore'):
        if l.startswith(' -4'): m=l[5:11].strip()
        elif l.startswith(' -3'): m=None
        elif l.startswith(' -1') and m in('DISP','STRESS'): (D if m=='DISP' else S).append([float(l[13+12*k:25+12*k]) for k in range(3 if m=='DISP' else 6)])
    shutil.rmtree(d);s=np.array(S);x,y,z,a_,b,c=s.T
    vm=np.sqrt(.5*((x-y)**2+(y-z)**2+(z-x)**2)+3*(a_**2+b**2+c**2));return round(float(vm.max()),3),round(float(np.abs(np.array(D)).max()),5),round(float(vm.sum()),1)
N=int(sys.argv[1]);T_=os.environ.get('TH','4');cases={'as_now':dict(OMP_NUM_THREADS=T_,CCX_NPROC_STIFFNESS=T_,CCX_NPROC_EQUATION_SOLVER=T_),'results1':dict(OMP_NUM_THREADS=T_,CCX_NPROC_STIFFNESS=T_,CCX_NPROC_EQUATION_SOLVER=T_,CCX_NPROC_RESULTS='1'),'solver1':dict(OMP_NUM_THREADS=T_,CCX_NPROC_STIFFNESS=T_,CCX_NPROC_EQUATION_SOLVER='1'),'both1':dict(OMP_NUM_THREADS=T_,CCX_NPROC_STIFFNESS=T_,CCX_NPROC_EQUATION_SOLVER='1',CCX_NPROC_RESULTS='1'),'all1':dict(OMP_NUM_THREADS='1')}
for k in sys.argv[2:]:
    t=time.time()
    with T(int(os.environ.get('PAR','3'))) as p: r=collections.Counter(p.map(one,[(k,cases[k],i) for i in range(N)]))
    print(k,round(time.time()-t),'s',r.most_common(6),'distinct',len(r),flush=True)
