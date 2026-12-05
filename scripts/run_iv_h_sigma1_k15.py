#!/usr/bin/env python3
"""Measure four graph-accounted CMM-H cells using the existing IV-A session protocol."""
import argparse
from collections import Counter
import json
from pathlib import Path
import platform
import sys
import tarfile
from tempfile import TemporaryDirectory
import time

from analyze_selective import DEFERRED_FIELDS, graph_summary
from run_iv_h import (
    Cell, QEMU_SHA, WORK_FIELDS, check_inputs, read, require, rows, run_cohort, save, sha, topk,
)

REPO = Path(__file__).resolve().parents[1]
OLD = 'artifacts/iv-a-deferred-2026-12-04'
ORIGINAL = 'artifacts/iv-a-cmmh-diskann-original-w4-sigma1-2026-12-04'
DISKANN = 'artifacts/iv-a-cmmh-diskann-deferred-k8-k15-2026-12-04'
FIRST = 'artifacts/iv-h-combined-2026-12-05/first-pass'
CMMH_CSV = OLD + '/cmmh/results.csv'
SSD_CSV = OLD + '/ssd/results.csv'
DISKANN_CSV = DISKANN + '/iv-a-diskann-w4-l300-combined.csv'
HISTORY_COMMIT = '4717368a68ba0db712f9c96eddeb6201146fe65b'
DISKANN_COMMIT = '344da5fc6b2270733aec0e4acfc66935ab9342ae'
FIRST_COMMIT = 'af19743ee8f664e55ed3a31a3fa07e0e638a3bc2'
LAYOUTS = ('starling', 'margo')


def case(cell):
    return 'original-s1' if cell.algorithm == 'page' else 'deferred-k15'


def cases(layout):
    order = [('page', 0), ('deferred', 15)]
    if layout == 'margo':
        order.reverse()
    return [
        Cell(layout, kind, alg, k, 0, 1, queries, detailed=kind == 'smoke', graph=True)
        for kind, queries in (('smoke', 32), ('performance', 10000)) for alg, k in order
    ]


def verify_inputs(output):
    check_inputs(output)
    manifest = read(output / 'inputs/input_manifest.json')['files']
    prior = read(REPO / OLD / 'ssd/provenance.json')['input_files']
    first = read(REPO / FIRST / 'provenance.json')['inputs']
    by_path = {r['path'].removeprefix('<LAYOUT_DATA>/'): r for r in prior.values()
               if r['path'].startswith('<LAYOUT_DATA>/')}
    for name, info in manifest.items():
        require(first[name]['sha256'] == info['sha256'] and first[name]['bytes'] == info['bytes'],
                f'IV-H first-pass input differs: {name}')
        historical_name = name if name in by_path else 'diskann/' + Path(name).name
        require(by_path[historical_name]['sha256'] == info['sha256']
                and by_path[historical_name]['bytes'] == info['bytes'], f'IV-A input differs: {name}')
    return {name: {'sha256': info['sha256'], 'bytes': info['bytes']} for name, info in manifest.items()}


def verify_setup(record, expected, device):
    require(record['configuration_verified'] and record['actual'] == expected
            and all(device.get(k) == v for k, v in record['raw'].items()),
            'historical device settings differ from the active VM')


