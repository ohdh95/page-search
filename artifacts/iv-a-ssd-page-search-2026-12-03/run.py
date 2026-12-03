#!/usr/bin/env python3
"""Validate and benchmark Original Page Search on a host SSD."""

import argparse
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import re
import subprocess
import threading

from analyze_iv_a import read, summarize
from analyze_selective import graph_summary
from iv_a_native.host import Protocol


def save(path, data):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class Output:
    def __init__(self, process, log):
        self.pid = process.pid
        self.lines = []
        self.queue = queue.Queue()
        self.thread = threading.Thread(target=self.collect, args=(process.stdout, log), daemon=True)
        self.thread.start()

    def collect(self, pipe, log):
        try:
            for line in pipe:
                log.write(line)
                self.queue.put(line.rstrip('\n'))
        finally:
            self.queue.put(None)


def direct_graph_fd(pid, graph):
    proc = Path('/proc') / str(pid)
    found = []
    for link in (proc / 'fd').iterdir():
        try:
            if link.readlink() != graph:
                continue
        except FileNotFoundError:
            continue
        info = (proc / 'fdinfo' / link.name).read_text()
        flags = int(re.search(r'^flags:\s*([0-7]+)', info, re.M)[1], 8)
        found.append(flags)
    if len(found) != 1 or not found[0] & os.O_DIRECT or found[0] & os.O_ACCMODE:
        raise ValueError('expected one O_DIRECT read-only graph file descriptor')
    return oct(found[0])


def block_stats(path):
    keys = ('reads_completed', 'reads_merged', 'read_sectors_512b', 'read_ms',
            'writes_completed', 'writes_merged', 'write_sectors_512b', 'write_ms',
            'in_flight', 'io_ms', 'weighted_io_ms')
    values = [int(value) for value in path.read_text().split()]
    return dict(zip(keys, values[:len(keys)], strict=True))


def run(args, output, device, mode, queries, trace_count):
    output.mkdir(parents=True, exist_ok=False)
    graph = args.data / 'bigann360m_disk.index'
    plan = output / 'plan.tsv'
    plan.write_text(f'{mode} {mode} 4 300 {queries} 0 {trace_count} page 0 {args.sigma}\n')
    stem = output / f'run_{mode}_300'
    cmd = ['numactl', f'--physcpubind={args.cpu}', f'--membind={args.node}', str(args.binary),
           '--storage_backend', 'ssd', '--page_mode', mode, '--search_mode', 'page', '--use_ratio', str(args.sigma),
           '--ssd_cache_mib', '0', '--graph_access_stats', '--search_first_cpu', str(args.cpu),
           '--data_type', 'uint8', '--dist_fn', 'l2', '--index_layout', 'identity',
           '--index_path_prefix', str(args.data / 'bigann360m'), '--disk_file_path', str(graph),
           '--query_file', str(args.data / 'query.public.10K.u8bin'),
           '--gt_file', str(args.data / 'bigann360m-gt.bin'), '-T', '1', '-W', '4', '-K', '10', '-L', '300',
           '--measurement_wait_for_go', '--measurement_wait_for_save',
           '--iv_a_session_plan', str(plan), '--result_path', str(output / 'run')]
    env = dict(os.environ, OMP_NUM_THREADS='1', OMP_DYNAMIC='FALSE', OMP_WAIT_POLICY='PASSIVE',
               MKL_NUM_THREADS='1', MKL_DYNAMIC='FALSE', OPENBLAS_NUM_THREADS='1', KMP_BLOCKTIME='0')
    save(output / 'command.json', cmd)
    with (output / 'stdout.log').open('w', buffering=1) as stdout, (output / 'stderr.log').open('w') as stderr:
        process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=stderr, stdin=subprocess.PIPE,
                                   text=True, bufsize=1, env=env)
        logs = Output(process, stdout)
        protocol = Protocol(logs)
        try:
            if protocol.expect('SESSION_NEXT', 120).get('pass') != mode:
                raise ValueError('wrong first condition')
            print('initializing', mode, queries, flush=True)
            process.stdin.write('LOAD\n')
            process.stdin.flush()
            if protocol.expect('SSD_READY', 900).get('L') != '300':
                raise ValueError('unexpected READY search size')
            fd_flags = direct_graph_fd(process.pid, graph)
            if os.sched_getaffinity(process.pid) != {args.cpu}:
                raise ValueError('application CPU affinity differs from plan')
            print('measuring', mode, queries, flush=True)
            start = datetime.now().astimezone().isoformat()
            before = block_stats(device / 'stat')
            process.stdin.write('GO\n')
            process.stdin.flush()
            measured = protocol.expect('SEARCH_MEASURED', 3600)
            after = block_stats(device / 'stat')
            end = datetime.now().astimezone().isoformat()
            if (int(measured['L']), int(measured['query_count'])) != (300, queries):
                raise ValueError('unexpected measured query scope')
            process.stdin.write('SAVE\n')
            process.stdin.flush()
            if protocol.expect('SESSION_SAVED', 120).get('pass') != mode or process.wait(timeout=60):
                raise ValueError('search output did not finish successfully')
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdin.close()
            logs.thread.join()
            process.stdout.close()

    meta, rows = read(stem)
    expected = dict(backend='ssd', page_mode=mode, search_mode='page', index_layout='identity',
                    H=0, T=1, W=4, K=10, L=300, query_count=queries, graph_access_stats=True,
                    search_cpu_affinities=[str(args.cpu)], ssd_host_cache_data_bytes=0)
    if any(meta[k] != v for k, v in expected.items()) or not math.isclose(meta['use_ratio'], args.sigma, abs_tol=1e-6):
        raise ValueError('measurement metadata differs from requested configuration')
    if args.sigma == 0 and any(int(row['extra_expand_count']) for row in rows):
        raise ValueError('sigma zero unexpectedly expanded remaining nodes')
    if not any(int(row['remaining_node_count']) for row in rows):
        raise ValueError('no remaining nodes were processed')
    if args.sigma == 0.3 and not any(int(row['extra_expand_count']) for row in rows):
        raise ValueError('sigma 0.3 did not expand any remaining nodes')
    result = summarize(stem)
    result.update(status='PASS', search_mode='page', use_ratio=args.sigma, L=300, K=10,
                  clock_scope='host application steady clock', elapsed_ns=int(measured['elapsed_ns']),
                  graph_access=graph_summary(stem, meta), topk_id_sha256=digest(Path(f'{stem}_idx_uint32.bin')),
                  topk_distance_sha256=digest(Path(f'{stem}_dists_float.bin')))
    save(output / 'summary.json', result)
    save(output / 'measurement.json', dict(start=start, end=end, process_cpu=args.cpu, host_memory_node=args.node,
                                           direct_io_flags=fd_flags, global_device_stat_before=before,
                                           global_device_stat_after=after,
                                           global_device_stat_delta={k: after[k]-v for k,v in before.items()
                                                                     if k != 'in_flight'}))
    print('validated', mode, queries, result['elapsed_ns'] / 1e9, 'seconds', flush=True)
    return stem, result, rows


