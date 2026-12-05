#!/usr/bin/env python3
"""Run the IV-H smoke, timing and NAND diagnostic cohorts on an attested Cylon+ VM."""
import argparse
from collections import defaultdict
import csv
from dataclasses import asdict, dataclass
import hashlib
from itertools import groupby
import json
import math
from pathlib import Path
import queue
import shlex
import statistics
import struct
import sys
import time

from analyze_nand_overlap import analyze


LAYOUTS = ('diskann', 'starling', 'margo')
HISTORICAL = {'beam': 'beam', 'deferred': 'deferred-k1'}
HERE = Path(__file__).resolve().parent
ALGORITHM_EVENTS = {
    'frontier_select', 'seed_expand', 'beam_candidate_insert',
    'deferred_candidate_insert', 'deferred_candidate_reject', 'deferred_candidate_expand',
}
WORK_FIELDS = (
    'logical_page_requests', 'beam_count', 'exact_distance_count', 'centroid_distance_count',
    'pq_distance_count', 'seed_expand_count', 'extra_expand_count', 'cached_expand_count',
    'n_ios', 'n_cmps', 'n_hops', 'n_cache_hits', 'remaining_node_count', 'recall_percent',
)
QEMU_SHA = '833a9779824369e5fb8da4f18c317e2ea9295d25098c24eef76409b080b63163'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def save(path, value):
    temporary = path.with_name('.' + path.name + '.tmp')
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')
    temporary.replace(path)


def read(path):
    return json.loads(path.read_text())


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def rows(path):
    with path.open(newline='') as stream:
        return list(csv.DictReader(stream))


@dataclass(frozen=True)
class Cell:
    layout: str
    kind: str
    algorithm: str
    k: int
    helpers: int
    repeat: int
    queries: int
    detailed: bool = False
    graph: bool = False
    device_trace: bool = False
    frontier_policy: str = 'node'
    frontier_columns: bool = False
    width: int = 4

    @property
    def mode(self):
        return 'parallel-load' if self.helpers else 'late-load'

    @property
    def name(self):
        suffix = '-graph' if self.graph else ''
        if self.frontier_policy == 'distinct-page':
            suffix += '-dp'
        return f'{self.kind}-{self.algorithm}-k{self.k}-h{self.helpers}-r{self.repeat}{suffix}'

    def line(self):
        line = (f'{self.name} {self.mode} {self.width} 300 {self.queries} 0 {self.queries if self.detailed else 0}'
                f' {self.algorithm} {self.k} 1 {"graph" if self.graph else "timing"}')
        if self.frontier_columns or self.frontier_policy != 'node':
            line += f' {self.frontier_policy}'
        return line

    def describe(self):
        return dict(asdict(self), cell_id=self.name, W=self.width, K=10, L=300, T=1, H=self.helpers,
                    page_mode=self.mode, graph_access_stats=self.graph, timing_only=not self.graph,
                    trace_count=self.queries if self.detailed else 0)


def cohort(layout, kind):
    pairs = [('beam', 0, 0), ('beam', 0, 4), ('deferred', 1, 4), ('deferred', 1, 0)]
    if kind == 'smoke':
        return [Cell(layout, kind, alg, k, 0, 1, 32, detailed=True, graph=True)
                for alg, k in [('beam', 0), ('deferred', 1)]] + [
                    Cell(layout, kind, alg, k, h, 1, 32, detailed=True, device_trace=(alg, k, h) in pairs)
                    for alg, k, h in pairs + [('deferred', 0, 0), ('deferred', 0, 4)]]
    offset = LAYOUTS.index(layout)
    result = []
    for rep in range(1, 4 if kind == 'timing' else 2):
        rotation = (offset + rep - 1) % len(pairs)
        order = pairs[rotation:] + pairs[:rotation]
        if rep == 2:
            order.reverse()
        for alg, k, h in order:
            result.append(Cell(layout, kind, alg, k, h, rep, 10000 if kind == 'timing' else 200,
                               device_trace=kind == 'diagnostic'))
    return result


