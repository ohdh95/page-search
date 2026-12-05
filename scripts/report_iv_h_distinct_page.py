#!/usr/bin/env python3
"""Report the matched IV-H Selective-DP experiment and its diagnostic traces."""
import argparse
from collections import defaultdict
from pathlib import Path
from statistics import mean, stdev

from report_iv_h import LAYOUT_LABEL, table
from report_iv_h_h4_comparison import diagnostic_row, timing_row
from run_iv_h import LAYOUTS, read, require, rows, save, sha
from run_iv_h_distinct_page import BASE, DP, METHODS, NODE, OLD_ARTIFACT, REPO, condition, extra_passes, first_pass, locate

LABEL = {
    'beam': 'Beam', 'original-s1': 'Original σ=1',
    NODE: 'Selective node', DP: 'Selective-DP',
}
WORK_FIELDS = (
    'round_count_all', 'frontier_candidates_scanned', 'frontier_duplicates_skipped', 'frontier_cursor_checks',
    'deferred_attempted', 'deferred_inserted_count', 'deferred_expanded_count',
)
REDUCTIONS = ('latency_mean_ms', 'nand_reads_per_query', 'graph_payload_kib_per_query', 'main_cpu_us',
              'prepare_plus_wait_us', 'pq_distances_per_query', 'nonempty_beams_per_query')


def collect_payload(root):
    prior = {(r['layout'], r['search']): r for r in rows(REPO / OLD_ARTIFACT / 'graph-payload-reference.csv')}
    payload = {}
    for layout in LAYOUTS:
        for method in METHODS:
            if method == DP:
                cell = next(c for c in first_pass(layout) if c.kind == 'graph')
                unit = locate(root, cell)
                summary = read(unit / 'summary.json')
                require(summary['graph'] and summary['queries'] == 10000, 'invalid H0 payload measurement')
                value = dict(graph_payload_kib_per_query=summary['graph_payload_kib_per_query'], origin='new-h0',
                             source_path=str(unit.relative_to(root)), source_commit=summary['source_revision'])
            else:
                source = prior[layout, 'deferred-k15' if method == NODE else method]
                require(source['H'] == '0' and source['queries'] == '10000', 'invalid archived payload scope')
                value = dict(graph_payload_kib_per_query=float(source['graph_payload_kib_per_query']), origin='archive-h0',
                             source_commit=BASE, source_path=OLD_ARTIFACT + '/graph-payload-reference.csv')
            payload[layout, method] = dict(value, layout=layout, search=method, H=0, W=4, L=300, K=10,
                                          queries=10000, extra_k=METHODS[method][1], frontier_policy=METHODS[method][2])
    return payload


def average_work(unit):
    data = rows(unit / 'queries.csv')
    return {field: mean(float(q[field]) for q in data) if data[0][field] else None for field in WORK_FIELDS}


def cache_callbacks(unit):
    actual = read(unit / 'cylon_stats.json')['raw']
    hits, misses = actual['buffer_totals']['read']
    return dict(buffer_read_hits=hits, buffer_read_misses=misses, mmio_read_callbacks=actual['path']['mmio_read_callbacks'],
                device_resident_pages_after=actual['resident_pages'], pending_demand_joins=actual['pending']['demand_joins'])


def measured_timing(root, unit, cell, payload):
    row = timing_row(unit, payload)
    row.update(search=condition(cell), extra_k=cell.k, frontier_policy=cell.frontier_policy,
               **average_work(unit), **cache_callbacks(unit), raw_path=str(unit.relative_to(root)))
    row['selected_nodes_per_batch'] = row['logical_page_requests_per_query']/row['nonempty_beams_per_query']
    row['unique_pages_per_batch'] = row['prepared_pages_per_query']/row['nonempty_beams_per_query']
    row['coalesced_targets_per_query'] = row['logical_page_requests_per_query']-row['prepared_pages_per_query']
    row['latency_outside_prepare_ms'] = row['latency_mean_ms']-row['prepare_plus_wait_us']/1000
    return row


