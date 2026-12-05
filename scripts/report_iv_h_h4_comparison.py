#!/usr/bin/env python3
"""Report H4 timings, archived search payload, and cold NAND service traces."""
import argparse
from pathlib import Path
from statistics import mean

from report_iv_h import LAYOUT_LABEL, table
from run_iv_h import LAYOUTS, read, require, rows, save, sha
from run_iv_h_h4_comparison import BASE_COMMIT, METHOD_ID, METHODS, PAYLOAD, REPO, cells, locate

LABEL = {'beam': 'Beam', 'page': 'Original σ=1', 'deferred': 'Deferred k=15'}
METRICS = {
    'nand_reads_per_query': 'nand_reads', 'latency_mean_ms': 'latency',
    'graph_payload_kib_per_query': 'payload', 'prepare_plus_wait_us': 'prepare_plus_wait',
}
QUERY_PHASES = {
    'prepare_or_submit_us': 'prepare_submit_us', 'wait_us': 'prepare_wait_us',
    'previous_page_us': 'previous_page_us', 'seed_expand_us': 'seed_expand_us',
    'remaining_node_count': 'remaining_nodes_per_query', 'extra_expand_count': 'extra_expands_per_query',
}


def timing_row(unit, payload):
    s, meta = (read(unit / name) for name in ('summary.json', 'metadata.json'))
    q = rows(unit / 'queries.csv')
    require(s['queries'] == len(q) == 10000 and s['verified'] and meta['timing_only']
            and not meta['graph_access_stats'] and not meta['trace_enabled'], 'invalid timing cell')
    phases = {output: mean(float(row[name]) for row in q) for name, output in QUERY_PHASES.items()}
    return dict(
        layout=s['layout'], search=METHOD_ID[s['algorithm']], algorithm=s['algorithm'],
        W=s['W'], L=s['L'], K=s['K'], T=s['T'], H=s['H'], queries=s['queries'], repeat=s['repeat'],
        origin='new_h4_measurement', source_revision=s['source_revision'], recall_percent=s['recall_percent'],
        total_nand_reads=s['demand_nand_reads'], nand_reads_per_query=s['nand_reads_per_query'],
        **{name: s[name] for name in ('latency_mean_ms', 'latency_p50_ms', 'latency_p95_ms', 'latency_p99_ms')},
        main_cpu_us=s['main_cpu_mean_us'], helper_cpu_us=s['helper_cpu_mean_us'],
        guest_cpu_us=s['main_cpu_mean_us']+s['helper_cpu_mean_us'],
        **phases, prepare_plus_wait_us=phases['prepare_submit_us']+phases['prepare_wait_us'],
        logical_page_requests_per_query=s['logical_page_requests_per_query'],
        logical_request_scope=meta['logical_page_request_policy'], prepared_pages_per_query=s['prep_pages_per_query'],
        coalesced_target_fraction=1-s['prep_pages_per_query']/s['logical_page_requests_per_query'],
        nonempty_beams_per_query=s['beam_rounds_per_query'], exact_distances_per_query=s['avg_exact_distances'],
        pq_distances_per_query=s['avg_pq_distances'], graph_payload_measured_h4_kib_per_query=None,
        graph_payload_kib_per_query=payload['graph_payload_kib_per_query'],
        graph_payload_source=payload['source_path'], graph_payload_reference_H=0,
    )


def diagnostic_row(unit):
    s, m = (read(unit / name) for name in ('summary.json', 'nand-overlap.json'))
    trace = m['trace_metadata']
    require(s['queries'] == 200 and m['status'] == 'PASS' and m['full_ppa_verified']
            and m['same_lun_serialization_verified'] and m['reads'] == s['demand_nand_reads']
            and trace['dropped'] == trace['clock_errors'] == 0, 'invalid cold NAND diagnostic')
    return dict(
        layout=s['layout'], search=METHOD_ID[s['algorithm']], algorithm=s['algorithm'], H=4,
        first_query_id=0, last_query_id=199, queries=200, start_state='cold',
        nand_reads=m['reads'], nand_reads_per_query=s['nand_reads_per_query'],
        service_sum_ns=m['service_sum_ns'], service_union_ns=m['service_union_ns'],
        mean_active=m['mean_service_concurrency_active'], max_active=m['max_service_concurrency'],
        model_clock=m['clock_domain'], trace_complete=trace['complete'], trace_dropped=trace['dropped'],
        clock_errors=trace['clock_errors'], full_ppa_verified=True, same_lun_serialization_verified=True,
        guest_trace_verified=True, guest_clock_comparable_to_model=False,
    )


