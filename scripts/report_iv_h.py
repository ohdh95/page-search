#!/usr/bin/env python3
"""Summarize verified IV-H timing, cold NAND diagnostics and historical graph payloads."""
import argparse
import csv
import json
from pathlib import Path
import shutil
import statistics
import subprocess

from run_iv_h import LAYOUTS, cohort, locate, read, require, rows, save, sha


LAYOUT_LABEL = {'diskann': 'DiskANN', 'starling': 'Starling', 'margo': 'MARGO'}
MEASURES = (
    'latency_mean_ms', 'latency_p50_ms', 'latency_p95_ms', 'latency_p99_ms',
    'nand_reads_per_query', 'recall_percent', 'main_cpu_mean_us', 'helper_cpu_mean_us', 'guest_cpu_mean_us',
    'prep_pages_per_query', 'logical_page_requests_per_query', 'beam_rounds_per_query', 'avg_exact_distances',
    'avg_pq_distances', 'prep_submit_mean_us', 'prep_wait_mean_us', 'prep_submit_and_wait_mean_us',
    'prepared_pages_per_round', 'coalesced_target_fraction',
)


def table(path, items):
    require(bool(items), f'no validated rows for {path}')
    keys = list(dict.fromkeys(key for row in items for key in row))
    with path.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=keys)
        writer.writeheader()
        writer.writerows(items)


def collected(root, cell):
    unit = locate(root, cell)
    require(unit is not None, f'missing validated cell {cell.layout}/{cell.name}')
    summary = read(unit / 'summary.json')
    require(summary['verified'], f'unverified raw result {unit}')
    summary['raw_directory'] = str(unit.relative_to(root))
    return unit, summary


def timings(root):
    individual, groups = [], {}
    for layout in LAYOUTS:
        for cell in cohort(layout, 'timing'):
            unit, row = collected(root, cell)
            q = rows(unit / 'queries.csv')
            helper, main = (row[k] for k in ('helper_cpu_mean_us', 'main_cpu_mean_us'))
            prep, wait = (statistics.mean(float(qr[k]) for qr in q)
                          for k in ('prepare_or_submit_us', 'wait_us'))
            row.update(guest_cpu_mean_us=helper + main, prep_submit_mean_us=prep, prep_wait_mean_us=wait,
                       prep_submit_and_wait_mean_us=prep + wait,
                       prepared_pages_per_round=row['prep_pages_per_query'] / row['beam_rounds_per_query'],
                       coalesced_target_fraction=(1 - row['prep_pages_per_query'] / row['logical_page_requests_per_query'])
                       if cell.helpers else None)
            individual.append(row)
            groups.setdefault((layout, cell.algorithm, cell.helpers), []).append(row)
    aggregate = {}
    for (layout, alg, h), group in groups.items():
        row = dict(layout=layout, algorithm=alg, H=h, W=4, L=300, K=10, T=1,
                   queries_per_repeat=10000, repeats=len(group), graph_payload_kib_per_query=None)
        for measure in MEASURES:
            values = [r[measure] for r in group if r[measure] is not None]
            row[measure] = statistics.mean(values) if values else None
            row[measure + '_sample_sd'] = statistics.stdev(values) if len(values) >= 2 else None
        aggregate[layout, alg, h] = row
    return individual, aggregate


def diagnostics(root):
    result = {}
    for layout in LAYOUTS:
        for cell in cohort(layout, 'diagnostic'):
            unit, row = collected(root, cell)
            overlap = read(unit / 'nand-overlap.json')
            result[layout, cell.algorithm, cell.helpers] = {
                'layout': layout, 'algorithm': cell.algorithm, 'H': cell.helpers,
                'queries': cell.queries, 'first_query_id': 0, 'last_query_id': cell.queries - 1,
                'nand_reads_per_query': row['nand_reads_per_query'], 'demand_nand_reads': overlap['reads'],
                **{key: overlap[key] for key in ('mean_service_concurrency_active', 'max_service_concurrency',
                                                'mean_service_concurrency_span', 'service_sum_ns', 'service_union_ns',
                                                'full_ppa_verified', 'same_lun_serialization_verified', 'clock_domain')},
                'trace_dropped': overlap['trace_metadata']['dropped'],
                'trace_clock_errors': overlap['trace_metadata']['clock_errors'], 'raw_directory': row['raw_directory'],
            }
    return result


