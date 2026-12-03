#!/usr/bin/env python3
"""Actual application fixture tests for the patched checkout (host RAM, not Cylon)."""
import argparse
from bisect import insort
import csv
import ctypes
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from collections import defaultdict
from run_equivalence import fixture
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from analyze_selective import graph_summary


def csvrows(path):
    with open(path) as f:return list(csv.DictReader(f))


def layout(prefix):
    blob=Path(str(prefix)+'_partition.bin').read_bytes();P,np,n=struct.unpack_from('<QQQ',blob);off=24;pages=[];loc={}
    for pid in range(np):
        count,=struct.unpack_from('<I',blob,off);off+=4
        ids=struct.unpack_from('<'+'I'*count,blob,off);off+=4*count
        for slot,id in enumerate(ids):loc[id]=(pid,slot)
        pages.append(ids)
    assert len(loc)==n
    return pages,loc


def reference_scores(prefix,dtype):
    # The repository's fixture uses exactly one PQ chunk, zero centroid,
    # integer/1/8-valued coordinates and code i for vector i. Its scores can
    # be recomputed independently without C++ search/PQ helper calls.
    query=Path(str(prefix)+'_query.bin').read_bytes();count,dim=struct.unpack_from('<II',query)
    fmt='B' if dtype=='uint8' else 'f';values=struct.unpack_from('<'+fmt*(count*dim),query,8)
    pivots=Path(str(prefix)+'_pq_pivots.bin').read_bytes();start,=struct.unpack_from('<Q',pivots,8)
    n,d=struct.unpack_from('<II',pivots,start);assert n==256 and d==dim
    centers=struct.unpack_from('<'+'f'*(n*d),pivots,start+8)
    codes=Path(str(prefix)+'_pq_compressed.bin').read_bytes();nodes,chunks=struct.unpack_from('<II',codes);assert chunks==1
    return [[sum((float(values[q*dim+i])-centers[codes[8+id]*dim+i])**2 for i in range(dim)) for id in range(nodes)] for q in range(count)]


def trace_check(stem,prefix,dtype,budget):
    pages,loc=layout(prefix);scores=reference_scores(prefix,dtype)
    events=csvrows(str(stem)+'_trace.csv');ranges=csvrows(str(stem)+'_graph_ranges.csv')
    rounds=defaultdict(list)
    for e in events:
        if e['event'] in ('frontier_select','seed_expand','selective_extra_expand'):
            rounds[int(e['query_id']),int(e['beam_id'])].append(e)
    expanded=defaultdict(set);seen=defaultdict(set);wanted=set()
    for (q,round_id),es in sorted(rounds.items()):
        targets=[int(e['node_id']) for e in es if e['event']=='frontier_select']
        seeds=[int(e['node_id']) for e in es if e['event']=='seed_expand']
        assert targets==seeds and len(targets)==len(set(targets))
        assert not expanded[q].intersection(seeds)
        expanded[q].update(seeds)
        wanted.update((q,round_id,id,'target') for id in seeds)
        actual=[int(e['node_id']) for e in es if e['event']=='selective_extra_expand'];expected=[]
        if budget:
            for id in targets:
                pid=loc[id][0]
                if pid in seen[q]:continue
                seen[q].add(pid)
                chosen=sorted((v for v in pages[pid] if v not in expanded[q] and v not in targets),key=lambda v:(scores[q][v],v))[:budget]
                expected.extend(chosen);expanded[q].update(chosen)
        assert actual==expected,(q,round_id,actual,expected)
        wanted.update((q,round_id,id,'extra') for id in actual)
    meta=json.loads(Path(str(stem)+'_metadata.json').read_text());record=meta['record_bytes'];vec=meta['vector_bytes']
    observed=defaultdict(list)
    for r in ranges:
        q=int(r['query_id']);round_id=int(r['round_id']);id=int(r['node_id']);pid,slot=loc[id]
        assert int(r['page_id'])==pid
        off=(pid+1)*4096+slot*record
        event=r['event'];size=int(r['bytes']);actual_off=int(r['graph_offset'])
        if event=='vector_read':assert (actual_off,size)==(off,vec)
        elif event=='degree_read':assert (actual_off,size)==(off+vec,4)
        else:assert event=='neighbors_read' and (actual_off,size)==(off+vec+4,31*4)
        observed[q,round_id,id,r['role']].append(event)
    assert set(observed)==wanted
    assert all(sorted(v)==['degree_read','neighbors_read','vector_read'] for v in observed.values())