def measured_diagnostic(root, unit, cell):
    row = diagnostic_row(unit)
    proof = read(unit / 'guest-trace-validation.json')
    n, batch = row['queries'], proof['batches']
    require(batch > 0 and proof['selected_batches'] == batch, 'preparation batch count differs from guest frontier')
    row.update(search=condition(cell), extra_k=cell.k, frontier_policy=cell.frontier_policy,
               batches=batch, batches_per_query=batch/n, nand_reads_per_batch=row['nand_reads']/batch,
               nand_reads_per_batch_scope='aggregate ratio over the cold prefix, no per-batch NAND attribution',
               **average_work(unit), **cache_callbacks(unit), raw_path=str(unit.relative_to(root)))
    extra = dict(
        selected_nodes_per_batch=proof['selected_nodes']/batch, unique_pages_per_batch=proof['selected_unique_pages']/batch,
        partial_batch_fraction=proof['partial_batches']/batch, coalesced_targets_per_query=proof['coalesced_targets']/n,
        skipped_candidates_selected_in_later_beam=proof['skipped_candidates_selected_in_later_beam'],
        pages_reselected_across_beams=proof['pages_reselected_across_beams'],
    )
    return row, dict(row, **extra)


def collect(root, status, payload):
    timing, diagnostics, frontier, verification = defaultdict(list), {}, [], []
    for layout in LAYOUTS:
        planned = first_pass(layout)
        if layout in status['repeat_layouts']:
            planned += extra_passes(layout)
        for cell in planned:
            unit = locate(root, cell)
            require(unit is not None, f'awaiting valid result: {layout}/{cell.name}')
            proof = read(unit / 'equivalence.json')
            require(proof['status'] == 'PASS', 'unexpected verification receipt')
            if cell.helpers:
                require(read(unit / 'workers-joined.json')['status'] == 'PASS', 'helper exit was not verified')
            if cell.detailed:
                proof['guest_frontier'] = read(unit / 'guest-trace-validation.json')
            verification.append(dict(layout=layout, case=cell.name, group=cell.kind, raw_path=str(unit.relative_to(root)),
                                     proof=proof))
            key = layout, condition(cell)
            if cell.kind == 'timing':
                timing[key].append(measured_timing(root, unit, cell, payload[key]))
            if cell.kind == 'diagnostic':
                diagnostics[key], counts = measured_diagnostic(root, unit, cell)
                frontier.append(counts)
    require(len(diagnostics) == 12 and sum(map(len,timing.values())) == status['timing'], 'wrong completed cell counts')
    return timing, diagnostics, frontier, verification


def measurements(timing, diagnostic):
    def reduce(a, b):
        return 100*(1-b/a) if a else None

    def pair(kind, left, right, paired=False):
        aa, bb = timing[left], timing[right]
        if not paired:
            aa, bb = aa[:1], bb[:1]
        require(len(aa) == len(bb), 'paired comparisons have unequal repeat counts')
        a, b = (mean(r['recall_percent'] for r in m) for m in (aa, bb))
        da, db = diagnostic[left], diagnostic[right]
        result = dict(comparison=kind, baseline_layout=left[0], baseline_search=left[1],
                      candidate_layout=right[0], candidate_search=right[1],
                      timing_repeats=len(aa), timing_basis='matched repeat means' if paired else 'first repeat',
                      recall_difference_pp=b-a, baseline_diagnostic_overlap=da['mean_active'],
                      candidate_diagnostic_overlap=db['mean_active'],
                      diagnostic_overlap_reduction_pct=reduce(da['mean_active'], db['mean_active']),
                      baseline_diagnostic_nand_reads_per_batch=da['nand_reads_per_batch'],
                      candidate_diagnostic_nand_reads_per_batch=db['nand_reads_per_batch'],
                      diagnostic_queries=200)
        for field in REDUCTIONS:
            v, w = (mean(r[field] for r in group) for group in (aa, bb))
            result[field+'_baseline'] = v
            result[field+'_candidate'] = w
            result[field+'_reduction_pct'] = reduce(v,w)
        individual = [reduce(x['latency_mean_ms'], y['latency_mean_ms']) for x, y in zip(aa,bb,strict=True)]
        result['paired_latency_reduction_min_pct'] = min(individual)
        result['paired_latency_reduction_max_pct'] = max(individual)
        result['paired_latency_reduction_sample_sd_pct'] = stdev(individual) if len(individual)>1 else None
        return result

    return ([pair('dp_vs_node', (layout, NODE), (layout, DP), paired=True) for layout in LAYOUTS]
            + [pair('layout_vs_diskann', ('diskann', m), (layout, m)) for layout in LAYOUTS[1:] for m in METHODS]
            + [pair('policy_within_layout', (layout, base), (layout, other))
               for layout in LAYOUTS for base, other in
               (('beam', NODE), ('beam', DP), ('beam', 'original-s1'), ('original-s1', NODE), ('original-s1', DP))]
            + [pair('combined_h4', ('diskann','beam'), (layout, DP)) for layout in LAYOUTS[1:]])