def comparisons(aggregate, diagnostic):
    conditions = []

    def pair(kind, baseline, candidate):
        a, b = (aggregate[key] for key in (baseline, candidate))
        d0, d1 = (diagnostic[key] for key in (baseline, candidate))
        return dict(comparison=kind, baseline_layout=a['layout'], baseline_algorithm=a['algorithm'], baseline_H=a['H'],
                    candidate_layout=b['layout'], candidate_algorithm=b['algorithm'], candidate_H=b['H'],
                    baseline_latency_ms=a['latency_mean_ms'], candidate_latency_ms=b['latency_mean_ms'],
                    latency_reduction_percent=100 * (1 - b['latency_mean_ms'] / a['latency_mean_ms']),
                    baseline_reads_per_query=a['nand_reads_per_query'], candidate_reads_per_query=b['nand_reads_per_query'],
                    nand_reads_reduction_percent=100 * (1 - b['nand_reads_per_query'] / a['nand_reads_per_query']),
                    baseline_recall_percent=a['recall_percent'], candidate_recall_percent=b['recall_percent'],
                    recall_difference_pp=b['recall_percent'] - a['recall_percent'],
                    baseline_guest_cpu_us=a['guest_cpu_mean_us'], candidate_guest_cpu_us=b['guest_cpu_mean_us'],
                    guest_cpu_difference_us=b['guest_cpu_mean_us'] - a['guest_cpu_mean_us'],
                    baseline_diagnostic_active_overlap=d0['mean_service_concurrency_active'],
                    candidate_diagnostic_active_overlap=d1['mean_service_concurrency_active'])

    for layout in LAYOUTS:
        for alg in ('beam', 'deferred'):
            conditions.append(pair('parallel_preparation', (layout, alg, 0), (layout, alg, 4)))
        for h in (0, 4):
            conditions.append(pair('deferred_k1', (layout, 'beam', h), (layout, 'deferred', h)))
            if layout != 'diskann':
                for alg in ('beam', 'deferred'):
                    conditions.append(pair('layout', ('diskann', alg, h), (layout, alg, h)))
        if layout != 'diskann':
            conditions.append(pair('combined', ('diskann', 'beam', 0), (layout, 'deferred', 4)))
    return conditions


def interactions(comparison_rows):
    indexed = {}
    for row in comparison_rows:
        if row['comparison'] in ('layout', 'deferred_k1'):
            key = tuple(row[k] for k in ('comparison', 'baseline_layout', 'baseline_algorithm',
                                         'candidate_layout', 'candidate_algorithm'))
            indexed.setdefault(key, {})[row['baseline_H']] = row
    result = []
    for key, group in indexed.items():
        h0, h4 = (group[h] for h in (0, 4))
        result.append(dict(zip(('comparison','baseline_layout','baseline_algorithm',
                                'candidate_layout','candidate_algorithm'), key),
                           h0_latency_reduction_percent=h0['latency_reduction_percent'],
                           h4_latency_reduction_percent=h4['latency_reduction_percent'],
                           change_in_latency_reduction_pp=h4['latency_reduction_percent']-h0['latency_reduction_percent'],
                           h0_read_reduction_percent=h0['nand_reads_reduction_percent'],
                           h4_read_reduction_percent=h4['nand_reads_reduction_percent'],
                           h0_guest_cpu_difference_us=h0['guest_cpu_difference_us'],
                           h4_guest_cpu_difference_us=h4['guest_cpu_difference_us']))
    return result


