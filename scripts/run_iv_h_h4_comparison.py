#!/usr/bin/env python3
"""Run the H4 page-search comparison on the attested BIGANN360M Cylon+ VM."""
import argparse
from collections import Counter
import csv
from itertools import zip_longest
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile

from run_iv_h import (
    ALGORITHM_EVENTS, Cell, LAYOUTS, check_inputs, check_probe, compare, read, require, rows,
    run_cohort, save, sha, topk,
)
from run_iv_h_sigma1_k15 import CMMH_CSV, ORIGINAL, REPO, verify_inputs

BASE_COMMIT = '789132969610b678077d38fb2c47b0e5d086bd2e'
PAYLOAD = 'artifacts/iv-h-sigma1-k15-2026-12-05'
METHODS = {'beam': 0, 'page': 0, 'deferred': 15}
METHOD_ID = {'beam': 'beam', 'page': 'original-s1', 'deferred': 'deferred-k15'}
CANONICAL = ALGORITHM_EVENTS | {'remaining_exact', 'extra_expand', 'topk'}
RUN_FILES = {'ids.bin': 'idx_uint32.bin', 'distances.bin': 'dists_float.bin', 'queries.csv': 'queries.csv'}


def cells(layout):
    order = {
        'diskann': ('beam', 'page', 'deferred'),
        'starling': ('deferred', 'beam', 'page'),
        'margo': ('page', 'deferred', 'beam'),
    }[layout]
    return ([Cell(layout, 'smoke', alg, k, 4, 1, 32, detailed=True)
             for alg, k in [*METHODS.items(), ('deferred', 0)]]
            + [Cell(layout, 'timing', alg, METHODS[alg], 4, 1, 10000) for alg in order]
            + [Cell(layout, 'diagnostic', alg, METHODS[alg], 4, 1, 200, detailed=True, device_trace=True)
               for alg in order])


def locate(root, cell):
    matches = list((root / 'runs' / cell.layout).glob(f'attempt-*/{cell.kind}/{cell.name}/summary.json'))
    require(len(matches) <= 1, f'duplicate acceptance for {cell.layout}/{cell.name}')
    return matches[0].parent if matches else None


def canonical(path):
    with path.open(newline='') as stream:
        for event in csv.DictReader(stream):
            if event['event'] in CANONICAL:
                yield tuple(event[key] for key in ('query_id', 'beam_id', 'event', 'page_id', 'node_id', 'slot'))


def compare_trace(left, right):
    for a, b in zip_longest(canonical(left), canonical(right)):
        require(a == b, f'canonical search event differs: reference={a}, current={b}')


def verify_deferred(path, k, expected):
    counts = Counter()
    inserted = {}
    expansions = set()
    seeds = set()
    with path.open(newline='') as stream:
        for row in csv.DictReader(stream):
            name = row['event']
            if name not in ALGORITHM_EVENTS:
                continue
            query, beam, page, node = (int(row[key]) for key in ('query_id', 'beam_id', 'page_id', 'node_id'))
            if name in ('deferred_candidate_insert', 'deferred_candidate_reject'):
                counts[query, page] += 1
                if name == 'deferred_candidate_insert':
                    require((query, node) not in inserted, 'duplicate Deferred insertion')
                    inserted[query, node] = (beam, page)
            elif name == 'deferred_candidate_expand':
                prior_beam, prior_page = inserted.get((query, node), (beam, -1))
                require(prior_beam < beam and prior_page == page, 'Deferred candidate expanded outside its later target')
                expansions.add((query, beam, page, node))
            elif name == 'seed_expand':
                seeds.add((query, beam, page, node))
    require(all(value <= k for value in counts.values()) and expansions <= seeds,
            'Deferred candidate budget/target expansion mismatch')
    if k:
        require(bool(inserted) and bool(expansions) and {q for q, _ in counts} == set(range(expected)),
                'Deferred trace did not exercise candidate admissions across the prefix')
    return {'max_attempts_per_page': max(counts.values(), default=0),
            'insertions': len(inserted), 'later_target_expansions': len(expansions)}


def beam_refs(history, earlier, layout):
    record = next(row for row in rows(REPO / CMMH_CSV)
                  if (row['layout'], row['W'], row['L'], row['case_id']) == (layout, '4', '300', 'beam'))
    timing = history / record['result_directory']
    trace = next((earlier / 'runs' / layout / 'smoke').glob('attempt-*/smoke-beam-k0-h0-r1-graph/trace.csv'))
    return timing, trace, 'run_'


def h0_refs(args, layout, alg):
    if alg == 'beam':
        return beam_refs(args.history, args.earlier, layout)
    if layout != 'diskann':
        old = args.sigma / 'runs' / layout / 'attempt-01'
        name = f'{alg}-k{METHODS[alg]}-h0-r1-graph'
        return old / f'performance-{name}', old / f'smoke-{name}' / 'trace.csv', ''
    if alg == 'deferred':
        old = args.k15_history / 'attempt-01/runs'
        return (old / 'performance-W4-L300-deferred-k15-r1-none',
                old / 'smoke-W4-L300-deferred-k15-r1-none/run_trace.csv', 'run_')
    return args.output / 'references/diskann-original-archive', args.original_smoke, 'run_'