def repeat_rows(timing):
    for (layout, method), values in timing.items():
        times = [row['latency_mean_ms'] for row in values]
        yield dict(layout=layout, search=method, repeats=len(times), H=4, W=4, L=300, K=10,
                   latency_mean_ms=mean(times), latency_min_ms=min(times), latency_max_ms=max(times),
                   latency_sample_sd_ms=stdev(times) if len(times)>1 else None,
                   nand_reads_mean_per_query=mean(r['nand_reads_per_query'] for r in values))


def figure(timing, diagnosis, path):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 3, figsize=(10.2, 3.1), layout='constrained')
    panels = ((timing, 'latency_mean_ms', 'Mean latency (ms/query)'),
              (timing, 'nand_reads_per_query', 'NAND reads/query'),
              (diagnosis, 'mean_active', 'Active NAND concurrency\n(cold first 200 queries)'))
    for ax, (data, metric, label) in zip(axes, panels, strict=True):
        for index, (m, color) in enumerate(zip(METHODS, ('#325976', '#ae6d30', '#37917e', '#7567aa'), strict=True)):
            values = []
            for layout in LAYOUTS:
                group = data[layout, m]
                values.append(group[0][metric] if isinstance(group, list) else group[metric])
            ax.bar([j+(index-1.5)*.19 for j in range(3)], values, width=.175, color=color, label=LABEL[m])
        ax.set_xticks(range(3), [LAYOUT_LABEL[layout] for layout in LAYOUTS])
        ax.set_ylabel(label)
        ax.spines[['top', 'right']].set_visible(False)
        ax.set_axisbelow(True)
        ax.grid(axis='y', alpha=.2)
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, ncols=4, loc='outside upper center', frameon=False)
    fig.savefig(path, metadata={'Title': 'IV-H Selective distinct-page frontier comparison'})
    plt.close(fig)


def paper_paragraphs(pairs):
    lines = [
        r'BIGANN360M에서 $W=4$, $L=300$, $H=4$를 고정하고 기존 Selective와 distinct-page 변형인 Selective-DP를 비교하였다. '
        r'Selective-DP는 PQ 거리순 후보에서 반복당 서로 다른 페이지에 속한 노드를 최대 $W$개 선택한다. '
        r'같은 페이지의 후순위 후보는 이후 반복에서 선택될 수 있다. 두 방식 모두 $k=15$를 사용하며, '
        'Deferred가 추가 삽입한 노드는 이후 정규 target으로 선정될 때 원본 벡터와 이웃을 읽는다.',
        '',
    ]
    for row in pairs:
        name = LAYOUT_LABEL[row['candidate_layout']]
        lines.append(f'{name}에서 기존 Selective 대비 Selective-DP의 지연 감소율은 '
                     f'{row["latency_mean_ms_reduction_pct"]:+.2f}\\%, 쿼리당 NAND 읽기 감소율은 '
                     f'{row["nand_reads_per_query_reduction_pct"]:+.2f}\\%, '
                     f'Recall@10 변화는 {row["recall_difference_pp"]:+.3f} percentage points였다. '
                     f'별도 콜드 200개 쿼리에서 활성 NAND 동시성은 {row["baseline_diagnostic_overlap"]:.3f}에서 '
                     f'{row["candidate_diagnostic_overlap"]:.3f}으로 변했다.')
    lines.append('지연과 정확도는 동일한 검색 깊이에서 비교하였다. Graph Payload는 H0에서 계측하고 검색 결과와 작업량을 H4와 대조하였다.')
    return '\n'.join(lines)+'\n'


