#!/usr/bin/env python3
"""Make a provenance-checked 15-cell graph-accounting table and IV-H comparisons."""
import argparse
from pathlib import Path

from analyze_selective import DEFERRED_FIELDS
from report_iv_h import LAYOUT_LABEL, table
from run_iv_h import read, require, save, sha
from run_iv_h_sigma1_k15 import CMMH_CSV, DISKANN_CSV, LAYOUTS, REPO, SSD_CSV, cases

ORDER = ('beam', 'original-s03', 'original-s1', 'deferred-k1', 'deferred-k15')
LABEL = {
    'beam': 'Beam', 'original-s03': 'Original σ=0.3', 'original-s1': 'Original σ=1',
    'deferred-k1': 'Deferred k=1', 'deferred-k15': 'Deferred k=15',
}


def historical_row(summary):
    k = summary['extra_k']
    return dict(
        backend='cmmh', layout=summary['layout'], case_id=summary['case_id'],
        search_mode=summary['search_mode'], sigma=float(summary['sigma']) if summary['search_mode'] == 'page' else None,
        extra_k=int(k) if k != '' and summary['search_mode'] == 'deferred' else None,
        W=4, L=300, K=10, T=1, H=0, queries=int(summary['queries']), repeat=1, graph_accounting=True,
        recall_percent=float(summary['recall_percent']), nand_reads_per_query=float(summary['nand_reads_per_query']),
        nand_reads_total=round(float(summary['nand_reads_per_query'])*int(summary['queries'])),
        graph_payload_kib_per_query=float(summary['graph_payload_kib_per_query']),
        logical_page_requests_per_query=float(summary['logical_page_requests_per_query']),
        pq_distance_count=float(summary['pq_distance_count']), exact_distance_count=float(summary['exact_distance_count']),
        **{key: float(summary[key]) if summary.get(key) not in ('', None) else None for key in DEFERRED_FIELDS},
        latency_ms_diagnostic=float(summary['latency_ms_diagnostic']), source=summary['source'],
        source_commit=summary['source_commit'], source_revision=summary['source_revision'],
        source_path=summary['source_path'], verification_status='PASS',
    )


def current_row(summary, unit, root, revision):
    return dict(
        backend='cmmh', layout=summary['layout'], case_id=summary['case_id'],
        search_mode=summary['algorithm'], sigma=1 if summary['algorithm'] == 'page' else None,
        extra_k=summary['k'] if summary['algorithm'] == 'deferred' else None,
        W=4, L=300, K=10, T=1, H=0, queries=summary['queries'], repeat=summary['repeat'], graph_accounting=True,
        recall_percent=summary['recall_percent'], nand_reads_per_query=summary['nand_reads_per_query'],
        nand_reads_total=summary['demand_nand_reads'], graph_payload_kib_per_query=summary['graph_payload_kib_per_query'],
        logical_page_requests_per_query=summary['logical_page_requests_per_query'],
        pq_distance_count=summary['avg_pq_distances'], exact_distance_count=summary['avg_exact_distances'],
        **{key: summary[key] for key in DEFERRED_FIELDS},
        latency_ms_diagnostic=summary['latency_mean_ms'], source='iv-h-sigma1-k15',
        source_commit=revision, source_revision=summary['source_revision'],
        source_path=str(unit.relative_to(root)), verification_status='PASS',
    )


def pairs(index):
    result = []

    def compare(kind, left, right):
        a, b = index[left], index[right]
        row = dict(comparison=kind, baseline_layout=a['layout'], baseline_case=a['case_id'],
                   candidate_layout=b['layout'], candidate_case=b['case_id'],
                   recall_difference_pp=b['recall_percent']-a['recall_percent'])
        for key in ('nand_reads_per_query','graph_payload_kib_per_query','logical_page_requests_per_query'):
            v, w = a[key], b[key]
            row.update({f'baseline_{key}': v, f'candidate_{key}': w, f'{key}_reduction_percent': (1-w/v)*100})
        result.append(row)

    for layout in LAYOUTS:
        for ident in ORDER:
            compare('layout_vs_diskann', ('diskann', ident), (layout, ident))
    for layout in LAYOUT_LABEL:
        compare('sigma1_vs_k15', (layout, 'original-s1'), (layout, 'deferred-k15'))
        compare('k1_vs_k15', (layout, 'deferred-k1'), (layout, 'deferred-k15'))
        compare('sigma03_vs_sigma1', (layout, 'original-s03'), (layout, 'original-s1'))
    return result


