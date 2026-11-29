#!/usr/bin/env python3
"""Application overlap only. SSD submit/collect intervals are upper bounds, not NAND service."""
import argparse
import csv
from collections import defaultdict, deque
import json
from pathlib import Path


def union(intervals):
    result = []
    for start, end in sorted(intervals):
        if end < start:
            raise ValueError('negative interval')
        if result and start <= result[-1][1]:
            result[-1][1] = max(result[-1][1], end)
        else:
            result.append([start, end])
    return result


def intersection(a, b):
    a, b = union(a), union(b)
    i = j = total = 0
    while i < len(a) and j < len(b):
        total += max(0, min(a[i][1], b[j][1]) - max(a[i][0], b[j][0]))
        if a[i][1] <= b[j][1]:
            i += 1
        else:
            j += 1
    return total


def analyze(path, metadata):
    groups = defaultdict(list)
    with Path(path).open() as stream:
        for row in csv.DictReader(stream):
            groups[(int(row['query_id']), int(row['beam_id']))].append(row)
    rows = []
    for (query, beam), events in sorted(groups.items()):
        pending = defaultdict(deque)
        reads, compute, upper = [], [], []
        for event in sorted(events, key=lambda e: int(e['timestamp_ns'])):
            kind, timestamp = event['event'], int(event['timestamp_ns'])
            if kind in ('main_read_start', 'helper_read_start', 'previous_start', 'cached_start', 'submit_start'):
                category = kind.rsplit('_', 1)[0]
                key = (category, event['thread_id'], event['page_id'])
                pending[key].append(timestamp)
            elif kind in ('main_read_end', 'helper_read_end', 'previous_end', 'cached_end', 'wait_end'):
                category = 'submit' if kind == 'wait_end' else kind.rsplit('_', 1)[0]
                key = (category, event['thread_id'], event['page_id'])
                if not pending[key]:
                    raise ValueError(f'unmatched {kind}: query={query}, beam={beam}')
                interval = (pending[key].popleft(), timestamp)
                if category in ('main_read', 'helper_read'):
                    reads.append(interval)
                elif category in ('previous', 'cached'):
                    compute.append(interval)
                else:
                    upper.append(interval)
        if any(pending.values()):
            raise ValueError(f'incomplete intervals: query={query}, beam={beam}')
        overlap = intersection(reads, compute)
        if metadata['backend'] == 'cmmh' and not metadata['page_pipeline'] and overlap:
            raise ValueError('CMM-H pipeline OFF overlaps current preparation with previous/cache phases')
        rows.append({'query_id': query, 'beam_id': beam,
                     'preparation_compute_overlap_ns': overlap if metadata['backend'] == 'cmmh' else None,
                     'submit_collect_compute_upper_bound_ns': intersection(upper, compute),
                     'preparation_union_ns': sum(b-a for a,b in union(reads)) if metadata['backend'] == 'cmmh' else None,
                     'previous_cached_phase_ns': sum(b-a for a,b in union(compute))})
    return {'scope': 'application preparation/computation; no NAND service timestamps',
            'backend': metadata['backend'], 'page_pipeline': metadata['page_pipeline'],
            'nand_service_overlap_ns': None, 'rows': rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--trace', type=Path, required=True)
    parser.add_argument('--metadata', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = analyze(args.trace, json.loads(args.metadata.read_text()))
    args.output.write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    main()