def extract_history(args, expected, device):
    base = [r for r in rows(REPO / CMMH_CSV) if (r['W'], r['L']) == ('4', '300')]
    assert len(base) == 9
    historical = []
    for item in base:
        raw = args.history / item['result_directory']
        verify_setup(read(raw / 'device-configuration.json'), expected, device)
        additional = read(raw / 'additional-device-properties.json')
        require(all(device.get(k) == v for k, v in additional.items()), 'historical Cylon geometry differs')
        historical.append(dict(item, source='iv-a-cmmh-18', source_path=CMMH_CSV, source_commit=HISTORY_COMMIT,
                               source_revision=read(raw / 'run_metadata.json')['source_revision']))
    diskann = [r for r in rows(REPO / DISKANN_CSV) if r['case_id'] in ('original-s1', 'deferred-k15')]
    assert len(diskann) == 2
    for item in diskann:
        if item['case_id'] == 'original-s1':
            with tarfile.open(REPO / ORIGINAL / 'raw-results.tar.gz') as archive:
                record = json.load(archive.extractfile('L300/device-configuration.json'))
                verify_setup(record, expected, device)
        else:
            raw = args.k15_history / 'attempt-01/runs/performance-W4-L300-deferred-k15-r1-none'
            verify_setup(read(raw / 'device-configuration.json'), expected, device)
        historical.append(dict(item, source='iv-a-diskann-combined', source_path=DISKANN_CSV,
                               source_commit=DISKANN_COMMIT))
    require(len({(r['layout'], r['case_id']) for r in historical}) == 11, 'invalid historical condition set')
    return historical