def make_comparisons(timing, diagnoses):
    def pair(kind, a, b):
        left, right = timing[a], timing[b]
        da, db = (diagnoses[key]['mean_active'] for key in (a, b))
        result = dict(comparison=kind, baseline_layout=a[0], baseline_search=left['search'],
                      candidate_layout=b[0], candidate_search=right['search'],
                      recall_difference_pp=right['recall_percent']-left['recall_percent'],
                      baseline_service_overlap=da, candidate_service_overlap=db, diagnostic_queries=200,
                      service_overlap_difference=db-da,
                      pq_distance_count_change=right['pq_distances_per_query']-left['pq_distances_per_query'],
                      exact_distance_count_change=right['exact_distances_per_query']-left['exact_distances_per_query'])
        for metric, name in METRICS.items():
            x, y = left[metric], right[metric]
            result.update({f'baseline_{name}': x, f'candidate_{name}': y,
                           f'{name}_reduction_pct': 100*(1-y/x) if x else None})
        return result

    layout_pairs = [pair('layout_vs_diskann', ('diskann', alg), (layout, alg))
                    for layout in LAYOUTS[1:] for alg in METHODS]
    policy_pairs = [pair('search_policy', (layout, baseline), (layout, candidate))
                    for layout in LAYOUTS for baseline, candidate in
                    (('page', 'deferred'), ('beam', 'page'), ('beam', 'deferred'))]
    combined = [pair('combined_layout_and_policy_h4', ('diskann', 'beam'), (layout, 'deferred'))
                for layout in LAYOUTS[1:]]
    return layout_pairs + policy_pairs + combined


def figure(timing, diagnostic, path):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 3, figsize=(9.4, 3.0), layout='constrained')
    panels = [(timing, 'latency_mean_ms', 'Mean latency (ms/query)'),
              (timing, 'nand_reads_per_query', 'NAND reads/query'),
              (diagnostic, 'mean_active', 'Active NAND concurrency\n(cold first 200 queries)')]
    for ax, (data, key, ylabel) in zip(axes, panels, strict=True):
        for i, (alg, color) in enumerate(zip(METHODS, ('#325976', '#ae6d30', '#37917e'), strict=True)):
            positions = [j+(i-1)*.24 for j in range(3)]
            ax.bar(positions, [data[layout, alg][key] for layout in LAYOUTS], label=LABEL[alg], width=.22, color=color)
        ax.set_xticks(range(3), [LAYOUT_LABEL[layout] for layout in LAYOUTS])
        ax.set_ylabel(ylabel)
        ax.spines[['top', 'right']].set_visible(False)
        ax.set_axisbelow(True)
        ax.grid(axis='y', alpha=.2)
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, ncols=3, loc='outside upper center', frameon=False)
    fig.savefig(path, metadata={'Title': 'IV-H H4 page search comparison on BIGANN360M'})
    plt.close(fig)


