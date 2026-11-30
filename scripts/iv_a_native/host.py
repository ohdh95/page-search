"""Bridge to the inspected research host's versioned native controls.

No VM boot, sudo, affinity mutation or firmware changes. Attach only to an
already prepared runtime and verify its identity on every measurement boundary.
"""
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import shlex
import subprocess
import sys
import time
from .counters import save
from .plan import helper_count
from verify_page_cpu_map import host as verify_host_cpus


def fields(line):
    pairs=re.findall(r'(\w+)=("(?:[^"\\]|\\.)*"|[^\s]+)',line)
    if len({k for k,v in pairs})!=len(pairs):raise ValueError('duplicate protocol field')
    return {k:json.loads(v) if v.startswith('"') else v for k,v in pairs}


def load_module(name,path):
    spec=importlib.util.spec_from_file_location(name,path);module=importlib.util.module_from_spec(spec)
    sys.modules[name]=module;spec.loader.exec_module(module);return module


class Protocol:
    gates={'SESSION_NEXT','CMMH_READY','SSD_READY','SEARCH_MEASURED','SESSION_SAVED','PROBE_READY','PROBE_MEASURED'}
    def __init__(self,stream):self.stream=stream
    @property
    def pid(self):return self.stream.pid
    @property
    def lines(self):return self.stream.lines
    def expect(self,marker,timeout=120):
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            try:line=self.stream.queue.get(timeout=min(10,max(.01,deadline-time.monotonic())))
            except queue.Empty:continue
            if line is None:raise RuntimeError('application exited before '+marker)
            self.stream.lines.append(line)
            first=line.split()[0] if line.split() else ''
            if first=='PAPER06_GUEST_PID':self.stream.pid=int(fields(line)['pid'])
            if first in self.gates:
                if first!=marker:raise ValueError('out-of-order gate: '+first+'; expected '+marker)
                return fields(line)
        raise TimeoutError('waiting for '+marker)
    def latest(self,marker):
        for line in reversed(self.lines):
            if line.startswith(marker+' '):return fields(line)
        raise ValueError('missing '+marker)
    def send(self,text):self.stream.send(text)
    def close(self,failed):self.stream.close(failed)