class Gates:
    markers = {'SESSION_NEXT', 'CMMH_READY', 'SEARCH_MEASURED', 'SESSION_SAVED'}

    def __init__(self, stream):
        self.stream = stream
        self.backing = None
        self.pq = None

    def wait(self, expected, timeout, **fields):
        deadline = time.monotonic() + timeout
        while True:
            try:
                line = self.stream.queue.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty as exc:
                raise TimeoutError(f'guest did not reach {expected}') from exc
            if line is None:
                raise RuntimeError(f'guest exited while awaiting {expected}: {self.stream.reader_error}')
            tag = line.split(maxsplit=1)[0] if line.strip() else ''
            if tag == 'CMMH_BACKING':
                self.backing = dict(part.split('=', 1) for part in shlex.split(line)[1:])
            if tag == 'SESSION_PQ':
                self.pq = line
            if tag in self.markers:
                actual = dict(part.split('=', 1) for part in line.split()[1:])
                require(tag == expected and all(actual.get(k) == str(v) for k, v in fields.items()),
                        f'expected {expected} {fields}, received {line}')
                return actual


def counter(raw, cold=False):
    path, pf, pending = (raw[key] for key in ('path', 'prefetch', 'pending'))
    mapped = path['mapped_nand_reads']
    require(mapped == raw['total_nand_reads'], 'NAND reads were not mapped demand reads')
    require(not any((path['skip_ftl_bypasses'], path['unmapped_read_alloc_writes'], pf['nand_reads'],
                     pf['scheduled'], pf['completed'], pending['pending'], pending['demand_joins'],
                     *raw['buffer_totals']['write'])), 'unexpected bypass, write, join, prefetch or pending fill')
    if cold:
        require(mapped == raw['resident_pages'] == 0, 'expected cold cache and counters')
    return mapped


def verify_placement(host, stream, binary, graph, backing):
    require(backing is not None and int(backing['pid']) == stream.pid and backing['staged_path'] == graph
            and int(backing['active_bytes']) == 92160004096 and int(backing['generation']) == 1
            and int(backing['numa_node']) == host.info['cmmh_node'], 'unexpected retained graph identity')
    request = dict(pid=stream.pid, binary=binary, backend='cmmh', graph=graph, backing=backing,
                   **{key: host.info[key] for key in ('cmmh_node', 'dram_node', 'cmmh_gpa_base', 'cmmh_bytes')})
    proof = json.loads(host.remote(host.guest_privileged(
        ['/usr/bin/python3', '/usr/local/libexec/iva-guest-memory.py', json.dumps(request)])))
    require('kernelpagesize_kB=4' in proof['backing_numa_line'].split(), 'backing is not resident in 4 KiB pages')
    return proof


def shape_metadata(unit, cell, revision):
    m = read(unit / 'metadata.json')
    expected = dict(backend='cmmh', L=300, K=10, W=cell.width, H=cell.helpers, T=1,
                    graph_access_stats=cell.graph, page_mode=cell.mode, extra_k=cell.k,
                    page_pipeline=int(cell.algorithm == 'page' and cell.mode == 'late-load'), use_ratio=1,
                    search_mode=cell.algorithm, query_count=cell.queries,
                    trace_enabled=cell.detailed, trace_count=cell.queries if cell.detailed else 0,
                    num_nodes_to_cache=0, mem_L=0, record_bytes=256, nodes_per_page=16,
                    vector_bytes=128, search_first_cpu=0, numa_node_requested=1,
                    helper_cpu_affinities=[str(cpu) for cpu in range(1, cell.helpers + 1)],
                    search_cpu_affinities=['0'], index_layout='identity' if cell.layout == 'diskann' else 'partition')
    mismatch = {key: (value, m.get(key)) for key, value in expected.items() if m.get(key) != value}
    require(not mismatch, f'unexpected binary metadata: {mismatch}')
    require(m.get('frontier_policy', 'node') == cell.frontier_policy, 'unexpected frontier policy')
    require(m.get('timing_only', False) == (not cell.graph)
            and (cell.graph or m['schema_version'] == 4), 'unexpected accounting schema')
    require(m['source_revision'] == revision, f'unexpected source revision {m["source_revision"]}')
    return m


def topk(path):
    data = path.read_bytes()
    n, k = struct.unpack_from('<II', data)
    require(k == 10 and len(data) == 8 + n * k * 4, f'invalid result shape in {path}')
    return n, data[8:]