def markdown(timing, diagnostic, pairs):
    lines = [
        '# IV-H H4 Page Search 비교', '',
        'BIGANN360M에서 W=4, L=300, K=10, T=1, H=4로 고정하고 Cylon+에서 세 검색 방식을 비교했습니다. '
        '각 조건을 같은 순서의 10,000개 쿼리로 한 번 측정했습니다. 이전 코호트에는 CPU 주파수 정책이 '
        '기록돼 있지 않아 Beam을 포함한 9조건을 모두 새로 측정했습니다.', '',
        '한 레이아웃의 세 검색 방식은 같은 그래프/PQ를 유지했고, 조건별 GO 이전에 장치 캐시와 EPT, '
        'NAND 카운터를 초기화했습니다. 병렬 준비는 현재 frontier의 페이지를 먼저 읽고, '
        'Original은 배리어 이후 이전 페이지 계산을 시작했습니다. 모든 조건의 Next-N은 0입니다.', '',
        '| 레이아웃 | 검색 | 평균 지연 (ms) | NAND reads/query | Recall@10 (%) | Graph Payload (KiB/query) | 준비·대기 (µs/query) | NAND 동시성 |',
        '|---|---|---:|---:|---:|---:|---:|---:|',
    ]
    for layout, alg in timing:
        t, d = timing[layout, alg], diagnostic[layout, alg]
        lines.append(f'| {LAYOUT_LABEL[layout]} | {LABEL[alg]} | {t["latency_mean_ms"]:.3f} | '
                     f'{t["nand_reads_per_query"]:.2f} | {t["recall_percent"]:.3f} | '
                     f'{t["graph_payload_kib_per_query"]:.2f} | {t["prepare_plus_wait_us"]:.1f} | {d["mean_active"]:.3f} |')
    lines.extend(['', '## 같은 검색 방식의 DiskANN 대비 변화', '',
                  '| 레이아웃 | 검색 | NAND 읽기 감소율 | 지연 감소율 | NAND 동시성 변화 |',
                  '|---|---|---:|---:|---:|'])
    for row in pairs:
        if row['comparison'] != 'layout_vs_diskann':
            continue
        alg = next(alg for alg, ident in METHOD_ID.items() if ident == row['candidate_search'])
        lines.append(f'| {LAYOUT_LABEL[row["candidate_layout"]]} | {LABEL[alg]} | '
                     f'{row["nand_reads_reduction_pct"]:+.2f}% | {row["latency_reduction_pct"]:+.2f}% | '
                     f'{row["service_overlap_difference"]:+.3f} |')
    lines.extend(['', '## 같은 레이아웃의 Original과 Deferred', ''])
    for row in pairs:
        if (row['baseline_search'], row['candidate_search']) == ('original-s1', 'deferred-k15'):
            lines.append(f'- {LAYOUT_LABEL[row["candidate_layout"]]}에서 Deferred의 Original 대비 감소율은 '
                         f'지연 {row["latency_reduction_pct"]:+.2f}%, NAND 읽기 {row["nand_reads_reduction_pct"]:+.2f}%, '
                         f'Graph Payload {row["payload_reduction_pct"]:+.2f}%였습니다. '
                         f'Recall 차이는 {row["recall_difference_pp"]:+.3f}%p였습니다.')
    lines.extend(['', '## 준비 시간과 NAND 서비스', ''])
    for layout in LAYOUTS:
        original, deferred = (timing[layout, alg] for alg in ('page', 'deferred'))
        overlap0, overlap1 = (diagnostic[layout, alg]['mean_active'] for alg in ('page', 'deferred'))
        lines.append(f'- {LAYOUT_LABEL[layout]}에서 Original과 Deferred의 준비·대기 시간은 각각 '
                     f'{original["prepare_plus_wait_us"]:.0f}µs와 {deferred["prepare_plus_wait_us"]:.0f}µs, '
                     f'검색 스레드 CPU 시간은 {original["main_cpu_us"]:.0f}µs와 {deferred["main_cpu_us"]:.0f}µs였습니다. '
                     f'별도 진단에서 NAND 서비스 동시성은 {overlap0:.2f}와 {overlap1:.2f}였습니다.')
    lines.extend(['', '## H4에서 레이아웃과 검색 정책의 결합', ''])
    for row in pairs:
        if row['comparison'] == 'combined_layout_and_policy_h4':
            lines.append(f'- DiskANN Beam H4 대비 {LAYOUT_LABEL[row["candidate_layout"]]} Deferred H4의 '
                         f'NAND 읽기 감소율은 {row["nand_reads_reduction_pct"]:+.2f}%, '
                         f'지연 감소율은 {row["latency_reduction_pct"]:+.2f}%였습니다. '
                         f'Recall 차이는 {row["recall_difference_pp"]:+.3f}%p였습니다.')
    lines.extend([
        '', '## 검증과 측정 범위', '',
        '- 전체 10,000쿼리의 Top-K ID·거리와 쿼리별 검색 작업량을 H0 원본과 대조했습니다. '
        '첫 32쿼리의 상세 이벤트로 frontier와 확장 순서를 확인했습니다.',
        '- 본 성능 측정은 그래프 계측과 상세 trace를 껐습니다. Graph Payload는 동등성을 확인한 기존 H0의 '
        '쿼리별 고유 그래프 캐시라인 추정치입니다. H4 helper touch와 CXL 전송량은 이 값의 측정 범위 밖입니다.',
        '- NAND 동시성은 조건별 cold 첫 200쿼리에서만 구했습니다. 서비스 구간 길이의 합을 활성 서비스 '
        '구간의 합집합 길이로 나눴습니다. 기기 모델 시계와 게스트 시계는 독립적으로 사용했습니다.',
        '- 그래프와 PQ 배치, CPU 고정, helper 종료를 검증했고 full-PPA trace의 NAND 카운터를 대조했습니다. '
        '고정 L 1회 측정으로 조건별 반복 편차나 동일 Recall에서의 성능은 추정하지 않았습니다.',
        '', '[전체 성능 CSV](timing-summary.csv) · [조건별 비교](comparisons.csv) · '
        '[NAND 진단 CSV](nand-overlap-summary.csv) · [논문용 그림](figures/latency-nand-overlap.pdf)', '',
        '[실행 출처](provenance.json) · [검증](verification.json) · [서버 원본 목록](raw-manifest.json)',
    ])
    return '\n'.join(lines) + '\n'


