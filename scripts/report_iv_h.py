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


def table(path, items, *, lineterminator='\r\n'):
    require(bool(items), f'no validated rows for {path}')
    keys = list(dict.fromkeys(key for row in items for key in row))
    with path.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=keys, lineterminator=lineterminator)
        writer.writeheader()
        writer.writerows(items)


def collected(root, cell):
    unit = locate(root, cell)
    require(unit is not None, f'missing validated cell {cell.layout}/{cell.name}')
    summary = read(unit / 'summary.json')
    require(summary['verified'], f'unverified raw result {unit}')
    summary['raw_directory'] = str(unit.relative_to(root))
    return unit, summary


def timings(root, first_only=False):
    individual, groups = [], {}
    for layout in LAYOUTS:
        for cell in cohort(layout, 'timing'):
            if first_only and cell.repeat != 1:
                continue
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


def comparisons(aggregate, diagnostic=None):
    conditions = []

    def pair(kind, baseline, candidate):
        a, b = (aggregate[key] for key in (baseline, candidate))
        result = dict(comparison=kind, baseline_layout=a['layout'], baseline_algorithm=a['algorithm'], baseline_H=a['H'],
                    candidate_layout=b['layout'], candidate_algorithm=b['algorithm'], candidate_H=b['H'],
                    baseline_latency_ms=a['latency_mean_ms'], candidate_latency_ms=b['latency_mean_ms'],
                    latency_reduction_percent=100 * (1 - b['latency_mean_ms'] / a['latency_mean_ms']),
                    baseline_reads_per_query=a['nand_reads_per_query'], candidate_reads_per_query=b['nand_reads_per_query'],
                    nand_reads_reduction_percent=100 * (1 - b['nand_reads_per_query'] / a['nand_reads_per_query']),
                    baseline_recall_percent=a['recall_percent'], candidate_recall_percent=b['recall_percent'],
                    recall_difference_pp=b['recall_percent'] - a['recall_percent'],
                    baseline_guest_cpu_us=a['guest_cpu_mean_us'], candidate_guest_cpu_us=b['guest_cpu_mean_us'],
                    guest_cpu_difference_us=b['guest_cpu_mean_us'] - a['guest_cpu_mean_us'])
        if diagnostic is not None:
            result['baseline_diagnostic_active_overlap'] = diagnostic[baseline]['mean_service_concurrency_active']
            result['candidate_diagnostic_active_overlap'] = diagnostic[candidate]['mean_service_concurrency_active']
        return result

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
        errors = [row['latency_mean_ms_sample_sd'] for row in ordered]
        ax.bar(positions, [float(row['latency_mean_ms']) for row in ordered], width=.17, label=label, color=color,
               yerr=[float(value) for value in errors] if all(errors) else None,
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


def generate_first(root, out):
    status = read(root / 'first-status.json')
    require(status['status'] == 'FIRST_COMPLETE', 'first timing repeat required for all layouts')
    out.mkdir(parents=True, exist_ok=True)
    (out / 'figures').mkdir(exist_ok=True)
    _, aggregate = timings(root, first_only=True)
    require(len(aggregate) == 12 and all(r['repeats'] == 1 for r in aggregate.values()),
            'initial report requires twelve first repeats')
    for layout in LAYOUTS:
        for phase in ('smoke', 'first'):
            proof = read(root / 'runs' / layout / phase / 'verification.json')
            require(proof['status'] == 'PASS', f'missing {phase} verification for {layout}')
    aggregate_rows = list(aggregate.values())
    table(out / 'timing-summary.csv', aggregate_rows)
    pairs = comparisons(aggregate)
    table(out / 'comparisons.csv', pairs)
    figure(out / 'timing-summary.csv', out / 'figures' / 'latency.pdf')
    old = read(root / 'inputs/reuse-manifest.json')
    table(out / 'iv-a-graph-payload.csv', [
        {k: row[k] for k in ('layout', 'W', 'L', 'case_id', 'sigma', 'queries', 'recall_percent',
                            'nand_reads_per_query', 'graph_payload_kib_per_query')}
        for row in old['anchors']
    ])
    plan = read(root / 'experiment-plan.json')
    env = read(root / 'environment.json')
    save(out / 'provenance.json', {
        'page_search_build_revision': plan['source_revision'], 'page_search_binary_sha256': status['binary_sha256'],
        'qemu_binary_sha256': env['qemu_sha256'], 'host_cpu_model': env.get('host_cpu_model'),
        'inputs': {name: {'bytes': info['bytes'], 'sha256': info['sha256']}
                   for name, info in read(root / 'inputs/input_manifest.json')['files'].items()},
        'iv_a_revision': old['source_revision'], 'iv_a_csv_sha256': old['source_sha256'],
        'probe_status': read(root / 'parallel-probe' / 'status.json'),
        'timing_order': [[{k: cell[k] for k in ('layout', 'algorithm', 'k', 'H', 'repeat', 'queries')}
                          for cell in group] for group in plan['schedule']['first']],
    })
    lines = [
        '# IV-H Cylon+ 1차 측정', '',
        'BIGANN360M의 DiskANN, Starling, MARGO에서 Beam과 Deferred(k=1)를 H0와 H4로 '
        '각각 한 번씩 실행했습니다. 모든 조건에서 W=4, L=300, K=10, T=1로 처음부터 '
        '동일한 10,000쿼리를 측정했습니다.', '',
        '같은 레이아웃에서는 그래프와 PQ를 유지하고 조건마다 장치 캐시와 카운터를 초기화했습니다. '
        '본 측정에서는 Graph Payload 계측과 상세 trace를 비활성화했습니다. 다음 두 반복과 '
        '200쿼리 NAND 서비스 동시성 진단 결과가 모이면 조건별 반복 편차를 계산할 수 있습니다.', '',
        '| 레이아웃 | 검색 | H | 평균 지연 (ms) | NAND reads/query | Recall@10 (%) |',
        '|---|---|---:|---:|---:|---:|',
    ]
    for layout in LAYOUTS:
        for algorithm in ('beam', 'deferred'):
            label = 'Beam' if algorithm == 'beam' else 'Deferred k=1'
            for h in (0, 4):
                row = aggregate[layout, algorithm, h]
                lines.append(f'| {LAYOUT_LABEL[layout]} | {label} | {h} | {row["latency_mean_ms"]:.3f} | '
                             f'{row["nand_reads_per_query"]:.2f} | {row["recall_percent"]:.3f} |')
    lines.extend(['', '## 결합 조건', ''])
    for row in pairs:
        if row['comparison'] != 'combined':
            continue
        change = row['latency_reduction_percent']
        lines.append(f'- {LAYOUT_LABEL[row["candidate_layout"]]} Deferred H4의 평균 지연은 '
                     f'DiskANN Beam H0 대비 {abs(change):.2f}% {"감소" if change >= 0 else "증가"}했습니다. '
                     f'Recall 차이는 {row["recall_difference_pp"]:+.3f}%p입니다.')
    lines.extend(['', '32쿼리 Cylon+ 검증에서 H0/H4의 Top-K ID, 거리와 검색 작업량이 일치했습니다. '
                  'IV-A의 Graph Payload는 기존 계측 결과를 그대로 보존했습니다.', '',
                  '- [타이밍과 NAND 카운터](timing-summary.csv)',
                  '- [조건별 비교](comparisons.csv)',
                  '- [지연 비교 그림](figures/latency.pdf)',
                  '- [기존 IV-A Graph Payload](iv-a-graph-payload.csv)',
                  '- [실험 설정과 입력 해시](provenance.json)'])
    (out / 'README.md').write_text('\n'.join(lines) + '\n')
    (out / 'checksums.sha256').write_text(''.join(f'{sha(p)}  {p.relative_to(out)}\n' for p in
        sorted(out.rglob('*')) if p.is_file() and p.name != 'checksums.sha256'))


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
        '# IV-H Cylon+ 결합 실험', '',
        'BIGANN360M의 세 레이아웃에 Beam과 Deferred Page Search(k=1)를 적용했습니다. '
        'W=4, L=300, K=10, T=1을 고정했습니다. H4는 현재 frontier의 서로 다른 페이지에서 '
        '워커 4개로 바이트를 한 번씩 읽고, 준비가 끝나면 seed를 확장합니다. '
        'H0는 검색 스레드가 확장 중에 페이지를 읽습니다.', '',
        '- 12개 조건을 각각 10,000쿼리로 3회 측정했습니다. 각 측정 전에 남은 NAND 작업을 확인하고 장치 캐시, '
        'EPT, 카운터를 초기화했습니다. 같은 레이아웃 세션에서는 그래프와 PQ를 유지했습니다.',
        '- 타이밍 측정에서는 그래프 계측과 상세 trace를 껐습니다. NAND 서비스 동시성은 각 조건에서 처음 200쿼리를 '
        '콜드 상태로 따로 실행해 full PPA를 검증한 장치 trace로 계산했습니다.',
        '- 측정 구간에서 pending fill, prefetch, bypass, 미매핑 할당, 쓰기 카운터가 모두 0임을 확인했습니다. '
        '장치 카운터에는 별도 GC 항목이 없습니다.',
        '- Graph Payload와 Original Page Search(σ=0.3)의 수치는 그래프 계측이 켜진 기존 IV-A H0 9개 조건에서 가져왔습니다. '
        'NAND 서비스 병렬성은 같은 QEMU 바이너리로 독립 검증했습니다.',
        '- 고정 L에서 Recall 차이를 그대로 기록했습니다. H0/H4 비교에는 워커 실행과 장치 캐시의 효과가 포함됩니다.',
        '- 실험 명령, 장치 카운터, Top-K, 쿼리별 수치, 메모리 배치 검증은 provenance에 적힌 원본 디렉터리에 보존했습니다.',
        '', '## 재현', '',
        '`scripts/run_iv_h.py`가 측정을 실행합니다. 원본 디렉터리의 `work/run.sh`에 실제 VM, IV-B 스크립트, '
        '검증된 입력 경로 및 기존 IV-A 원본 경로가 기록돼 있습니다.',
        '', '`scripts/report_iv_h.py --raw <run-directory> --output <artifact-directory>`로 전체 보고서를 재생성할 수 있습니다. '
        '그림은 `scripts/report_iv_h.py --figure <timing-aggregate.csv> --pdf <output.pdf>`로 다시 그릴 수 있습니다.',
        '', '측정값은 [paper-numbers.md](paper-numbers.md), 쌍별 감소율은 [comparisons.csv](comparisons.csv)에 있습니다. '
        '각 CSV의 `raw_directory`가 쿼리별 원본의 상대 경로입니다.']
    failures = sorted(root.glob('runs/*/*/attempt-*/error.json'))
    if failures:
        notes.extend(['', '## 오류와 재실행', '', *[
            f'- `{path.relative_to(root)}`에 실행 오류와 원본 로그를 남겼습니다.' for path in failures]])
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
    parser.add_argument('--first', action='store_true')
    args = parser.parse_args()
    if args.figure and args.pdf:
        figure(args.figure, args.pdf)
    elif args.raw and args.output:
        maker = generate_first if args.first else generate
        maker(args.raw.resolve(), args.output.resolve())
    else:
        parser.error('supply --raw and --output, or --figure and --pdf')


if __name__ == '__main__':
    main()
