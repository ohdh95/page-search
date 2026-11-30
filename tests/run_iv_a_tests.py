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
import sys
import threading
from run_equivalence import fixture
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from verify_page_cpu_map import guest as verify_guest_cpus


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--build',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    env=dict(os.environ,OMP_DYNAMIC='FALSE',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1')
    env.pop('LD_PRELOAD',None)
    summary={'scope':'host-RAM correctness, not device performance','status':'RUNNING','commands':[],'fixtures':[]}
    def run(cmd,label,success=True,placement=None):
        cmd=list(map(str,cmd));summary['commands'].append(cmd)
        with (a.output/(label+'.log')).open('w') as out:
            if placement is None:
                rc=subprocess.run(cmd,stdout=out,stderr=subprocess.STDOUT,env=env,timeout=120).returncode
            else:
                proc=subprocess.Popen(cmd,stdout=subprocess.PIPE,stdin=subprocess.PIPE,stderr=subprocess.STDOUT,env=env,text=True)
                timer=threading.Timer(120,proc.kill);timer.start();gates=[]
                try:
                    for line in proc.stdout:
                        out.write(line)
                        if line.startswith('CMMH_READY '):
                            evidence=verify_guest_cpus(proc.pid,**placement)
                            (a.output/(label+'-cpu-map.json')).write_text(json.dumps(evidence,indent=2)+'\n')
                            proc.stdin.write('GO\n');proc.stdin.flush();gates.append('ready')
                        elif line.startswith('SEARCH_MEASURED '):
                            proc.stdin.write('SAVE\n');proc.stdin.flush();gates.append('measured')
                    rc=proc.wait();assert gates==['ready','measured']
                finally:
                    timer.cancel()
                    if proc.poll() is None:proc.kill();proc.wait()
                    proc.stdout.close();proc.stdin.close()
        if (rc==0)!=success:raise RuntimeError('unexpected exit: '+label)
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
        cpus=sorted(os.sched_getaffinity(0));assert len(cpus)>=5,'five allowed CPUs required'
        common=[a.build/'page_search','--data_type','float','--dist_fn','l2','--index_path_prefix',prefix,
                '--disk_file_path',str(prefix)+'_disk.index','--query_file',str(prefix)+'_query.bin',
                '--gt_file',str(prefix)+'_truth.bin','-T',1,'-K',10,'-L',25,'--use_ratio',1,'--index_layout','partition','--search_first_cpu',cpus[0]]
        for W in [1,4]:
            ref=None;work=None;logical=None
            for mode in ['ssd-async','ssd-sync','sync-load','helper-prefetch','helper-immediate-wait','late-load','late-prepare','parallel-load','parallel-prefetch']:
                label=f'cli-W{W}-{mode}';stem=a.output/label
                opts=[] if mode.startswith('ssd-') else ['--cmmh_numa_node',node]
                H=W if mode.startswith('parallel-') else int(mode.startswith('helper-'))
                selected=cpus[1::2][:H] if len(cpus[1::2])>=H else cpus[1:1+H]
                if H:opts+=['--page_helper_cpus',','.join(map(str,selected))]
                placement=None
                if mode.startswith('parallel-'):
                    opts+=['--measurement_wait_for_go','--measurement_wait_for_save']
                    placement=dict(mode=mode,main_cpu=cpus[0],helper_cpus=selected,width=W)
                run([*common,'-W',W,'--page_mode',mode,*opts,'--result_path',stem,'--search_trace','--trace_first',1,'--trace_count',2],label,placement=placement)
                result=Path(str(stem)+'_25_idx_uint32.bin').read_bytes()+Path(str(stem)+'_25_dists_float.bin').read_bytes()
                rows=list(csv.DictReader(Path(str(stem)+'_25_queries.csv').open()))
                counters=[[r[k] for k in ['algorithm_digest','logical_page_requests','exact_distance_count','remaining_node_count','pq_distance_count']] for r in rows]
                events=list(csv.DictReader(Path(str(stem)+'_25_trace.csv').open()))
                assert {e['query_id'] for e in events}=={'1','2'}
                decisions=[(e['query_id'],e['beam_id'],e['event'],e['page_id'],e['node_id'],e['slot']) for e in events if e['event'] in ['frontier_select','remaining_exact','extra_expand','seed_expand','topk']]
                if ref is None:ref,work,logical=result,counters,decisions
                else:assert (result,counters,decisions)==(ref,work,logical),label
                meta=json.loads(Path(str(stem)+'_25_metadata.json').read_text())
                assert meta['H']==H
                for r in rows:
                    cpu=[float(x) for x in r['helper_cpu_per_thread_us'].split(';') if x]
                    assert len(cpu)==H and abs(sum(cpu)-float(r['helper_cpu_us']))<1e-5
                assert 0 <= meta['recall_percent'] <= 100
                assert abs(sum(float(r['recall_percent']) for r in rows)/len(rows)-meta['recall_percent']) < 0.0001
                assert meta['search_cpu_affinities']==[str(cpus[0])]
                assert meta['helper_cpu_affinities']==list(map(str,selected))
                if not mode.startswith('ssd-'):assert meta['sector_scratch_bytes']==meta['last_pages_bytes']==0
                if mode=='sync-load':assert all(float(r['helper_cpu_us'])==0 for r in rows)
        identity=a.output/'uint8-identity'
        native=a.output/'uint8-native'
        import shutil
        for source in a.output.glob('uint8-identity_*'):
            if source.name.endswith('_partition.bin'):continue
            shutil.copy2(source,source.with_name(source.name.replace('uint8-identity_','uint8-native_',1)))
        for mode in ['ssd-async','sync-load','helper-prefetch','parallel-load','parallel-prefetch']:
            cmd=list(map(str,common));cmd[cmd.index('--data_type')+1]='uint8';cmd[cmd.index('--index_layout')+1]='identity'
            for option,suffix in [('--index_path_prefix',''),('--disk_file_path','_disk.index'),('--query_file','_query.bin'),('--gt_file','_truth.bin')]:cmd[cmd.index(option)+1]=str(native)+suffix
            stem=a.output/('native-'+mode);opts=[] if mode=='ssd-async' else ['--cmmh_numa_node',node]
            H=4 if mode.startswith('parallel-') else int(mode.startswith('helper-'))
            if H:opts+=['--page_helper_cpus',','.join(map(str,cpus[1:1+H]))]
            run([*cmd,'-W',4,'--page_mode',mode,*opts,'--result_path',stem,'--search_trace'],'native-'+mode)
            if mode=='ssd-async':native_ref=stem
            else:
                for suffix in ['idx_uint32.bin','dists_float.bin']:
                    assert Path(str(stem)+'_25_'+suffix).read_bytes()==Path(str(native_ref)+'_25_'+suffix).read_bytes()
            assert json.loads(Path(str(stem)+'_25_metadata.json').read_text())['index_layout']=='identity'
        # Compare implicit identity mapping with the same original partition order.
        cmd[cmd.index('--index_layout')+1]='partition'
        for option,suffix in [('--index_path_prefix',''),('--disk_file_path','_disk.index'),('--query_file','_query.bin'),('--gt_file','_truth.bin')]:cmd[cmd.index(option)+1]=str(identity)+suffix
        run([*cmd,'-W',4,'--page_mode','ssd-async','--result_path',a.output/'identity-sidecar'],'identity-sidecar')
        for suffix in ['idx_uint32.bin','dists_float.bin']:
            assert Path(str(native_ref)+'_25_'+suffix).read_bytes()==Path(str(a.output/'identity-sidecar')+'_25_'+suffix).read_bytes()
        for opts in [['-T',2],['--mem_L',1],['--num_nodes_to_cache',1],['--use_sq',1],['--search_mode','beam'],['--cmmh_beam_workers',0],['--page_pipeline',0]]:
            invalid_common=list(common)
            if opts[0]=='-T':invalid_common[invalid_common.index('-T')+1]=opts[1];opts=[]
            run([*invalid_common,'--cmmh_numa_node',node,'--page_mode','helper-prefetch','--result_path',a.output/'invalid',*opts],'invalid-'+str(len(summary['commands'])),False)
        for options in [['--page_helper_cpus',f'{cpus[1]},{cpus[1]}'],['--page_helper_cpus',str(cpus[1])],['--page_helper_cpus',','.join(map(str,cpus[:4]))],['--page_pipeline','1']]:
            run([*common,'-W',4,'--cmmh_numa_node',node,'--page_mode','parallel-load','--result_path',a.output/'invalid',*options], 'invalid-parallel-'+str(len(summary['commands'])),False)
        summary['comparisons']=sum(int(x) for f in a.output.glob('*-paths.log') for x in re.findall(r'IV_A_COMPARISONS=(\d+)',f.read_text()))
        summary.update(status='PASS',original_logical_trace_and_topk=True,backing_immutable=True,one_byte_per_page=True,
                       forced_pending_read_overlap_W1_W4=True,controls_and_affinity=True,live_process_affinity_checked=True,
                       native_identity_layout=True,parallel_helper_pool=True,device_validation='NOT RUN')
    except BaseException as e:
        summary.update(status='FAIL',error=repr(e));raise
    finally:(a.output/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print('PASS IV-A:',summary['comparisons'],'comparisons')


if __name__=='__main__':main()
