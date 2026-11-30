#!/usr/bin/env python3
"""Six fresh n=1 IV-A performance cells; never reuse prior measurements or invent SD."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import statistics
import sys

REPO=Path('/home/ohdh95/graduate_work/page-search')
sys.path.insert(0,str(REPO/'scripts'))
from analyze_iv_a import summarize,read,WORK,PHASES
from run_native_iv_a import check_metadata
from iv_a_native.counters import normalize

MODES={'ssd':['ssd-sync','ssd-async'],'cmmh':['late-prepare','sync-load','parallel-load','parallel-prefetch']}
PAIRS=[('H1','ssd-sync','ssd-async'),('H2','late-prepare','sync-load'),('H3','parallel-load','parallel-prefetch')]
def load(path):return json.loads(path.read_text())
def save(path,value):
    with path.open('x') as f:json.dump(value,f,indent=2,ensure_ascii=False,allow_nan=False);f.write('\n')
def table(path,rows):
    with path.open('x',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator='\n');writer.writeheader();writer.writerows(rows)
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def analyze(raw,out):
    collection=load(raw/'collection-status.json')
    if collection['status']!='COLLECTION_COMPLETE' or set(collection['completed_backends'])!=set(MODES):raise ValueError('collection incomplete')
    rows=[];validation=[];reference=None;inputs=None;backing=None;source=[]
    for backend,modes in MODES.items():
        session=raw/(backend+'-session-a1');manifest=load(session/'manifest.json');state=load(session/'status.json');config=manifest['config']
        if state['status']!='COMPLETE' or state['completed']!=[c['label'] for c in manifest['cells']]:raise ValueError('session incomplete')
        if [c['mode'] for c in manifest['cells']]!=modes or manifest['scope']!='performance':raise ValueError('unexpected measured modes/scope')
        if manifest['source_commit']!='33492d1493370f03e6e40b1296cff0a8614ae1b2':raise ValueError('wrong native controller commit')
        if config['repetitions']!=1 or config['use_ratio']!=1 or config['index_layout']!='partition':raise ValueError('pilot settings differ')
        identity=sha(session/'input-provenance.json')
        if inputs and inputs!=identity:raise ValueError('backend input provenance mismatch')
        inputs=identity;source.append(dict(session=str(session),config=config,source_commit=manifest['source_commit'],input_provenance_sha256=identity))
        for cell in manifest['cells']:
            if cell['queries']!=10000 or cell['trace_count'] or cell['device_trace'] or cell['repetition']!=1 or cell['W']!=4 or cell['L']!=300:
                raise ValueError('not a fresh 10k trace-OFF pilot cell')
            unit=session/'runs'/cell['label'];stem=unit/'run';meta,query_rows=read(stem);check_metadata(meta,cell,config)
            if meta['trace_enabled'] or (unit/'device-trace.csv').exists() or (unit/'run_trace.csv').exists():raise ValueError('trace-enabled performance data')
            actual=summarize(stem,compare=reference);reference=reference or stem
            if actual['recall_percent']!=load(Path(str(reference)+'_metadata.json'))['recall_percent']:raise ValueError('Recall mismatch')
            window=normalize(backend,load(unit/'native-counter-raw.json'),10000,unit/'native-counter-raw.json',True)
            recorded=load(unit/'nand-window.json')
            for k in window:
                if k!='raw_counter_file' and window[k]!=recorded[k]:raise ValueError('native window reconciliation failed: '+k)
            if normalize(backend,load(unit/'counter-zero.json'),1,unit/'counter-zero.json',True)['nand_reads_total']!=0:raise ValueError('nonzero starting counter')
            placement=load(unit/'placement.json');device=load(unit/'device-configuration.json')
            if placement['status']!='ok' or not placement['host']['physical_cores_distinct'] or not device['configuration_verified']:raise ValueError('placement/device verification missing')
            if backend=='cmmh':
                current=load(unit/'retained-backing.json')
                if backing is not None and current!=backing:raise ValueError('retained backing changed')
                backing=current
            phases={k:actual['phase_mean_us'][k]/1000 for k in PHASES}
            latency=actual['latency_us']['mean']/1000;other=latency-sum(phases.values())
            if other < -0.0001:raise ValueError('negative wall time residual')
            row=dict(backend=backend,mode=cell['mode'],repetitions=1,queries=10000,latency_ms=latency,repeat_sd_ms=None,
                nand_reads_total=window['nand_reads_total'],nand_reads_per_query=window['nand_reads_per_query'],recall_percent=actual['recall_percent'],
                prepare_submit_ms=phases['prepare_or_submit_us'],wait_ms=phases['wait_us'],
                prepare_wait_ms=phases['prepare_or_submit_us']+phases['wait_us'],remaining_ms=phases['previous_page_us'],
                target_ms=phases['seed_expand_us'],cached_node_ms=phases['cached_node_us'],other_ms=other,
                main_cpu_ms=actual['cpu_mean_us']['main']/1000,helper_cpu_ms=actual['cpu_mean_us']['helper']/1000,
                H=meta['H'],**{k:actual['work_mean'][k] for k in WORK if k!='algorithm_digest'})
            rows.append(row)
            validation.append(dict(cell=cell['label'],backend=backend,status='PASS',queries=10000,reference=str(reference),
                result_ids_sha256=sha(unit/'run_idx_uint32.bin'),result_distances_sha256=sha(unit/'run_dists_float.bin'),
                logical_work_and_digest_equal=True,bit_exact_topk_equal=True,recall_equal=True,trace_off=True,
                device_configuration_verified=True,actual_cpu_numa_placement_verified=True,
                raw_query_csv=str(unit/'run_queries.csv'),native_raw_counter=str(unit/'native-counter-raw.json')))
    by={r['mode']:r for r in rows};comparisons=[]
    for hypothesis,baseline,test in PAIRS:
        a,b=by[baseline],by[test]
        comparisons.append(dict(hypothesis=hypothesis,backend=a['backend'],baseline=baseline,test=test,baseline_normalized=1,
            test_normalized=b['latency_ms']/a['latency_ms'],latency_reduction_percent=100*(a['latency_ms']-b['latency_ms'])/a['latency_ms'],
            nand_change_percent=100*(b['nand_reads_total']-a['nand_reads_total'])/a['nand_reads_total'],
            prepare_wait_change_ms=b['prepare_wait_ms']-a['prepare_wait_ms'],remaining_change_ms=b['remaining_ms']-a['remaining_ms'],
            main_cpu_change_ms=b['main_cpu_ms']-a['main_cpu_ms'],helper_cpu_change_ms=b['helper_cpu_ms']-a['helper_cpu_ms'],
            results_and_work_equal=True,repeat_sd_available=False))
    decisions={
        'H1':dict(direction_supported=comparisons[0]['latency_reduction_percent']>0 and comparisons[0]['prepare_wait_change_ms']<0,
            criterion='SSD Async faster with lower exposed prepare+wait; inspect measured NAND change separately'),
        'H2':dict(direction_supported=comparisons[1]['latency_reduction_percent']<comparisons[0]['latency_reduction_percent'],
            criterion='Direct-load repositioning improvement smaller than SSD improvement; both CMM-H controls have explicit overlap OFF'),
        'H3':dict(direction_supported=comparisons[2]['latency_reduction_percent']>0 and comparisons[2]['prepare_wait_change_ms']<0,
            criterion='Same H4: ParallelPrefetch faster with lower exposed prepare+wait'),
        'scope':'single-run preliminary direction only; no significance, measured overlap fraction or device superiority claim'}
    out.mkdir(parents=True,exist_ok=False)
    table(out/'pilot-summary.csv',rows);table(out/'pilot-comparisons.csv',comparisons);save(out/'equivalence.json',validation)
    save(out/'hypotheses.json',decisions);save(out/'provenance.json',dict(run_id=raw.name,raw_root=str(raw),sessions=source,
        reused_performance_or_trace_measurements=False,repetitions=1,repeat_standard_deviation=None,
        guest_trace=False,native_trace=False,retained_cmmh_backing_verified=True,input_provenance_equal=True))
    a,b=by['sync-load'],by['parallel-prefetch']
    save(out/'supplementary-total-change.json',dict(baseline=a['mode'],test=b['mode'],latency_reduction_percent=100*(a['latency_ms']-b['latency_ms'])/a['latency_ms'],
        scope='combines helper resource use, parallel issue and wait position; not overlap-only effect'))
    figures=out/'figures';figures.mkdir()
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig,axes=plt.subplots(1,3,figsize=(13,4.5))
    for ax,c in zip(axes,comparisons):
        ax.bar([c['baseline'],c['test']],[1,c['test_normalized']],color=['#8b9299','#2476ad']);ax.set_ylim(0,max(1,c['test_normalized'])*1.28)
        ax.set_title(c['hypothesis']+f": latency reduction {c['latency_reduction_percent']:.2f}%")
        ax.set_ylabel('Mean latency / baseline');ax.tick_params(axis='x',labelrotation=18)
    fig.suptitle('Fresh IV-A pilot: 10,000 queries, one run per mode, trace OFF; no repeat error bars')
    fig.tight_layout();fig.savefig(figures/'pilot-normalized-latency.pdf');plt.close(fig)
    fig,ax=plt.subplots(figsize=(13,5.7));labels=[r['mode'] for r in rows];bottom=[0.]*len(rows)
    for key,label in [('prepare_submit_ms','Prepare / submit'),('wait_ms','Wait / late preparation'),('remaining_ms','Remaining'),
                      ('target_ms','Target'),('cached_node_ms','Cached node'),('other_ms','Other')]:
        values=[r[key] for r in rows];ax.bar(labels,values,bottom=bottom,label=label);bottom=[a+b for a,b in zip(bottom,values)]
    for i,total in enumerate(bottom):ax.text(i,total+max(bottom)*.015,f'{total:.3f}',ha='center',fontsize=9)
    ax.set_ylim(0,max(bottom)*1.22);ax.set_ylabel('Mean search latency (ms/query)');ax.tick_params(axis='x',labelrotation=22)
    ax.set_title('Fresh n=1 pilot: search-thread wall time; helper CPU excluded from stack')
    ax.legend(ncol=3,fontsize=9);fig.tight_layout();fig.savefig(figures/'pilot-latency-breakdown.pdf');plt.close(fig)
    return rows,comparisons,decisions

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--raw',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    analyze(a.raw.resolve(),a.output.resolve())