def reference(args, layout, alg):
    full, trace, prefix = h0_refs(args, layout, alg)
    name = METHOD_ID[alg]
    target = args.output / 'references' / layout / name
    target.mkdir(parents=True, exist_ok=True)
    for alias, suffix in RUN_FILES.items():
        origin = full / (prefix + suffix if prefix else alias)
        path = target / alias
        require(origin.is_file(), f'missing archived H0 result: {origin.name}')
        if path.is_symlink():
            require(path.resolve() == origin.resolve(), f'archived H0 reference changed: {path.name}')
        else:
            path.symlink_to(origin.resolve())
    dest = target / 'trace.csv'
    require(trace.is_file(), f'missing H0 algorithm trace for {layout}/{name}')
    trace_prefix = 'run_' if trace.name == 'run_trace.csv' else ''
    metadata = read(trace.parent / (trace_prefix + 'metadata.json'))
    require(metadata['trace_first'] == 0 and metadata['trace_count'] == 32 and metadata['query_count'] == 32,
            f'H0 trace does not cover the exactly matched prefix: {layout}/{name}')
    for alias in ('ids.bin', 'distances.bin'):
        smoke = trace.parent / (trace_prefix + RUN_FILES[alias] if trace_prefix else alias)
        _, prior = topk(target / alias)
        count, observed = topk(smoke)
        require(count == 32 and observed == prior[:32 * 40], f'H0 smoke does not match the full run: {layout}/{name}')
    if dest.is_symlink():
        require(dest.resolve() == trace.resolve(), 'archived H0 trace changed')
    else:
        dest.symlink_to(trace.resolve())
    return target


def stage_original_archive(root):
    directory = root / 'references/diskann-original-archive'
    directory.mkdir(parents=True, exist_ok=True)
    with tarfile.open(REPO / ORIGINAL / 'raw-results.tar.gz') as archive:
        for suffix in RUN_FILES.values():
            name = f'run_{suffix}'
            with archive.extractfile(f'L300/{name}') as source, (directory / name).open('wb') as target:
                shutil.copyfileobj(source, target)


def current_environment(host, args):
    env = host.environment(list(range(5)))
    check_probe(args.earlier, env)
    independent = read(args.earlier / 'parallel-probe/environment.json')
    keys = ('host_kernel', 'guest_kernel', 'guest_nodes', 'device', 'guest_to_host_cpu', 'memory')
    require(all(json.loads(json.dumps(env[key])) == independent[key] for key in keys),
            'the independent full-PPA microprobe was run under a different boot or device configuration')
    mount = json.loads(host.remote(['findmnt', '-J', '-o', 'TARGET,SOURCE,FSTYPE,OPTIONS', '-T',
                                    read(args.output / 'inputs/input_manifest.json')['guest_path']]))['filesystems'][0]
    require('ro' in mount['options'].split(','), 'the experiment input mount is writable')
    online_cpus = set(env['guest_to_host_cpu'].values())
    online_cpus.update(group[0] for group in env['ftl_and_poller_cpus'].values())
    fields = ('scaling_driver', 'scaling_governor', 'scaling_min_freq', 'scaling_max_freq', 'energy_performance_preference')
    env['host_cpu_frequency'] = {}
    for cpu in sorted(online_cpus):
        cpufreq = Path(f'/sys/devices/system/cpu/cpu{cpu}/cpufreq')
        env['host_cpu_frequency'][cpu] = {key: (cpufreq / key).read_text().strip()
                                          for key in fields if (cpufreq / key).is_file()}
    env['host_cpu_model'] = next((row.partition(':')[2].strip() for row in Path('/proc/cpuinfo').read_text().splitlines()
                                 if row.startswith('model name')), platform.machine())
    env['input_mount'] = mount
    return env