def markdown(timing, diagnostic, pairs, status):
    lines = [
        '# IV-H Selective-DP', '',
        'BIGANN360M의 DiskANN, Starling BNF, MARGO에서 Beam, Original σ=1, Selective node 및 Selective-DP를 '
        '비교했습니다. W=4, L=300, K=10, T=1, H=4, Next-N=0을 고정했습니다. '
        '레이아웃마다 그래프와 PQ를 유지했고 각 구간의 GO 전에 장치 캐시·EPT와 NAND 카운터를 초기화했습니다.', '',
        'Selective-DP는 현재 빔에서 같은 페이지의 후순위 후보를 건너뛰고 다른 페이지의 후보를 선택합니다. '
        '건너뛴 후보의 확장 여부는 그대로 두므로 다음 빔에서도 선택될 수 있습니다. '
        'Deferred의 페이지 후보 삽입과 이후 target 확장 규칙은 기존과 같습니다.', '',
        '## 첫 10,000쿼리 본 측정', '',
        '| 레이아웃 | 검색 | 지연 (ms/query) | NAND reads/query | Recall@10 (%) | H0 Graph Payload (KiB/query) | 활성 NAND 동시성 |',
        '|---|---|---:|---:|---:|---:|---:|',
    ]
    for layout in LAYOUTS:
        for m in METHODS:
            a, b = timing[layout,m][0], diagnostic[layout,m]
            lines.append(f'| {LAYOUT_LABEL[layout]} | {LABEL[m]} | {a["latency_mean_ms"]:.3f} | '
                         f'{a["nand_reads_per_query"]:.3f} | {a["recall_percent"]:.3f} | '
                         f'{a["graph_payload_kib_per_query"]:.3f} | {b["mean_active"]:.3f} |')
    lines.extend(['', '## Selective-DP와 기존 Selective 비교', '',
                  '| 레이아웃 | 본 측정 반복/방식 | 지연 감소율 | NAND 읽기 감소율 | Graph Payload 감소율 | Recall 차이 (%p) | 콜드 NAND reads/batch |',
                  '|---|---:|---:|---:|---:|---:|---:|'])
    for row in pairs:
        if row['comparison'] != 'dp_vs_node':
            continue
        lines.append(f'| {LAYOUT_LABEL[row["candidate_layout"]]} | {row["timing_repeats"]} | '
                     f'{row["latency_mean_ms_reduction_pct"]:+.2f}% | {row["nand_reads_per_query_reduction_pct"]:+.2f}% | '
                     f'{row["graph_payload_kib_per_query_reduction_pct"]:+.2f}% | {row["recall_difference_pp"]:+.3f} | '
                     f'{row["baseline_diagnostic_nand_reads_per_batch"]:.3f} → {row["candidate_diagnostic_nand_reads_per_batch"]:.3f} |')
    lines.extend(['', '동일 레이아웃의 node·DP 지연은 같은 횟수의 반복 평균으로, 레이아웃과 다른 방식의 비교는 '
                   '모든 조건에 공통으로 존재하는 첫 반복으로 계산했습니다. '
                   '1차 지연 차이 절댓값이 2% 미만인 레이아웃에서 node·DP 각 2회를 추가하고 순서를 교차했습니다.', '',
                   '## 검증과 해석', '',
                   '- 기존 정책의 Top-K, 거리, 검색 작업량과 표본 확장 순서를 이전 H4 원본과 대조했습니다. '
                   'Selective-DP는 새 H0 계측과 H4 본 측정에서 10,000쿼리의 Top-K·거리와 쿼리별 검색 작업량을 대조했습니다.',
                   '- Graph Payload는 검색의 고유 캐시라인 집합을 H0에서 계측한 값입니다. '
                   '페이지를 준비하는 helper의 touch와 CXL 전송량은 이 지표의 측정 범위 밖입니다.',
                   '- 준비 배치별 선택 노드와 고유 페이지는 게스트 trace에서 셌습니다. NAND reads/batch는 '
                   '동일한 콜드 200쿼리 구간의 장치 읽기 수를 준비 배치 수로 나눈 집계값입니다. '
                   '버퍼 히트·미스는 장치 콜백의 카운터이며 게스트 전체 접근량은 EPT에 따라서도 달라집니다.',
                   '- 장치 trace는 full PPA와 동일 LUN 직렬화, 발행·완료 및 NAND 카운터 일치를 검증했습니다. '
                   '게스트와 장치의 시계는 별도로 분석했습니다. Recall 차이는 고정 L에서 관측한 값입니다.',
                   '- 원본 보존 위치와 해시는 raw manifest에 있습니다. 서버에서는 이 manifest와 같은 이름의 디렉터리에서 '
                   '원본을 확인할 수 있습니다. 해당 디렉터리의 work/run.sh가 검증된 VM, 바이너리 및 기존 원본을 인자로 넘깁니다.',
                   '', '[전체 본 측정](timing-summary.csv) · [반복 집계](repeat-summary.csv) · [조건별 비교](comparisons.csv) · '
                   '[NAND 진단](nand-overlap-summary.csv) · [frontier 진단](frontier-summary.csv)', '',
                   '[Graph Payload 출처](graph-payload-reference.csv) · [검증](verification.json) · '
                   '[실행 출처](provenance.json) · [원본 manifest](raw-manifest.json) · [그림](figures/latency-nand-overlap.pdf)'])
    return '\n'.join(lines)+'\n'