def summarize(unit, cell, revision, nand, gate, placement):
    metadata = shape_metadata(unit, cell, revision)
    q = rows(unit / 'queries.csv')
    require([int(r['query_id']) for r in q] == list(range(cell.queries)), 'query IDs or count changed')
    require(all(r['search_cpu_affinity'] == '0' for r in q), 'main search affinity changed')
    require(all(len(r['helper_cpu_per_thread_us'].split(';')) == cell.helpers if cell.helpers
                else not r['helper_cpu_per_thread_us'] and float(r['helper_cpu_us']) == 0 for r in q),
            'unexpected helper CPU evidence')
    require(all(topk(unit / name)[0] == cell.queries for name in ('ids.bin', 'distances.bin')), 'wrong Top-K count')
    require(all(math.isfinite(float(r['latency_us'])) and float(r['latency_us']) > 0 for r in q),
            'invalid query latency')
    recall = statistics.mean(float(r['recall_percent']) for r in q)
    require(math.isclose(recall, metadata['recall_percent'], abs_tol=0.0001), 'per-query recall and overall recall differ')
    t = sorted(float(r['latency_us']) / 1000 for r in q)

    def percentile(p):
        index = p * (len(t) - 1)
        left, right = math.floor(index), math.ceil(index)
        return t[left] + (t[right] - t[left]) * (index - left)

    return dict(cell.describe(), source_revision=revision, recall_percent=recall,
                demand_nand_reads=nand, nand_reads_per_query=nand / cell.queries,
                latency_mean_ms=statistics.mean(t), latency_p50_ms=percentile(.5),
                latency_p95_ms=percentile(.95), latency_p99_ms=percentile(.99),
                main_cpu_mean_us=statistics.mean(float(r['search_thread_cpu_us']) for r in q),
                helper_cpu_mean_us=statistics.mean(float(r['helper_cpu_us']) for r in q),
                prep_pages_per_query=statistics.mean(int(r['page_touch_count']) for r in q),
                logical_page_requests_per_query=statistics.mean(int(r['logical_page_requests']) for r in q),
                beam_rounds_per_query=statistics.mean(int(r['beam_count']) for r in q),
                avg_exact_distances=statistics.mean(int(r['exact_distance_count']) for r in q),
                avg_pq_distances=statistics.mean(int(r['pq_distance_count']) for r in q),
                elapsed_ns=int(gate['elapsed_ns']), ids_sha256=sha(unit / 'ids.bin'),
                distances_sha256=sha(unit / 'distances.bin'), placement=placement)