class SsdEquivalence:
    def __init__(self, root):
        self.root = root
        self.cases = {(r['layout'], r['case_id']): r for r in rows(REPO / SSD_CSV)
                      if (r['W'], r['L']) == ('4', '300')}

    def __call__(self, unit, cell, summary):
        ident = case(cell)
        ref = self.cases[cell.layout, ident]
        raw = self.root / ref['result_directory']
        prefix = raw / ('run_' + ident + '_300_')
        suffix = {'ids.bin': 'idx_uint32.bin', 'distances.bin': 'dists_float.bin'}
        checks = {}
        for name, old in suffix.items():
            path = Path(str(prefix) + old)
            n, blob = topk(unit / name)
            original_n, original = topk(path)
            require(original_n == 10000 and n == cell.queries and blob == original[:n * 40],
                    f'{ident} {name} differs from SSD {cell.queries}-query prefix')
            checks[old] = sha(path)

        new_work = rows(unit / 'queries.csv')
        old_work = rows(Path(str(prefix) + 'queries.csv'))[:cell.queries]
        required = ('query_id', *WORK_FIELDS)
        for a, b in zip(new_work, old_work, strict=True):
            require(all(a[k] == b[k] for k in required),
                    f'{ident} work differs from SSD at query {a["query_id"]}: '
                    + ', '.join(key for key in required if a[key] != b[key]))

        new_graph = rows(unit / 'graph_access.csv')
        old_graph = rows(Path(str(prefix) + 'graph_access.csv'))[:cell.queries]
        for a, b in zip(new_graph, old_graph, strict=True):
            keys = a.keys() - {'ssd_read_payload_bytes'}
            require(all(a[k] == b[k] for k in keys),
                    f'{ident} graph accounting differs from SSD at query {a["query_id"]}')
        with TemporaryDirectory(dir=unit) as directory:
            stem = Path(directory) / 'run'
            for name in ('metadata.json', 'queries.csv', 'graph_access.csv', 'graph_ranges.csv', 'trace.csv'):
                path = unit / name
                if path.exists():
                    Path(f'{stem}_{name}').symlink_to(path.resolve())
            accounted = graph_summary(stem)

        if cell.detailed and cell.algorithm == 'deferred':
            attempts = Counter((r['query_id'], r['page_id']) for r in rows(unit / 'trace.csv')
                               if r['event'] in ('deferred_candidate_insert', 'deferred_candidate_reject'))
            require(attempts and max(attempts.values()) <= 15, 'Deferred exceeds 15 insertion attempts per query per page')
        if cell.detailed and cell.algorithm == 'page':
            require(any(int(r['remaining_node_count']) > 0 for r in new_work)
                    and any(int(r['extra_expand_count']) > 0 for r in new_work),
                    'Original sigma=1 did not evaluate and expand additional page records')
        graph = accounted['mean']
        summary.update(case_id=ident, graph_payload_kib_per_query=graph['unique_line_payload_bytes'] / 1024,
                       rounds=graph['round_count_all'],
                       **{key: graph.get(key, 0) for key in DEFERRED_FIELDS})
        save(unit / 'ssd-equivalence.json', dict(
            status='PASS', queries=cell.queries, ids_and_distances_byte_identical=True,
            per_query_search_work_identical=True, graph_accounting_identical=True,
            traced_graph_queries=accounted['trace_queries'], reference_path=ref['result_directory'],
            reference_checksums=checks, graph_summary=accounted,
        ))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('runtime', 'output', 'binary', 'ivb-scripts', 'history', 'k15-history', 'ssd'):
        parser.add_argument('--' + key, required=True, type=Path)
    parser.add_argument('--revision', required=True)
    a = parser.parse_args()
    a.output = a.output.resolve()
    sys.path.insert(0, str(a.output / 'work'))
    from alerts import notify

    sys.path.insert(0, str(a.ivb_scripts.resolve()))
    from guest import Stream
    from run_overlap import EXPECTED, Host

    active = None
    status = a.output / 'status.json'
    binary = sha(a.binary)
    try:
        inputs = verify_inputs(a.output)
        active = Host(a.runtime, a.output)
        env = active.environment([0])
        require(env['qemu_sha256'] == QEMU_SHA, 'unexpected Cylon+ device binary')
        historical = extract_history(a, EXPECTED, env['device'])
        save(a.output / 'historical.json', historical)
        save(a.output / 'provenance.json', {
            'repository_main_at_start': FIRST_COMMIT, 'page_search_binary_revision': a.revision,
            'page_search_binary_sha256': binary, 'cylon_binary_sha256': env['qemu_sha256'],
            'environment': {key: env[key] for key in ('host_kernel', 'guest_kernel', 'device', 'memory', 'guest_to_host_cpu')},
            'host_cpu': next((row.partition(':')[2].strip() for row in Path('/proc/cpuinfo').read_text().splitlines()
                              if row.startswith('model name')), platform.machine()),
            'input_hashes': inputs, 'historical_device_configuration': EXPECTED,
            'historical_input_reference': OLD + '/ssd/provenance.json',
            'first_pass_input_reference': FIRST + '/provenance.json',
            'order': [[dict(c.describe(), case_id=case(c)) for c in cases(layout)] for layout in LAYOUTS],
            'controller_sha256': sha(Path(__file__)),
        })
        verify = SsdEquivalence(a.ssd)
        for layout in LAYOUTS:
            group = a.output / 'runs' / layout
            group.mkdir(parents=True, exist_ok=True)
            save(status, dict(status='RUNNING', layout=layout, binary_sha256=binary))
            for retry in range(2):
                left = [c for c in cases(layout) if not list(group.glob(f'attempt-*/{c.name}/summary.json'))]
                if not left:
                    break
                attempt = group / f'attempt-{len(list(group.glob("attempt-*"))) + 1:02d}'
                attempt.mkdir()
                try:
                    check_inputs(a.output)
                    previous = active.stats(attempt, 'transition_drain')
                    require(previous['pending']['pending'] == 0, 'guest/device still has pending fills from a previous job')
                    run_cohort(active, Stream, a, layout, left, a.revision, attempt,
                               iv_a_graph_session=True, validate_cell=verify)
                except (OSError, RuntimeError, ValueError) as exc:
                    save(attempt / 'error.json', dict(error=repr(exc)))
                    notify(f'ivh-sigma1-k15-{layout}-retry', f'[IV-H σ=1·k=15] {layout} 측정에서 오류가 발생했습니다. 로그를 보존하고 복구를 진행합니다.\n{exc}')
                    if retry:
                        raise
                    active.validate()
                    time.sleep(3)
        save(status, dict(status='MEASURED', binary_sha256=binary))
    except BaseException as exc:
        save(status, dict(status='INTERRUPTED' if isinstance(exc, KeyboardInterrupt) else 'INCOMPLETE',
                          error=repr(exc)))
        notify(f'ivh-sigma1-k15-stop-{time.time_ns()}',
               f'[IV-H σ=1·k=15] 측정이 중단됐습니다. 완료한 측정 원본과 오류 로그를 보존했습니다.\n{exc}')
        raise
    finally:
        if active is not None:
            active.close()


if __name__ == '__main__':
    main()
