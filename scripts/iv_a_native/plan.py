"""Separate performance, guest-trace and short native-trace cohorts."""
from pathlib import Path

MODES={'cmmh':['late-prepare','sync-load','helper-prefetch','parallel-load','parallel-prefetch'],
       'ssd':['ssd-sync','ssd-async']}


def helper_count(mode,width):
    if type(width) is not int or not 1<=width<=128:raise ValueError('W must be 1..128')
    if mode in ('parallel-load','parallel-prefetch'):return width
    if mode in ('helper-prefetch','helper-immediate-wait'):return 1
    if mode in ('sync-load','late-load','late-prepare','ssd-sync','ssd-async'):return 0
    raise ValueError('unsupported mode: '+mode)


def plan(config,phase):
    from selective_plan import SCHEMAS
    if config.get('schema') in SCHEMAS:
        from selective_plan import plan as new_plan
        return new_plan(config,phase)
    backend=config['backend'];modes=config.get('modes',MODES[backend]);W=config.get('W',4)
    if type(config.get('L',300)) is not int or config.get('L',300)<10:raise ValueError('L must be an integer >= K10')
    cpus=[config['main_cpu'],*config.get('helper_cpus',[])]
    if any(type(c) is not int or c<0 for c in cpus):raise ValueError('CPU IDs must be nonnegative integers')
    if not set(cpus)<=set(config['allowed_guest_cpus']):raise ValueError('selected CPUs outside allowed guest pool')
    if type(config.get('repetitions',3)) is not int or config.get('repetitions',3)<1:raise ValueError('positive repetition count required')
    if not modes or len(set(modes))!=len(modes):raise ValueError('empty or duplicate modes')
    for mode in modes:
        H=helper_count(mode,W)
        if mode.startswith('ssd-')!=(backend=='ssd'):raise ValueError('mixed session backends')
        cpus=config.get('helper_cpus',[])[:H]
        if len(cpus)!=H or len(set([config['main_cpu'],*cpus]))!=H+1:raise ValueError('insufficient/disjoint CPU pool')
    if phase not in ('performance','guest-trace','smoke'):raise ValueError('unknown phase')
    cells=[]
    windows=[('early',0),('middle',4992),('late',9984)] if phase=='guest-trace' else [('none',0)]
    for repetition in range(1,(config.get('repetitions',3) if phase=='performance' else 1)+1):
        for window,first in windows:
            for mode in modes if repetition%2 else list(reversed(modes)):
                queries=config.get('smoke_queries',32) if phase=='smoke' else config.get('query_count',10000)
                trace_count=min(16,queries) if phase!='performance' else 0
                if first+trace_count>queries:raise ValueError('trace interval exceeds query stream')
                if phase=='smoke' and not 1<=queries<=64:raise ValueError('native trace limited to a short <=64-query stream')
                cells.append(dict(label=f'{phase}-W{W}-{mode}-r{repetition}-{window}',phase=phase,mode=mode,W=W,L=config.get('L',300),
                    queries=queries,repetition=repetition,trace_first=first,trace_count=trace_count,device_trace=phase=='smoke'))
    return cells


def tsv(cells):
    if cells and 'search_mode' in cells[0]:
        return ''.join(f'{c["label"]} {c["mode"]} {c["W"]} {c["L"]} {c["queries"]} {c["trace_first"]} {c["trace_count"]} {c["search_mode"]} {c["extra_k"]} {c["use_ratio"]}\n' for c in cells)
    return ''.join(f'{c["label"]} {c["mode"]} {c["W"]} {c["L"]} {c["queries"]} {c["trace_first"]} {c["trace_count"]}\n' for c in cells)


def command(config,cells,guest_dir):
    if cells and 'search_mode' in cells[0]:
        from selective_plan import command as new_command
        return new_command(config,cells,guest_dir)
    first=cells[0];backend=config['backend'];binary=config['guest_binary']
    args=['env','OMP_NUM_THREADS=1','OMP_DYNAMIC=FALSE','OMP_WAIT_POLICY=PASSIVE','MKL_NUM_THREADS=1','MKL_DYNAMIC=FALSE',
          'OPENBLAS_NUM_THREADS=1','KMP_BLOCKTIME=0','numactl','--physcpubind='+','.join(map(str,config['allowed_guest_cpus'])),
          '--membind='+str(config.get('dram_node',0)),binary,'--storage_backend',backend,'--data_type','uint8','--dist_fn','l2',
          '--index_path_prefix',config['index_prefix'],'--disk_file_path',config['graph'],'--query_file',config['query_file'],
          '--gt_file',config['ground_truth'],'--index_layout',config.get('index_layout','partition'),
          '--page_mode',first['mode'],'--search_first_cpu',str(config['main_cpu']),'--num_nodes_to_cache','0','--mem_L','0',
          '--use_sq','0','--use_ratio',str(config.get('use_ratio',1.0)),'-T','1','-W',str(first['W']),'-L',str(first['L']),'-K','10',
          '--measurement_wait_for_go','--measurement_wait_for_save','--iv_a_session_plan',guest_dir+'/plan.tsv','--result_path',guest_dir+'/run']
    if backend=='cmmh':
        args+=['--cmmh_numa_node',str(config['cmmh_node'])]
        if any(helper_count(c['mode'],c['W']) for c in cells):args+=['--page_helper_cpus',','.join(map(str,config['helper_cpus']))]
    else:args+=['--ssd_cache_mib','0']
    return args