def paper(timing, diagnosis, comparisons):
    layout = {r['candidate_layout']: r for r in comparisons
              if r['comparison'] == 'layout_vs_diskann' and r['candidate_search'] == 'deferred-k15'}
    def comparison(name):
        return next(r for r in comparisons if r['candidate_layout'] == name
                    and (r['baseline_search'], r['candidate_search']) == ('original-s1', 'deferred-k15'))
    star, mar = (comparison(name) for name in LAYOUTS[1:])
    return (
        r'With four read-preparation workers fixed at $W=4$ and search depth $L=300$, '
        'we compared Beam Search, Original Page Search ($\\sigma=1$), and Selective Page Search ($k=15$) on BIGANN360M. '
        f'Selective reduced NAND reads by {layout["starling"]["nand_reads_reduction_pct"]:.2f}\\% and '
        f'{layout["margo"]["nand_reads_reduction_pct"]:.2f}\\% on Starling and MARGO, respectively, relative to the '
        'same search on the DiskANN layout. On those two layouts, Selective reduced the search Graph Payload '
        f'by {star["payload_reduction_pct"]:.2f}\\% and {mar["payload_reduction_pct"]:.2f}\\% relative to Original, '
        f'with Recall@10 differences of {star["recall_difference_pp"]:+.3f} and {mar["recall_difference_pp"]:+.3f} percentage points. '
        'Graph Payload excludes helper preparation touches.\n\n'
        'On the independent cold first-200-query traces, active NAND service concurrency for Selective was '
        f'{diagnosis["starling","deferred"]["mean_active"]:.2f} on Starling and '
        f'{diagnosis["margo","deferred"]["mean_active"]:.2f} on MARGO. '
        'The matched full-stream timing gave Selective mean search latencies of '
        f'{timing["starling","deferred"]["latency_mean_ms"]:.2f} and '
        f'{timing["margo","deferred"]["latency_mean_ms"]:.2f} ms/query. '
        f'Compared with Original, these correspond to latency reductions of {star["latency_reduction_pct"]:.2f}\\% '
        f'and {mar["latency_reduction_pct"]:.2f}\\%. Search-thread CPU time and the page-preparation wait '
        'were recorded per query, while service concurrency was measured on the device model clock in separate passes. '
        'Each latency is from one 10,000-query pass at fixed worker count and search depth.\n'
    )


