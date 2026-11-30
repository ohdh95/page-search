#!/usr/bin/env python3
from iv_a_device import *
import argparse

def main():
    p=argparse.ArgumentParser();p.add_argument('backend',choices=['cmmh','ssd']);p.add_argument('--attempt',type=int,default=1);a=p.parse_args()
    os.sched_setaffinity(0,{24})
    for key in ['OMP_NUM_THREADS','MKL_NUM_THREADS','OPENBLAS_NUM_THREADS']:os.environ[key]='1'
    (OUT/'runtime').mkdir(exist_ok=True)
    state={'status':'starting','backend':a.backend,'controller_pid':os.getpid()}
    path=OUT/(a.backend+'-boot.json');save(path,state)
    try:
        vm=VM(a.backend,40,a.attempt).start()
        state.update(status='ready',runtime=str(vm.runtime),pid=vm.pid);save(path,state)
        vm.q.close() # Release the single QMP transport to the measurement controller.
        with Health(8196,vm.runtime/'qemu.log') as health:
            while not (vm.runtime/'CLOSE_REQUEST').exists():
                health.check()
                if vm.process.poll() is not None:raise RuntimeError('VM exited unexpectedly')
                time.sleep(2)
        if Path('/proc',str(vm.pid)).exists():
            vm.q=C.AuthenticatedQMP(vm.socket,vm.launch,vm.pin);vm.close()
        state['status']='closed';save(path,state)
    except BaseException as e:
        state.update(status='stopped',error=repr(e));save(path,state)
        NOTICE(OUT,'boot-'+a.backend+'-a'+str(a.attempt)+'-stopped','[IV-A VM 준비 중단] '+a.backend+' VM 단계에서 '+type(e).__name__+'. 로그를 보존했으며 본 실험 완료가 아닙니다. run=iv-a-20261129-a1')
        raise
if __name__=='__main__':main()
