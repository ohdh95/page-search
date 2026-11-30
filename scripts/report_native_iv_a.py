#!/usr/bin/env python3
"""Aggregate independent repetitions; keep trace/smoke cohorts out of performance."""
import argparse
import csv
import json
import hashlib
from pathlib import Path
import statistics as st
from analyze_iv_a import summarize,WORK,PHASES
from iv_a_native.counters import save

PAIRS=[('ssd','ssd-sync','ssd-async'),('cmmh','late-prepare','sync-load'),('cmmh','sync-load','helper-prefetch'),
       ('cmmh','parallel-load','parallel-prefetch'),('cmmh','helper-immediate-wait','helper-prefetch'),
       ('cmmh','sync-load','parallel-load'),('cmmh','helper-prefetch','parallel-prefetch')]


def write_csv(path,rows,fields):
    with path.open('x',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)


def reductions(base,test):
    if base<=0:raise ValueError('nonpositive comparison baseline')
    return 100*(base-test)/base


def report(inputs,out):
    out.mkdir(parents=True,exist_ok=False);groups={};overlap=[];nand=[];equivalence=[];seen=set();source=[]
    signatures={};shared_references={};work=[]
    for directory in inputs:
        manifest=json.loads((directory/'manifest.json').read_text());state=json.loads((directory/'status.json').read_text())
        if state['status']!='COMPLETE' or state['completed']!=[c['label'] for c in manifest['cells']]:raise ValueError('incomplete session cannot be published as complete')
        config=manifest['config'];backend=config['backend']
        input_provenance=directory/'input-provenance.json'
        input_identity=hashlib.sha256(input_provenance.read_bytes()).hexdigest() if input_provenance.exists() else str(directory)
        signature={k:config.get(k) for k in ['index_layout','use_ratio','W','L','query_count','expected_device','application_binary_sha256']}
        # Separate sessions can be included as separate reports, never silently pooled.
        if backend in signatures and manifest['scope']=='performance':raise ValueError('multiple performance sessions for one backend; report separately')
        if manifest['scope']=='performance':signatures[backend]=signature
        refs={}
        for cell in manifest['cells']:
            unit=directory/'runs'/cell['label'];s=json.loads((unit/'summary.json').read_text())
            if s['status']!='PASS':raise ValueError('failed cell')
            stem=unit/'run';key=(cell['W'],cell['L'],cell['queries'],cell['trace_first'],cell['trace_count'])
            actual=summarize(stem,compare=refs.get(key));refs.setdefault(key,stem)
            s['stem']=str(stem.resolve()) # Reports remain usable after relocating a cohort.
            shared_key=(input_identity,config.get('index_layout'),config.get('use_ratio'),*key)
            if shared_key in shared_references:
                summarize(stem,compare=shared_references[shared_key])
            shared_references.setdefault(shared_key,stem)
            if s['recall_percent']!=actual['recall_percent']:raise ValueError('summary recall mismatch')
            work.append(dict(backend=backend,cell=cell['label'],phase=cell['phase'],queries=cell['queries'],
                **{k:actual.get('work_mean',{}).get(k) for k in WORK if k!='algorithm_digest'}))
            equivalence.append(dict(session=str(directory),cell=cell['label'],reference=str(refs[key]),status='PASS',recall_percent=s['recall_percent']))
            if cell['phase']=='performance':
                if cell['trace_count'] or cell['device_trace']:raise ValueError('traced latency in performance cohort')
                k=(backend,cell['mode']);unique=(backend,cell['mode'],cell['repetition'])
                if unique in seen:raise ValueError('duplicate repetition')
                seen.add(unique);groups.setdefault(k,[]).append(s)
            if cell['trace_count']:
                guest=s.get('guest_overlap',{})
                overlap.append(dict(backend=backend,cell=cell['label'],phase=cell['phase'],query_first=cell['trace_first'],trace_count=cell['trace_count'],
                    overlap_fraction=guest.get('overlap_fraction') if backend=='cmmh' else None,
                    max_active_loads=guest.get('max_active_loads') if backend=='cmmh' else None,
                    meaning='load-call wall time vs remaining (includes stalls)' if backend=='cmmh' else 'N/A; guest load intervals do not measure SSD I/O'))
            native=unit/'nand-concurrency.json'
            if native.exists():
                n=json.loads(native.read_text());nand.append(dict(backend=backend,cell=cell['label'],phase=cell['phase'],queries=cell['queries'],reads=n['reads'],
                    mean_active=n['mean_service_concurrency_active'],max_active=n['max_service_concurrency'],guest_clock_calibrated=False))
        source.append(dict(path=str(directory),scope=manifest['scope'],source_commit=manifest['source_commit'],config=config))
    aggregate=[];lookup={}
    for (backend,mode),runs in sorted(groups.items()):
        runs.sort(key=lambda r:r['repetition'])
        if [r['repetition'] for r in runs]!=[1,2,3] or any(r['query_count']!=10000 for r in runs):raise ValueError('primary report requires exactly three 10k runs')
        values={
            'latency_ms':[r['latency_us']['mean']/1000 for r in runs],
            'nand_reads_per_query':[r['nand']['nand_reads_per_query'] for r in runs],
            'recall_percent':[r['recall_percent'] for r in runs],
            'prepare_wait_ms':[(r['phase_mean_us']['prepare_or_submit_us']+r['phase_mean_us']['wait_us'])/1000 for r in runs],
            'remaining_ms':[r['phase_mean_us']['previous_page_us']/1000 for r in runs],
            'main_cpu_ms':[r['cpu_mean_us']['main']/1000 for r in runs],
            'helper_cpu_ms':[r['cpu_mean_us']['helper']/1000 for r in runs]}
        row=dict(backend=backend,mode=mode,repetitions=3,queries_per_repetition=10000)
        for metric,data in values.items():row[metric+'_mean']=st.mean(data);row[metric+'_sd']=st.stdev(data)
        row['latency_cv_percent']=100*row['latency_ms_sd']/row['latency_ms_mean'];row['variability_review_needed']=row['latency_cv_percent']>5
        aggregate.append(row);lookup[backend,mode]=row
    comparisons=[]
    for backend,baseline,test in PAIRS:
        if (backend,baseline) not in lookup or (backend,test) not in lookup:continue
        a,b=lookup[backend,baseline],lookup[backend,test]
        for ar,br in zip(groups[backend,baseline],groups[backend,test]):
            summarize(Path(br['stem']),compare=Path(ar['stem']))
            if ar['recall_percent']!=br['recall_percent']:raise ValueError('paired recall differs')
        comparisons.append(dict(backend=backend,baseline=baseline,test=test,
            latency_improvement_percent=reductions(a['latency_ms_mean'],b['latency_ms_mean']),
            nand_change_percent=100*(b['nand_reads_per_query_mean']-a['nand_reads_per_query_mean'])/a['nand_reads_per_query_mean'] if a['nand_reads_per_query_mean'] else None,
            prepare_wait_change_ms=b['prepare_wait_ms_mean']-a['prepare_wait_ms_mean'],remaining_change_ms=b['remaining_ms_mean']-a['remaining_ms_mean'],
            recall_and_logical_work_equal=True,causal_scope='within backend/layout; helper-count changes also change CPU resources'))
    write_csv(out/'aggregated.csv',aggregate,list(aggregate[0]) if aggregate else ['backend','mode','repetitions'])
    write_csv(out/'comparisons.csv',comparisons,list(comparisons[0]) if comparisons else ['backend','baseline','test'])
    write_csv(out/'equivalence.csv',equivalence,['session','cell','reference','status','recall_percent'])
    write_csv(out/'work.csv',work,['backend','cell','phase','queries',*[k for k in WORK if k!='algorithm_digest']])
    write_csv(out/'overlap.csv',overlap,['backend','cell','phase','query_first','trace_count','overlap_fraction','max_active_loads','meaning'])
    write_csv(out/'nand-concurrency.csv',nand,['backend','cell','phase','queries','reads','mean_active','max_active','guest_clock_calibrated'])
    save(out/'provenance.json',dict(sessions=source,statistics='sample SD of three per-run query means; not 30000 independent queries',
        trace_latency_in_primary=False,auto_additional_repetitions=False,cv_review_threshold_percent=5))
    figures=out/'figures';figures.mkdir()
    if aggregate:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        fig,axes=plt.subplots(1,3,figsize=(13,4))
        for ax,(backend,a,b) in zip(axes,[PAIRS[0],PAIRS[1],PAIRS[3]]):
            ax.set_title(backend.upper());ax.set_ylabel('Latency / paired baseline')
            if (backend,a) not in groups or (backend,b) not in groups:ax.text(.5,.5,'Not measured',ha='center');continue
            ratios=[r['latency_us']['mean']/q['latency_us']['mean'] for q,r in zip(groups[backend,a],groups[backend,b])]
            ax.bar([a,b],[1,st.mean(ratios)],yerr=[0,st.stdev(ratios)],capsize=4);ax.tick_params(axis='x',labelrotation=20)
        fig.tight_layout();fig.savefig(figures/'normalized-latency.pdf');plt.close(fig)
        fig,ax=plt.subplots(figsize=(13,5));labels=[b+':'+m for b,m in sorted(groups)];bottom=[0.]*len(labels)
        for phase in PHASES+['other_us']:
            values=[st.mean(r['phase_mean_us'][phase] for r in groups[k])/1000 for k in sorted(groups)]
            if any(x<-.0001 for x in values):raise ValueError('negative wall-time phase')
            ax.bar(labels,values,bottom=bottom,label=phase);bottom=[a+b for a,b in zip(bottom,values)]
        ax.errorbar(labels,bottom,yerr=[st.stdev(r['latency_us']['mean']/1000 for r in groups[k]) for k in sorted(groups)],fmt='none',ecolor='black',capsize=3)
        ax.set_ylabel('Search thread wall time (ms)');ax.tick_params(axis='x',labelrotation=35);ax.legend();fig.tight_layout()
        fig.savefig(figures/'wall-time-breakdown.pdf');plt.close(fig)
    if overlap or nand:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        fig,axes=plt.subplots(2,1,figsize=(13,10))
        for ax,rows,value,ylabel in [(axes[0],[r for r in overlap if r['overlap_fraction'] is not None],'overlap_fraction','Guest load–remaining fraction'),
                                     (axes[1],nand,'mean_active','NAND mean active services')]:
            labels=[r['backend']+':'+r['cell'].replace('smoke-W4-','').replace('-r1-none','') for r in rows]
            ax.bar(labels,[r[value] for r in rows]);ax.set_ylabel(ylabel);ax.tick_params(axis='x',labelrotation=30)
        fig.tight_layout();fig.savefig(figures/'separate-overlap-domains.pdf');plt.close(fig)
    text=['# Native IV-A results','',f'Validated sessions: {len(inputs)}. Performance conditions: {len(aggregate)}.','',
          'Statistics use three per-run means and sample SD. Trace/smoke latency is excluded. No absolute SSD-versus-CMM-H superiority claim.','',
          '| Backend | Mode | Mean ms ± SD | NAND reads/query | Recall@10 (%) | Prepare+wait ms | Remaining ms | Main CPU ms | Helper CPU ms |',
          '|---|---|---:|---:|---:|---:|---:|---:|---:|']
    for r in aggregate:text.append(f'| {r["backend"]} | {r["mode"]} | {r["latency_ms_mean"]:.4f} ± {r["latency_ms_sd"]:.4f} | {r["nand_reads_per_query_mean"]:.3f} | {r["recall_percent_mean"]:.4f} | {r["prepare_wait_ms_mean"]:.4f} | {r["remaining_ms_mean"]:.4f} | {r["main_cpu_ms_mean"]:.4f} | {r["helper_cpu_ms_mean"]:.4f} |')
    text+=['','Detailed values: [aggregate with sample SD for all metrics](aggregated.csv), [comparisons](comparisons.csv), [equivalence](equivalence.csv), [logical work](work.csv), [guest overlap](overlap.csv), [NAND overlap](nand-concurrency.csv).',
           'Guest remaining includes load stalls. NAND model time and guest time are not calibrated. Helper/main NAND origin and pure-compute overlap are unavailable.',
           'LatePrepare and SyncLoad both have explicit preparation–remaining overlap OFF. CV >5% flags review; no repetitions are silently added or pooled.']
    (out/'result.md').write_text('\n'.join(text)+'\n')
    return aggregate,comparisons

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--input',type=Path,nargs='+',required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();report(a.input,a.output)
