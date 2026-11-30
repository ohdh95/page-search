#!/usr/bin/env python3
"""Prepare an E2/E3/E5 matrix; --execute uses external gated device hooks."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import struct
from run_gated import run
from analyze_iv_a import summarize

MODES=['sync-load','helper-prefetch','helper-immediate-wait','late-load','late-prepare','ssd-async','ssd-sync','parallel-load','parallel-prefetch']

def commands(config,output):
    modes=config.get('modes',MODES[:2]);widths=config.get('widths',[1,4]);reps=config.get('repetitions',3)
    if not modes or len(set(modes))!=len(modes) or any(m not in MODES for m in modes):raise ValueError('invalid modes')
    if not widths or len(set(widths))!=len(widths) or any(type(w)!=int or not 1<=w<=128 for w in widths) or reps<1:raise ValueError('invalid width/repetitions')
    layout=config.get('index_layout','partition')
    if layout not in ['identity','partition']:raise ValueError('index_layout must be identity or partition')
    next_n=config.get('next_n',0)
    if type(next_n)!=int or next_n<0:raise ValueError('invalid device Next-N setting')
    # Alternate pair order by repetition to avoid a fixed execution-order bias.
    for W in widths:
        for rep in range(1,reps+1):
            for mode in modes if rep%2 else list(reversed(modes)):
                label=f'W{W}-r{rep}-{mode}';stem=output/label
                backend='ssd' if mode.startswith('ssd-') else 'cmmh'
                cmd=[config['binary'],'--page_mode',mode,'--storage_backend',backend,'--data_type',config['data_type'],'--dist_fn','l2',
                     '--index_path_prefix',config['index_prefix'],'--disk_file_path',config['ssd_graph'] if backend=='ssd' else config['cmmh_graph'],
                     '--query_file',config['query_file'],'--gt_file',config['ground_truth'],'--index_layout',layout,
                     '-T','1','-W',str(W),'-K','10','-L',*map(str,config.get('lists',[300])),
                     '--use_ratio',str(config.get('use_ratio',1.0)),'--num_nodes_to_cache','0','--mem_L','0','--use_sq','0',
                     '--search_first_cpu',str(config['main_cpu']),'--measurement_wait_for_go','--measurement_wait_for_save',
                     '--result_path',str(stem)]
                if backend=='cmmh':cmd+=['--cmmh_numa_node',str(config['cmmh_node'])]
                H=W if mode.startswith('parallel-') else int(mode.startswith('helper-'))
                if H:
                    if 'helper_cpus' in config:
                        cpus=config['helper_cpus'][:H]
                        if len(cpus)!=H or any(type(c)!=int or c<0 for c in cpus) or len(set(cpus+[config['main_cpu']]))!=H+1:
                            raise ValueError('need H distinct helper CPUs separate from main')
                        cmd+=['--page_helper_cpus',','.join(map(str,cpus))]
                    else:cmd+=['--page_helper_cpu',str(config['helper_cpu'])]
                if config.get('trace_count',0):cmd+=['--search_trace','--trace_first',str(config.get('trace_first',0)),'--trace_count',str(config['trace_count'])]
                yield label,backend,cmd

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--execute',action='store_true');a=p.parse_args()
    config=json.loads(a.config.read_text());matrix=list(commands(config,a.output.resolve()))
    a.output.mkdir(parents=True,exist_ok=False)
    env=dict(os.environ,OMP_NUM_THREADS='1',OMP_DYNAMIC='FALSE',OMP_WAIT_POLICY='PASSIVE',MKL_NUM_THREADS='1',
             MKL_DYNAMIC='FALSE',OPENBLAS_NUM_THREADS='1',KMP_BLOCKTIME='0')
    manifest={'config':config,'commands':[{'label':x,'backend':y,'argv':z} for x,y,z in matrix],
              'input_hashes_recomputed':False,'status':'PLANNED','environment':{k:env[k] for k in ['OMP_NUM_THREADS','OMP_DYNAMIC','OMP_WAIT_POLICY','MKL_NUM_THREADS','MKL_DYNAMIC','OPENBLAS_NUM_THREADS','KMP_BLOCKTIME']}}
    path=a.output/'manifest.json'
    def save():path.write_text(json.dumps(manifest,indent=2)+'\n')
    save()
    if not a.execute:print(path);return
    try:
        def dimensions(path):
            with Path(path).open('rb') as stream:return struct.unpack('<II',stream.read(8))
        query_count,_=dimensions(config['query_file']);gt_count,gt_k=dimensions(config['ground_truth'])
        if query_count!=config.get('expected_query_count',10000) or query_count!=gt_count or gt_k<10:
            raise ValueError('query/ground-truth count or K does not match experiment configuration')
        binary=Path(config['binary']);manifest['binary_sha256']=hashlib.sha256(binary.read_bytes()).hexdigest()
        manifest['source_commit']=subprocess.check_output(['git','-C',str(Path(__file__).resolve().parents[1]),'rev-parse','HEAD'],text=True).strip()
        # Preserve existing provenance without rereading hundreds of GB of graph data.
        manifest['input_provenance']=json.loads(Path(config['input_provenance']).read_text())
        hooks=json.loads(Path(config['hooks']).read_text());manifest['hooks']=hooks;manifest['status']='RUNNING';save()
        baselines={}
        for label,backend,command in matrix:
            state=run(command,hooks,a.output/(label+'-control'),backend,config.get('timeout_seconds',86400),env,
                      expected_next_n=config.get('next_n',0),expected_device=config.get('expected_device'))
            ready=[g for g in state['gates'] if g['phase']=='ready'];measured=[g for g in state['gates'] if g['phase']=='measured']
            lists=config.get('lists',[300])
            if len(ready)!=len(lists) or len(measured)!=len(lists):raise ValueError('measurement gates do not match L values')
            for position,L in enumerate(lists):
                stem=a.output/f'{label}_{L}';key=(label.split('-')[0],L)
                summary=summarize(stem,ready[position]['evidence'],measured[position]['evidence'],baselines.get(key),config.get('next_n',0))
                if summary['recall_percent'] is None:raise ValueError('missing recall validation')
                baselines.setdefault(key,stem)
                Path(str(stem)+'_summary.json').write_text(json.dumps(summary,indent=2)+'\n')
        manifest['status']='COMPLETE'
    except BaseException as e:manifest.update(status='FAILED_OR_INTERRUPTED',error=repr(e));raise
    finally:save()
if __name__=='__main__':main()