def run_cohort(host, Stream, args, layout, cells, revision, attempt, *,
               iv_a_graph_session=False, validate_cell=None, separate_kinds=False):
    worker_source = (HERE / 'verify_page_cpu_map.py').read_text()
    directory = f'/var/tmp/ivh-{int(time.time())}-{layout}-{attempt.name}'
    binary = directory + '/page_search'
    host.remote(['mkdir', '-m', '700', directory])
    host.guest.upload(args.binary, binary)
    host.remote(['chmod', '500', binary])
    plan = attempt / 'plan.tsv'
    plan.write_text('\n'.join(c.line().rsplit(' ', 1)[0] if iv_a_graph_session else c.line()
                              for c in cells) + '\n')
    host.guest.upload(plan, directory + '/plan.tsv')
    guest_inputs = read(args.output / 'inputs/input_manifest.json')['guest_path']
    prefix = f'{guest_inputs}/{layout}/bigann360m'
    graph = prefix + '_disk.index'
    command = [
        'env', 'LD_LIBRARY_PATH=/mnt/iva-inputs/lib', 'OMP_DYNAMIC=FALSE', 'OMP_NUM_THREADS=1',
        'MKL_NUM_THREADS=1', 'numactl', '--membind=0', binary,
        '--storage_backend', 'cmmh', '--cmmh_numa_node', '1', '--search_first_cpu', '0',
        '--page_helper_cpus', '1,2,3,4', '--index_layout', 'identity' if layout == 'diskann' else 'partition',
        '--index_path_prefix', prefix, '--disk_file_path', graph, '--query_file',
        guest_inputs + '/query.public.10K.u8bin', '--gt_file', guest_inputs + '/bigann360m-gt.bin',
        '--search_mode', 'beam', '--page_mode', 'late-load', '--dist_fn', 'l2', '--data_type', 'uint8',
        '-T', '1', '-W', '4', '-K', '10', '-L', '300',
        '--iv_a_session_plan' if iv_a_graph_session else '--iv_h_session_plan', directory + '/plan.tsv',
        '--measurement_wait_for_go', '--measurement_wait_for_save', '--retain_pq_data',
        '--result_path', directory + '/run',
    ]
    if iv_a_graph_session:
        require(all(c.graph and not c.helpers for c in cells), 'IV-A Graph session requires H0 accounting cells')
        command.append('--graph_access_stats')
    save(attempt / 'command.json', dict(argv=command, binary_sha256=sha(args.binary), source_revision=revision))
    stream = Stream(host.guest, command, binary, attempt)
    gate = Gates(stream)
    traced = False
    staged = False
    failed = True
    try:
        retained = None
        for i, cell in enumerate(cells):
            unit = attempt / cell.kind / cell.name if separate_kinds else attempt / cell.name
            unit.mkdir(parents=True)
            labels = {"pass": cell.name}
            if cell.frontier_columns or cell.frontier_policy != 'node':
                labels['frontier_policy'] = cell.frontier_policy
            gate.wait("SESSION_NEXT", 240, **labels)
            if i == 0:
                print(f'{layout}: staging retained graph and PQ', flush=True)
                host.device.staging_fast = True
                save(attempt / 'staging-timing.json', host.device.delay(True, quiesced=True))
                staged = True
            gate.pq = None
            stream.send('LOAD')
            gate.wait('CMMH_READY', 2400 if i == 0 else 180, L=300)
            require(gate.pq == f'SESSION_PQ {"reused" if i else "loaded"} bytes=11520000000',
                    f'unexpected PQ evidence: {gate.pq}')
            before = verify_placement(host, stream, binary, graph, gate.backing)
            if retained is None:
                retained = before['pfn_samples']
            require(retained == before['pfn_samples'], 'retained index PFNs changed')
            save(unit / 'placement-before.json', before)
            if staged:
                save(attempt / 'search-timing.json', host.device.delay(False, quiesced=True))
                staged = False
            pin = json.loads(host.remote(['python3', '-c', worker_source, 'guest', '--pid', str(stream.pid),
                                          '--mode', cell.mode, '--width', str(cell.width), '--main-cpu', '0',
                                          '--helper-cpus', ','.join(str(cpu) for cpu in range(1, cell.helpers + 1))]))
            save(unit / 'affinity.json', pin)
            save(unit / 'cell.json', cell.describe())
            require(not host.stats(unit, 'before_clear')['pending']['pending'], 'previous cell not drained')
            (unit / 'cache-clear.json').write_bytes(host.device.clear(quiesced=True))
            counter(host.stats(unit, 'counter_zero'), cold=True)
            if cell.device_trace:
                save(unit / 'trace-start.json', host.device.trace(
                    host.q, 'start', unit / 'nand_trace.csv', args.trace_capacity, quiesced=True))
                traced = True
            stream.send('GO')
            measured = gate.wait('SEARCH_MEASURED', 2400, L=300, query_count=cell.queries)
            if traced:
                save(unit / 'trace-stop.json', host.device.trace(host.q, 'stop', quiesced=True))
                traced = False
            nand = counter(host.stats(unit, 'cylon_stats'))
            require(nand > 0, 'no measured NAND demand reads')
            after = verify_placement(host, stream, binary, graph, gate.backing)
            require(after['pfn_samples'] == retained, 'PFN samples changed during measured search')
            save(unit / 'placement-after.json', after)
            stream.send('SAVE')
            gate.wait('SESSION_SAVED', 240, **{'pass': cell.name})
            last = i + 1 == len(cells)
            if last:
                stream.close(False)
            if cell.helpers and last:
                save(unit / 'workers-joined.json', {'status': 'PASS', 'boundary': 'successful process exit'})
            elif cell.helpers:
                drain_check = """
import sys
from pathlib import Path
names = [(task / 'comm').read_text().strip() for task in Path('/proc', sys.argv[1], 'task').iterdir()]
if any(name.startswith('ps-read-') for name in names):
    raise SystemExit('frontier helpers still running after SESSION_SAVED')
"""
                host.remote(['python3', '-c', drain_check, str(stream.pid)])
                save(unit / 'workers-joined.json', {'status': 'PASS', 'boundary': 'SESSION_SAVED'})
            artifacts = {'metadata.json': 'metadata.json', 'queries.csv': 'queries.csv',
                         'ids.bin': 'idx_uint32.bin', 'distances.bin': 'dists_float.bin'}
            if cell.detailed:
                artifacts['trace.csv'] = 'trace.csv'
            if cell.graph:
                artifacts['graph_access.csv'] = 'graph_access.csv'
                if cell.detailed:
                    artifacts['graph_ranges.csv'] = 'graph_ranges.csv'
            run_prefix = f'{directory}/run_{cell.name}_300_'
            for local, remote in artifacts.items():
                host.guest.fetch(run_prefix + remote, unit / local)
            summary = summarize(unit, cell, revision, nand, measured, 'PFN-stable')
            summary['pq'] = gate.pq
            if cell.device_trace:
                metrics, _ = analyze(unit / 'nand_trace.csv', nand, 40, require_full_ppa=True)
                require(cell.helpers or metrics['max_service_concurrency'] == 1, 'late-load H0 is not serial')
                save(unit / 'nand-overlap.json', metrics)
            if cell.detailed:
                save(unit / 'guest-trace-validation.json', validate_guest_trace(unit, cell))
            if validate_cell is not None:
                validate_cell(unit, cell, summary)
            summary['verified'] = True
            save(unit / 'summary.json', summary)
            print(f'PASS {layout} {cell.name}: {summary["latency_mean_ms"]:.3f} ms, '
                  f'{summary["nand_reads_per_query"]:.2f} NAND/query', flush=True)
        stream.close(False)
        failed = False
    finally:
        if failed:
            try:
                stream.close(True)
            finally:
                try:
                    if traced:
                        host.device.trace(host.q, 'stop', quiesced=True)
                finally:
                    if staged:
                        host.device.delay(False, quiesced=True)


