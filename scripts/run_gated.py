#!/usr/bin/env python3
"""Run an application with explicit external verification/counter hooks at its gates.

Hooks are argv arrays, never shell strings. No built-in sudo, VM boot, cache reset,
or guessed device configuration. The operator supplies the prepared device hooks.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time
from verify_page_cpu_map import distinct_physical_cores

_spec=importlib.util.spec_from_file_location('iv_a_nand',Path(__file__).with_name('cylon-nand-counters.py'))
_nand=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(_nand)

def run(command,hooks,directory,backend,timeout=86400,env=None,expected_next_n=0,expected_device=None):
    if type(expected_next_n)!=int or expected_next_n<0:raise ValueError('invalid expected Next-N')
    expected_device=expected_device or {}
    if not isinstance(expected_device,dict):raise ValueError('expected device configuration must be an object')
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=False)
    state={'status':'RUNNING','command':command,'backend':backend,'gates':[],'hardware_verified_by_app':False}
    path=directory/'status.json'
    def save():path.write_text(json.dumps(state,indent=2)+'\n')
    save();proc=None
    try:
        for key in ['ready','measured']:
            if not isinstance(hooks.get(key),list) or not hooks[key] or not all(isinstance(x,str) for x in hooks[key]):
                raise ValueError('missing argv hook: '+key)
        proc=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                              text=True,bufsize=1,env=env)
        state['pid']=proc.pid;save();lines=queue.Queue()
        def read_lines():
            for line in proc.stdout:lines.put(line)
            lines.put(None)
        thread=threading.Thread(target=read_lines,daemon=True);thread.start()
        deadline=time.monotonic()+timeout;round_id=0;ready=False;measured=0
        with (directory/'stdout.log').open('w') as log:
            while True:
                left=deadline-time.monotonic()
                if left<=0:raise TimeoutError('application deadline')
                try:line=lines.get(timeout=min(left,1))
                except queue.Empty:continue
                if line is None:break
                log.write(line);log.flush()
                first=line.split()[0] if line.split() else ''
                phase,reply=(('ready','GO') if first in ['CMMH_READY','SSD_READY','E0_READY'] else
                             ('prepared','PROBE') if first=='E0_PREPARED' else
                             ('measured','SAVE') if first in ['SEARCH_MEASURED','E0_MEASURED'] else (None,None))
                if phase is None:continue
                if phase=='ready':
                    if ready:raise RuntimeError('duplicate ready gate')
                    round_id+=1;ready=True
                elif not ready:raise RuntimeError('measurement without ready gate')
                if phase not in hooks:raise ValueError('missing hook: '+phase)
                unit=directory/f'gate-{round_id:03d}-{phase}';unit.mkdir()
                hook_env=dict(env or os.environ,IV_A_PID=str(proc.pid),IV_A_RUN_DIR=str(directory.resolve()),
                              IV_A_GATE_DIR=str(unit.resolve()),IV_A_GATE_LINE=line.strip(),IV_A_BACKEND=backend,
                              IV_A_EXPECTED_NEXT_N=str(expected_next_n),IV_A_EXPECTED_DEVICE=json.dumps(expected_device))
                completed=subprocess.run(hooks[phase],env=hook_env,capture_output=True,text=True,
                                         timeout=min(300,max(1,deadline-time.monotonic())))
                (unit/'stdout.json').write_text(completed.stdout);(unit/'stderr.log').write_text(completed.stderr)
                completed.check_returncode();evidence=json.loads(completed.stdout)
                if evidence.get('status')!='ok':raise ValueError('hook did not verify success')
                if phase=='ready':
                    if evidence.get('next_n')!=expected_next_n or evidence.get('next_n_verified') is not True or evidence.get('page_bytes')!=4096:
                        raise ValueError('requested Next-N / 4KiB device configuration not verified')
                    if evidence.get('cpu_pinning_verified') is not True:raise ValueError('host/guest CPU mapping not verified')
                    if expected_device and (evidence.get('device_configuration_verified') is not True or
                        any(evidence.get('device_configuration',{}).get(k)!=v for k,v in expected_device.items())):
                        raise ValueError('requested device geometry/cache/latency not verified')
                    mode=command[command.index('--page_mode')+1] if '--page_mode' in command else ''
                    if mode in ['parallel-load','parallel-prefetch']:
                        width=int(command[command.index('-W')+1] if '-W' in command else command[command.index('--beamwidth')+1])
                        host_map=evidence.get('page_host_cpu_map',{})
                        guest_map=evidence.get('page_guest_cpu_map',{})
                        if host_map.get('status')!='ok' or host_map.get('domain')!='host' or guest_map.get('status')!='ok' or guest_map.get('domain')!='guest':
                            raise ValueError('parallel modes require host and guest CPU evidence')
                        if guest_map.get('pid')!=proc.pid or guest_map.get('mode')!=mode or guest_map.get('W')!=width or guest_map.get('H')!=width:
                            raise ValueError('guest placement evidence belongs to another run')
                        rows=host_map.get('rows',[])
                        if len(rows)!=width+1:raise ValueError('missing host mapping for main or a helper')
                        distinct_physical_cores(rows)
                        main=int(command[command.index('--search_first_cpu')+1])
                        helpers=([int(c) for c in command[command.index('--page_helper_cpus')+1].split(',')][:width]
                                 if '--page_helper_cpus' in command else list(range(int(command[command.index('--page_helper_cpu')+1]),int(command[command.index('--page_helper_cpu')+1])+width)))
                        if guest_map.get('main_vcpu')!=main or [r['vcpu'] for r in guest_map.get('helpers',[])]!=helpers or {r['vcpu'] for r in rows}!={main,*helpers}:
                            raise ValueError('placement evidence does not cover the selected CPUs')
                    if backend=='cmmh' and evidence.get('residency_verified') is not True:raise ValueError('backing residency not verified')
                if 'nand_snapshot' not in evidence:raise ValueError('hook must capture a NAND snapshot at every gate')
                snapshot=_nand.validate_snapshot(json.dumps(evidence['nand_snapshot']))
                if snapshot['device_prefetch_degree']!=expected_next_n or snapshot['page_bytes']!=4096:
                    raise ValueError('device counter snapshot contradicts Next-N/page-size verification')
                if backend=='cmmh' and (snapshot['femu_mode']!=6 or snapshot['cxl_skip_ftl']):
                    raise ValueError('CMM-H requires mode6 with FTL enabled')
                state['gates'].append({'phase':phase,'line':line.strip(),'evidence':str(unit/'stdout.json'),
                                       'sha256':hashlib.sha256(completed.stdout.encode()).hexdigest()});save()
                proc.stdin.write(reply+'\n');proc.stdin.flush()
                if phase=='measured':ready=False;measured+=1
        rc=proc.wait(timeout=max(1,deadline-time.monotonic()))
        if rc or ready or not measured:raise RuntimeError(f'incomplete application: exit={rc}, measured={measured}, pending={ready}')
        state['status']='COMPLETE';save()
    except BaseException as error:
        state.update(status='FAILED_OR_INTERRUPTED',error=repr(error));save()
        if proc and proc.poll() is None:
            proc.terminate()
            try:proc.wait(timeout=10)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
        raise
    finally:
        if proc:
            if proc.stdin:proc.stdin.close()
            if proc.stdout:proc.stdout.close()
    return state

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--hooks',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--backend',choices=['cmmh','ssd'],required=True)
    p.add_argument('--timeout',type=int,default=86400);p.add_argument('--expected-next-n',type=int,default=0)
    p.add_argument('--expected-device',type=Path,help='JSON object of required device configuration fields')
    p.add_argument('command',nargs=argparse.REMAINDER);a=p.parse_args()
    command=a.command[1:] if a.command[:1]==['--'] else a.command
    if not command:p.error('command required after --')
    run(command,json.loads(a.hooks.read_text()),a.output,a.backend,a.timeout,expected_next_n=a.expected_next_n,
        expected_device=json.loads(a.expected_device.read_text()) if a.expected_device else None)
if __name__=='__main__':main()
