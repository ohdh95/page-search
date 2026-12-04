#!/usr/bin/env python3
"""Retained graph vs independent invocations, including H0/H1/HW transitions."""
import csv,json,os,re,subprocess,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from run_equivalence import fixture

build=Path(sys.argv[1]).resolve();out=Path(sys.argv[2]).resolve();out.mkdir(parents=True,exist_ok=True)
prefix=out/'fixture';fixture(prefix,'float',True,dim=96,record=512,per_page=8,n=77,degree31=True)
cpus=sorted(os.sched_getaffinity(0));assert len(cpus)>=5
node=int(subprocess.check_output(['bash','-c',"awk '/Mems_allowed_list/ {split($2,a,/[-,]/);print a[1]}' /proc/self/status"],text=True))
common=[str(build/'page_search'),'--data_type','float','--dist_fn','l2','--index_layout','partition',
        '--index_path_prefix',str(prefix),'--disk_file_path',str(prefix)+'_disk.index',
        '--query_file',str(prefix)+'_query.bin','--gt_file',str(prefix)+'_truth.bin',
        '-T','1','-K','10','-L','25','-W','1','--use_ratio','1','--search_first_cpu',str(cpus[0])]
env=dict(os.environ,OMP_NUM_THREADS='1',OMP_DYNAMIC='FALSE',OMP_WAIT_POLICY='PASSIVE',MKL_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1')
work=['logical_page_requests','seed_expand_count','remaining_node_count','extra_expand_count','pq_distance_count','exact_distance_count','algorithm_digest']
for backend,modes in [('cmmh',['sync-load','helper-prefetch','helper-immediate-wait','late-load','late-prepare','parallel-load','parallel-prefetch','helper-prefetch','sync-load']),('ssd',['ssd-async','ssd-sync','ssd-async'])]:
    cells=[(f'{backend}-{i}-W{W}',mode,W,3 if W==1 else 7) for W in [1,4] for i,mode in enumerate(modes)]
    plan=out/(backend+'.tsv');plan.write_text(''.join(f'{name} {mode} {W} 25 {count} 1 2\n' for name,mode,W,count in cells))
    opts=['--storage_backend',backend]+(['--cmmh_numa_node',str(node),'--page_helper_cpus',','.join(map(str,cpus[1:5]))] if backend=='cmmh' else [])
    cmd=common+opts+['--page_mode',modes[0],'--iv_a_session_plan',str(plan),'--result_path',str(out/'session'),
                   '--measurement_wait_for_go','--measurement_wait_for_save','--retain_pq_data']
    with (out/(backend+'-session.log')).open('w') as log:
        subprocess.run(cmd,input='LOAD\nGO\nSAVE\n'*len(cells),text=True,stdout=log,stderr=subprocess.STDOUT,check=True,env=env,timeout=180)
    text=(out/(backend+'-session.log')).read_text()
    assert text.count('SESSION_PQ loaded ') == 1
    assert text.count('SESSION_PQ reused ') == len(cells)-1
    if backend=='cmmh':
        assert text.count('CMMH_STAGE_BEGIN ')==1
        hooks=[x for x in text.splitlines() if x.startswith('CMMH_BACKING ')]
        assert len(hooks)==len(cells)
        assert len({re.search(r'address=(\S+)',x)[1] for x in hooks})==1
        assert all('generation=1 ' in x for x in hooks)
    for name,mode,W,count in cells:
        single=out/('single-'+name)
        cmd=common+opts+['-W',str(W),'--page_mode',mode,'--result_path',str(single),'--search_trace','--trace_first','1','--trace_count','2']
        # Boost rejects duplicate options; set the common width before invoking.
        cmd=common.copy();cmd[cmd.index('-W')+1]=str(W)
        cmd+=opts+['--page_mode',mode,'--result_path',str(single),'--search_trace','--trace_first','1','--trace_count','2']
        with (out/(name+'-single.log')).open('w') as log:subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT,check=True,env=env,timeout=90)
        a=str(out/('session_'+name+'_25'));b=str(single)+'_25'
        for suffix in ['idx_uint32.bin','dists_float.bin']:
            av=Path(a+'_'+suffix).read_bytes();bv=Path(b+'_'+suffix).read_bytes()
            assert av[8:]==bv[8:8+count*10*4]
        def rows(stem):return list(csv.DictReader(Path(stem+'_queries.csv').open()))
        ar,br=rows(a),rows(b);assert len(ar)==count
        assert [[r[k] for k in work] for r in ar]==[[r[k] for k in work] for r in br[:count]]
        def trace(stem):return [(r['query_id'],r['beam_id'],r['event'],r['page_id'],r['node_id'],r['slot']) for r in csv.DictReader(Path(stem+'_trace.csv').open()) if r['event'] in ['frontier_select','remaining_exact','extra_expand','seed_expand','topk']]
        assert trace(a)==trace(b)
        am=json.loads(Path(a+'_metadata.json').read_text());bm=json.loads(Path(b+'_metadata.json').read_text())
        for k in ['W','H','page_mode','helper_cpu_affinities','search_cpu_affinities']:assert am[k]==bm[k]
        assert abs(am['recall_percent']-sum(float(r['recall_percent']) for r in br[:count])/count)<.0001
print('PASS retained backing: W1/W4, H0/H1/HW transitions, query prefix, logical trace, TopK, CPU metadata')