def make_readme(path, new, comparison):
    content = [
        '# IV-H Original σ=1과 Deferred k=15', '',
        'BIGANN360M의 Starling BNF와 MARGO 레이아웃에서 Original Page Search(σ=1)와 '
        'Selective Page Search의 Deferred 구현(k=15)을 비교했습니다. W=4, L=300, K=10, T=1, '
        'H=0, Next-N=0으로 조건별 10,000쿼리를 한 번 측정했습니다.', '',
        'Cylon+는 8채널 × 8 LUN, 40µs NAND 읽기와 4,915 MiB 16-way FIFO 캐시를 사용했습니다. '
        '그래프와 PQ는 레이아웃마다 한 번 적재했고 각 구간 전에 장치 캐시·EPT와 NAND 카운터를 '
        '초기화했습니다. Graph Payload 계측을 켰으며 본 측정의 상세 trace는 껐습니다.', '',
        '| 레이아웃 | 검색 | Recall@10 (%) | NAND reads/query | Graph Payload (KiB/query) | 논리 페이지 요청/query |',
        '|---|---|---:|---:|---:|---:|',
    ]
    for r in new:
        content.append(f'| {LAYOUT_LABEL[r["layout"]]} | {LABEL[r["case_id"]]} | {r["recall_percent"]:.3f} | '
                       f'{r["nand_reads_per_query"]:.4f} | {r["graph_payload_kib_per_query"]:.4f} | '
                       f'{r["logical_page_requests_per_query"]:.4f} |')
    content.extend(['', '## 비교', ''])
    for layout in LAYOUTS:
        layout_label = LAYOUT_LABEL[layout]
        layout_rows = {r['candidate_case']: r for r in comparison
                       if r['comparison'] == 'layout_vs_diskann' and r['candidate_layout'] == layout}
        base = layout_rows['original-s1']
        k15 = layout_rows['deferred-k15']
        pair, budget = [next(r for r in comparison if r['comparison'] == key and r['candidate_layout'] == layout)
                        for key in ('sigma1_vs_k15', 'k1_vs_k15')]
        content.extend([
            f'- {layout_label}의 DiskANN 대비 NAND 읽기 감소율은 Original σ=1에서 '
            f'{base["nand_reads_per_query_reduction_percent"]:.2f}%, Deferred k=15에서 '
            f'{k15["nand_reads_per_query_reduction_percent"]:.2f}%였습니다.',
            f'- {layout_label}에서 Original σ=1을 기준으로 Deferred k=15의 Graph Payload 감소율은 '
            f'{pair["graph_payload_kib_per_query_reduction_percent"]:.2f}%, NAND 읽기 감소율은 '
            f'{pair["nand_reads_per_query_reduction_percent"]:+.2f}%, '
            f'Recall 차이는 {pair["recall_difference_pp"]:+.3f}%p였습니다.',
            f'- {layout_label}에서 Deferred k=1을 기준으로 k=15의 NAND 읽기 감소율은 '
            f'{budget["nand_reads_per_query_reduction_percent"]:+.2f}%, '
            f'Recall 차이는 {budget["recall_difference_pp"]:+.3f}%p였습니다.',
        ])
    content.extend([
        '', '## 검증과 해석 범위', '',
        '신규 4조건의 처음 32쿼리와 전체 10,000쿼리를 기존 물리 SSD 원본과 대조했습니다. '
        'Top-K ID와 거리 파일은 바이트 단위로 일치했고, 쿼리별 PQ·exact 계산과 Graph Payload의 '
        '계측 카운터도 일치했습니다. Deferred trace에서 첫 페이지당 삽입 시도는 최대 15회였고 '
        '삽입 후보의 벡터 읽기는 후속 정규 확장 시에만 발생했습니다.', '',
        '기존 CMM-H 11조건과 신규 4조건은 입력 해시와 Cylon 장치 설정을 대조했습니다. '
        '비교는 고정 L에서 수행했습니다. NAND 읽기는 CMM-H 장치 카운터이며, '
        'Graph Payload는 고유 그래프 캐시라인으로 계산했습니다. 지연 열은 계측을 포함한 진단값입니다.', '',
        '- [신규 4조건 CSV](results.csv) · [통합 15조건 CSV](combined-results.csv) · [조건별 비교](comparisons.csv)',
        '- [입력 및 실행 출처](provenance.json) · [검증](verification.json) · [서버에 보존한 원본](raw-manifest.json)',
    ])
    path.write_text('\n'.join(content) + '\n')


