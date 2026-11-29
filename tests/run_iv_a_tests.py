#!/usr/bin/env python3
"""Host-RAM correctness only; no claims about Cylon NAND or latency."""
import argparse
import csv
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from run_equivalence import fixture


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--build',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    env=dict(os.environ,OMP_DYNAMIC='FALSE',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1')
    env.pop('LD_PRELOAD',None)
    summary={'scope':'host-RAM correctness, not device performance','status':'RUNNING','commands':[],'fixtures':[]}
    def run(cmd,label,success=True):
        cmd=list(map(str,cmd));summary['commands'].append(cmd)
        with (a.output/(label+'.log')).open('w') as out:
            result=subprocess.run(cmd,stdout=out,stderr=subprocess.STDOUT,env=env,timeout=120)
        if (result.returncode==0)!=success:raise RuntimeError('unexpected exit: '+label)
    try:
        for dtype,dim,record,per_page in [('uint8',128,256,16),('float',96,512,8)]:
            for shape,n,shuffled in [('identity',77,False),('permuted',77,True),('singleton-tail',65,True)]:
                name=f'{dtype}-{shape}';prefix=a.output/name
                fixture(prefix,dtype,shuffled,dim=dim,record=record,per_page=per_page,n=n,degree31=True)
                graph=Path(str(prefix)+'_disk.index');before=hashlib.sha256(graph.read_bytes()).hexdigest()
                run([a.build/'iv_a_reference',prefix,dtype],name+'-reference')
                run([a.build/'iv_a_equivalence',prefix,dtype],name+'-paths')
                assert hashlib.sha256(graph.read_bytes()).hexdigest()==before
                summary['fixtures'].append({'name':name,'dim':dim,'record':record,'nodes_per_page':per_page,'R':31,'graph_sha256':before})
        prefix=a.output/'float-permuted'
        run([a.build/'iv_a_pipeline_overlap',prefix],'forced-overlap')
        lib=ctypes.CDLL('libnuma.so.1');mask=ctypes.c_void_p.in_dll(lib,'numa_all_nodes_ptr')
        lib.numa_bitmask_isbitset.argtypes=[ctypes.c_void_p,ctypes.c_uint]
        node=next(i for i in range(lib.numa_max_node()+1) if lib.numa_bitmask_isbitset(mask,i))
        cpus=sorted(os.sched_getaffinity(0));assert len(cpus)>=2,'two allowed CPUs required'
        common=[a.build/'page_search','--data_type','float','--dist_fn','l2','--index_path_prefix',prefix,
                '--disk_file_path',str(prefix)+'_disk.index','--query_file',str(prefix)+'_query.bin',
                '--gt_file',str(prefix)+'_truth.bin','-T',1,'-K',10,'-L',25,'--use_ratio',1,'--index_layout','partition','--search_first_cpu',cpus[0]]
        for W in [1,4]:
            ref=None;work=None;logical=None
            for mode in ['ssd-async','ssd-sync','sync-load','helper-prefetch','helper-immediate-wait','late-load','late-prepare']:
                label=f'cli-W{W}-{mode}';stem=a.output/label
                opts=[] if mode.startswith('ssd-') else ['--cmmh_numa_node',node]
                if mode.startswith('helper-'):opts+=['--page_helper_cpu',cpus[1]]
                run([*common,'-W',W,'--page_mode',mode,*opts,'--result_path',stem,'--search_trace','--trace_first',1,'--trace_count',2],label)
                result=Path(str(stem)+'_25_idx_uint32.bin').read_bytes()+Path(str(stem)+'_25_dists_float.bin').read_bytes()
                rows=list(csv.DictReader(Path(str(stem)+'_25_queries.csv').open()))
                counters=[[r[k] for k in ['algorithm_digest','logical_page_requests','exact_distance_count','remaining_node_count','pq_distance_count']] for r in rows]
                events=list(csv.DictReader(Path(str(stem)+'_25_trace.csv').open()))
                assert {e['query_id'] for e in events}=={'1','2'}
                decisions=[(e['query_id'],e['beam_id'],e['event'],e['page_id'],e['node_id'],e['slot']) for e in events if e['event'] in ['frontier_select','remaining_exact','extra_expand','seed_expand','topk']]
                if ref is None:ref,work,logical=result,counters,decisions
                else:assert (result,counters,decisions)==(ref,work,logical),label
                meta=json.loads(Path(str(stem)+'_25_metadata.json').read_text())
                assert meta['H']==int(mode.startswith('helper-'))
                assert 0 <= meta['recall_percent'] <= 100
                assert abs(sum(float(r['recall_percent']) for r in rows)/len(rows)-meta['recall_percent']) < 0.0001
                assert meta['search_cpu_affinities']==[str(cpus[0])]
                if mode.startswith('helper-'):assert meta['helper_cpu_affinities']==[str(cpus[1])]
                if not mode.startswith('ssd-'):assert meta['sector_scratch_bytes']==meta['last_pages_bytes']==0
                if mode=='sync-load':assert all(float(r['helper_cpu_us'])==0 for r in rows)
        for opts in [['-T',2],['--mem_L',1],['--num_nodes_to_cache',1],['--use_sq',1],['--search_mode','beam'],['--cmmh_beam_workers',0],['--page_pipeline',0]]:
            invalid_common=list(common)
            if opts[0]=='-T':invalid_common[invalid_common.index('-T')+1]=opts[1];opts=[]
            run([*invalid_common,'--cmmh_numa_node',node,'--page_mode','helper-prefetch','--result_path',a.output/'invalid',*opts],'invalid-'+str(len(summary['commands'])),False)
        summary['comparisons']=sum(int(x) for f in a.output.glob('*-paths.log') for x in re.findall(r'IV_A_COMPARISONS=(\d+)',f.read_text()))
        summary.update(status='PASS',original_logical_trace_and_topk=True,backing_immutable=True,one_byte_per_page=True,
                       forced_pending_read_overlap_W1_W4=True,controls_and_affinity=True,device_validation='NOT RUN')
    except BaseException as e:
        summary.update(status='FAIL',error=repr(e));raise
    finally:(a.output/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print('PASS IV-A:',summary['comparisons'],'comparisons')


if __name__=='__main__':main()
