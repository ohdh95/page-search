#!/usr/bin/env python3
"""T1 latency/work/CPU and guest load–remaining overlap. Never infer NAND from touches."""
import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path
import statistics
from analyze_search_trace import union, intersection

WORK=['logical_page_requests','beam_count','seed_expand_count','remaining_node_count',
      'extra_expand_count','exact_distance_count','centroid_distance_count','pq_distance_count','algorithm_digest']
PHASES=['prepare_or_submit_us','previous_page_us','cached_node_us','wait_us','seed_expand_us']

def read(stem):
    meta=json.loads(Path(str(stem)+'_metadata.json').read_text())
    with Path(str(stem)+'_queries.csv').open() as f:rows=list(csv.DictReader(f))
    if len(rows)!=meta['query_count'] or not rows or meta['T']!=1:raise ValueError('incomplete or non-T1 data')
    if [int(r['query_id']) for r in rows]!=list(range(len(rows))):raise ValueError('query sequence mismatch')
    return meta,rows

def overlap(path):
    groups=defaultdict(list)
    with Path(path).open() as f:
        for e in csv.DictReader(f):groups[(int(e['query_id']),int(e['beam_id']))].append(e)
    result=[]
    for (query,beam),events in sorted(groups.items()):
        pending={};reads=[];remaining=[];wait_end=None;target_start=None
        for e in sorted(events,key=lambda e:int(e['timestamp_ns'])):
            name=e['event'];ts=int(e['timestamp_ns'])
            if name=='wait_end':wait_end=ts
            if name=='seed_start':target_start=ts
            if name not in ['main_read_start','main_read_end','helper_read_start','helper_read_end','previous_start','previous_end']:continue
            category,action=name.rsplit('_',1);key=(category,e['thread_id'],e['page_id'])
            if action=='start':
                if key in pending:raise ValueError('duplicate interval start')
                pending[key]=ts
            else:
                if key not in pending:raise ValueError('missing interval start')
                interval=(pending.pop(key),ts)
                (remaining if category=='previous' else reads).append(interval)
        if pending:raise ValueError('incomplete interval')
        if reads and (wait_end is None or any(end>wait_end for _,end in reads) or target_start is None or target_start<wait_end):
            raise ValueError('target used before completion')
        duration=sum(b-a for a,b in union(reads));both=intersection(reads,remaining)
        result.append(dict(query_id=query,round_id=beam,load_union_ns=duration,load_remaining_overlap_ns=both,
                           overlap_fraction=both/duration if duration else None))
    return result

def nand_delta(before,after,queries,backend):
    def unpack(path):
        value=json.loads(Path(path).read_text())
        return value.get('nand_snapshot',value.get('after',value.get('before',value)))
    a,b=unpack(before),unpack(after)
    for key in ['schema','generation','page_bytes','count_point','device_prefetch_degree','femu_mode','cxl_skip_ftl']:
        if a[key]!=b[key]:raise ValueError('counter configuration/generation changed: '+key)
    if b['count_point']!='model_issue' or b['page_bytes']!=4096 or b['device_prefetch_degree']!=0:
        raise ValueError('invalid NAND semantics or Next-N enabled')
    if backend=='cmmh' and (b['femu_mode']!=6 or b['cxl_skip_ftl']!=0):raise ValueError('CMM-H FTL bypass/wrong mode')
    fields=['cxl_demand_read','cxl_write_fetch','nvme_read','nvme_write_fetch','prefetch','gc','other']
    deltas={k:b[k]-a[k] for k in fields}
    total=b['total']-a['total']
    if min(deltas.values())<0 or sum(deltas.values())!=total or deltas['prefetch'] or b['cxl_read_unmapped_programs']!=a['cxl_read_unmapped_programs']:
        raise ValueError('counter rollback/category mismatch, prefetch, or first-touch programs')
    return dict(total=total,total_per_query=total/queries,categories=deltas,helper_origin=None,main_origin=None,refetch=None,
                scope='model-issued NAND reads; origin cannot be inferred from demand category')

def summarize(stem,before=None,after=None,compare=None):
    meta,rows=read(stem);lat=sorted(float(r['latency_us']) for r in rows)
    if any(sum(float(r[k]) for k in PHASES)>float(r['latency_us'])+.1 for r in rows):raise ValueError('phase durations exceed query')
    avg=lambda field:statistics.mean(float(r[field]) for r in rows)
    mode=meta['page_mode'];prep=avg('prepare_or_submit_us');wait=avg('wait_us')
    result=dict(mode=mode,query_count=len(rows),W=meta['W'],H=meta['H'],recall_percent=meta['recall_percent'],
                latency_us=dict(mean=statistics.mean(lat),**{f'p{p}':lat[min(len(lat)-1,int(len(lat)*p/100))] for p in [50,95,99]}),
                work_mean={k:avg(k) for k in WORK if k!='algorithm_digest'},phase_mean_us={k:avg(k) for k in PHASES},
                main_prepare_us=prep if mode=='sync-load' else wait if mode=='late-prepare' else 0,
                helper_submit_us=prep if mode.startswith('helper-') else 0,helper_wait_us=wait if mode.startswith('helper-') else 0,
                cpu_mean_us=dict(main=avg('search_thread_cpu_us'),helper=avg('helper_cpu_us'),total=avg('search_thread_cpu_us')+avg('helper_cpu_us')),
                nand=None,nand_compute_overlap=None,clock_scope='guest steady clock; host NAND timeline analyzed separately',
                helper_cpu_scope=meta['helper_cpu_scope'])
    trace=Path(str(stem)+'_trace.csv')
    if trace.exists():
        rounds=overlap(trace);duration=sum(r['load_union_ns'] for r in rounds);both=sum(r['load_remaining_overlap_ns'] for r in rounds)
        if mode in ['sync-load','helper-immediate-wait','late-prepare'] and both:raise ValueError('serial control overlaps preparation/remaining')
        result['guest_overlap']=dict(rounds=rounds,load_union_ns=duration,load_remaining_overlap_ns=both,
                                     overlap_fraction=both/duration if duration else None)
    if bool(before)!=bool(after):raise ValueError('both counter snapshots required')
    if before:result['nand']=nand_delta(before,after,len(rows),meta['backend'])
    if compare:
        other,other_rows=read(compare)
        for key in ['W','L','K','use_ratio','query_count','search_io_limit']:
            if meta[key]!=other[key]:raise ValueError('comparison parameter mismatch: '+key)
        if [[r[k] for k in WORK] for r in rows]!=[[r[k] for k in WORK] for r in other_rows]:raise ValueError('logical work/digest mismatch')
        for suffix in ['_idx_uint32.bin','_dists_float.bin']:
            if Path(str(stem)+suffix).read_bytes()!=Path(str(compare)+suffix).read_bytes():raise ValueError('TopK mismatch')
        result['equivalent_to']=str(compare)
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--stem',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--compare',type=Path)
    p.add_argument('--nand-before',type=Path);p.add_argument('--nand-after',type=Path);a=p.parse_args()
    a.output.write_text(json.dumps(summarize(a.stem,a.nand_before,a.nand_after,a.compare),indent=2)+'\n')
if __name__=='__main__':main()
