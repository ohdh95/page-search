#!/usr/bin/env python3
"""Opt-in, host-specific bootstrap for this short IV-A smoke cohort.

Uses preserved device binaries and an isolated overlay. No host configuration
changes or automatic sudo renewal. CMM-H pinning uses the previously authorized
iv-a-page-search pane; a failed sudo -n leaves the VM for explicit recovery.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

p=argparse.ArgumentParser(description=__doc__);p.add_argument('backend',choices=['cmmh','ssd']);p.add_argument('--execute',action='store_true')
p.add_argument('--resume-pinned',action='store_true',help='continue the same CMM-H VM after a successful scoped pin retry');a=p.parse_args()
ROOT=Path('/home/ohdh95/graduate_work');OUT=ROOT/'results/raw/IV-A-PageSearch/iv-a-native-smoke-20261130-a1'
if not a.execute:
    print('Prepared VM bootstrap only with --execute; output='+str(OUT));sys.exit(0)
os.environ['IV_A_NATIVE_RUN_DIR']=str(OUT)
for manifest_name in ['iv-a-native-host-dependencies.json','iv-a-smoke-bootstrap-dependencies.json']:
    manifest=json.loads((Path(__file__).resolve().parents[2]/'configs'/manifest_name).read_text())
    for name,digest in manifest['sha256'].items():
        if hashlib.sha256((ROOT/name).read_bytes()).hexdigest()!=digest:
            raise ValueError('research host dependency changed: '+name)
from device import *
check_host();(OUT/'runtime').mkdir(parents=True,exist_ok=True)
preparation=OUT/'vm-preparation';preparation.mkdir(exist_ok=True)
if not (preparation/'COMPLETE.json').exists():
    old=json.loads((ROOT/'results/raw/IV-A-PageSearch/iv-a-20261129-a1/vm-preparation/COMPLETE.json').read_text())
    assert old['exact_session']['boot_id']==Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    assert os.access('/dev/mem',os.R_OK|os.W_OK)
    session=old['exact_session']
    actual_pane=int(subprocess.check_output(['tmux','-L','iv-a-page-search','display-message','-p','-t','%0','#{pane_pid}'],text=True))
    if actual_pane!=session['pane']['pid']:raise RuntimeError('prepared pane changed')
    save(preparation/'session.json',session)
    save(preparation/'COMPLETE.json',dict(status='PASS',scope='same-boot existing preparation reused; no host mutations',
        original_record=str(ROOT/'results/raw/IV-A-PageSearch/iv-a-20261129-a1/vm-preparation/COMPLETE.json'),current_memlock=list(resource.getrlimit(resource.RLIMIT_MEMLOCK))))
path=OUT/(a.backend+'-boot.json')
if path.exists() and not a.resume_pinned:raise FileExistsError('bootstrap already attempted; preserve its runtime and status')
if a.resume_pinned and (not path.exists() or json.loads(path.read_text())['status']!='stopped'):
    raise ValueError('pin recovery requires a stopped bootstrap')
state={'status':'starting','backend':a.backend};save(path,state)
try:
    os.sched_setaffinity(0,{24})
    if a.resume_pinned:
        if a.backend!='cmmh':raise ValueError('pin recovery is CMM-H only')
        vm=VM(a.backend,40)
        vm.launch=json.loads((vm.runtime/'launch.json').read_text())
        request=json.loads((vm.runtime/'pin-request.json').read_text())
        evidence=json.loads((vm.runtime/'privileged-pin-retry1.json').read_text())
        if evidence['status']!='PASS' or evidence['pid']!=request['pid'] or evidence['runtime']!=vm.name:raise ValueError('pin retry not verified')
        vm.pid=request['pid'];binary=Path(vm.launch['qemu_argv'][0]);C.AUTH.BINARY=binary
        C.AUTH.authenticate_process(vm.pid,os.getuid(),vm.launch,request)
        mapping={int(t):v for t,v in evidence['affinities'].items()}
        if not all(os.sched_getaffinity(t)==set(c) for t,c in mapping.items()):raise ValueError('pin retry affinity changed')
        tasks={int(p.name):(p/'comm').read_text().strip() for p in Path(f'/proc/{vm.pid}/task').iterdir()}
        vm.finish_ready(binary,mapping,tasks)
    else:vm=VM(a.backend,40).start()
    scp(ROOT/'page-search/build-native/page_parallel_probe',GUEST+'/page_parallel_probe')
    if a.backend=='ssd':
        from stage_ssd import stage_ssd
        stage_ssd(vm)
    state.update(status='ready',runtime=str(vm.runtime),pid=vm.pid);save(path,state);vm.q.close()
    with Health(8196,vm.runtime/'qemu.log') as health:
        while not (vm.runtime/'CLOSE_REQUEST').exists():
            health.check()
            if not Path(f'/proc/{vm.pid}').exists():raise RuntimeError('VM exited unexpectedly')
            time.sleep(2)
    vm.q=C.AuthenticatedQMP(vm.socket,vm.launch,vm.pin);vm.close();state['status']='closed';save(path,state)
except BaseException as e:
    state.update(status='stopped',error=repr(e));save(path,state);raise
