#!/usr/bin/env python3
"""Guest-only memory/O_DIRECT verification at a parked Page Search gate."""
import json
import os
from pathlib import Path
import re
import struct
import sys


def verify(config):
    pid=config['pid'];root=Path('/proc')/str(pid);binary=Path(config['binary'])
    if (root/'exe').resolve()!=binary:raise ValueError('wrong guest executable')
    status=(root/'status').read_text()
    if int(re.search(r'VmSwap:\s*(\d+)',status)[1]):raise ValueError('swapped process')
    mappings=(root/'numa_maps').read_text().splitlines();vmas=(root/'maps').read_text().splitlines()
    backing=config.get('backing');samples=[];backing_line=None;backing_vma=None
    if config['backend']=='cmmh':
        if not backing:raise ValueError('missing CMMH_BACKING record')
        addr=int(backing['address'],0);size=int(backing['active_bytes']);pages=(size+4095)//4096
        spans=[line for line in vmas if int(line.split('-')[0],16)<=addr<int(line.split('-')[1].split()[0],16)]
        if len(spans)!=1:raise ValueError('backing VMA missing')
        backing_vma=spans[0].split('-')[0];backing_line=next(line for line in mappings if line.split()[0]==backing_vma)
        nodes={int(n):int(count) for n,count in re.findall(r'\bN(\d+)=(\d+)',backing_line)}
        if nodes.get(config['cmmh_node'],0)<pages or any(count and n!=config['cmmh_node'] for n,count in nodes.items()):
            raise ValueError('backing not resident entirely on the CMM-H NUMA node')
        indices=sorted(set(range(min(pages,16)))|{pages//4,pages//2,3*pages//4,pages-1})
        if config.get('sample_all_pages'):
            if pages>4097:raise ValueError('full PFN walk permitted only for a bounded microprobe')
            indices=list(range(pages))
        with (root/'pagemap').open('rb',buffering=0) as f:
            for i in indices:
                f.seek((addr//4096+i)*8);entry=struct.unpack('<Q',f.read(8))[0]
                gpa=(entry&((1<<55)-1))*4096
                if not entry>>63 or entry&(1<<62) or not config['cmmh_gpa_base']<=gpa<config['cmmh_gpa_base']+config['cmmh_bytes']:
                    raise ValueError('PFN absent, swapped, redacted or outside device range')
                samples.append(dict(file_page=i,gpa=gpa,lpn=(gpa-config['cmmh_gpa_base'])//4096))
    for line in mappings:
        if backing_vma and line.split()[0]==backing_vma:continue
        if any(int(count)>0 and int(n)!=config['dram_node'] for n,count in re.findall(r'\bN(\d+)=(\d+)',line)):
            raise ValueError('non-backing allocation outside ordinary DRAM')
    graph=str(Path(config['graph']).resolve());fds=[]
    for f in (root/'fd').iterdir():
        try:target=os.readlink(f)
        except FileNotFoundError:continue
        if target==graph:
            flags=int(re.search(r'flags:\s*([0-7]+)',(root/'fdinfo'/f.name).read_text())[1],8)
            fds.append(dict(fd=f.name,path=target,flags=flags))
    if config['backend']=='ssd' and (len(fds)!=1 or not fds[0]['flags']&os.O_DIRECT):raise ValueError('SSD graph is not O_DIRECT')
    if config['backend']=='cmmh' and fds:raise ValueError('CMM-H graph file still open after staging')
    return dict(status='ok',pid=pid,backing=backing,pfn_samples=samples,all_pages_walked=bool(config.get('sample_all_pages')),
                numa_maps=mappings,graph_fds=fds,dram_node=config['dram_node'],backing_numa_line=backing_line)

if __name__=='__main__':print(json.dumps(verify(json.loads(sys.argv[1])),indent=2))