def compare(first, second):
    _, a, rows_a = first
    _, b, rows_b = second
    keys = ('recall_percent', 'work_mean', 'topk_id_sha256', 'topk_distance_sha256', 'graph_access')
    equal = {key: a[key] == b[key] for key in keys}
    equal['per_query_algorithm_digest'] = [r['algorithm_digest'] for r in rows_a] == [r['algorithm_digest'] for r in rows_b]
    return equal


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('binary', 'data', 'output'):
        parser.add_argument('--'+key, required=True, type=Path)
    for key in ('cpu', 'node'):
        parser.add_argument('--'+key, required=True, type=int)
    parser.add_argument('--device', required=True)
    parser.add_argument('--sigma', type=float, choices=(0, 0.3), default=0)
    args = parser.parse_args()
    args.binary = args.binary.resolve(strict=True)
    args.data = args.data.resolve(strict=True)
    args.output = args.output.resolve()
    device = Path('/sys/class/block') / args.device
    graph_dev = (args.data / 'bigann360m_disk.index').stat().st_dev
    if device.parent != Path('/sys/class/block') or (device / 'dev').read_text().strip() != f'{os.major(graph_dev)}:{os.minor(graph_dev)}':
        raise ValueError('selected block device does not directly back the graph filesystem')
    args.output.mkdir(parents=True, exist_ok=False)
    save(args.output / 'environment.json', dict(binary_sha256=digest(args.binary), kernel=os.uname().release,
         device=args.device, device_model=(device / 'device/model').read_text().strip(),
         io_scheduler=(device / 'queue/scheduler').read_text().strip(), cpu=args.cpu, memory_node=args.node))
    state = {'status':'RUNNING', 'completed':[]}
    try:
        for phase, count, trace in [('smoke', 32, 4), ('performance', 10000, 0)]:
            cases = []
            for mode in ('ssd-sync', 'ssd-async'):
                state.update(phase=phase, current=mode)
                save(args.output / 'status.json', state)
                cases.append(run(args, args.output / phase / mode, device, mode, count, trace))
                state['completed'].append(f'{phase}/{mode}')
                save(args.output / 'status.json', state)
            equivalent = compare(*cases)
            save(args.output / phase / 'equivalence.json', equivalent)
            if not all(equivalent.values()):
                raise ValueError(f'{phase} sync/async logical equivalence check failed')
        state.update(status='COMPLETE', phase='complete')
    except BaseException as error:
        state.update(status='FAILED', error=repr(error))
        raise
    finally:
        save(args.output / 'status.json', state)


if __name__ == '__main__':
    main()
