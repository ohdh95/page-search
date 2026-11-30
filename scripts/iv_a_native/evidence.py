"""Immutable code snapshots and traced-frontier validation."""
import csv
import hashlib
from pathlib import Path
from collections import Counter,defaultdict
from .counters import save


def source_snapshot(out,root):
    target=Path(out)/'controller-source';target.mkdir(exist_ok=False)
    hashes={}
    for path in sorted((Path(root)/'scripts').rglob('*.py')):
        rel=path.relative_to(root);dest=target/rel;dest.parent.mkdir(parents=True,exist_ok=True)
        data=path.read_bytes();dest.write_bytes(data);hashes[str(rel)]=hashlib.sha256(data).hexdigest()
    save(Path(out)/'controller-source-sha256.json',hashes)
    return hashes


def frontier_loads(path,mode,width):
    groups=defaultdict(list)
    with Path(path).open() as f:
        for event in csv.DictReader(f):groups[event['query_id'],event['beam_id']].append(event)
    checked=partial=0
    for events in groups.values():
        frontier=[e['page_id'] for e in events if e['event']=='frontier_select']
        loads=[e for e in events if e['event'] in ('main_read_start','helper_read_start')]
        if mode=='late-load':
            if loads:raise ValueError('late-load issued explicit preparation')
            continue
        if Counter(frontier)!=Counter(e['page_id'] for e in loads):raise ValueError('missing, extra or duplicate prepared frontier page')
        if mode.startswith('parallel-') and (len(loads)>width or len({e['thread_id'] for e in loads})!=len(loads)):
            raise ValueError('parallel frontier not assigned one page to each active helper')
        if mode.startswith('helper-') and len({e['thread_id'] for e in loads})>1:raise ValueError('H1 mode used multiple workers')
        if loads:checked+=1;partial+=len(loads)<width
    return dict(status='PASS',checked_frontiers=checked,partial_frontiers=partial,
                one_touch_per_selected_page=True,no_inactive_helper_touches=True)
