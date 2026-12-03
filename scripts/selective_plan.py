"""Policy-aware extension for the existing native Cylon/FEMU retained session.

Used by selective-page-v1 and selective-page-v2 native sessions.
"""
import math
import re


SCHEMAS = ('selective-page-v1', 'selective-page-v2')
EXTRA_MODES = ('selective', 'deferred')


def plan(config, phase):
    backend = config['backend']
    if backend not in ('cmmh', 'ssd'):
        raise ValueError('unsupported backend')
    if phase not in ('performance', 'guest-trace', 'smoke'):
        raise ValueError('unknown phase')
    dims = (config.get('data_type', 'uint8'), config.get('dimension', 128))
    if dims not in (('uint8',128), ('float',96)):
        raise ValueError('expected BIGANN uint8/128 or DEEP float/96')
    per_page = config.get('nodes_per_page', 16 if dims[0]=='uint8' else 8)
    if type(per_page) is not int or per_page!=(16 if dims[0]=='uint8' else 8):
        raise ValueError('unexpected dataset geometry; C++ also validates loaded index')
    W = config.get('W',4)
    Ls = config.get('L',[300])
    if type(Ls) is int: Ls=[Ls]
    reps = config.get('repetitions',1)
    qcount = config.get('query_count',10000)
    if type(W) is not int or not 1<=W<=128 or not Ls or len(set(Ls))!=len(Ls) or any(type(L) is not int or L<10 for L in Ls):
        raise ValueError('invalid W/L')
    if type(reps) is not int or reps<1 or type(qcount) is not int or qcount<1:
        raise ValueError('invalid repetitions/query count')
    if config.get('K',10)!=10 or config.get('T',1)!=1 or config.get('next_n',0)!=0 or config['expected_device']['next_n']!=0:
        raise ValueError('requires K10/T1/Next-N0')
    if config.get('index_layout','partition') not in ('identity','partition'):
        raise ValueError('explicit identity or partition required')
    if config['main_cpu'] not in config['allowed_guest_cpus'] or config.get('helper_cpus',[]):
        raise ValueError('requires pinned main CPU and zero helpers')
    cases=config['cases']
    if not cases:raise ValueError('empty cases')
    names=set(); normalized=[]
    algorithms = ('beam', 'page', 'selective')
    if config.get('schema') == 'selective-page-v2':
        algorithms += ('deferred',)
    for c in cases:
        name=c['label']; algorithm=c['search_mode']; mode=c.get('page_mode','late-load' if backend=='cmmh' else 'ssd-sync')
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,24}',name) or name in names:
            raise ValueError('invalid/duplicate case label')
        names.add(name)
        if algorithm not in algorithms or (backend=='cmmh' and mode!='late-load') or (backend=='ssd' and mode not in ('ssd-sync','ssd-async')) or (algorithm!='page' and mode=='ssd-async'):
            raise ValueError('algorithm/access mode mismatch')
        extra=c.get('extra_k',0); sigma=c.get('use_ratio',1.0)
        if type(extra) is not int or not 0<=extra<per_page or (algorithm not in EXTRA_MODES and 'extra_k' in c):
            raise ValueError('extra_k requires selective or deferred mode and must be in [0,P-1]')
        if (algorithm!='page' and 'use_ratio' in c) or not isinstance(sigma,(float,int)) or not math.isfinite(sigma) or not 0<=sigma<=1:
            raise ValueError('use_ratio is page-only, in [0,1]')
        normalized.append(dict(case_id=name,search_mode=algorithm,mode=mode,extra_k=extra,use_ratio=float(sigma)))
    if phase=='smoke':
        count=config.get('smoke_queries',32)
        if type(count) is not int or not 1<=count<=min(64,qcount):raise ValueError('native smoke limited to 64 queries')
    else:count=qcount
    if phase=='guest-trace':
        size=min(16,count);windows=[('early',0),('middle',max(0,(count-size)//2)),('late',count-size)]
        windows=list(dict((pos,(label,pos)) for label,pos in windows).values())
    else:windows=[('none',0)]
    out=[]
    for rep in range(1,(reps if phase=='performance' else 1)+1):
        for L in Ls:
            for window,first in windows:
                for c in normalized if rep%2 else list(reversed(normalized)):
                    label=f'{phase}-W{W}-L{L}-{c["case_id"]}-r{rep}-{window}'
                    if len(label)>80:raise ValueError('session label too long')
                    out.append(dict(c,label=label,phase=phase,W=W,L=L,queries=count,repetition=rep,
                                    trace_first=first,trace_count=0 if phase=='performance' else min(16,count),
                                    device_trace=phase=='smoke'))
    return out


def command(config,cells,guest_dir):
    first=cells[0];backend=config['backend']
    args=['env','OMP_NUM_THREADS=1','OMP_DYNAMIC=FALSE','OMP_WAIT_POLICY=PASSIVE','MKL_NUM_THREADS=1','MKL_DYNAMIC=FALSE',
          'OPENBLAS_NUM_THREADS=1','KMP_BLOCKTIME=0','numactl','--physcpubind='+','.join(map(str,config['allowed_guest_cpus'])),
          '--membind='+str(config.get('dram_node',0)),config['guest_binary'],'--storage_backend',backend,
          '--data_type',config.get('data_type','uint8'),'--dist_fn','l2','--index_path_prefix',config['index_prefix'],
          '--disk_file_path',config['graph'],'--query_file',config['query_file'],'--gt_file',config['ground_truth'],
          '--index_layout',config.get('index_layout','partition'),'--search_mode',first['search_mode'],
          '--page_mode',first['mode'],'--graph_access_stats','--search_first_cpu',str(config['main_cpu']),
          '--num_nodes_to_cache','0','--mem_L','0','--use_sq','0','-T','1','-W',str(first['W']),'-K','10','-L',str(first['L']),
          '--measurement_wait_for_go','--measurement_wait_for_save','--iv_a_session_plan',guest_dir+'/plan.tsv',
          '--result_path',guest_dir+'/run']
    if config.get('guest_library_dir'):
        args.insert(1, 'LD_LIBRARY_PATH=' + config['guest_library_dir'])
    if first['search_mode'] in EXTRA_MODES:args+=['--extra_k',str(first['extra_k'])]
    if first['search_mode']=='page':args+=['--use_ratio',str(first['use_ratio'])]
    if backend=='cmmh':args+=['--cmmh_numa_node',str(config['cmmh_node'])]
    else:args+=['--ssd_cache_mib','0']
    return args