class ResearchHost:
    def __init__(self,config,out):
        self.config=config;self.backend=config['backend'];self.runtime=Path(config['runtime']).resolve();self.out=Path(out)
        root=Path(config['research_workspace']).resolve();self.root=root
        manifest=json.loads(Path(config['host_dependencies']).read_text())
        for name,digest in manifest['sha256'].items():
            if hashlib.sha256((root/name).read_bytes()).hexdigest()!=digest:raise ValueError('research host dependency changed: '+name)
        sys.dont_write_bytecode=True
        self.C=load_module('iv_a_native_control',root/'scripts/ispass01-control.py')
        self.S=load_module('iv_a_native_stream',root/'scripts/paper06-stream.py')
        self.CPU=load_module('iv_a_native_cpu',root/'scripts/ispass03-thread-cpu.py')
        for module in list(sys.modules.values()):
            path=getattr(module,'__file__',None)
            if path and Path(path).resolve().is_relative_to(root/'scripts'):
                rel=str(Path(path).resolve().relative_to(root))
                if rel not in manifest['sha256']:raise ValueError('unrecorded loaded host dependency: '+rel)
        self.launch=json.loads((self.runtime/'launch.json').read_text());self.pin=json.loads((self.runtime/'pinning.json').read_text())
        self.pid=self.pin['pid'];self.q=None;self.lock=None
        if self.launch['backend']!=self.backend or self.launch['uid']!=os.getuid() or os.getuid()==0 or self.pin['owner_uid']!=os.getuid():
            raise ValueError('runtime backend/ordinary owner mismatch')
        if self.runtime.stat().st_uid!=os.getuid() or self.launch['boot_id']!=Path('/proc/sys/kernel/random/boot_id').read_text().strip():
            raise ValueError('stale or foreign runtime')
        self.C.AUTH.BINARY=Path(self.launch['qemu_argv'][0])
        self.path='/machine/peripheral/'+('femu-cxlssd' if self.backend=='cmmh' else 'femu-ssd')
        self.lock=open(self.launch['qmp']+'.ispass01.lock','a');fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:
            self.q=self.C.AuthenticatedQMP(Path(self.launch['qmp']),self.launch,self.pin)
            self.validate()
            save(self.out/'runtime-launch.json',self.launch);save(self.out/'runtime-pinning.json',self.pin)
            save(self.out/'external-dependencies.json',manifest)
            provenance=json.loads(Path(config['device_provenance']).read_text())
            if hashlib.sha256(Path(self.launch['qemu_argv'][0]).read_bytes()).hexdigest()!=provenance['binary_sha256']:
                raise ValueError('device binary differs from supplied source/build provenance')
            save(self.out/'device-provenance.json',provenance)
        except BaseException:self.close();raise
    def property(self,name):return dict(path=self.path,property=name)
    def remote(self,args,timeout=120):return self.C.remote(args,timeout=timeout)
    def validate(self):
        self.C.AUTH.authenticate_process(self.pid,os.getuid(),self.launch,self.pin)
        if self.q.command('query-name')['name']!=self.launch['name'] or self.q.command('query-status')['status']!='running':
            raise ValueError('wrong VM name or non-running VM')
        if int(Path('/proc/sys/kernel/tainted').read_text())!=self.config['expected_host_taint']:
            raise ValueError('host health baseline changed')
        for tid,mask in self.pin['affinities'].items():
            try:actual=os.sched_getaffinity(int(tid))
            except ProcessLookupError:
                if len(mask)==1:raise
                continue
            if actual!=set(mask):raise ValueError('runtime affinity changed')
    def verify_configuration(self,unit):
        self.validate();expected=self.config['expected_device'];actual={}
        if self.backend=='cmmh':
            # The validated normal-timing command sets the live sp timing values.
            receipt=self.C.delay(False,quiesced=True);save(Path(unit)/'normal-timing-control.json',receipt)
            properties=['femu_mode','devsz_mb','secsz','secs_per_pg','nchs','luns_per_ch','pg_rd_lat','bufsz_mb','buffer_way','replacement','prefetch_degree','cxl_skip_ftl']
            raw={name:self.q.command('qom-get',self.property(name)) for name in properties}
            if raw['femu_mode']!=6 or raw['cxl_skip_ftl'] or raw['replacement']!=2:raise ValueError('wrong CMM-H engine/path/policy')
            actual=dict(engine='v2',device_mib=raw['devsz_mb'],page_bytes=raw['secsz']*raw['secs_per_pg'],channels=raw['nchs'],
                luns_per_channel=raw['luns_per_ch'],nand_read_us=raw['pg_rd_lat']/1000,cache_mib=raw['bufsz_mb'],
                cache_ways=1<<raw['buffer_way'],cache_policy='FIFO',next_n=raw['prefetch_degree'])
        else:
            self.q.command('qom-set',dict(self.property('page-femu'),value='timing:'+str(int(expected['nand_read_us']*1000))))
            raw=json.loads(self.q.command('qom-get',self.property('page-femu')))
            if raw['schema']!='page-femu-nand/v1' or raw['trace_enabled']:raise ValueError('wrong SSD API or leftover trace')
            actual=dict(engine='page-femu',device_mib=raw['pages']*raw['page_bytes']//(1<<20),page_bytes=raw['page_bytes'],
                channels=raw['channels'],luns_per_channel=raw['luns_per_channel'],nand_read_us=raw['read_ns']/1000,
                device_data_cache=raw['device_data_cache'],next_n=raw['prefetch'])
        if any(actual.get(k)!=v for k,v in expected.items()):raise ValueError('actual device configuration differs: '+repr(actual))
        evidence=dict(status='ok',configuration_verified=True,expected=expected,actual=actual,raw=raw,
            timing_scope='live normal timing command plus configured read latency; native smoke also checks modeled service intervals')
        save(Path(unit)/'device-configuration.json',evidence);return evidence
    def placement(self,stream,cell,unit):
        config=self.config;H=helper_count(cell['mode'],cell['W']);helpers=config.get('helper_cpus',[])[:H]
        # Park persistent staging/library threads on spare guest CPUs; never
        # modify search/helper affinity here (the application owns those).
        spare=[c for c in config.get('auxiliary_guest_cpus',range(5,16)) if c not in [config['main_cpu'],*helpers]]
        pin_aux='import os,json,pathlib,sys;p=int(sys.argv[1]);cpus=json.loads(sys.argv[2]);tasks={int(t.name):(t/"comm").read_text().strip() for t in pathlib.Path(f"/proc/{p}/task").iterdir()};others=sorted(t for t,n in tasks.items() if t!=p and n!="ps-prefetch" and not n.startswith("ps-read-"));assert len(others)<=len(cpus);[(os.sched_setaffinity(t,{c})) for t,c in zip(others,cpus)];print(json.dumps({t:sorted(os.sched_getaffinity(t)) for t in others}))'
        aux=json.loads(self.remote(['python3','-c',pin_aux,str(stream.pid),json.dumps(spare)]))
        verifier=Path(__file__).resolve().parents[1]/'verify_page_cpu_map.py'
        guest=json.loads(self.remote(['python3','-c',verifier.read_text(),'guest','--pid',str(stream.pid),'--mode',cell['mode'],
            '--width',str(cell['W']),'--main-cpu',str(config['main_cpu']),'--helper-cpus',','.join(map(str,helpers)),
            '--expected-comm',Path(config['guest_binary']).name[:15]]))
        cpus=self.q.command('query-cpus-fast');save(Path(unit)/'query-cpus-fast.json',cpus)
        tasks={int(p.name):(p/'comm').read_text().strip() for p in Path(f'/proc/{self.pid}/task').iterdir()}
        ftl=[tid for tid,name in tasks.items() if name=='FEMU-FTL-Thread']
        pollers=sorted(set(map(int,re.findall(r'FEMU-NVMe-Poller-TID:\s*(\d+)',(self.runtime/'qemu.log').read_text()))))
        if len(ftl)!=1 or len(pollers)!=8:raise ValueError('FTL/poller identity unavailable')
        reserved=[];controls=[]
        for tid in ftl+pollers:
            mask=os.sched_getaffinity(tid)
            if len(mask)!=1:raise ValueError('FTL/poller not pinned')
            reserved.extend(mask);controls.append(dict(tid=tid,host_cpu=next(iter(mask))))
        host=verify_host_cpus(self.pid,cpus,config['main_cpu'],helpers,reserved)
        backing=stream.latest('CMMH_BACKING') if self.backend=='cmmh' else None
        request=dict(pid=stream.pid,binary=config['guest_binary'],backend=self.backend,graph=config['graph'],backing=backing,
            cmmh_node=config.get('cmmh_node'),dram_node=config['dram_node'],cmmh_gpa_base=config.get('cmmh_gpa_base'),cmmh_bytes=config.get('cmmh_bytes'),
            sample_all_pages=config.get('sample_all_pages',False))
        memory=json.loads(self.remote(['python3','-c',Path(__file__).with_name('guest_memory.py').read_text(),json.dumps(request)]))
        result=dict(status='ok',guest=guest,host=host,ftl_pollers=controls,memory=memory,auxiliary_guest_affinities=aux)
        save(Path(unit)/'placement.json',result);return result
    def upload(self,source,target):
        script='import sys;f=open(sys.argv[1],"xb");f.write(sys.stdin.buffer.read());f.close()'
        with Path(source).open('rb') as f:
            subprocess.run([*self.C.TRANSPORT.ssh_argv(),shlex.join(['python3','-c',script,target])],stdin=f,check=True,timeout=120)
    def fetch(self,source,target):
        with Path(target).open('xb') as f:f.write(self.remote(['cat','--',source]))
    def stream(self,args,binary,directory):return Protocol(self.S.Stream(self.C,args,binary,Path(directory)))
    def cpu(self):return self.CPU.snapshot(self.pid,'host')
    def close(self):
        if self.q:self.q.close();self.q=None
        if self.lock:self.lock.close();self.lock=None
