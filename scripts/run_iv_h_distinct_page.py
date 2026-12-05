#!/usr/bin/env python3
"""Run the Cylon+ Deferred distinct-page frontier comparison."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from analyze_selective import graph_summary
from run_iv_h import Cell, LAYOUTS, check_inputs, compare, read, require, rows, run_cohort, save, sha
from run_iv_h_h4_comparison import (compare_trace, current_environment, locate as old_locate, reference,
                                    stage_original_archive, verify_deferred)
from run_iv_h_sigma1_k15 import REPO, verify_inputs

BASE = 'dc9e23e99eea4b9ea56669bbd5767ba2016e42d5'
OLD_ARTIFACT = 'artifacts/iv-h-h4-page-search-comparison-2026-12-05'
METHODS = {
    'beam': ('beam', 0, 'node'), 'original-s1': ('page', 0, 'node'),
    'deferred-k15-node': ('deferred', 15, 'node'), 'deferred-k15-dp': ('deferred', 15, 'distinct-page'),
}
NODE, DP = 'deferred-k15-node', 'deferred-k15-dp'
PRACTICAL_MARGIN_PERCENT = 2.0
FRONTIER_WORK = ('round_count_all', 'frontier_candidates_scanned', 'frontier_duplicates_skipped',
                 'frontier_cursor_checks', 'deferred_attempted', 'deferred_inserted_count', 'deferred_expanded_count')


def cell_for(layout, kind, method, *, h=4, repeat=1):
    algorithm, k, policy = METHODS[method]
    queries = {'smoke': 32, 'graph': 10000, 'timing': 10000, 'diagnostic': 200}[kind]
    return Cell(layout, kind, algorithm, k, h, repeat, queries, detailed=kind in ('smoke', 'diagnostic'),
                graph=h == 0, device_trace=kind == 'diagnostic', frontier_policy=policy, frontier_columns=True)


def condition(cell):
    return next(name for name, config in METHODS.items() if config == (cell.algorithm, cell.k, cell.frontier_policy))


def first_pass(layout):
    order = {'diskann': (NODE, DP, 'beam', 'original-s1'),
             'starling': (DP, 'original-s1', NODE, 'beam'),
             'margo': ('beam', NODE, 'original-s1', DP)}[layout]
    return ([cell_for(layout, 'smoke', m, h=0) for m in (NODE, DP)]
            + [cell_for(layout, 'smoke', m) for m in METHODS]
            + [cell_for(layout, 'graph', DP, h=0)]
            + [cell_for(layout, kind, m) for kind in ('timing', 'diagnostic') for m in order])


def extra_passes(layout):
    first_methods = [condition(c) for c in first_pass(layout) if c.kind == 'timing' and condition(c) in (NODE, DP)]
    return [cell_for(layout, 'timing', m, repeat=repeat) for repeat, order in
            ((2, reversed(first_methods)), (3, first_methods)) for m in order]


def locate(root, cell):
    found = list((root / 'runs' / cell.layout).glob(f'attempt-*/{cell.kind}/{cell.name}/summary.json'))
    require(len(found) <= 1, f'duplicate receipt: {cell.layout}/{cell.name}')
    return found[0].parent if found else None


def verify_new_work(first, second, count):
    compare(first, second, count)
    left, right = (rows(unit / 'queries.csv')[:count] for unit in (first, second))
    for a, b in zip(left, right, strict=True):
        require(all(a[k] == b[k] for k in FRONTIER_WORK),
                f'distinct-page search work differs at query {a["query_id"]}')


def graph_accounting(unit):
    names = ['metadata.json', 'queries.csv', 'graph_access.csv', 'graph_ranges.csv', 'trace.csv']
    with TemporaryDirectory(dir=unit) as directory:
        stem = Path(directory) / 'run'
        for name in names:
            path = unit / name
            if path.exists():
                Path(f'{stem}_{name}').symlink_to(path)
        return graph_summary(stem)


def previous_h4(root, cell, kind):
    old = Cell(cell.layout, kind, cell.algorithm, cell.k, 4, 1, 32 if kind == 'smoke' else 10000,
               detailed=kind == 'smoke')
    unit = old_locate(root, old)
    require(unit is not None, f'previous H4 reference missing for {cell.layout}/{cell.algorithm}')
    return unit


def finish_cell(args, refs, unit, cell, summary):
    method, layout = condition(cell), cell.layout
    proof = {'status': 'PASS', 'policy': cell.frontier_policy, 'queries': cell.queries}
    if cell.graph:
        graph = graph_accounting(unit)
        summary['graph_payload_kib_per_query'] = graph['mean']['unique_line_payload_bytes'] / 1024
        save(unit / 'graph-validation.json', graph)
        if cell.kind == 'graph':
            smoke = locate(args.output, cell_for(layout, 'smoke', DP, h=0))
            require(smoke is not None, 'DP full graph requires an accepted H0 smoke')
            verify_new_work(smoke, unit, 32)
            proof['h0_graph_matches_smoke_prefix'] = True
    if method != DP:
        ref = refs[layout, cell.algorithm] if not cell.helpers else previous_h4(
            args.prior_h4, cell, 'smoke' if cell.kind == 'smoke' else 'timing')
        compare(ref, unit, cell.queries)
        proof['unchanged_policy_matches_archived_topk_and_search_work'] = True
        if cell.detailed and cell.kind == 'smoke':
            compare_trace(ref / 'trace.csv', unit / 'trace.csv')
            proof['unchanged_policy_canonical_trace_identical'] = True
    elif cell.helpers:
        kind = 'smoke' if cell.kind == 'smoke' else 'graph'
        ref = locate(args.output, cell_for(layout, kind, DP, h=0))
        require(ref is not None, f'DP H0 reference missing for {layout}/{cell.kind}')
        verify_new_work(ref, unit, cell.queries)
        proof['new_policy_h0_h4_topk_and_search_work_identical'] = True
        if cell.kind == 'smoke':
            compare_trace(ref / 'trace.csv', unit / 'trace.csv')
            proof['new_policy_h0_h4_canonical_trace_identical'] = True
    if cell.detailed and cell.algorithm == 'deferred':
        proof['deferred'] = verify_deferred(unit / 'trace.csv', cell.k, cell.queries)
    if method == DP and cell.detailed:
        trace = read(unit / 'guest-trace-validation.json')
        require(trace['coalesced_targets'] == 0, 'a DP frontier required preparation coalescing')
        if cell.kind == 'diagnostic' and trace['duplicate_candidates_skipped']:
            require(trace['skipped_candidates_selected_in_later_beam'] > 0,
                    'the diagnosis observed skips, but no delayed candidate was selected')
    if cell.kind == 'diagnostic':
        timing = locate(args.output, cell_for(layout, 'timing', method))
        require(timing is not None, 'diagnostic requires verified full-query timing')
        verify_new_work(timing, unit, cell.queries)
        proof['new_timing_prefix_identical'] = True
    save(unit / 'equivalence.json', proof)


def run_group(args, host, stream_cls, refs, layout, planned):
    group = args.output / 'runs' / layout
    group.mkdir(exist_ok=True, parents=True)
    for retry in range(2):
        left = [cell for cell in planned if locate(args.output, cell) is None]
        if not left:
            break
        attempt = group / f'attempt-{len(list(group.glob("attempt-*"))) + 1:02d}'
        attempt.mkdir()
        try:
            check_inputs(args.output)
            run_cohort(host, stream_cls, args, layout, left, args.revision, attempt, separate_kinds=True,
                       validate_cell=lambda unit, cell, summary: finish_cell(args, refs, unit, cell, summary))
        except (OSError, ValueError, RuntimeError) as error:
            err = attempt / 'guest-stderr.log'
            tail = err.read_text(errors='replace').splitlines()[-3:] if err.exists() else []
            save(attempt / 'error.json', {'error': repr(error), 'stderr_tail': tail})
            print(f'{layout} {attempt.name} failed: {error}', file=sys.stderr, flush=True)
            if retry:
                raise
            host.validate()
    require(all(locate(args.output, c) for c in planned), f'missing verified {layout} runs')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('runtime', 'output', 'binary', 'ivb-scripts', 'history', 'earlier', 'sigma', 'k15-history',
                 'original-smoke', 'prior-h4'):
        parser.add_argument('--'+name, type=Path, required=True)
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
        checked = verify_inputs(args.output)
        baseline = read(REPO / OLD_ARTIFACT / 'provenance.json')
        require(checked == read(args.output / 'inputs/fresh-sha256.json') == baseline['inputs'], 'input hash mismatch')
        sha_binary = sha(args.binary)
        previous = args.output / 'provenance.json'
        if previous.exists():
            require(read(previous)['binary_sha256'] == sha_binary, 'resume would mix search binaries')
        stage_original_archive(args.output)
        refs = {(layout, alg): reference(args, layout, alg) for layout in LAYOUTS for alg in ('beam', 'page', 'deferred')}
        host = Host(args.runtime, args.output)
        env = current_environment(host, args)
        settings = {key: env[key] for key in ('device', 'host_kernel', 'guest_kernel', 'host_cpu_model',
                                              'host_cpu_frequency', 'guest_to_host_cpu')}
        require(env['qemu_sha256'] == baseline['qemu_sha256'] and all(
            json.loads(json.dumps(settings[key])) == baseline['environment'][key] for key in settings
        ), 'Cylon+, CPU policy or device configuration differs from the archived H4 experiment')
        settings['input_mount_read_only'] = True
        save(args.output / 'environment-raw.json', env)
        source = subprocess.check_output(['git', '-C', str(REPO), 'rev-parse', args.revision], text=True).strip()
        provenance = dict(base_commit=BASE, binary_commit=source, binary_sha256=sha_binary,
                          qemu_sha256=env['qemu_sha256'], controller_sha256=sha(Path(__file__)),
                          prior_h4_reference=OLD_ARTIFACT, environment=settings, inputs=checked,
                          first_pass_plan={layout: [c.describe() for c in first_pass(layout)] for layout in LAYOUTS},
                          practical_margin_percent=PRACTICAL_MARGIN_PERCENT)
        save(previous, provenance)
        for layout in LAYOUTS:
            save(status, {'status': 'RUNNING', 'stage': 'first-pass', 'layout': layout})
            run_group(args, host, Stream, refs, layout, first_pass(layout))
        selected = {}
        for layout in LAYOUTS:
            units = [locate(args.output, cell_for(layout, 'timing', method)) for method in (NODE, DP)]
            a, b = (read(unit / 'summary.json')['latency_mean_ms'] for unit in units)
            delta = (1-b/a)*100
            if abs(delta) < PRACTICAL_MARGIN_PERCENT:
                selected[layout] = delta
        provenance['repeat_decisions'] = {
            'first_run_abs_latency_change_below_percent': PRACTICAL_MARGIN_PERCENT,
            'selected_layouts': selected, 'plan': {layout: [c.describe() for c in extra_passes(layout)]
                                                   for layout in selected}}
        save(previous, provenance)
        for layout in selected:
            save(status, {'status': 'RUNNING', 'stage': 'paired-repeats', 'layout': layout})
            run_group(args, host, Stream, refs, layout, extra_passes(layout))
        save(status, {'status': 'MEASURED', 'timing': 12+4*len(selected), 'graph': 3, 'diagnostic': 12, 'smoke': 18,
                      'repeat_layouts': list(selected)})
    except BaseException as error:
        save(status, {'status': 'INCOMPLETE', 'error': repr(error)})
        raise
    finally:
        if host is not None:
            host.close()


if __name__ == '__main__':
    main()