def figure(source, output):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    data = rows(source)
    fig, ax = plt.subplots(figsize=(7.2, 2.9), layout='constrained')
    keys = [('beam', '0'), ('beam', '4'), ('deferred', '0'), ('deferred', '4')]
    labels = ['Beam H0', 'Beam H4', 'Deferred k=1 H0', 'Deferred k=1 H4']
    colors = ['#283e56', '#6399c1', '#9c4b1a', '#dea153']
    for j, ((alg, workers), label, color) in enumerate(zip(keys, labels, colors, strict=True)):
        ordered = [next(row for row in data if (row['layout'], row['algorithm'], row['H']) == (layout, alg, workers))
                   for layout in LAYOUTS]
        positions = [i + (j - 1.5) * .18 for i in range(3)]
        ax.bar(positions, [float(row['latency_mean_ms']) for row in ordered], width=.17, label=label, color=color,
               yerr=[float(row['latency_mean_ms_sample_sd']) for row in ordered],
               error_kw={'capsize': 2, 'elinewidth': .9})
    ax.set_xticks(range(3), [LAYOUT_LABEL[layout] for layout in LAYOUTS])
    ax.set_ylabel('Mean search latency (ms/query)')
    ax.legend(frameon=False, ncols=4, loc='upper center', bbox_to_anchor=(.5, 1.14), fontsize=8)
    ax.spines[['top', 'right']].set_visible(False)
    ax.set_axisbelow(True)
    ax.grid(axis='y', alpha=.18)
    fig.savefig(output, metadata={'Title': 'Cylon+ BIGANN360M search latency at W=4, L=300'})
    plt.close(fig)


def make_paper_numbers(path, historical, aggregate, overlap, comparisons_):
    lines = [
        '# IV-H paper numbers', '',
        'BIGANN360M, Cylon+, W=4, L=300, K=10, T=1. Timing rows report the mean and sample SD '
        'of three complete 10,000-query runs. NAND concurrency is from an independent cold first-200-query run per cell.', '',
        '| Layout | Search | H | Latency (ms/query) | NAND reads/query | NAND active concurrency | Recall@10 (%) | Guest CPU (µs/query) |',
        '|---|---|---:|---:|---:|---:|---:|---:|',
    ]
    for layout in LAYOUTS:
        for alg in ('beam', 'deferred'):
            for h in (0, 4):
                r, d = aggregate[layout, alg, h], overlap[layout, alg, h]
                label = 'Beam' if alg == 'beam' else 'Deferred k=1'
                lines.append(f'| {LAYOUT_LABEL[layout]} | {label} | {h} | '
                             f'{r["latency_mean_ms"]:.3f} ± {r["latency_mean_ms_sample_sd"]:.3f} | '
                             f'{r["nand_reads_per_query"]:.2f} | {d["mean_service_concurrency_active"]:.3f} | '
                             f'{r["recall_percent"]:.3f} | {r["guest_cpu_mean_us"]:.1f} |')
    lines.extend(['', '## Historical Graph Payload', '',
                  'IV-A measured unique graph cache lines with H0 instrumentation enabled. Each line contributes 64 bytes. '
                  'Only Graph Payload, NAND reads, recall and search work from those runs are reused here.', '',
                  '| Layout | Search | Graph Payload (KiB/query) | NAND reads/query | Recall@10 (%) |',
                  '|---|---|---:|---:|---:|'])
    names = {'beam': 'Beam', 'deferred-k1': 'Deferred k=1', 'original-s03': 'Original σ=0.3'}
    for item in historical['anchors']:
        lines.append(f'| {LAYOUT_LABEL[item["layout"]]} | {names[item["case_id"]]} | '
                     f'{float(item["graph_payload_kib_per_query"]):.2f} | {float(item["nand_reads_per_query"]):.2f} | '
                     f'{float(item["recall_percent"]):.3f} |')
    lines.extend(['', '## Combined conditions', ''])
    for row in comparisons_:
        if row['comparison'] == 'combined':
            outcome = 'decreased' if row['latency_reduction_percent'] >= 0 else 'increased'
            lines.append(f'- {LAYOUT_LABEL[row["candidate_layout"]]} with Deferred k=1 H4 {outcome} mean latency by '
                         f'{abs(row["latency_reduction_percent"]):.2f}% relative to DiskANN Beam H0. '
                         f'NAND read reduction was {row["nand_reads_reduction_percent"]:+.2f}% and '
                         f'the recall difference was {row["recall_difference_pp"]:+.3f} percentage points at fixed L.')
    lines.extend(['', '## Interpretation limits', '',
                  'H4 changes demand-load scheduling, helper CPU cost, and the timing of arrivals at the device cache. '
                  'The comparison measures this complete preparation policy. Absolute latencies are specific to Cylon+ '
                  'on the recorded host. The model intervals establish NAND service overlap in the diagnostic prefix. '
                  'Guest trace intervals establish preparation order on the guest clock. Device and guest clocks '
                  'were collected independently.'])
    path.write_text('\n'.join(lines) + '\n')