def trace_rounds(path, queries):
    count = 0
    with path.open(newline='') as stream:
        for query, events in groupby(csv.DictReader(stream), key=lambda row: int(row['query_id'])):
            require(query == count, 'missing or unordered guest trace query')
            rounds = defaultdict(list)
            for event in events:
                rounds[int(event['beam_id'])].append(event)
            for beam, group in rounds.items():
                yield query, beam, group
            count += 1
    require(count == queries, 'incomplete guest trace')


def validate_guest_trace(unit, cell, helper_cpus=(1, 2, 3, 4)):
    duplicates = partial = batches = total = 0
    per_query = defaultdict(int)
    skips_per_query = defaultdict(int)
    selected_batches = selected_nodes = selected_unique = selected_partial = 0
    reused_pages_in_query = skipped_then_selected = 0
    skipped_nodes, visited_pages = set(), set()
    current_query = None
    dp = cell.frontier_policy == 'distinct-page'

    def target(event):
        return tuple(int(event[key]) for key in ('page_id', 'node_id', 'slot'))

    last_ticket = 0
    for query, beam, events in trace_rounds(unit / 'trace.csv', cell.queries):
        if query != current_query:
            current_query = query
            skipped_nodes.clear()
            visited_pages.clear()
        first_by_page = {}
        selected = []
        for event in events:
            if event['event'] == 'frontier_select':
                page, node, slot = target(event)
                require(page >= 0 and node >= 0 and 0 <= slot < 16, 'invalid frontier target address')
                first_by_page.setdefault(page, (page, node, slot))
                selected.append(node)
        count = len(selected)
        require(count <= cell.width, 'frontier exceeds the beam width')
        if count:
            selected_batches += 1
            selected_nodes += count
            selected_unique += len(first_by_page)
            selected_partial += len(first_by_page) < cell.width
        reused_pages_in_query += len(visited_pages.intersection(first_by_page))
        visited_pages.update(first_by_page)
        skipped_then_selected += len(skipped_nodes.intersection(selected))
        skipped_nodes.difference_update(selected)
        skips = [target(e) for e in events if e['event'] == 'frontier_skip_duplicate']
        for page, node, slot in skips:
            require(dp and page in first_by_page and node not in selected and 0 <= slot < 16,
                    'duplicate-page skip must preserve an unselected candidate')
            skipped_nodes.add(node)
        skips_per_query[query] += len(skips)
        starts = [e for e in events if e['event'] == 'helper_read_start']
        ends = [e for e in events if e['event'] == 'helper_read_end']
        if cell.algorithm == 'page' or dp:
            require(count == len(first_by_page), 'distinct-page search selected a duplicate frontier page')
        if not cell.helpers or not first_by_page:
            require(not starts and not ends, 'unexpected preparation in H0 or an empty frontier')
            continue
        duplicates += count - len(first_by_page)
        partial += len(first_by_page) < cell.width
        batches += 1
        total += len(first_by_page)
        per_query[query] += len(first_by_page)
        c = len(first_by_page)
        require(len(starts) == len(ends) == c <= cell.width, 'one helper touch per unique frontier page required')
        require([target(e) for e in sorted(starts, key=lambda e: int(e['vcpu']))]
                == list(first_by_page.values()), 'helper slots differ from first-occurrence page order')
        require(sorted(int(e['vcpu']) for e in starts) == list(helper_cpus[:c]), 'wrong active helper CPUs')
        seq = {e['batch_seq'] for e in starts + ends}
        require(len(seq) == 1 and int(next(iter(seq))) > 0, 'helper markers have different batch generations')
        ticket = int(next(iter(seq)))
        require(ticket > last_ticket, 'helper batch generation is stale or out of order')
        last_ticket = ticket
        start = {(target(e), e['vcpu'], e['thread_id']): int(e['timestamp_ns']) for e in starts}
        end = {(target(e), e['vcpu'], e['thread_id']): int(e['timestamp_ns']) for e in ends}
        barrier = [int(e['timestamp_ns']) for e in events if e['event'] == 'wait_end']
        compute = [int(e['timestamp_ns']) for e in events if e['event'] in ('seed_start', 'seed_expand')
                   or (cell.algorithm == 'page' and e['event'] == 'previous_start')]
        require(len(barrier) == 1 and compute and barrier[0] <= min(compute)
                and start.keys() == end.keys() and all(start[key] <= end[key] <= barrier[0] for key in start),
                f'helper barrier violated in query {query}, beam {beam}')
    for row in rows(unit / 'queries.csv'):
        query = int(row['query_id'])
        require(int(row['page_touch_count']) == per_query[query], 'helper touch count differs from trace')
        if dp and cell.width > 1:
            require(int(row['frontier_duplicates_skipped']) == skips_per_query[query],
                    'duplicate skips differ from trace')
    require(not cell.helpers or batches > 0, 'no helper batches observed')
    return dict(status='PASS', batches=batches, coalesced_targets=duplicates, partial_batches=partial,
                prep_pages=total, clock_scope='guest steady clock', barrier_before_expansion=True,
                barrier_before_previous_page=cell.algorithm == 'page' and bool(cell.helpers),
                selected_batches=selected_batches, selected_nodes=selected_nodes, selected_unique_pages=selected_unique,
                selected_partial_batches=selected_partial, duplicate_candidates_skipped=sum(skips_per_query.values()),
                skipped_candidates_selected_in_later_beam=skipped_then_selected,
                pages_reselected_across_beams=reused_pages_in_query)


