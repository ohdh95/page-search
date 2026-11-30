#!/usr/bin/env python3
"""Run six fresh trace-OFF cells with the pinned native controller, then close VMs."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT=Path('/home/ohdh95/graduate_work')
REPO=ROOT/'page-search'
OUT=ROOT/'results/raw/IV-A-PageSearch/iv-a-pilot-20261130-a1'
PINNED='33492d1493370f03e6e40b1296cff0a8614ae1b2'
state=dict(status='RUNNING',completed_backends=[],backend=None,phase='preflight')
def now():return datetime.datetime.now(datetime.timezone.utc).isoformat()
def record(**values):
    state.update(values,updated_utc=now())
    p=OUT/'collection-status.json.tmp';p.write_text(json.dumps(state,indent=2)+'\n');p.replace(OUT/'collection-status.json')
def read(path):return json.loads(path.read_text()) if path.exists() else {}

controller=None
try:
    if (OUT/'collection-status.json').exists():raise FileExistsError('collection already attempted')
    os.sched_setaffinity(0,{24})
    state['started_utc']=now();record()
    assert subprocess.check_output(['git','-C',str(REPO),'rev-parse','HEAD'],text=True).strip()==PINNED
    assert hashlib.sha256((REPO/'build-native/page_search').read_bytes()).hexdigest()=='644190fae83fb1882e9163cae53e9ffb6428228e3a64fea2d6879f53ae02189b'
    for backend,count in [('cmmh',4),('ssd',2)]:
        manifest=read(OUT/'plans'/backend/'manifest.json')
        assert len(manifest['cells'])==count
        assert all(c['queries']==10000 and c['repetition']==1 and c['trace_count']==0 and not c['device_trace'] for c in manifest['cells'])
        record(backend=backend,phase='boot_and_stage')
        with (OUT/(backend+'-bootstrap.log')).open('x') as log:
            boot=subprocess.Popen([sys.executable,'-u','-B',str(OUT/'automation/boot_pilot_vm.py'),backend,'--execute'],stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        record(bootstrap_pid=boot.pid)
        deadline=time.monotonic()+1800
        while True:
            status=read(OUT/(backend+'-boot.json'))
            if status.get('status')=='ready':break
            if boot.poll() is not None or status.get('status')=='stopped':raise RuntimeError(backend+' bootstrap stopped; inspect preserved boot status and log')
            if time.monotonic()>deadline:raise TimeoutError(backend+' bootstrap deadline')
            time.sleep(1)
        session=OUT/(backend+'-session-a1')
        record(phase='performance',session=str(session))
        with (OUT/(backend+'-controller.log')).open('x') as log:
            controller=subprocess.Popen([sys.executable,'-u','-B',str(REPO/'scripts/run_native_iv_a.py'),'--config',str(OUT/(backend+'-config.json')),
                '--phase','performance','--output',str(session),'--execute'],cwd=REPO,stdout=log,stderr=subprocess.STDOUT)
        record(controller_pid=controller.pid)
        while controller.poll() is None:
            if boot.poll() is not None or read(OUT/(backend+'-boot.json')).get('status')!='ready':
                controller.send_signal(signal.SIGINT)
                controller.wait(timeout=180)
                raise RuntimeError(backend+' VM health/bootstrap failed during measurement')
            time.sleep(1)
        if controller.returncode:raise RuntimeError(backend+' measurement controller failed')
        controller=None
        assert read(session/'status.json')['status']=='COMPLETE'
        record(phase='closing_vm')
        (Path(status['runtime'])/'CLOSE_REQUEST').touch(exist_ok=False)
        if boot.wait(timeout=180):raise RuntimeError(backend+' clean close failed')
        assert read(OUT/(backend+'-boot.json'))['status']=='closed'
        state['completed_backends'].append(backend);record()
    record(status='COLLECTION_COMPLETE',phase='awaiting_analysis',finished_utc=now())
except BaseException as error:
    if controller and controller.poll() is None:
        controller.send_signal(signal.SIGINT)
        controller.wait(timeout=180)
    record(status='STOPPED',error=repr(error))
    raise