def report(root, target):
    require(read(root / 'status.json')['status'] == 'MEASURED', 'all experiment phases must be measured')
    target.mkdir(parents=True, exist_ok=True)
    (target / 'figures').mkdir(exist_ok=True)
    old = {(row['layout'], row['case_id']): row for row in rows(REPO / PAYLOAD / 'combined-results.csv')}
    payload = {}
    for layout in LAYOUTS:
        for alg, ident in METHOD_ID.items():
            row = old[layout, ident]
            require(row['H'] == '0' and row['graph_accounting'] == 'True', 'invalid H0 payload scope')
            payload[layout, alg] = {
                'layout': layout, 'search': ident, 'H': 0, 'queries': row['queries'],
                'graph_payload_kib_per_query': float(row['graph_payload_kib_per_query']),
                'source_commit': BASE_COMMIT, 'source_path': PAYLOAD + '/combined-results.csv',
                'original_source_commit': row['source_commit'],
                'original_source_path': row['source_path'] if row['source'] != 'iv-h-sigma1-k15' else PAYLOAD + '/results.csv',
            }
    timing, diagnoses, checked = {}, {}, []
    for layout in LAYOUTS:
        for cell in cells(layout):
            unit = locate(root, cell)
            require(unit is not None, f'missing accepted run: {layout}/{cell.name}')
            s = read(unit / 'summary.json')
            proof = read(unit / 'equivalence.json')
            joined = read(unit / 'workers-joined.json')
            require(s['verified'] and proof['status'] == joined['status'] == 'PASS', 'incomplete cell validation')
            raw_path = str(unit.relative_to(root))
            evidence = dict(cell=cell.name, layout=layout, group=cell.kind, raw_path=raw_path,
                            equivalence=proof, workers=joined, pfns_stable=True, cold_counter_zero=True)
            if cell.detailed:
                evidence['guest_trace'] = read(unit / 'guest-trace-validation.json')
            if cell.kind == 'timing':
                timing[layout, cell.algorithm] = dict(timing_row(unit, payload[layout, cell.algorithm]), raw_path=raw_path)
            if cell.kind == 'diagnostic':
                diagnoses[layout, cell.algorithm] = dict(diagnostic_row(unit), raw_path=raw_path)
            checked.append(evidence)
    require(len(timing) == len(diagnoses) == 9 and len(checked) == 30, 'unexpected completed cell counts')
    keys = [(layout, alg) for layout in LAYOUTS for alg in METHODS]
    timing = {key: timing[key] for key in keys}
    diagnoses = {key: diagnoses[key] for key in keys}
    comparison = make_comparisons(timing, diagnoses)
    tables = {'timing-summary.csv': list(timing.values()), 'nand-overlap-summary.csv': list(diagnoses.values()),
              'graph-payload-reference.csv': list(payload.values()), 'comparisons.csv': comparison}
    for name, records in tables.items():
        table(target / name, records, lineterminator='\n')
    figure(timing, diagnoses, target / 'figures/latency-nand-overlap.pdf')
    (target / 'README.md').write_text(markdown(timing, diagnoses, comparison))
    (target / 'paper-paragraphs.tex').write_text(paper(timing, diagnoses, comparison))
    save(target / 'verification.json', {'status': 'PASS', 'timing': 9, 'diagnostic': 9, 'smoke': 12, 'runs': checked})
    save(target / 'provenance.json', read(root / 'provenance.json'))
    paths = [root / name for name in ('environment-raw.json', 'provenance.json', 'status.json', 'work/run.sh')]
    paths += sorted(p for group in ('runs', 'inputs', 'logs') for p in (root / group).rglob('*') if p.is_file()
                    and p.name != 'report.log')
    save(target / 'raw-manifest.json', {
        'directory': root.name, 'storage': 'experiment server',
        'files': [{'path': str(p.relative_to(root)), 'bytes': p.stat().st_size, 'sha256': sha(p)} for p in paths],
    })
    files = sorted(p for p in target.rglob('*') if p.is_file() and p.name != 'checksums.sha256')
    (target / 'checksums.sha256').write_text(''.join(f'{sha(p)}  {p.relative_to(target)}\n' for p in files))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--raw', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report(args.raw.resolve(), args.output.resolve())


if __name__ == '__main__':
    main()