def compare(first, second, prefix, *, canonical=False):
    for name in ('ids.bin', 'distances.bin'):
        n, a = topk(first / name)
        m, b = topk(second / name)
        require(n >= prefix and m >= prefix and a[:prefix * 40] == b[:prefix * 40],
                f'{name} differs over {prefix} queries: {first.name}, {second.name}')
    a, b = (rows(unit / 'queries.csv')[:prefix] for unit in (first, second))
    for left, right in zip(a, b, strict=True):
        for key in WORK_FIELDS:
            require(left[key] == right[key], f'{key} differs in query {left["query_id"]}: {first.name}, {second.name}')
    if canonical:
        def events(unit):
            return [tuple(row[key] for key in ('query_id','beam_id','event','page_id','node_id','slot'))
                    for row in rows(unit / 'trace.csv') if row['event'] in ALGORITHM_EVENTS]
        require(events(first) == events(second),
                f'canonical frontier/expansion/admission sequence differs: {first.name}, {second.name}')


def locate(root, cell):
    folder = root / 'runs' / cell.layout
    matches = sorted((folder / cell.kind).glob(f'attempt-*/{cell.name}/summary.json'))
    if cell.kind in ('timing', 'diagnostic'):
        for segment in ('measurement', 'first', 'remaining'):
            matches.extend(sorted((folder / segment).glob(f'attempt-*/{cell.name}/summary.json')))
    require(len(matches) <= 1, f'multiple accepted attempts for {cell.layout} {cell.name}')
    return matches[-1].parent if matches else None


