"""Host-RAM probe transport/pool test; does not attest physical NAND mapping."""
import ctypes,json,os,subprocess,sys,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from run_native_lun_probe import load_intervals
cpus=sorted(os.sched_getaffinity(0));assert len(cpus)>=5
lib=ctypes.CDLL('libnuma.so.1');mask=ctypes.c_void_p.in_dll(lib,'numa_all_nodes_ptr')
lib.numa_bitmask_isbitset.argtypes=[ctypes.c_void_p,ctypes.c_uint]
node=next(i for i in range(lib.numa_max_node()+1) if lib.numa_bitmask_isbitset(mask,i))
with tempfile.TemporaryDirectory() as tmp:
 stem=Path(tmp)/'probe'
 cmd=[sys.argv[1],str(node),str(cpus[0]),','.join(map(str,cpus[1:5])),'16',str(stem)]
 result=subprocess.run(cmd,input='GO\nSAVE\nGO 1,2,3,4\nSAVE\nGO 5,6,7,8\nSAVE\n',text=True,capture_output=True,timeout=20)
 assert result.returncode==0,result.stderr
 assert result.stdout.count('PROBE_READY ')==result.stdout.count('PROBE_MEASURED ')==3
 for case in ['independent','same']:
  cc=load_intervals(str(stem)+'_'+case+'_trace.csv',4);assert cc['max_active']>=1
 bad=cmd[:-1]+[str(Path(tmp)/'bad')]
 result=subprocess.run(bad,input='GO\nSAVE\nGO 1,1,2,3\n',text=True,capture_output=True,timeout=20)
 assert result.returncode!=0
print('PASS host-RAM microprobe: bounded gates, four helper callbacks, duplicate-page rejection; NAND not measured')