def generate(root, out):
    status = read(root / 'status.json')
    require(status['status'] == 'COMPLETE', 'full timing and diagnostic run required')
    out.mkdir(parents=True, exist_ok=True)
    (out / 'figures').mkdir(exist_ok=True)
    (out / 'smoke').mkdir(exist_ok=True)
    check = {}
    for kind in ('smoke', 'timing', 'diagnostic'):
        check[kind] = {}
        for layout in LAYOUTS:
            verification = read(root / 'runs' / layout / kind / 'verification.json')
            require(verification['status'] == 'PASS', f'missing verification for {layout}/{kind}')
            check[kind][layout] = verification
    for layout in LAYOUTS:
        output = []
        for cell in cohort(layout, 'smoke'):
            unit, summary = collected(root, cell)
            trace = read(unit / 'guest-trace-validation.json')
            trace.pop('status')
            summary.update(trace)
            if cell.device_trace:
                nand = read(unit / 'nand-overlap.json')
                summary['nand_active_concurrency'] = nand['mean_service_concurrency_active']
            output.append(summary)
        table(out / 'smoke' / f'{layout}.csv', output)
    individual, aggregate = timings(root)
    diagnosis = diagnostics(root)
    pairs = comparisons(aggregate, diagnosis)
    historical = read(root / 'inputs/reuse-manifest.json')
    write = {'timing-summary.csv': individual, 'timing-aggregate.csv': list(aggregate.values()),
             'nand-diagnostic-summary.csv': list(diagnosis.values()), 'comparisons.csv': pairs,
             'interactions.csv': interactions(pairs)}
    for name, content in write.items():
        table(out / name, content)
    figure(out / 'timing-aggregate.csv', out / 'figures' / 'latency.pdf')
    make_paper_numbers(out / 'paper-numbers.md', historical, aggregate, diagnosis, pairs)
    for name in ('experiment-plan.json', 'status.json', 'inputs/input_manifest.json', 'inputs/reuse-manifest.json'):
        shutil.copy(root / name, out / Path(name).name)
    env = read(root / 'environment.json')
    env.pop('qemu_arguments')
    save(out / 'environment.json', env)
    save(out / 'verification.json', check)
    provenance = root / 'inputs' / 'cylon-revisions.txt'
    repo = Path(__file__).resolve().parent.parent
    revision = read(root / 'experiment-plan.json')['source_revision']
    resolved = subprocess.check_output(['git','-C',str(repo),'rev-parse',revision], text=True).strip()
    save(out / 'provenance.json', dict(page_search_commit=resolved, page_search_binary_sha256=status['binary_sha256'],
                                      qemu_binary_sha256=env['qemu_sha256'], cylon_refs=provenance.read_text().splitlines(),
                                      source_ref_iv_a=historical['source_revision'], probe_status=read(
                                          root / 'parallel-probe' / 'status.json'), raw_directory=str(root)))
    notes = [
        '# IV-H combined Cylon+ experiment', '',
        'This experiment combines graph layouts, Deferred Page Search and parallel frontier preparation at '
        'BIGANN360M W=4, L=300, K=10 and T=1. H4 issues one demand byte load per distinct current frontier page '
        'using four pinned helpers and waits for the batch before seed expansion. H0 expands with demand loads on the main thread.', '',
        '- Three layouts, two search algorithms and two helper settings. Timing uses all 10,000 queries, three repeats per cell.',
        '- Each independently cold cell drains outstanding NAND work and clears device cache, EPT state and the counter baseline. '
        'The graph mapping and PQ data remain resident across cells in the same layout session.',
        '- Timing disables graph accounting and detailed traces. The 200-query diagnostic sessions collect full device PPA intervals.',
        '- Counter windows verify zero pending fills, prefetch reads, bypasses, unmapped allocations, and writes. '
        'The device counters do not expose a separate garbage-collection count in this run.',
        '- Graph Payload and Original Page Search at σ=0.3 come from the nine earlier IV-A H0 cells with accounting enabled.',
        '- Fixed-L comparisons retain the observed recall differences. The H0/H4 comparison includes helper execution and page-cache behavior.',
        'The independent microbenchmark verifies model NAND overlap on the active QEMU binary. Earlier IV-H-only measurements '
        'were not needed for these numerical comparisons.',
        '- The timing and diagnostic cohorts retain raw commands, counter windows, Top-K, per-query measurements, and placement '
        'records in the directory recorded in provenance. Historical IV-A artifacts are retained.',
        '', '## Reproduction', '',
        'From the workspace, the versioned controller is `scripts/run_iv_h.py`. '
        'Use the runtime, IV-B Python support scripts, verified input manifest, and prior IV-A raw directory '
        'from provenance and the stored command. The server-specific launcher is `work/run.sh` under the raw directory.',
        '', 'Use `scripts/report_iv_h.py --figure <timing-aggregate.csv> --pdf <output.pdf>` to regenerate the figure. '
        'The full report is reproducible with `scripts/report_iv_h.py --raw <run-directory> --output <artifact-directory>`.',
        '', 'See [paper-numbers.md](paper-numbers.md) for the measured values and [comparisons.csv](comparisons.csv) '
        'for paired reductions. Query-level data can be found from the relative raw-directory fields.']
    failures = sorted(root.glob('runs/*/*/attempt-*/error.json'))
    if failures:
        notes.extend(['', '## Recoveries', '', *[
            f'- {path.relative_to(root)} recorded a controller failure and preserves its raw log.' for path in failures]])
    (out / 'README.md').write_text('\n'.join(notes) + '\n')
    raw_files = sorted(path for subdir in ('runs', 'parallel-probe', 'inputs', 'logs')
                       for path in (root / subdir).rglob('*')
                       if path.is_file() and path.name not in ('report.log', 'slack-deliveries.jsonl'))
    with (root / 'raw-checksums.sha256').open('w') as stream:
        for path in raw_files:
            stream.write(f'{sha(path)}  {path.relative_to(root)}\n')
    exported = sorted(path for path in out.rglob('*') if path.is_file() and path.name != 'checksums.sha256')
    (out / 'checksums.sha256').write_text(''.join(f'{sha(path)}  {path.relative_to(out)}\n' for path in exported))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--raw', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--figure', type=Path)
    parser.add_argument('--pdf', type=Path)
    args = parser.parse_args()
    if args.figure and args.pdf:
        figure(args.figure, args.pdf)
    elif args.raw and args.output:
        generate(args.raw.resolve(), args.output.resolve())
    else:
        parser.error('supply --raw and --output, or --figure and --pdf')


if __name__ == '__main__':
    main()