def deferred_trace_check(stem, prefix, dtype, budget):
    pages, locations = layout(prefix)
    scores = reference_scores(prefix, dtype)
    graph = Path(str(prefix) + '_disk.index').read_bytes()
    metadata = json.loads(Path(str(stem) + '_metadata.json').read_text())
    records = {}
    for node, (page, slot) in locations.items():
        offset = (page + 1) * 4096 + slot * metadata['record_bytes'] + metadata['vector_bytes']
        degree, = struct.unpack_from('<I', graph, offset)
        records[node] = struct.unpack_from(f'<{degree}I', graph, offset + 4)
    rounds = defaultdict(list)
    for event in csvrows(str(stem) + '_trace.csv'):
        rounds[int(event['query_id']), int(event['beam_id'])].append(event)
    visited, considered, candidate_distances = defaultdict(set), defaultdict(set), defaultdict(list)
    for (query, _), events in sorted(rounds.items()):
        targets = [int(e['node_id']) for e in events if e['event'] == 'frontier_select']
        if not targets:
            continue
        discovered = visited[query]
        pool = candidate_distances[query]
        if not pool:
            assert len(targets) == 1
            discovered.add(targets[0])
            pool.append(scores[query][targets[0]])

        def visit(node):
            assert node not in discovered
            discovered.add(node)
            score = scores[query][node]
            if len(pool) == metadata['L'] and score >= pool[-1]:
                return False
            insort(pool, score)
            if len(pool) > metadata['L']:
                pool.pop()
            return True

        for target in targets:
            assert target in discovered
            for neighbor in records[target]:
                if neighbor not in discovered:
                    visit(neighbor)
        expected = []
        if budget:
            for target in targets:
                page = locations[target][0]
                if page in considered[query]:
                    continue
                considered[query].add(page)
                eligible = (node for node in pages[page] if node not in discovered)
                ranked = sorted(eligible, key=lambda node: (scores[query][node], node))[:budget]
                for node in ranked:
                    event = 'deferred_candidate_insert' if visit(node) else 'deferred_candidate_reject'
                    expected.append((event, node, *locations[node]))
        actual = [(e['event'], int(e['node_id']), int(e['page_id']), int(e['slot'])) for e in events
                  if e['event'] in ('deferred_candidate_insert', 'deferred_candidate_reject')]
        assert actual == expected


