#!/usr/bin/env python3
"""Deterministic small host-RAM tests, never a device performance measurement."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import struct
import subprocess
import sys


def matrix(rows, cols, fmt, values):
    return struct.pack('<II', rows, cols) + struct.pack('<' + fmt * len(values), *values)


def fixture(prefix, dtype, shuffled, dim=None, record=256, sq=False, multi=False, per_page=16, n=77, degree31=False):
    rng = random.Random(20261127)
    dim = dim or (32 if dtype == 'float' else 128)
    if dtype == 'float':
        centers = [[rng.randrange(-90, 90) / 8.0 for _ in range(dim)] for _ in range(256)]
        fmt = 'f'
    else:
        low, high = (-100, 100) if dtype == 'int8' else (0, 200)
        centers = [[rng.randrange(low, high) for _ in range(dim)] for _ in range(256)]
        fmt = 'b' if dtype == 'int8' else 'B'
    vectors = centers[:n]
    queries = [centers[i % n] for i in (0, 7, 19, 31, 48, 66, 76)]
    # Include exact-distance ties and duplicate/shared neighbors.
    vectors[5] = list(vectors[4])
    centers[5] = list(centers[4])
    order = list(range(n))
    if shuffled:
        rng.shuffle(order)
    pages = [order[i:i + per_page] for i in range(0, n, per_page)]
    id2page = [0] * n
    for page, members in enumerate(pages):
        for item in members:
            id2page[item] = page
    part = struct.pack('<QQQ', per_page, len(pages), n)
    for members in pages:
        part += struct.pack('<I', len(members)) + struct.pack('<' + 'I' * len(members), *members)
    Path(str(prefix) + '_partition.bin').write_bytes(part + struct.pack('<' + 'I' * n, *id2page))
    disk = bytearray(4096 * (1 + len(pages)))
    header = matrix(9, 1, 'Q', [n, dim, 0, record, per_page, 0, 0, 0, len(disk)])
    disk[:len(header)] = header
    for p, members in enumerate(pages):
        for slot, item in enumerate(members):
            neighbors = [(item + delta) % n for delta in (1, 2, 3, 7, 13, 17, 23, 31, 43, 53, 67, 1)]
            if degree31: neighbors = (neighbors + [(item+j*11)%n for j in range(19)])
            data = bytes(max(0, min(255, round((v + 16) * 255 / 32))) for v in vectors[item]) if sq else struct.pack('<' + fmt * dim, *vectors[item])
            data += struct.pack('<I', len(neighbors)) + struct.pack('<' + 'I' * len(neighbors), *neighbors)
            offset = (p + 1) * 4096 + slot * record
            disk[offset:offset + len(data)] = data
    Path(str(prefix) + '_disk.index').write_bytes(disk)
    Path(str(prefix) + '_pq_compressed.bin').write_bytes(matrix(n, 1, 'B', list(range(n))))
    blocks = [matrix(256, dim, 'f', sum(centers, [])), matrix(dim, 1, 'f', [0.] * dim),
              matrix(dim, 1, 'I', list(range(dim))), matrix(2, 1, 'I', [0, dim])]
    offsets, end = [], 4096
    for block in blocks:
        offsets.append(end)
        end += len(block)
    offsets.append(end)
    header = matrix(5, 1, 'Q', offsets)
    Path(str(prefix) + '_pq_pivots.bin').write_bytes(header.ljust(4096, b'\0') + b''.join(blocks))
    query = matrix(len(queries), dim, fmt, sum(queries, []))
    Path(str(prefix) + '_query.bin').write_bytes(query)
    Path(str(prefix) + '_sample_data.bin').write_bytes(query)
    # Independent brute-force ground truth, outside all measured search calls.
    truth_ids, truth_distances = [], []
    for q in queries:
        truth = sorted((sum((float(a)-float(b))**2 for a,b in zip(q,v)),i) for i,v in enumerate(vectors))
        truth_ids += [i for _,i in truth]
        truth_distances += [d for d,_ in truth]
    Path(str(prefix)+'_truth.bin').write_bytes(struct.pack('<II',len(queries),n) +
        struct.pack('<'+'I'*len(truth_ids),*truth_ids) + struct.pack('<'+'f'*len(truth_distances),*truth_distances))

    if sq:
        Path(str(prefix) + '_sq_max_min.bin').write_bytes(matrix(2 * dim, 1, 'f', [16.] * dim + [-16.] * dim))
        Path(str(prefix) + '_disk.index_medoids.bin').write_bytes(matrix(1, 1, 'I', [0]))
        Path(str(prefix) + '_disk.index_centroids.bin').write_bytes(matrix(1, dim, 'f', vectors[0]))
    if multi:
        Path(str(prefix) + '_disk.index_medoids.bin').write_bytes(matrix(2, 1, 'I', [0, 31]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--build', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parents[1]
    provenance = json.loads((source / 'source-provenance.json').read_text())
    assert hashlib.sha256((source / 'tests/reference_page_search.cpp').read_bytes()).hexdigest() == provenance['search_sha256']
    assert hashlib.sha256((source / provenance['reference_core_source']).read_bytes()).hexdigest() == provenance['reference_core_sha256']
    env = os.environ.copy()
    env.update(OMP_DYNAMIC='FALSE', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1')
    env.pop('LD_PRELOAD', None)
    summary = {'status': 'running', 'scope': 'Host RAM correctness; no CMM-H latency claim',
               'original_reference_source_unchanged': True, 'direct_memory_search': True,
               'parallel_beam': 'main reader 1 plus W-1 helpers', 'pipeline_compute_workers': 0,
               'query_page_copy_bytes': 0, 'cases': [], 'commands': []}
    def run(argv, label, stdin=None):
        argv = list(map(str, argv))
        summary['commands'].append(argv)
        with (args.output / (label + '.log')).open('w') as log:
            subprocess.run(argv, env=env, check=True, stdout=log, stderr=subprocess.STDOUT, timeout=90, input=stdin, text=True)
    try:
        for dtype in ('float', 'int8', 'uint8'):
            for shuffled in (False, True):
                name = dtype + ('-permuted' if shuffled else '-identity')
                prefix = args.output / name
                fixture(prefix, dtype, shuffled)
                run([args.build / 'ssd_original_equivalence', prefix, dtype], name + '-original')
                run([args.build / 'cmmh_search_equivalence', prefix, dtype], name + '-paths')
                run([args.build / 'cmmh_search_equivalence', prefix, dtype, 'beam'], name + '-beam-paths')
                summary['cases'].append({'fixture': name, 'checks': 'IDs, distances, logical page batch sequence, work counters, serial and main+W-1 helpers, cache, sigma0/0.3/1, W1/2/4/8, L10/25, I/O limits, immutable backing, zero page copies'})
        # Non-SIMD-aligned record offsets and a vector requiring zero padding.
        prefix = args.output / 'float-tail-unaligned'
        fixture(prefix, 'float', True, dim=31, record=252)
        run([args.build / 'ssd_original_equivalence', prefix, 'float'], 'float-tail-unaligned-original')
        run([args.build / 'cmmh_search_equivalence', prefix, 'float'], 'float-tail-unaligned-paths')
        run([args.build / 'cmmh_search_equivalence', prefix, 'float', 'beam'], 'float-tail-unaligned-beam-paths')
        summary['cases'].append({'fixture': 'float-tail-unaligned', 'checks': 'original vector padding/alignment and zero page copies'})
        prefix = args.output / 'float-sq'
        fixture(prefix, 'float', True, sq=True)
        run([args.build / 'ssd_original_equivalence', prefix, 'float', 'sq'], 'float-sq-original')
        run([args.build / 'cmmh_search_equivalence', prefix, 'float', 'sq'], 'float-sq-paths')
        summary['sq_pipeline_equivalence'] = True
        for shuffled in (False, True):
            name = 'float-multimedoid-' + ('permuted' if shuffled else 'identity')
            prefix = args.output / name
            fixture(prefix, 'float', shuffled, multi=True)
            run([args.build / 'cmmh_search_equivalence', prefix, 'float', 'beam'], name + '-paths')
        assert (args.output / 'float-multimedoid-identity_beam_nodes.txt').read_bytes() == (args.output / 'float-multimedoid-permuted_beam_nodes.txt').read_bytes()
        summary['multimedoid_layout_fallback'] = True
        # Also validate the two executable front ends and concurrent query contexts.
        prefix = args.output / 'float-permuted'
        common = ['--data_type', 'float', '--dist_fn', 'l2', '--index_path_prefix', prefix,
                  '--disk_file_path', str(prefix) + '_disk.index', '--query_file', str(prefix) + '_query.bin',
                  '-K', 10, '-L', 10, 25, '-W', 4, '-T', 2, '--use_ratio', 0.3]
        run([args.build / 'page_search_ssd_reference', *common, '--result_path', args.output / 'ref'], 'cli-reference')
        # The current CPU's node may not be in this process's memory-node mask.
        import ctypes
        libnuma = ctypes.CDLL('libnuma.so.1')
        mask = ctypes.c_void_p.in_dll(libnuma, 'numa_all_nodes_ptr')
        libnuma.numa_bitmask_isbitset.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        node = next(i for i in range(libnuma.numa_max_node() + 1)
                    if libnuma.numa_bitmask_isbitset(mask, i))
        for helpers in (None, 0, 3):
            label = 'cli-auto' if helpers is None else f'cli-h{helpers}'
            stem = args.output / label
            helper_args = [] if helpers is None else ['--cmmh_beam_workers', helpers]
            run([args.build / 'page_search', *common, '--cmmh_numa_node', node,
                 *helper_args, '--result_path', stem], label)
            expected = 3 if helpers is None else helpers
            assert f'CMMH_PAGE_PIPELINE helpers={expected} main_beam_reader=1' in (args.output / (label + '.log')).read_text()
            for L in (10, 25):
                for suffix in ('idx_uint32.bin', 'dists_float.bin'):
                    assert Path(f'{stem}_{L}_{suffix}').read_bytes() == (args.output / f'ref_{L}_{suffix}').read_bytes()
        import csv
        counter_fields = ['logical_page_requests', 'beam_count', 'exact_distance_count', 'centroid_distance_count',
                          'pq_distance_count', 'seed_expand_count', 'extra_expand_count', 'cached_expand_count',
                          'n_ios', 'n_cmps', 'n_hops', 'n_cache_hits']
        metric_reference = {}
        for search in ('page', 'beam'):
            for storage in ('ssd', 'cmmh'):
                for pipeline in ((1, 0) if search == 'page' else (0,)):
                    label = f'cli-{search}-{storage}-p{pipeline}'
                    stem = args.output / label
                    options = ['--storage_backend', storage, '--search_mode', search, '--page_pipeline', pipeline,
                               '--index_layout', 'partition', '--search_trace']
                    if storage == 'cmmh': options += ['--cmmh_numa_node', node]
                    run([args.build / 'page_search', *common, *options, '--result_path', stem], label)
                    for L in (10, 25):
                        metadata = json.loads(Path(f'{stem}_{L}_metadata.json').read_text())
                        assert metadata['backend'] == storage and metadata['page_pipeline'] == bool(pipeline)
                        assert metadata['W'] == 4 and metadata['H'] == (3 if storage == 'cmmh' else 0)
                        assert metadata['mapping_allocated_bytes'] > 0 and metadata['nand_counters'] is None
                        with Path(f'{stem}_{L}_queries.csv').open() as f: rows = list(csv.DictReader(f))
                        counters = [[row[k] for k in counter_fields] for row in rows]
                        key = (search, L)
                        if key not in metric_reference: metric_reference[key] = (stem, counters)
                        else: assert counters == metric_reference[key][1]
                        reference_stem = args.output / 'ref' if search == 'page' else metric_reference[key][0]
                        for suffix in ('idx_uint32.bin', 'dists_float.bin'):
                            assert Path(f'{stem}_{L}_{suffix}').read_bytes() == Path(f'{reference_stem}_{L}_{suffix}').read_bytes()
                        assert all(float(row['latency_us']) > 0 and float(row['search_thread_cpu_us']) > 0 for row in rows)
                        if storage == 'ssd': assert all(float(row['helper_cpu_us']) == 0 for row in rows)
                        else: assert sum(float(row['helper_cpu_us']) for row in rows) > 0
                        run([sys.executable, source / 'scripts/analyze_search_trace.py', '--trace', f'{stem}_{L}_trace.csv',
                             '--metadata', f'{stem}_{L}_metadata.json', '--output', f'{stem}_{L}_overlap.json'], f'{label}-{L}-trace-analysis')
                        with Path(f'{stem}_{L}_trace.csv').open() as f: events = list(csv.DictReader(f))
                        groups = {}
                        for event in events: groups.setdefault((event['query_id'],event['beam_id']),[]).append(event)
                        for group in groups.values():
                            names = [e['event'] for e in group]
                            assert names.count('submit_start') == names.count('wait_end')
                            if 'submit_start' in names and not pipeline:
                                end = int(next(e['timestamp_ns'] for e in group if e['event']=='wait_end'))
                                assert all(int(e['timestamp_ns']) >= end for e in group if e['event'] in ('previous_start','cached_start','seed_start'))
                                assert all(int(e['timestamp_ns']) <= end for e in group if e['event'] in ('main_read_end','helper_read_end'))
        cached_reference = None
        for storage in ('ssd', 'cmmh'):
            stem = args.output / f'cli-cache-{storage}'
            options = ['--storage_backend', storage, '--page_pipeline', 0, '--num_nodes_to_cache', 3]
            if storage == 'cmmh': options += ['--cmmh_numa_node', node]
            run([args.build / 'page_search', *common, *options, '--result_path', stem], f'cli-cache-{storage}')
            if cached_reference is None: cached_reference = stem
            for L in (10,25):
                for suffix in ('idx_uint32.bin','dists_float.bin'):
                    assert Path(f'{stem}_{L}_{suffix}').read_bytes() == Path(f'{cached_reference}_{L}_{suffix}').read_bytes()
        # The unchanged identity-layout beam path must match the new mapped identity path.
        prefix = args.output / 'float-identity'
        identity_common = list(common)
        identity_common[identity_common.index('--index_path_prefix')+1] = prefix
        identity_common[identity_common.index('--disk_file_path')+1] = str(prefix)+'_disk.index'
        identity_common[identity_common.index('--query_file')+1] = str(prefix)+'_query.bin'
        for layout in ('identity', 'partition'):
            stem = args.output / ('cli-identity-'+layout)
            run([args.build / 'page_search', *identity_common, '--storage_backend', 'ssd', '--search_mode', 'beam',
                 '--page_pipeline', 0, '--index_layout', layout, '--result_path', stem], 'cli-identity-'+layout)
        for L in (10,25):
            for suffix in ('idx_uint32.bin','dists_float.bin'):
                assert (args.output/f'cli-identity-identity_{L}_{suffix}').read_bytes() == (args.output/f'cli-identity-partition_{L}_{suffix}').read_bytes()
        prefix = args.output / 'float-permuted'
        allowed = os.sched_getaffinity(0)
        first = next((cpu for cpu in sorted(allowed) if all(cpu+i in allowed for i in range(5))), None)
        if first is not None:
            stem = args.output / 'cli-placement-gate'
            run([args.build/'page_search', *common, '--cmmh_numa_node', node, '--page_pipeline', 0,
                 '--search_first_cpu', first, '--cmmh_beam_first_cpu', first+2, '--measurement_wait_for_go',
                 '--result_path', stem], 'cli-placement-gate', stdin='GO\nGO\n')
            for L in (10,25):
                metadata = json.loads(Path(f'{stem}_{L}_metadata.json').read_text())
                assert set(metadata['search_cpu_affinities']).issubset({str(first),str(first+1)})
                assert metadata['helper_cpu_affinities'] == [str(first+i) for i in (2,3,4)]
            summary['explicit_affinity_and_go_gate'] = True
        else:
            summary['explicit_affinity_and_go_gate'] = 'SKIP: five contiguous allowed CPUs unavailable'
        summary['cli_pipeline_metrics_trace'] = True
        for invalid in (1, 4, -2):
            argv = list(map(str, [args.build / 'page_search', *common, '--cmmh_numa_node', node,
                                 '--cmmh_beam_workers', invalid, '--result_path', args.output / 'invalid']))
            summary['commands'].append(argv)
            completed = subprocess.run(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10)
            (args.output / f'cli-invalid-h{invalid}.log').write_bytes(completed.stdout)
            assert completed.returncode != 0
            assert b'CMMH_PAGE_PIPELINE' not in completed.stdout
        summary['cli_multithread_exact'] = True
        run([args.build / 'cmmh_pipeline_overlap', prefix], 'actual-pipeline-overlap')
        summary['actual_search_loop_overlap'] = True
        import re
        summary['exact_search_comparisons'] = sum(
            int(cases) for log in args.output.glob('*-paths.log')
            for cases in re.findall(r'TOTAL_COMPARISONS=(\d+)', log.read_text()))
        for dtype in ('float', 'int8', 'uint8'):
            assert (args.output / (dtype + '-identity_beam_nodes.txt')).read_bytes() == (args.output / (dtype + '-permuted_beam_nodes.txt')).read_bytes()
        summary['beam_relayout_invariance'] = True
        summary['status'] = 'PASS'
    except BaseException as error:
        summary.update(status='FAIL', error=repr(error))
        raise
    finally:
        (args.output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print('PASS original/CMM-H search equivalence:', args.output / 'summary.json')


if __name__ == '__main__':
    main()
