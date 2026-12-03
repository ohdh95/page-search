#!/usr/bin/env python3
"""Validate semantic ranges; report payload estimates, never measured CXL bytes."""
import argparse
import csv
import json
import statistics
from collections import OrderedDict
from pathlib import Path

LINE=64
FIELDS=('round_count_all','extra_rank_pq_count','extra_pages_considered','extra_candidates_eligible','extra_nodes_selected',
        'expanded_unique_nodes','full_exact_unique_nodes','repeated_expansions','vector_read_bytes','degree_read_bytes',
        'neighbors_read_bytes','graph_semantic_bytes','graph_line_refs','graph_unique_lines','unique_line_payload_bytes',
        'no_reuse_line_payload_bytes','prep_touch_count','ssd_read_payload_bytes')

DEFERRED_FIELDS = (
    'deferred_pages_considered', 'deferred_candidates_ranked', 'deferred_attempted',
    'deferred_rejected_by_distance', 'deferred_inserted_count', 'deferred_expanded_count',
    'deferred_not_expanded_count',
)
BEAM_MODES = ('beam', 'selective', 'deferred')


def lines_for_range(offset,size):
    if offset<0 or size<0:raise ValueError('negative range')
    return range(offset//LINE,(offset+size-1)//LINE+1) if size else range(0)


def read_csv(path):
    with Path(path).open() as f:return list(csv.DictReader(f))


def validate_deferred_trace(stem, ranges, stats):
    traced = {query: {} for query in ranges}
    rejected = {query: set() for query in ranges}
    counts = {query: [0, 0, 0] for query in ranges}
    for event in read_csv(str(stem) + '_trace.csv'):
        name = event['event']
        if name not in ('deferred_candidate_insert', 'deferred_candidate_reject', 'deferred_candidate_expand'):
            continue
        query, node, round_id, page, slot = (
            int(event[key]) for key in ('query_id', 'node_id', 'beam_id', 'page_id', 'slot')
        )
        if query not in traced:
            raise ValueError('unexpected deferred trace query')
        candidates = traced[query]
        if name == 'deferred_candidate_expand':
            first = candidates.get(node)
            if first is None or round_id <= first[0] or (page, slot) != first[1:3] or first[3] is not None:
                raise ValueError('deferred expansion lacks an earlier insertion on the same page')
            candidates[node] = (*first[:3], round_id)
            counts[query][2] += 1
        else:
            if node in candidates or node in rejected[query]:
                raise ValueError('duplicate deferred discovery')
            if name == 'deferred_candidate_insert':
                candidates[node] = (round_id, page, slot, None)
                counts[query][0] += 1
            else:
                rejected[query].add(node)
                counts[query][1] += 1
    for query, reads in ranges.items():
        vector_reads = set()
        for read in reads:
            node = int(read['node_id'])
            if node in rejected[query]:
                raise ValueError('rejected deferred candidate was read')
            if node not in traced[query]:
                continue
            _, page, _, expanded = traced[query][node]
            if int(read['round_id']) != expanded or int(read['page_id']) != page:
                raise ValueError('deferred record read outside its later target expansion')
            if read['event'] == 'vector_read':
                vector_reads.add(node)
        if vector_reads != {node for node, candidate in traced[query].items() if candidate[3] is not None}:
            raise ValueError('deferred expansion has no associated vector read')
        expected = [stats[query][field] for field in
                    ('deferred_inserted_count', 'deferred_rejected_by_distance', 'deferred_expanded_count')]
        if counts[query] != expected:
            raise ValueError('deferred counters differ from sampled events')


def graph_summary(stem,meta=None):
    stem=Path(stem)
    if meta is None:meta=json.loads(Path(str(stem)+'_metadata.json').read_text())
    if meta.get('graph_access_stats') is not True or meta['cache_line_bytes']!=LINE or meta['H']!=0:
        raise ValueError('requires graph-accounted H0 run')
    rows=read_csv(str(stem)+'_graph_access.csv');work=read_csv(str(stem)+'_queries.csv')
    if len(rows)!=meta['query_count'] or len(rows)!=len(work) or not rows:raise ValueError('incomplete graph accounting')
    stats=[];algo=meta['search_mode'];budget=meta['extra_k'];record=meta['record_bytes'];vector=meta['vector_bytes']
    deferred = algo == 'deferred'
    if deferred and meta.get('schema_version') != 3:
        raise ValueError('deferred output requires schema version 3')
    fields = FIELDS + (DEFERRED_FIELDS if deferred else ())
    for q,(r,w) in enumerate(zip(rows,work)):
        if int(r['query_id'])!=q or int(w['query_id'])!=q:raise ValueError('query order mismatch')
        d={k:int(r[k]) for k in fields}
        if min(d.values())<0 or d['prep_touch_count'] or d['graph_semantic_bytes']!=sum(d[k] for k in ('vector_read_bytes','degree_read_bytes','neighbors_read_bytes')):
            raise ValueError('invalid graph scope/counters')
        if d['graph_unique_lines']>d['graph_line_refs'] or d['unique_line_payload_bytes']!=LINE*d['graph_unique_lines'] or d['no_reuse_line_payload_bytes']!=LINE*d['graph_line_refs']:
            raise ValueError('inconsistent line model')
        if d['round_count_all']<int(w['beam_count']) or d['vector_read_bytes']!=int(w['exact_distance_count'])*vector:
            raise ValueError('round or exact/vector accounting mismatch')
        if algo in BEAM_MODES:
            if d['repeated_expansions'] or d['expanded_unique_nodes']!=int(w['seed_expand_count'])+int(w['extra_expand_count']) or d['expanded_unique_nodes']!=d['full_exact_unique_nodes']:
                raise ValueError('duplicate or missing expansion')
            if d['extra_nodes_selected']!=int(w['extra_expand_count']) or d['extra_nodes_selected']>budget*d['extra_pages_considered'] or d['extra_rank_pq_count']!=d['extra_candidates_eligible'] or d['extra_nodes_selected']>d['extra_candidates_eligible']:
                raise ValueError('invalid selective work/budget')
            if budget==0 and any(d[k] for k in ('extra_rank_pq_count','extra_pages_considered','extra_candidates_eligible','extra_nodes_selected')):
                raise ValueError('k=0 must do no extra selection')
        if deferred:
            pages, ranked, attempted, rejected, inserted, expanded, unexpanded = (
                d[field] for field in DEFERRED_FIELDS
            )
            if not (expanded <= inserted <= attempted <= min(ranked, budget * pages)
                    and inserted + rejected == attempted and unexpanded == inserted - expanded):
                raise ValueError('invalid deferred work/budget')
            if int(w['extra_expand_count']) or any(d[key] for key in (
                    'extra_rank_pq_count', 'extra_pages_considered',
                    'extra_candidates_eligible', 'extra_nodes_selected')):
                raise ValueError('deferred candidates cannot expand as immediate extras')
            if budget == 0 and (pages or ranked):
                raise ValueError('deferred k=0 must skip page ranking')
        if meta['backend']=='ssd':
            if d['ssd_read_payload_bytes']!=4096*int(w['logical_page_requests']):raise ValueError('SSD no-cache payload mismatch')
        elif d['ssd_read_payload_bytes']:raise ValueError('unexpected SSD payload')
        stats.append(d)
    path=Path(str(stem)+'_graph_ranges.csv');trace_count=0
    if path.exists():
        grouped={}
        for r in read_csv(path):
            q=int(r['query_id']);off=int(r['graph_offset']);size=int(r['bytes']);pid=int(r['page_id']);slot=(off%4096)//record
            if not 0<=q<len(stats) or off//4096!=pid+1 or not 0<=slot<meta['nodes_per_page'] or size<=0 or off%4096+size>(slot+1)*record:
                raise ValueError('invalid graph-relative record range')
            if r['event'] not in ('vector_read','degree_read','neighbors_read') or r['role'] not in ('target','remaining','extra'):
                raise ValueError('invalid semantic range classification')
            rows_q=grouped.setdefault(q,[])
            if int(r['sequence'])!=len(rows_q):raise ValueError('range sequence mismatch')
            if algo in BEAM_MODES and r['role']=='remaining':raise ValueError('beam/selected-only path read a remaining record')
            if deferred and r['role']!='target':
                raise ValueError('deferred graph read must be a target')
            rows_q.append(r)
        for q,rs in grouped.items():
            refs=0;unique=set();bytes_total=0
            for r in rs:
                off=int(r['graph_offset']);size=int(r['bytes']);ls=lines_for_range(off,size)
                refs+=len(ls);unique.update(ls);bytes_total+=size
            if (refs,len(unique),bytes_total)!=(stats[q]['graph_line_refs'],stats[q]['graph_unique_lines'],stats[q]['graph_semantic_bytes']):
                raise ValueError('trace/counter mismatch')
        if deferred:
            validate_deferred_trace(stem, grouped, stats)
        trace_count=len(grouped)
        expected=min(meta['trace_count'],max(0,meta['query_count']-meta['trace_first']))
        if trace_count!=expected:raise ValueError('missing sampled range queries')
    elif meta['trace_enabled']:raise ValueError('missing graph range trace')
    return dict(scope='semantic graph reads; per-query cold unique-line and no-reuse range models, not measured CXL bytes',
                graph_query_count=len(stats),trace_queries=trace_count,
                mean={k:statistics.mean(d[k] for d in stats) for k in fields})


def cache_model(ranges,capacity,ways,reset_each_query=True):
    """Graph-only set associative LRU over SEMANTIC ranges, no CPU/HW prefetch."""
    if type(capacity) is not int or type(ways) is not int or ways<1 or capacity<LINE*ways or capacity%(LINE*ways):
        raise ValueError('capacity must be a positive multiple of line size * ways')
    nsets=capacity//(LINE*ways);sets={};fills=refs=0;previous=None;queries=set()
    for r in ranges:
        q=int(r['query_id'])
        if previous is not None and q<previous:raise ValueError('unordered query stream')
        if reset_each_query and q!=previous:sets.clear()
        previous=q;queries.add(q)
        for line in lines_for_range(int(r['graph_offset']),int(r['bytes'])):
            refs+=1;s=sets.setdefault(line%nsets,OrderedDict())
            if line in s:s.move_to_end(line)
            else:
                fills+=1;s[line]=None
                if len(s)>ways:s.popitem(last=False)
    return dict(scope='graph-only modeled LRU, semantic ranges; cold-query' if reset_each_query else 'graph-only modeled LRU, contiguous stream initialized cold',
                capacity_bytes=capacity,ways=ways,queries=len(queries),line_refs=refs,line_fills=fills,modeled_payload_bytes=fills*LINE)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--stem',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--cache-mib',type=int);p.add_argument('--ways',type=int,default=16)
    a=p.parse_args();result=graph_summary(a.stem)
    if a.cache_mib is not None:
        # Sampled streams cannot reconstruct warm cache state. Always cold/query.
        result['cache_model']=cache_model(read_csv(str(a.stem)+'_graph_ranges.csv'),a.cache_mib*(1<<20),a.ways)
    with a.output.open('x') as f:json.dump(result,f,indent=2,allow_nan=False);f.write('\n')
if __name__=='__main__':main()