def report(root, out, revision):
    status = read(root / 'status.json')
    require(status['status'] in ('MEASURED', 'PUBLISHED'), 'measurements are incomplete')
    out.mkdir(parents=True, exist_ok=True)
    new = []
    verified = []
    for layout in LAYOUTS:
        for cell in cases(layout):
            found = list((root / 'runs' / layout).glob(f'attempt-*/{cell.name}/summary.json'))
            require(len(found) == 1, f'missing or duplicated cell: {layout} {cell.name}')
            unit = found[0].parent
            summary = read(found[0])
            evidence = read(unit / 'ssd-equivalence.json')
            require(summary['verified'] and evidence['status'] == 'PASS', f'unverified cell {found[0]}')
            verified.append(dict(layout=layout, kind=cell.kind, case_id=summary['case_id'],
                                 **{key: value for key, value in evidence.items() if key != 'graph_summary'}))
            if cell.kind == 'performance':
                new.append(current_row(summary, unit, root, revision))
    combined = [historical_row(r) for r in read(root / 'historical.json')] + new
    index = {(r['layout'], r['case_id']): r for r in combined}
    require(len(new) == 4 and len(index) == len(combined) == 15, 'expected 4 new and 15 total conditions')
    sorted_all = [index[layout, mode] for layout in LAYOUT_LABEL for mode in ORDER]
    comparisons = pairs(index)
    table(out / 'results.csv', new)
    table(out / 'combined-results.csv', sorted_all)
    table(out / 'comparisons.csv', comparisons)
    make_readme(out / 'README.md', new, comparisons)
    save(out / 'verification.json', dict(status='PASS', smoke_runs=4, new_full_runs=4,
                                        historical_runs=11, runs=verified))
    provenance = read(root / 'provenance.json')
    provenance.update(source_csv_sha256={p: sha(REPO / p) for p in (CMMH_CSV, SSD_CSV, DISKANN_CSV)},
                      controller_commit=revision, historical_metrics_scope='graph-accounted CMM-H')
    save(out / 'provenance.json', provenance)
    raw = sorted(path for path in (root / 'runs').rglob('*') if path.is_file())
    save(out / 'raw-manifest.json', {
        'storage': 'experiment server', 'directory': root.name,
        'files': [{'path': str(p.relative_to(root)), 'bytes': p.stat().st_size, 'sha256': sha(p)} for p in raw],
    })
    files = sorted(p for p in out.iterdir() if p.is_file() and p.name != 'checksums.sha256')
    (out / 'checksums.sha256').write_text(''.join(f'{sha(p)}  {p.name}\n' for p in files))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--raw', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--revision', required=True)
    args = parser.parse_args()
    report(args.raw.resolve(), args.output.resolve(), args.revision)


if __name__ == '__main__':
    main()