def report(root, output):
    status = read(root / 'status.json')
    require(status['status'] == 'MEASURED', 'distinct-page measurements have not completed')
    output.mkdir(parents=True, exist_ok=True)
    (output / 'figures').mkdir(exist_ok=True)
    payload = collect_payload(root)
    timing, diagnosis, frontier, verification = collect(root, status, payload)
    pairs = measurements(timing, diagnosis)
    tables = {
        'timing-summary.csv': [r for group in timing.values() for r in group],
        'comparisons.csv': pairs, 'repeat-summary.csv': list(repeat_rows(timing)),
        'graph-payload-reference.csv': list(payload.values()),
        'nand-overlap-summary.csv': list(diagnosis.values()), 'frontier-summary.csv': frontier,
    }
    for name, records in tables.items():
        table(output / name, records, lineterminator='\n')
    (output / 'README.md').write_text(markdown(timing, diagnosis, pairs, status))
    (output / 'paper-paragraphs.tex').write_text(paper_paragraphs(
        [r for r in pairs if r['comparison'] == 'dp_vs_node']))
    figure(timing, diagnosis, output / 'figures/latency-nand-overlap.pdf')
    save(output / 'verification.json', dict(status='PASS', runs=verification, counts=status))
    save(output / 'provenance.json', read(root / 'provenance.json'))
    raw = [root / p for p in ('work/run.sh', 'environment-raw.json', 'provenance.json', 'status.json')]
    raw += sorted(p for group in ('runs', 'inputs', 'logs') for p in (root / group).rglob('*')
                  if p.is_file() and p.name not in ('report.log','publish.log'))
    save(output / 'raw-manifest.json', {'directory': root.name, 'storage': 'experiment server',
        'files': [{'path': str(p.relative_to(root)), 'bytes': p.stat().st_size, 'sha256': sha(p)} for p in raw]})
    files = sorted(p for p in output.rglob('*') if p.is_file() and p.name != 'checksums.sha256')
    (output / 'checksums.sha256').write_text(''.join(f'{sha(p)}  {p.relative_to(output)}\n' for p in files))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--raw', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report(args.raw.resolve(), args.output.resolve())


if __name__ == '__main__':
    main()
