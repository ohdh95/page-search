#!/usr/bin/env python3
"""Read-only checks of guest helper affinity or QEMU vCPU-to-physical-core placement.

The host map must be a fresh QMP query-cpus-fast result from the specified VM.
This tool neither creates threads nor changes affinity; failed evidence blocks GO.
"""
import argparse
import json
import os
from pathlib import Path

MODES=['ssd-sync','ssd-async','sync-load','helper-prefetch','parallel-load','parallel-prefetch','helper-immediate-wait','late-load','late-prepare']


def distinct_physical_cores(rows):
    if any(type(r.get(k)) is not int or r[k]<0 for r in rows for k in ['vcpu','host_cpu']):
        raise ValueError('invalid CPU identity')
    if any(not isinstance(r.get('physical_core'),list) or len(r['physical_core'])!=2 or
           any(type(x) is not int or x<0 for x in r['physical_core']) for r in rows):
        raise ValueError('missing package/core topology')
    guest=[r['vcpu'] for r in rows];host=[r['host_cpu'] for r in rows]
    cores=[tuple(r['physical_core']) for r in rows]
    if len(set(guest))!=len(rows) or len(set(host))!=len(rows) or len(set(cores))!=len(rows):
        raise ValueError('search/helpers share a vCPU, host CPU, or SMT physical core')


def guest(pid,mode,main_cpu,helper_cpus,width,expected_comm='page_search'):
    if mode not in MODES:raise ValueError('unsupported page mode')
    if not 1<=width<=128:raise ValueError('invalid beam width')
    expected=width if mode in ['parallel-load','parallel-prefetch'] else int(mode in ['helper-prefetch','helper-immediate-wait'])
    if len(helper_cpus)!=expected or len(set([main_cpu,*helper_cpus]))!=expected+1:
        raise ValueError('incorrect/disjoint helper CPU configuration')
    root=Path('/proc')/str(pid)
    if (root/'comm').read_text().strip()!=expected_comm:raise ValueError('not the expected process')
    if os.sched_getaffinity(pid)!={main_cpu}:raise ValueError('search thread not pinned')
    tasks={int(t.name):(t/'comm').read_text().strip() for t in (root/'task').iterdir()}
    names=[f'ps-read-{i}' for i in range(expected)] if mode.startswith('parallel-') else ['ps-prefetch'] if expected else []
    helpers={tid:name for tid,name in tasks.items() if name=='ps-prefetch' or name.startswith('ps-read-')}
    if sorted(helpers.values())!=sorted(names):raise ValueError('wrong helper pool or leftover workers')
    workers=[]
    for name,cpu in zip(names,helper_cpus):
        tid=next(t for t,n in helpers.items() if n==name)
        if os.sched_getaffinity(tid)!={cpu}:raise ValueError('helper affinity mismatch')
        workers.append(dict(name=name,tid=tid,vcpu=cpu))
    return dict(status='ok',domain='guest',pid=pid,mode=mode,W=width,H=expected,main_vcpu=main_cpu,helpers=workers)


def host(pid,qmp_cpus,main_cpu,helper_cpus,reserved=()):
    mapping={int(r['cpu-index']):int(r['thread-id']) for r in qmp_cpus}
    if len(mapping)!=len(qmp_cpus):raise ValueError('duplicate QMP vCPU')
    rows=[];root=Path('/proc')/str(pid)
    if not (root/'comm').read_text().strip().startswith('qemu-system'):
        raise ValueError('host PID is not a QEMU process')
    for vcpu in [main_cpu,*helper_cpus]:
        tid=mapping[vcpu]
        if not (root/'task'/str(tid)).is_dir():raise ValueError('vCPU thread does not belong to this VM')
        mask=os.sched_getaffinity(tid)
        if len(mask)!=1:raise ValueError('host vCPU thread not pinned to one CPU')
        cpu=next(iter(mask));topology=Path('/sys/devices/system/cpu')/f'cpu{cpu}'/'topology'
        core=[int((topology/'physical_package_id').read_text()),int((topology/'core_id').read_text())]
        rows.append(dict(vcpu=vcpu,host_tid=tid,host_cpu=cpu,physical_core=core))
    distinct_physical_cores(rows)
    reserved_cores=set()
    for cpu in reserved:
        topology=Path('/sys/devices/system/cpu')/f'cpu{cpu}'/'topology'
        reserved_cores.add((int((topology/'physical_package_id').read_text()),int((topology/'core_id').read_text())))
    if any(tuple(r['physical_core']) in reserved_cores for r in rows):raise ValueError('search/helper shares an FTL/poller physical core')
    return dict(status='ok',domain='host',qemu_pid=pid,rows=rows,physical_cores_distinct=True,
                boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                process_start_ticks=int((root/'stat').read_text().split(') ',1)[1].split()[19]))


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('domain',choices=['guest','host'])
    p.add_argument('--pid',type=int,required=True);p.add_argument('--main-cpu',type=int,required=True)
    p.add_argument('--helper-cpus',default='');p.add_argument('--width',type=int,default=4)
    p.add_argument('--mode',choices=MODES)
    p.add_argument('--expected-comm',default='page_search')
    p.add_argument('--qmp-cpus',type=Path);p.add_argument('--reserved-host-cpus',default='');a=p.parse_args()
    helpers=[int(c) for c in a.helper_cpus.split(',') if c]
    if a.domain=='guest':
        if not a.mode:p.error('guest requires --mode')
        result=guest(a.pid,a.mode,a.main_cpu,helpers,a.width,a.expected_comm)
    else:
        if not a.qmp_cpus:p.error('host requires --qmp-cpus')
        cpus=json.loads(a.qmp_cpus.read_text());cpus=cpus.get('return') if isinstance(cpus,dict) else cpus
        result=host(a.pid,cpus,a.main_cpu,helpers,[int(c) for c in a.reserved_host_cpus.split(',') if c])
    print(json.dumps(result,indent=2))
if __name__=='__main__':main()
