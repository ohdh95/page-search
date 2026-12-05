#!/usr/bin/env python3
"""Exercise IV-H native CLI and equivalence with a graph in host RAM."""
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from run_equivalence import fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from run_iv_h import Cell, compare, validate_guest_trace
from run_iv_h_h4_comparison import compare_trace

binary, destination = (Path(value).resolve() for value in sys.argv[1:])
destination.mkdir(parents=True, exist_ok=True)
cpus = sorted(os.sched_getaffinity(0))
assert len(cpus) >= 5
with Path('/proc/self/status').open() as status:
    node = next(line.split()[1].split(',')[0].split('-')[0]
                for line in status if line.startswith('Mems_allowed_list:'))
env = dict(os.environ, OMP_NUM_THREADS='1', OMP_DYNAMIC='FALSE', OMP_WAIT_POLICY='PASSIVE',
           MKL_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1')

with tempfile.TemporaryDirectory(dir=destination, prefix='test-') as temporary:
    out = Path(temporary)
    for layout, partition in (('diskann', False), ('starling', True)):
        prefix = out / layout
        fixture(prefix, 'uint8', partition, dim=128, record=256, per_page=16, n=101, degree31=True)
        cells = [Cell(layout, 'smoke', alg, k, h, 1, 7, detailed=True, graph=graph)
                 for alg, k, h, graph in (('beam', 0, 0, True), ('beam', 0, 0, False), ('beam', 0, 4, False),
                                          ('deferred', 0, 0, False), ('deferred', 0, 4, False),
                                          ('deferred', 1, 0, True), ('deferred', 1, 0, False),
                                          ('deferred', 1, 4, False), ('deferred', 15, 0, True),
                                          ('deferred', 15, 4, False), ('page', 0, 4, False))]
        plan = out / f'{layout}.tsv'
        plan.write_text('\n'.join(cell.line().replace(' 4 300 ', ' 4 25 ', 1) for cell in cells) + '\n')
        cmd = [str(binary), '--storage_backend', 'cmmh', '--data_type', 'uint8', '--dist_fn', 'l2',
               '--search_mode', 'beam', '--page_mode', 'late-load',
               '--page_helper_cpus', ','.join(map(str, cpus[1:5])),
               '--search_first_cpu', str(cpus[0]), '--cmmh_numa_node', node,
               '--index_layout', 'partition' if partition else 'identity',
               '--index_path_prefix', str(prefix), '--disk_file_path', str(prefix) + '_disk.index',
               '--query_file', str(prefix) + '_query.bin', '--gt_file', str(prefix) + '_truth.bin',
               '-T', '1', '-K', '10', '-L', '25', '-W', '4', '--iv_h_session_plan', str(plan),
               '--result_path', str(out / layout), '--measurement_wait_for_go', '--measurement_wait_for_save',
               '--retain_pq_data']
        process = subprocess.run(cmd, input='LOAD\nGO\nSAVE\n' * len(cells), text=True, capture_output=True,
                                 env=env, timeout=90)
        assert process.returncode == 0, process.stdout + process.stderr
        assert process.stdout.count('SESSION_PQ loaded ') == 1
        assert process.stdout.count('SESSION_PQ reused ') == len(cells)-1
        assert process.stdout.count('CMMH_STAGE_BEGIN ') == 1
        units = {}
        deduplicated = partial = 0
        for cell in cells:
            unit = out / f'{layout}-{cell.name}'
            unit.mkdir()
            stem = f'{layout}_{cell.name}_25_'
            for emitted, local in (('idx_uint32.bin', 'ids.bin'), ('dists_float.bin', 'distances.bin'),
                                   ('queries.csv', 'queries.csv'), ('trace.csv', 'trace.csv')):
                shutil.copy(out / (stem + emitted), unit / local)
            metadata = json.loads((out / (stem + 'metadata.json')).read_text())
            assert metadata['H'] == cell.helpers and metadata['graph_access_stats'] == cell.graph
            assert not metadata['page_pipeline']
            assert metadata.get('timing_only', False) == (not cell.graph)
            assert (out / (stem + 'graph_access.csv')).exists() == cell.graph
            result = validate_guest_trace(unit, cell, helper_cpus=cpus[1:5])
            deduplicated += result['coalesced_targets']
            partial += result['partial_batches']
            units[cell.algorithm, cell.k, cell.helpers, cell.graph] = unit
        assert deduplicated > 0 and partial > 0
        for alg, k in (('beam', 0), ('deferred', 1)):
            compare(units[alg, k, 0, True], units[alg, k, 0, False], 7, canonical=True)
            compare(units[alg, k, 0, False], units[alg, k, 4, False], 7, canonical=True)
        for h in (0, 4):
            compare(units['beam', 0, h, False], units['deferred', 0, h, False], 7, canonical=True)
        compare(units['deferred', 15, 0, True], units['deferred', 15, 4, False], 7, canonical=True)
        original = units['page', 0, 4, False]
        single = cmd[:cmd.index('--iv_h_session_plan')]
        single[single.index('--search_mode') + 1] = 'page'
        for mode, options in [('late-load', ['--graph_access_stats']),
                              ('parallel-load', []), ('parallel-load', ['--timing_only'])]:
            unit = Path(tempfile.mkdtemp(dir=out))
            single[single.index('--page_mode') + 1] = mode
            run = subprocess.run(single + ['--use_ratio', '1', '--search_trace', '--trace_count', '7',
                                           '--result_path', str(unit / 'original'), *options],
                                 capture_output=True, text=True, env=env, timeout=30)
            assert run.returncode == 0, run.stdout + run.stderr
            for emitted, local in (('idx_uint32.bin', 'ids.bin'), ('dists_float.bin', 'distances.bin'),
                                   ('queries.csv', 'queries.csv'), ('trace.csv', 'trace.csv')):
                (unit / ('original_25_' + emitted)).rename(unit / local)
            metadata = json.loads((unit / 'original_25_metadata.json').read_text())
            assert metadata.get('timing_only', False) == ('--timing_only' in options)
            assert metadata['page_pipeline'] == (mode == 'late-load')
            compare(unit, original, 7)
            compare_trace(unit / 'trace.csv', original / 'trace.csv')
        for invalid in (replace(cells[2], graph=True).line(), replace(cells[-1], helpers=0).line(),
                        replace(cells[-1], graph=True).line(), cells[-1].line().replace(' 1 timing', ' 0.3 timing')):
            plan.write_text(invalid + '\n')
            process = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, timeout=20)
            assert process.returncode != 0 and 'invalid IV-H cell' in process.stdout + process.stderr, process
            assert 'CMMH_STAGE_BEGIN' not in process.stdout
print('PASS IV-H retained timing and standalone Original, Deferred k=0/1/15, coalescing and helper barrier')