def verify_cohort(args, layout, kind, cells):
    index = {(c.algorithm, c.k, c.helpers, c.repeat, c.graph): locate(args.output, c) for c in cells}
    for c in cells:
        require(locate(args.output, c) is not None, f'missing validated unit {c.name}')
    checks = []

    def pair(a, b, reason, count, canonical=False):
        compare(a, b, count, canonical=canonical)
        checks.append(dict(reason=reason, left=str(a), right=str(b), queries=count, canonical=canonical))

    for alg, k in (('beam', 0), ('deferred', 1)):
        h0, h4 = (index[alg, k, h, 1, False] for h in (0, 4))
        pair(h0, h4, 'H0/H4 equivalent search work', cells[0].queries, kind == 'smoke')
        if kind == 'smoke':
            pair(index[alg, k, 0, 1, True], h0, 'Graph accounting ON/OFF', 32, True)
            history = read(args.output / 'inputs/reuse-manifest.json')['anchors']
            anchor = next(r for r in history if r['layout'] == layout and r['case_id'] == HISTORICAL[alg])
            raw = args.history / anchor['result_directory']
            for old, name in [('run_idx_uint32.bin', 'ids.bin'), ('run_dists_float.bin', 'distances.bin')]:
                n, current = topk(h0 / name)
                n0, previous = topk(raw / old)
                require(n == 32 and n0 == 10000 and current == previous[:n * 40],
                        f'{layout} {alg} differs from historical {old}')
            checks.append(dict(reason='historical IV-A Top-K and distances', left=str(raw), right=str(h0), queries=32))
        elif kind == 'timing':
            for rep in sorted({c.repeat for c in cells} - {1}):
                for h, reference in ((0, h0), (4, h4)):
                    pair(reference, index[alg, k, h, rep, False], 'repeat reproduced Top-K and search work', 10000)
        elif kind == 'diagnostic':
            for h, diagnostic in ((0, h0), (4, h4)):
                timing = locate(args.output, Cell(layout, 'timing', alg, k, h, 1, 10000))
                pair(timing, diagnostic, 'diagnostic matches full-query prefix', 200)
    if kind == 'smoke':
        for h in (0, 4):
            pair(index['beam', 0, h, 1, False], index['deferred', 0, h, 1, False],
                 'Deferred k=0 equals Beam', 32, True)
    output = args.output / 'runs' / layout / kind
    output.mkdir(parents=True, exist_ok=True)
    save(output / 'verification.json', dict(status='PASS', checks=checks))


def check_inputs(output):
    manifest = read(output / 'inputs/input_manifest.json')
    stage = Path(manifest['host_stage'])
    for relative, expected in manifest['files'].items():
        actual = (stage / relative).stat()
        require((actual.st_size, actual.st_dev, actual.st_ino, actual.st_mtime_ns)
                == tuple(expected[key] for key in ('bytes', 'device', 'inode', 'mtime_ns')),
                f'attested input changed: {relative}')


