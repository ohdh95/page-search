#!/usr/bin/env python3
"""Resume only verified completed cells; fresh output for failed attempts."""
from iv_a_device import *
from iv_a_measure import measure
import argparse


def plan(backend):
    modes=['sync-load','helper-prefetch','helper-immediate-wait','late-load'] if backend=='cmmh' else ['ssd-async','ssd-sync']
    items=[]
    for W in [1,4]:
        for mode in modes:
            items.append(dict(label=f'E1-W{W}-{mode}',phase='E1',W=W,mode=mode,queries=32,repetition=1,trace_first=0,trace_count=16,device_trace=True))
    for rep in range(1,4):
        order=modes[rep-1:]+modes[:rep-1] if rep<=len(modes) else modes[::-1]
        for mode in order:
            items.append(dict(label=f'E2-W1-{mode}-r{rep}',phase='E2',W=1,mode=mode,queries=10000,repetition=rep))
    modes4=modes[:2] if backend=='cmmh' else modes[:1]
    for rep in range(1,4):
        for mode in modes4 if rep%2 else modes4[::-1]:
            items.append(dict(label=f'E3-W4-{mode}-r{rep}',phase='E3',W=4,mode=mode,queries=10000,repetition=rep))
    if backend=='cmmh':
        for name,first in [('early',0),('middle',4992),('late',9984)]:
            for mode in modes[:3]:
                items.append(dict(label=f'E4-W1-{mode}-{name}',phase='E4',W=1,mode=mode,queries=10000,repetition=1,trace_first=first,trace_count=16))
    return items


def main():
    p=argparse.ArgumentParser();p.add_argument('backend',choices=['cmmh','ssd']);p.add_argument('--only-e1',action='store_true');p.add_argument('--session',action='store_true');a=p.parse_args()
    os.sched_setaffinity(0,{24});os.environ['OPENBLAS_NUM_THREADS']='1'
    vm=attach(a.backend);items=plan(a.backend)
    if a.only_e1:items=[i for i in items if i['phase']=='E1']
    save(OUT/(a.backend+'-plan.json'),items)
    refs={}
    for path in sorted((OUT/'runs').glob('*/summary.json')):
        s=json.loads(path.read_text());refs.setdefault((s['W'],s['query_count']),s['stem'])
    state=dict(status='running',backend=a.backend,controller_pid=os.getpid(),planned=len(items),completed=[])
    status=OUT/(a.backend+'-collection.json');save(status,state)
    session=None
    try:
        if a.session:
            pending=[]
            for item in items:
                base=item['label'];attempt=1
                while (OUT/'runs'/item['label']).exists() and not (OUT/'runs'/item['label']/'summary.json').exists():
                    attempt+=1;item=dict(item,label=base+'-a'+str(attempt))
                if not (OUT/'runs'/item['label']/'summary.json').exists():pending.append(item)
                else:state['completed'].append(item['label'])
            items=pending;directory=OUT/('session-'+a.backend+'-'+str(int(time.time())));directory.mkdir()
            guest=GUEST+'/'+directory.name;remote(['mkdir','-m','700',guest])
            path=directory/'plan.tsv';path.write_text(''.join(f'{i["label"]} {i["mode"]} {i["W"]} 300 {i["queries"]} {i.get("trace_first",0)} {i.get("trace_count",0)}\n' for i in items))
            scp(path,guest+'/plan.tsv');prefix=GUEST+'/bnf';binary=GUEST+'/page_search'
            command=['env','OMP_NUM_THREADS=1','OMP_DYNAMIC=FALSE','OMP_WAIT_POLICY=PASSIVE','MKL_NUM_THREADS=1','MKL_DYNAMIC=FALSE',
                'OPENBLAS_NUM_THREADS=1','KMP_BLOCKTIME=0','numactl','--physcpubind=0-11','--membind=0',binary,
                '--storage_backend',a.backend,'--data_type','uint8','--dist_fn','l2','--index_path_prefix',prefix,'--disk_file_path',prefix+'_disk.index',
                '--query_file',GUEST+'/q10000-query.u8bin','--gt_file',GUEST+'/q10000-gt.bin','--index_layout','partition',
                '--page_mode','sync-load' if a.backend=='cmmh' else 'ssd-async','--search_first_cpu','0','--num_nodes_to_cache','0','--mem_L','0',
                '--use_sq','0','--use_ratio','1','-T','1','-W','1','-L','300','-K','10','--measurement_wait_for_go','--measurement_wait_for_save',
                '--iv_a_session_plan',guest+'/plan.tsv','--result_path',guest+'/run']
            if a.backend=='cmmh':command+=['--cmmh_numa_node','1','--page_helper_cpu','1']
            else:command+=['--ssd_cache_mib','0']
            save(directory/'command.json',command)
            session=dict(stream=S.Stream(C,command,binary,directory),first=True,command=command,guest=guest)
        for item in items:
            existing=OUT/'runs'/item['label']/'summary.json'
            if existing.exists():
                s=json.loads(existing.read_text());assert s['status']=='PASS'
            else:
                # Failed attempts are kept intact. A retry has an explicit suffix.
                base=item['label'];attempt=1
                while (OUT/'runs'/item['label']).exists():
                    attempt+=1;item=dict(item,label=base+'-a'+str(attempt))
                    existing=OUT/'runs'/item['label']/'summary.json'
                    if existing.exists():break
                state.update(current=item,phase='collecting');save(status,state)
                if existing.exists():s=json.loads(existing.read_text())
                else:s=measure(vm,item,refs.get((item['W'],item['queries'])),session=session)
            refs.setdefault((item['W'],item['queries']),s['stem'])
            state['completed'].append(s['label']);save(status,state)
        if session:session['stream'].close(False);session=None
        state.update(status='collection_complete',phase='collected');save(status,state)
    except BaseException as exc:
        state.update(status='stopped',error=repr(exc));save(status,state)
        NOTICE(OUT,f'{a.backend}-collection-stopped-{int(time.time())}',
               f'[IV-A 측정 중단] {a.backend} {state.get("current",{}).get("label","unknown")}에서 {type(exc).__name__} 오류를 확인했습니다. 실패 로그를 보존하고 원인을 확인합니다. 본 실험 완료가 아닙니다. run=iv-a-20261129-a1')
        raise
    finally:
        if session:
            with contextlib.suppress(Exception):session['stream'].close(True)
        vm.q.close()

if __name__=='__main__':main()
