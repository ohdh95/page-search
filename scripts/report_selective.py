#!/usr/bin/env python3
"""Aggregate a complete policy-aware native cohort, including n=1 pilot.

One performance session per invocation avoids pooling different backings.
Use measured points only at requested recall thresholds; no extrapolation.
"""
import argparse,csv,json,statistics as st
from pathlib import Path
from analyze_selective import DEFERRED_FIELDS, graph_summary
from selective_plan import SCHEMAS


def write(path,rows):
    with path.open('x',newline='') as f:
        if not rows:return
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)


def report(directory,out,targets):
    manifest=json.loads((directory/'manifest.json').read_text());status=json.loads((directory/'status.json').read_text())
    schema = manifest['config'].get('schema')
    if schema not in SCHEMAS or status['status']!='COMPLETE' or status['completed']!=[c['label'] for c in manifest['cells']]:raise ValueError('complete selective cohort required')
    out.mkdir(parents=True,exist_ok=False);groups={};traces=[]
    for c in manifest['cells']:
        unit=directory/'runs'/c['label'];s=json.loads((unit/'summary.json').read_text());m=json.loads((unit/'run_metadata.json').read_text())
        g=graph_summary(unit/'run',m)
        if s['status']!='PASS' or g!=s['graph_access']:raise ValueError('unverified cell: '+c['label'])
        graph = dict(g['mean'])
        if schema == 'selective-page-v2':
            for field in DEFERRED_FIELDS:
                graph.setdefault(field, 0)
        if c['phase']!='performance':
            trace = dict(case=c['case_id'],L=c['L'],W=c['W'],phase=c['phase'],trace_queries=g['trace_queries'],**graph)
            if schema == 'selective-page-v2':
                trace['search_mode'] = c['search_mode']
            traces.append(trace)
            continue
        if c['trace_count'] or c['device_trace']:raise ValueError('traced performance cell')
        key=(m['backend'],m['index_layout'],c['case_id'],c['search_mode'],c['extra_k'],c['use_ratio'],c['L'],c['W'])
        groups.setdefault(key,[]).append(dict(rep=c['repetition'],recall_percent=s['recall_percent'],nand_reads_per_query=s['nand']['nand_reads_per_query'],
            latency_ms_diagnostic=s['latency_us']['mean']/1000,exact_distance_count=s['work_mean']['exact_distance_count'],
            pq_distance_count=s['work_mean']['pq_distance_count'],**graph))
    aggregate=[]
    for key,runs in groups.items():
        n=len(runs);expected=manifest['config'].get('repetitions',1)
        if sorted(r['rep'] for r in runs)!=list(range(1,expected+1)):raise ValueError('incomplete/duplicate repetitions')
        row=dict(zip(('backend','layout','case','search_mode','extra_k','use_ratio','L','W'),key));row['repetitions']=n
        for field in runs[0]:
            if field=='rep':continue
            vals=[r[field] for r in runs];row[field]=st.mean(vals);row[field+'_sd']=st.stdev(vals) if n>1 else None
        row['payload_for_backend']=row['ssd_read_payload_bytes'] if row['backend']=='ssd' else row['unique_line_payload_bytes']
        row['payload_scope']='SSD submitted read payload' if row['backend']=='ssd' else 'estimated cold-query unique-line graph payload'
        aggregate.append(row)
    write(out/'aggregated.csv',aggregate);write(out/'diagnostic_traces.csv',traces)
    # Report all qualifying observed points, plus explicit missing cases.
    matched=[]
    for target in targets:
        for case in sorted({r['case'] for r in aggregate}):
            eligible=[r for r in aggregate if r['case']==case and r['recall_percent']>=target]
            if not eligible:matched.append(dict(target_recall=target,case=case,status='not_reached',L=None,recall_percent=None,nand_reads_per_query=None,payload=None,pareto=None));continue
            for r in eligible:
                others=[x for x in aggregate if x['recall_percent']>=target]
                dominated=any(x['nand_reads_per_query']<=r['nand_reads_per_query'] and x['payload_for_backend']<=r['payload_for_backend'] and (x['nand_reads_per_query']<r['nand_reads_per_query'] or x['payload_for_backend']<r['payload_for_backend']) for x in others)
                matched.append(dict(target_recall=target,case=case,status='measured',L=r['L'],recall_percent=r['recall_percent'],nand_reads_per_query=r['nand_reads_per_query'],payload=r['payload_for_backend'],pareto=not dominated))
    write(out/'recall_thresholds.csv',matched)
    (out/'README.md').write_text('# Selective Page Search results\n\nOnly complete source sessions are included. Repetition SD is blank for n=1. Latency is diagnostic with graph accounting enabled, not uninstrumented timing or real CMM-H latency. Graph payload is estimated, not actual CXL wire traffic. Recall thresholds use all observed qualifying points; no interpolation/extrapolation. Pareto compares NAND reads and payload within this cohort. SSD and CMM-H reports use different payload definitions.\n')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--input',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--recall',nargs='+',type=float,default=[90,95]);a=p.parse_args();report(a.input,a.output,a.recall)