def validate_one(args, refs, unit, cell):
    alg = 'beam' if cell.algorithm == 'deferred' and cell.k == 0 else cell.algorithm
    ref = refs[cell.layout, alg]
    compare(ref, unit, cell.queries)
    proof = {'status': 'PASS', 'reference': f'{cell.layout}/{METHOD_ID[alg]}',
             'reference_queries_compared': cell.queries, 'topk_and_distances_bitwise': True,
             'per_query_search_work_identical': True}
    if cell.kind == 'smoke':
        compare_trace(ref / 'trace.csv', unit / 'trace.csv')
        proof['canonical_search_order_identical_to_h0'] = True
        if cell.algorithm == 'deferred' and not cell.k:
            beam = locate(args.output, Cell(cell.layout, 'smoke', 'beam', 0, 4, 1, 32, detailed=True))
            require(beam is not None, 'Beam H4 smoke must precede Deferred k=0')
            compare(beam, unit, 32, canonical=True)
            proof['deferred_k0_equals_beam_h4'] = True
    if cell.detailed and cell.algorithm == 'deferred':
        proof['deferred'] = verify_deferred(unit / 'trace.csv', cell.k, cell.queries)
    if cell.kind == 'diagnostic':
        timing = locate(args.output, Cell(cell.layout, 'timing', cell.algorithm, cell.k, 4, 1, 10000))
        require(timing is not None, 'diagnostic requires an accepted timing run')
        compare(timing, unit, cell.queries)
        proof['new_timing_prefix_identical'] = True
    save(unit / 'equivalence.json', proof)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('runtime', 'output', 'binary', 'ivb-scripts', 'history', 'earlier', 'sigma', 'k15-history', 'original-smoke'):
        parser.add_argument('--' + key, required=True, type=Path)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--trace-capacity', type=int, default=2_000_000)
    args = parser.parse_args()
    args.output = args.output.resolve()
    sys.path.insert(0, str(args.ivb_scripts.resolve()))
    from guest import Stream
    from run_overlap import Host

    status = args.output / 'status.json'
    host = None
    try:
        inputs = verify_inputs(args.output)
        require(inputs == read(args.output / 'inputs/fresh-sha256.json')
                == read(REPO / PAYLOAD / 'provenance.json')['input_hashes'], 'new or archived input SHA-256 mismatch')
        binary = sha(args.binary)
        prior = args.output / 'provenance.json'
        if prior.exists():
            require(read(prior)['binary_sha256'] == binary, 'resume would mix search binaries')
        stage_original_archive(args.output)
        refs = {(layout, alg): reference(args, layout, alg) for layout in LAYOUTS for alg in METHODS}
        host = Host(args.runtime, args.output)
        env = current_environment(host, args)
        require(env['guest_nodes']['cmmh_node'] == 1 and env['guest_nodes']['dram_node'] == 0,
                'guest NUMA setup does not match the retained-session launcher')
        save(args.output / 'environment-raw.json', env)
        environment = {'device': env['device'], 'host_kernel': env['host_kernel'], 'guest_kernel': env['guest_kernel'],
                       'host_cpu_model': env['host_cpu_model'], 'host_cpu_frequency': env['host_cpu_frequency'],
                       'guest_to_host_cpu': env['guest_to_host_cpu'], 'input_mount_read_only': True}
        origin = subprocess.check_output(['git', '-C', str(REPO), 'rev-parse', args.revision], text=True).strip()
        save(prior, {'base_commit': BASE_COMMIT, 'page_search_binary_commit': origin, 'binary_sha256': binary,
                     'controller_sha256': sha(Path(__file__)),
                     'qemu_sha256': env['qemu_sha256'], 'environment': environment, 'inputs': inputs,
                     'beam_origin': 'remeasured', 'beam_reason': 'historical CPU-frequency policy was not recorded',
                     'schedule': {layout: [cell.describe() for cell in cells(layout)] for layout in LAYOUTS},
                     'h0_reference_sha256': {f'{layout}/{alg}': {name: sha(ref / name) for name in (*RUN_FILES, 'trace.csv')}
                                             for (layout, alg), ref in refs.items()},
                     'probe': {'reused_same_runtime': True, 'status': read(args.earlier / 'parallel-probe/status.json')},
                     'payload_reference': PAYLOAD + '/combined-results.csv'})
        for layout in LAYOUTS:
            group = args.output / 'runs' / layout
            group.mkdir(parents=True, exist_ok=True)
            save(status, {'status': 'RUNNING', 'layout': layout})
            for retry in range(2):
                left = [cell for cell in cells(layout) if locate(args.output, cell) is None]
                if not left:
                    break
                attempt = group / f'attempt-{len(list(group.glob("attempt-*"))) + 1:02d}'
                attempt.mkdir()
                try:
                    check_inputs(args.output)
                    run_cohort(host, Stream, args, layout, left, args.revision, attempt, separate_kinds=True,
                               validate_cell=lambda unit, cell, summary: validate_one(args, refs, unit, cell))
                except (OSError, RuntimeError, ValueError) as error:
                    err = attempt / 'guest-stderr.log'
                    tail = err.read_text(errors='replace').splitlines()[-3:] if err.exists() else []
                    save(attempt / 'error.json', {'error': repr(error), 'stderr_tail': tail})
                    print(f'{layout} attempt {attempt.name} failed: {error}', file=sys.stderr, flush=True)
                    if retry:
                        raise
                    host.validate()
            require(all(locate(args.output, cell) for cell in cells(layout)), f'incomplete layout: {layout}')
        save(status, {'status': 'MEASURED', 'timing': 9, 'diagnostic': 9, 'smoke': 12})
    except BaseException as error:
        save(status, {'status': 'INCOMPLETE', 'error': repr(error)})
        raise
    finally:
        if host is not None:
            host.close()


if __name__ == '__main__':
    main()