def check_probe(output, host_environment):
    probe = output / 'parallel-probe'
    status = read(probe / 'status.json')
    require(status['status'] == 'COMPLETE' and status['full_ppa_verified'], 'independent real-PPA probe not complete')
    require(read(probe / 'environment.json')['qemu_sha256'] == host_environment['qemu_sha256'] == QEMU_SHA,
            'independent probe and ANN do not use the same attested full-PPA binary')
    by_mode = defaultdict(list)
    for r in rows(probe / 'processed' / 'runs.csv'):
        by_mode[r['mode']].append(r)
    require(set(by_mode) == {'seq', 'par'} and all(len(cases) == 5 for cases in by_mode.values())
            and all(float(r['service_overlap']) == 1 for r in by_mode['seq'])
            and all(float(r['service_overlap']) >= 2 for r in by_mode['par']),
            'independent probe did not demonstrate real service concurrency')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('runtime', 'output', 'binary', 'ivb-scripts', 'history'):
        parser.add_argument('--' + key, required=True, type=Path)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--kind', choices=('all','smoke','timing','diagnostic','first','remaining'), default='all')
    parser.add_argument('--trace-capacity', type=int, default=2_000_000)
    args = parser.parse_args()
    args.output = args.output.resolve()
    sys.path.insert(0, str(args.ivb_scripts.resolve()))
    from guest import Stream
    from run_overlap import Host

    sys.path.insert(0, str(args.output / 'work'))
    from alerts import notify

    check_inputs(args.output)
    smoke_layouts = [cohort(layout, 'smoke') for layout in LAYOUTS]
    timing_layouts = [cohort(layout, 'timing') for layout in LAYOUTS]
    diagnostic_layouts = [cohort(layout, 'diagnostic') for layout in LAYOUTS]
    measurement_layouts = [timing + diagnostic for timing, diagnostic in zip(timing_layouts, diagnostic_layouts)]
    first_layouts = [[c for c in cells if c.repeat == 1] for cells in timing_layouts]
    remaining_layouts = [[c for c in timing if c.repeat > 1] + diagnostic
                         for timing, diagnostic in zip(timing_layouts, diagnostic_layouts)]
    stages = {
        'smoke': smoke_layouts, 'timing': timing_layouts, 'diagnostic': diagnostic_layouts,
        'measurement': measurement_layouts, 'first': first_layouts, 'remaining': remaining_layouts,
    }
    selected = {'all': ('smoke', 'measurement'), 'first': ('smoke', 'first')}.get(args.kind, (args.kind,))
    if args.kind == 'remaining':
        publication = read(args.output / 'first-publication.json')
        require(publication.get('github_commit') and publication.get('slack_delivered') is True,
                'first results must be published and acknowledged by Slack before the remaining repeats')
    binary_hash = sha(args.binary)
    plan_path = args.output / 'experiment-plan.json'
    if plan_path.exists():
        previous = read(plan_path)
        accepted = next((locate(args.output, c) for cohorts in (smoke_layouts, measurement_layouts)
                         for cells in cohorts for c in cells if locate(args.output, c) is not None), None)
        if accepted:
            require((previous['binary_sha256'], previous['source_revision']) == (binary_hash, args.revision),
                    'accepted results use another binary or revision')
    save(plan_path, {
        'schema': 'ivh-combined-v1', 'dataset': 'BIGANN360M', 'source_revision': args.revision,
        'binary_sha256': binary_hash, 'controller_sha256': sha(Path(__file__)),
        'stages': selected,
        'schedule': {kind: [[c.describe() for c in cells] for cells in stages[kind]]
                     for kind in ('smoke', 'first', 'remaining', 'measurement')},
    })
    host = None
    try:
        host = Host(args.runtime, args.output)
        env = host.environment(list(range(5)))
        check_probe(args.output, env)
        for line in Path('/proc/cpuinfo').read_text().splitlines():
            key, _, value = line.partition(':')
            if key.strip() == 'model name':
                env['host_cpu_model'] = value.strip()
                break
        save(args.output / 'environment.json', env)
        for kind in selected:
            for cells in stages[kind]:
                layout = cells[0].layout
                save(args.output / 'status.json', dict(status='RUNNING', stage=kind, layout=layout,
                                                      binary_sha256=binary_hash))
                directory = args.output / 'runs' / layout / kind
                directory.mkdir(parents=True, exist_ok=True)
                for retry in range(2):
                    check_inputs(args.output)
                    left = [c for c in cells if locate(args.output, c) is None]
                    if not left:
                        break
                    num = len(list(directory.glob('attempt-*'))) + 1
                    attempt = directory / f'attempt-{num:02d}'
                    attempt.mkdir()
                    try:
                        run_cohort(host, Stream, args, layout, left, args.revision, attempt)
                    except (OSError, RuntimeError, ValueError) as error:
                        guest_log = attempt / 'guest-stderr.log'
                        tail = guest_log.read_text(errors='replace').strip().splitlines()[-3:] if guest_log.exists() else []
                        save(attempt / 'error.json', {'error': repr(error), 'guest_stderr_tail': tail})
                        print(f'{layout} {kind} failed: {error} {" ".join(tail)}', file=sys.stderr, flush=True)
                        notify(f'ivh-{layout}-{kind}',
                               f'[IV-H] {layout} {kind}에서 오류가 발생했습니다. 기존 결과를 보존하고 원인을 확인합니다.\n{error}')
                        if retry == 1:
                            raise
                        host.validate()
                        time.sleep(3)
                if kind in ('measurement', 'remaining'):
                    for pair_kind in ('timing', 'diagnostic'):
                        verify_cohort(args, layout, pair_kind, cohort(layout, pair_kind))
                else:
                    verify_cohort(args, layout, kind, cells)
            if kind == 'smoke':
                notify('ivh-smoke-passed', '[IV-H] 실제 Cylon+에서 세 레이아웃의 결과 동등성과 준비 단계 검증을 통과했습니다.')
        status = {'all': 'COMPLETE', 'first': 'FIRST_COMPLETE', 'remaining': 'COMPLETE'}.get(
            args.kind, 'STAGE_COMPLETE')
        record = dict(status=status, scope=args.kind, binary_sha256=binary_hash)
        save(args.output / 'status.json', record)
        if args.kind == 'first':
            save(args.output / 'first-status.json', record)
    except BaseException as error:
        save(args.output / 'status.json', {'status': 'INCOMPLETE', 'error': repr(error)})
        notify('ivh-run-stopped', f'[IV-H] 측정이 중단되었습니다. 로그와 완료된 셀을 보존했습니다.\n{error}')
        raise
    finally:
        if host is not None:
            host.close()


if __name__ == '__main__':
    main()
