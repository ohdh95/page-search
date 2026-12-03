#!/usr/bin/env python3
"""Measure six Original Page Search list sizes on a host SSD."""

import argparse
from datetime import datetime
import math
import os
from pathlib import Path
import runpy
import subprocess

from analyze_iv_a import read, summarize
from analyze_selective import graph_summary
from iv_a_native.host import Protocol


BASELINE = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'run.py'))
save = BASELINE['save']
digest = BASELINE['digest']
LEVELS = (50, 100, 150, 200, 300, 400)
QUERIES = 10000


def send(process, token):
    process.stdin.write(token + '\n')
    process.stdin.flush()


def measure(process, protocol, level, device, graph, cpu):
    if protocol.expect('SSD_READY', 900).get('L') != str(level):
        raise ValueError(f'unexpected READY gate for L={level}')
    flags = BASELINE['direct_graph_fd'](process.pid, graph)
    if os.sched_getaffinity(process.pid) != {cpu}:
        raise ValueError('application CPU affinity differs from plan')
    started = datetime.now().astimezone().isoformat()
    before = BASELINE['block_stats'](device / 'stat')
    print(f'measuring L={level} with {QUERIES} queries', flush=True)
    send(process, 'GO')
    measured = protocol.expect('SEARCH_MEASURED', 3600)
    after = BASELINE['block_stats'](device / 'stat')
    ended = datetime.now().astimezone().isoformat()
    if (int(measured['L']), int(measured['query_count'])) != (level, QUERIES):
        raise ValueError('unexpected measured query scope')
    return dict(L=level, elapsed_ns=int(measured['elapsed_ns']), start=started, end=ended,
                direct_io_flags=flags, global_device_stat_before=before, global_device_stat_after=after,
                global_device_stat_delta={key: after[key]-value for key,value in before.items() if key != 'in_flight'})


def validate(stem, level, elapsed_ns, cpu, sigma):
    meta, rows = read(stem)
    expected = dict(backend='ssd', page_mode='ssd-async', search_mode='page', index_layout='identity',
                    H=0, T=1, W=4, K=10, L=level, query_count=QUERIES, graph_access_stats=True,
                    trace_enabled=False, search_cpu_affinities=[str(cpu)], ssd_host_cache_data_bytes=0)
    if any(meta[key] != value for key,value in expected.items()) or not math.isclose(meta['use_ratio'], sigma, abs_tol=1e-6):
        raise ValueError(f'measurement metadata differs from the plan for L={level}')
    if not any(int(row['extra_expand_count']) > 0 for row in rows):
        raise ValueError(f'sigma {sigma:g} did not expand any remaining nodes for L={level}')
    summary = summarize(stem)
    summary.update(status='PASS', L=level, K=10, use_ratio=sigma, elapsed_ns=elapsed_ns,
                   logical_page_requests_total=sum(int(row['logical_page_requests']) for row in rows),
                   source_revision=meta['source_revision'], clock_scope='host application steady clock',
                   graph_access=graph_summary(stem, meta), topk_id_sha256=digest(Path(f'{stem}_idx_uint32.bin')),
                   topk_distance_sha256=digest(Path(f'{stem}_dists_float.bin')))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('binary', 'data', 'output'):
        parser.add_argument('--'+key, required=True, type=Path)
    for key in ('cpu', 'node'):
        parser.add_argument('--'+key, required=True, type=int)
    parser.add_argument('--device', required=True)
    parser.add_argument('--sigma', type=float, choices=(0.3, 1.0), default=0.3)
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    data = args.data.resolve(strict=True)
    out = args.output.resolve()
    graph = data / 'bigann360m_disk.index'
    device = Path('/sys/class/block') / args.device
    graph_dev = graph.stat().st_dev
    if device.parent != Path('/sys/class/block') or (device/'dev').read_text().strip() != f'{os.major(graph_dev)}:{os.minor(graph_dev)}':
        raise ValueError('selected block device does not directly back the graph filesystem')

    out.mkdir(parents=True, exist_ok=False)
    command = ['numactl', f'--physcpubind={args.cpu}', f'--membind={args.node}', str(binary),
               '--storage_backend', 'ssd', '--page_mode', 'ssd-async', '--search_mode', 'page', '--use_ratio', str(args.sigma),
               '--ssd_cache_mib', '0', '--graph_access_stats', '--search_first_cpu', str(args.cpu),
               '--data_type', 'uint8', '--dist_fn', 'l2', '--index_layout', 'identity',
               '--index_path_prefix', str(data/'bigann360m'), '--disk_file_path', str(graph),
               '--query_file', str(data/'query.public.10K.u8bin'), '--gt_file', str(data/'bigann360m-gt.bin'),
               '-T', '1', '-W', '4', '-K', '10', '-L', *map(str,LEVELS), '--measurement_wait_for_go',
               '--measurement_wait_for_save', '--result_path', str(out/'run')]
    settings = dict(OMP_NUM_THREADS='1', OMP_DYNAMIC='FALSE', OMP_WAIT_POLICY='PASSIVE', MKL_NUM_THREADS='1',
                    MKL_DYNAMIC='FALSE', OPENBLAS_NUM_THREADS='1', KMP_BLOCKTIME='0')
    save(out/'command.json', command)
    save(out/'environment.json', dict(binary_sha256=digest(binary), kernel=os.uname().release,
         device=args.device, device_model=(device/'device/model').read_text().strip(),
         io_scheduler=(device/'queue/scheduler').read_text().strip(), cpu=args.cpu, memory_node=args.node,
         thread_environment=settings))
    state = {'status':'RUNNING', 'current_L':None, 'measured':[], 'validated':[]}
    windows = []
    try:
        with (out/'stdout.log').open('w', buffering=1) as stdout, (out/'stderr.log').open('w') as stderr:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
                                       text=True, bufsize=1, env=dict(os.environ, **settings))
            logs = BASELINE['Output'](process, stdout)
            protocol = Protocol(logs)
            try:
                for level in LEVELS:
                    state['current_L'] = level
                    save(out/'status.json', state)
                    window = measure(process, protocol, level, device, graph, args.cpu)
                    windows.append(window)
                    save(out/f'L-{level}-measurement.json', window)
                    send(process, 'SAVE')
                    state['measured'].append(level)
                    print(f'measured L={level} in {window["elapsed_ns"] / 1e9:.3f} s', flush=True)
                if process.wait(timeout=120):
                    raise ValueError('failed to write the last search results')
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                process.stdin.close()
                logs.thread.join()
                process.stdout.close()
        for window in windows:
            level = window['L']
            summary = validate(out/f'run_{level}', level, window['elapsed_ns'], args.cpu, args.sigma)
            save(out/f'L-{level}-summary.json', summary)
            state['validated'].append(level)
        state.update(status='COMPLETE', current_L=None)
    except BaseException as error:
        state.update(status='FAILED', error=repr(error))
        raise
    finally:
        save(out/'status.json', state)


if __name__ == '__main__':
    main()