def main():
    p=argparse.ArgumentParser();p.add_argument('--build',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    a.output.mkdir(parents=True,exist_ok=True)
    lib=ctypes.CDLL('libnuma.so.1');mask=ctypes.c_void_p.in_dll(lib,'numa_all_nodes_ptr');lib.numa_bitmask_isbitset.argtypes=[ctypes.c_void_p,ctypes.c_uint]
    node=next(i for i in range(lib.numa_max_node()+1) if lib.numa_bitmask_isbitset(mask,i));cpu=min(os.sched_getaffinity(0))
    env=dict(os.environ,OMP_DYNAMIC='FALSE',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',KMP_BLOCKTIME='0')
    env.pop('LD_PRELOAD',None)
    report={'status':'RUNNING','scope':'host-RAM fixture correctness, not CXL traffic or device latency','cases':[]}
    def run(prefix,dtype,index_layout,mode,W,extra=None,ratio=None,backend='cmmh',legacy=False):
        name=f'{prefix.name}-{backend}-{mode}-W{W}-k{extra}-s{ratio}'+('-legacy' if legacy else '')
        root=a.output/name;stem=Path(str(root)+'_25');policy='legacy' if legacy else 'late-load' if backend=='cmmh' else 'ssd-sync'
        cmd=[a.build/'page_search','--storage_backend',backend,'--search_mode',mode,'--page_mode',policy,
             '--index_layout',index_layout,'--data_type',dtype,'--dist_fn','l2','--index_path_prefix',prefix,
             '--disk_file_path',str(prefix)+'_disk.index','--query_file',str(prefix)+'_query.bin','--gt_file',str(prefix)+'_truth.bin',
             '-T','1','-W',str(W),'-K','10','-L','25','--search_first_cpu',str(cpu),'--result_path',root,'--search_trace']
        if backend=='cmmh':cmd+=['--cmmh_numa_node',str(node)]
        if legacy:cmd+=['--cmmh_beam_workers','0']
        else:cmd+=['--graph_access_stats']
        if extra is not None:cmd+=['--extra_k',str(extra)]
        if ratio is not None:cmd+=['--use_ratio',str(ratio)]
        with (a.output/(name+'.log')).open('w') as f:subprocess.run(list(map(str,cmd)),env=env,stdout=f,stderr=subprocess.STDOUT,check=True,timeout=90)
        if not legacy:graph_summary(stem)
        report['cases'].append(name)
        return stem
    def equal(first,second,digest=True):
        for suffix in ('idx_uint32.bin','dists_float.bin'):
            assert Path(str(first)+'_'+suffix).read_bytes()==Path(str(second)+'_'+suffix).read_bytes()
        fields=['logical_page_requests','beam_count','seed_expand_count','extra_expand_count','exact_distance_count','pq_distance_count']+(['algorithm_digest'] if digest else [])
        work=lambda stem:[[r[k] for k in fields] for r in csvrows(str(stem)+'_queries.csv')]
        assert work(first)==work(second)
    def graph_equivalence(first, second):
        normal = lambda stem: [tuple(row.items()) for row in csvrows(str(stem) + '_graph_ranges.csv')]
        assert normal(first) == normal(second)

    def retained_deferred(prefix):
        plan = a.output / 'deferred-session.tsv'
        stem = a.output / 'retained'
        cells = [('active', 'deferred', 15), ('beam', 'beam', 0),
                 ('zero', 'deferred', 0), ('immediate', 'selective', 15)]
        plan.write_text(''.join(f'{label} ssd-sync 4 25 5 0 5 {mode} {budget} 1\n'
                                for label, mode, budget in cells))
        cmd = [a.build / 'page_search', '--storage_backend', 'ssd', '--search_mode', 'deferred',
               '--extra_k', '15', '--page_mode', 'ssd-sync', '--index_layout', 'identity',
               '--data_type', 'uint8', '--dist_fn', 'l2', '--index_path_prefix', prefix,
               '--disk_file_path', str(prefix) + '_disk.index',
               '--query_file', str(prefix) + '_query.bin', '--gt_file', str(prefix) + '_truth.bin',
               '-T', '1', '-W', '4', '-K', '10', '-L', '25', '--search_first_cpu', str(cpu),
               '--result_path', stem, '--iv_a_session_plan', plan,
               '--measurement_wait_for_go', '--measurement_wait_for_save']
        with (a.output / 'deferred-session.log').open('w') as log:
            subprocess.run(list(map(str, cmd)), input='LOAD\nGO\nSAVE\n' * len(cells),
                           text=True, env=env, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=90)
        for label, mode, budget in cells:
            output = f'{stem}_{label}_25'
            meta = json.loads(Path(output + '_metadata.json').read_text())
            assert (meta['search_mode'], meta['extra_k']) == (mode, budget)
            graph_summary(output, meta)
        equal(f'{stem}_beam_25', f'{stem}_zero_25')
        graph_equivalence(f'{stem}_beam_25', f'{stem}_zero_25')

    try:
        coverage = defaultdict(float)
        for dtype,dim,record,P in [('uint8',128,256,16),('float',96,512,8)]:
            for shape,n,shuffled in [('identity',77,False),('partition',P*4+1,True)]:
                prefix=a.output/f'{dtype}-{shape}';fixture(prefix,dtype,shuffled,dim=dim,record=record,per_page=P,n=n,degree31=True)
                graph=Path(str(prefix)+'_disk.index');sha=hashlib.sha256(graph.read_bytes()).hexdigest()
                for W in (1,2,4,8):
                    beam=run(prefix,dtype,shape,'beam',W)
                    zero=run(prefix,dtype,shape,'selective',W,0);equal(beam,zero);trace_check(zero,prefix,dtype,0)
                    if W==4:
                        legacy=run(prefix,dtype,shape,'beam',W,legacy=True);equal(beam,legacy,False)
                        for k in sorted({1,2,4,P-1}):
                            result=run(prefix,dtype,shape,'selective',W,k);trace_check(result,prefix,dtype,k)
                            if k==4:
                                ssd=run(prefix,dtype,shape,'selective',W,k,backend='ssd');equal(result,ssd);trace_check(ssd,prefix,dtype,k)
                        deferred_zero = run(prefix, dtype, shape, 'deferred', W, 0)
                        equal(beam, deferred_zero)
                        graph_equivalence(beam, deferred_zero)
                        deferred_trace_check(deferred_zero, prefix, dtype, 0)
                        for k in (1, P-1):
                            deferred = run(prefix, dtype, shape, 'deferred', W, k)
                            ssd_deferred = run(prefix, dtype, shape, 'deferred', W, k, backend='ssd')
                            equal(deferred, ssd_deferred)
                            graph_equivalence(deferred, ssd_deferred)
                            deferred_trace_check(deferred, prefix, dtype, k)
                            for field, value in graph_summary(deferred)['mean'].items():
                                coverage[field] += value
                        original=run(prefix,dtype,shape,'page',W,ratio=0.0)
                        assert any(int(r['remaining_node_count'])>0 for r in csvrows(str(original)+'_queries.csv'))
                        assert all(int(r['extra_expand_count'])==0 for r in csvrows(str(original)+'_queries.csv'))
                if dtype == 'uint8' and shape == 'identity':
                    retained_deferred(prefix)
                assert hashlib.sha256(graph.read_bytes()).hexdigest()==sha
        assert coverage['deferred_inserted_count'] > 0
        assert coverage['deferred_expanded_count'] > 0
        assert coverage['deferred_rejected_by_distance'] > 0
        report['status']='PASS'
    except BaseException as e:report.update(status='FAIL',error=repr(e));raise
    finally:(a.output/'validation.json').write_text(json.dumps(report,indent=2)+'\n')
if __name__=='__main__':main()
