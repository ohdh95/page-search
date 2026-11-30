"""Page Search FEMU controls; CMM-H pinning uses the authorized tmux pane."""
from pathlib import Path
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import resource
import shlex
import socket
import subprocess
import sys
import time

sys.dont_write_bytecode=True
ROOT=Path('/home/ohdh95/graduate_work')
OUT=ROOT/'results/raw/IV-A-PageSearch/iv-a-20261129-a1'
OLD=ROOT/'results/raw/ISPASS-07-PageSearch/pipeline-af-20261127-a1'
GUEST='/root/iv-a-20261129'
STAGE='/mnt/exp22-stage'
def module(name,file):
    spec=importlib.util.spec_from_file_location(name,ROOT/'scripts'/file)
    m=importlib.util.module_from_spec(spec);sys.modules[name]=m;spec.loader.exec_module(m);return m
R=module('page_femu_retained','run-page-pipeline-retained.py')
C,M,S=R.C,R.M,R.S
save=R.save
remote=C.remote
scp=M.scp
fetch=R.scp_from
NOTICE=R.NOTICE
Health=R.Health
VCPUS=[2,3,4,5,6,7,8,9,10,11,0,1,21,22,23,48]
CONTROL=[0,1,21,22,23,48,49,69,70,71]
ALL=sorted(set(VCPUS+CONTROL+list(range(12,21))))

def predecessor_complete():
    state=json.loads((OLD/'finalization-status.json').read_text())
    if state['status']!='complete':return False
    publication=json.loads((OLD/'publication.json').read_text())
    if not state['slack_delivery_confirmed'] or publication['status']!='pushed_and_verified':
        raise RuntimeError('predecessor publication/notification not verified')
    return True

def check_host():
    assert os.getuid()==1004 and os.uname().release=='6.4.6-cylon-dualslot-fix'
    assert int(Path('/proc/sys/kernel/tainted').read_text())==8196
    assert os.access('/dev/kvm',os.R_OK|os.W_OK)
    assert resource.getrlimit(resource.RLIMIT_MEMLOCK)[0]>=96<<30

def finish_previous_vm():
    assert predecessor_complete()
    with C.locked_client(R.RUNTIME) as (launch,pin,q):
        # Publication finished. No exact Page Search executable may remain.
        active=remote(['python3','-c',"import pathlib,json; print(json.dumps([p.name for p in pathlib.Path('/proc').iterdir() if p.name.isdigit() and (p/'comm').exists() and (p/'comm').read_text().strip() in ('page_search','read_microbench')]))"])
        assert json.loads(active)==[],active
        remote(['sync'])
        save(OUT/'predecessor-vm-transition.json',{'pid':pin['pid'],'runtime':str(R.RUNTIME),'publication':json.loads((OLD/'publication.json').read_text()),'action':'QMP quit after completed experiment','host_reboot':False})
        q.command('quit')
    for _ in range(100):
        if not Path('/proc',str(pin['pid'])).exists():return
        time.sleep(.1)
    raise RuntimeError('old QEMU did not exit')

class VM:
    def __init__(self,backend,latency,attempt=1):
        assert backend in ('ssd','cmmh') and latency in (0,20,40,80)
        self.backend,self.latency=backend,latency
        assert isinstance(attempt,int) and attempt>=1
        self.name=f'iv-a-{backend}-{latency}-a{attempt}'
        self.runtime=OUT/'runtime'/self.name
        self.socket=ROOT/'results/scratch/ivaq'/(self.name+'.qmp')
        self.path='/machine/peripheral/'+('femu-ssd' if backend=='ssd' else 'femu-cxlssd')
        self.q=None;self.tag=12000000

    def start(self):
        check_host();assert json.loads((OUT/'vm-preparation/COMPLETE.json').read_text())['status']=='PASS'
        assert not C.L.BASE.processes(),'another QEMU is running'
        self.runtime.mkdir();self.socket.parent.mkdir(parents=True,exist_ok=True)
        assert not self.socket.exists()
        old=json.loads((R.RUNTIME/'launch.json').read_text())
        args=old['qemu_argv'].copy();source=ROOT/'Cylon/worktrees/page-femu-20261128/CylonFEMU'
        binary=source/'build-page-femu/qemu-system-x86_64' if self.backend=='ssd' else Path(args[0])
        args[0]=str(binary);args[args.index('-name')+1]=self.name+',debug-threads=on'
        args[args.index('-drive')+1]=f'file={self.runtime}/os-overlay.qcow2,if=none,aio=threads,cache=writeback,format=qcow2,id=hd0'
        args[args.index('-qmp')+1]=f'unix:{self.socket},server=on,wait=off'
        i=next(i for i,a in enumerate(args) if a.startswith('femu,'))
        args[i]=args[i].replace('pg_rd_lat=40000',f'pg_rd_lat={self.latency*1000}')
        if self.backend=='ssd':
            props=args[i].split(',');props=[x for x in props if not x.startswith(('backend_dev=','bdev_offset=','hpa_base=','cxl_skip_ftl=','cxl-stats-map-digest='))]
            props=[{'id=femu-cxlssd':'id=femu-ssd','femu_mode=6':'femu_mode=1','bufsz_mb=4915':'bufsz_mb=0'}.get(x,x) for x in props]
            # nvme_rw forwards namespace slba/nlb to the FTL. Its8 sectors/page
            # assume512-byte sectors; Cylon's default4KiB control namespace
            # would give the wrong page mapping for actual NVMe data I/O.
            props.append('lba_index=0')
            args[i]=','.join(props)
            # Remove only the explicit CXL topology, retaining the same guest CPU/RAM/OS.
            for prefix in ('pxb-cxl,','cxl-rp,','cxl-type3,','cxl-fmw.'):
                j=next(j for j,a in enumerate(args) if a.startswith(prefix));del args[j-1:j+1]
            args[args.index('-machine')+1]='type=q35,accel=kvm'
            args[args.index('-L')+1]=str(source/'pc-bios')
        else:
            assert os.access('/dev/mem',os.R_OK|os.W_OK)
            assert subprocess.check_output(['getcap',str(binary)],text=True).strip()==str(binary)+' cap_sys_rawio=ep'
        values={k:int(v)*1024 for k,v in re.findall(r'Node 0 ([A-Za-z_()]+):\s*(\d+)\s+kB',Path('/sys/devices/system/node/node0/meminfo').read_text())}
        budget=values['MemFree']+max(0,values['Inactive(file)']-values['Dirty']-values['Writeback']-values['Shmem'])//2
        assert budget>=(208 if self.backend=='ssd' else 112)<<30,('node0 budget',budget)
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('127.0.0.1',8080));s.listen(1)
        seed=C.L.BASE.SEED
        chain=json.loads(subprocess.check_output(['qemu-img','info','--output=json','--backing-chain',str(seed)],text=True))
        assert all(not m.get('dirty-flag') and not m.get('format-specific',{}).get('data',{}).get('corrupt') for m in chain)
        subprocess.run(['qemu-img','create','-q','-f','qcow2','-F','qcow2','-b',str(seed),str(self.runtime/'os-overlay.qcow2')],check=True)
        self.launch=dict(schema='page-femu-vm/v1',qemu_argv=args,uid=os.getuid(),boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            binary_bytes=binary.stat().st_size,binary_mtime_ns=binary.stat().st_mtime_ns,backend=self.backend,read_us=self.latency,
            qmp=str(self.socket),name=self.name,guest_dram_gib=96,cache_mib=4915 if self.backend=='cmmh' else 0,source_seed=str(seed),seed_chain=chain,node0_budget=budget)
        save(self.runtime/'launch.json',self.launch)
        with (self.runtime/'qemu.log').open('x') as log:
            self.process=subprocess.Popen(['numactl','--all','--physcpubind='+','.join(map(str,ALL)),'--membind=0',*args],cwd=self.runtime,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        self.pid=self.process.pid
        for _ in range(600):
            if self.process.poll() is not None:raise RuntimeError('QEMU launch failed: '+str(self.runtime/'qemu.log'))
            if self.socket.exists():
                try:
                    remote(['true'],timeout=12);break
                except subprocess.SubprocessError:pass
            time.sleep(1)
        else:raise RuntimeError('guest boot timeout')
        cpus=C.L.BASE.pin_cpus(self.socket,self.pid,os.getuid(),self.name)
        assert sorted(r['cpu-index'] for r in cpus)==list(range(16))
        tasks={int(p.name):(p/'comm').read_text().strip() for p in Path(f'/proc/{self.pid}/task').iterdir()}
        ftl=[tid for tid,name in tasks.items() if name=='FEMU-FTL-Thread']
        pollers=sorted(set(map(int,re.findall(r'FEMU-NVMe-Poller-TID:\s*(\d+)',(self.runtime/'qemu.log').read_text()))))
        assert len(ftl)==1 and len(pollers)==8,(ftl,pollers)
        mapping={r['thread-id']:[VCPUS[r['cpu-index']]] for r in cpus}
        mapping[ftl[0]]=[12];mapping.update({tid:[cpu] for tid,cpu in zip(pollers,range(13,21))})
        mapping.update({tid:CONTROL for tid in tasks if tid not in mapping})
        if self.backend=='cmmh':
            # A capability-bearing QEMU requires privileged host affinity
            # control even though its process owner is the ordinary user.
            # The existing authenticated pane runs one exact pin operation;
            # authentication is never renewed and no privileged service stays.
            request=dict(pid=self.pid,owner_uid=os.getuid(),affinities=mapping,recorded_executable=str(binary),
                process_start_ticks=int(Path(f'/proc/{self.pid}/stat').read_text().split(') ',1)[1].split()[19]))
            save(self.runtime/'pin-request.json',request)
            session=json.loads((OUT/'vm-preparation/session.json').read_text())
            p=Path('/proc')/str(session['pane']['pid']);fields=(p/'stat').read_text().split(') ',1)[1].split()
            scope=dict(owner_uid=os.getuid(),boot_id=self.launch['boot_id'],binary=str(binary),binary_bytes=binary.stat().st_size,
                binary_mtime_ns=binary.stat().st_mtime_ns,authorized_pane=dict(pid=session['pane']['pid'],start_ticks=int(fields[19]),tty_nr=int(fields[4])),
                runtimes={self.name:dict(qemu_argv=args,qmp=str(self.socket))})
            save(OUT/'pin-scope.json',scope)
            command=shlex.join(['sudo','-n','/usr/bin/python3','-B',str(ROOT/'scripts/iv_a_pin.py'),'--runtime',self.name])
            command+=' > '+shlex.quote(str(self.runtime/'privileged-pin.json'))+' 2> '+shlex.quote(str(self.runtime/'privileged-pin.stderr'))
            command+='; printf \'%s\\n\' "$?" > '+shlex.quote(str(self.runtime/'pin-exit.txt'))
            subprocess.run(['tmux','-L','iv-a-page-search','send-keys','-t','%0','-l',command],check=True)
            subprocess.run(['tmux','-L','iv-a-page-search','send-keys','-t','%0','Enter'],check=True)
            deadline=time.monotonic()+90
            while not (self.runtime/'pin-exit.txt').exists():
                assert int(Path('/proc/sys/kernel/tainted').read_text())==8196
                if time.monotonic()>deadline:raise RuntimeError('scoped CMM-H pinning timed out; inspect authorized pane')
                time.sleep(.5)
            if int((self.runtime/'pin-exit.txt').read_text()):
                raise RuntimeError('scoped CMM-H pinning failed; inspect privileged-pin.stderr; no sudo renewal')
            evidence=json.loads((self.runtime/'privileged-pin.json').read_text())
            assert evidence['status']=='PASS' and evidence['pid']==self.pid and evidence['runtime']==self.name
            mapping={int(t):v for t,v in evidence['affinities'].items()}
        else:
            for tid,cpus in mapping.items():
                try:os.sched_setaffinity(tid,cpus)
                except ProcessLookupError:
                    if len(cpus)==1:raise
        assert all(os.sched_getaffinity(tid)==set(cpus) for tid,cpus in mapping.items() if len(cpus)==1)
        self.pin=dict(pid=self.pid,owner_uid=os.getuid(),affinities=mapping,verified=True,recorded_executable=str(binary),
            process_start_ticks=int(Path(f'/proc/{self.pid}/stat').read_text().split(') ',1)[1].split()[19]),thread_names=tasks)
        save(self.runtime/'pinning.json',self.pin)
        C.AUTH.BINARY=binary
        self.q=C.AuthenticatedQMP(self.socket,self.launch,self.pin)
        assert self.q.command('query-name')['name']==self.name
        assert remote(['uname','-r']).decode().strip()=='6.4.6'
        if self.backend=='cmmh':
            prep=module('page_femu_guest_prep','run-cylon-dualslot-smoke.py').GUEST_PREPARE
            (self.runtime/'guest-memory-prepare.log').write_bytes(remote(['python3','-c',prep,'fresh'],timeout=900))
        remote(['sh','-eu','-c',f'mkdir -p {STAGE}; mountpoint -q {STAGE} || mount -t 9p -o trans=virtio,version=9p2000.L,ro exp22stage {STAGE}; mkdir -m 700 {GUEST}'])
        mount=remote(['findmnt','-rn','-M',STAGE,'-o','SOURCE,FSTYPE,OPTIONS']).decode().split()
        assert mount[:2]==['exp22stage','9p'] and 'ro' in mount[2].split(',')
        remote(['sysctl','-w','kernel.numa_balancing=0'])
        scp(ROOT/'page-search/build/page_search',GUEST+'/page_search')
        for name in ('q10000-query.u8bin','q10000-gt.bin','q32-query.u8bin','q32-gt.bin'):
            scp(OLD/'inputs'/name,GUEST+'/'+name)
        pairs={'partition.bin':'starling_bnf16_part.bin','pq_pivots.bin':'margo_pq_pivots.bin','pq_compressed.bin':'margo_pq_compressed.bin'}
        for suffix,target in pairs.items():remote(['ln','-s',STAGE+'/exp28-native-a1/'+target,GUEST+'/bnf_'+suffix])
        if self.backend=='cmmh':remote(['ln','-s',STAGE+'/exp28-native-a1/starling_bnf16_disk.index',GUEST+'/bnf_disk.index'])
        guestsha=remote(['sha256sum',GUEST+'/page_search']).decode().split()[0]
        assert guestsha==hashlib.sha256((ROOT/'page-search/build/page_search').read_bytes()).hexdigest()
        save(self.runtime/'guest-ready.json',{'kernel':'6.4.6','mount':mount,'ann_sha256':guestsha,'backend':self.backend})
        return self

    def stats(self,unit,name,clear=False):
        if self.backend=='cmmh':
            self.tag+=1;return C.window_stats(self.q,self.runtime,'v2',self.tag,unit/name,quiesced=True)
        value=json.loads(self.q.command('qom-get',{'path':self.path,'property':'page-femu'}))
        if clear:self.q.command('qom-set',{'path':self.path,'property':'page-femu','value':'reset'})
        result=dict(demand=value['demand'],prefetch=0,total=value['demand']+value['gc_reads'],
                    unmapped_programs=value['unmapped_reads'],raw=value)
        save(unit/(name+'.json'),result);return result

    def cold(self,unit):
        self.stats(unit,'discard',clear=True)
        if self.backend=='cmmh':C.clear(quiesced=True)
        value=self.stats(unit,'zero')
        assert value['total']==0 and value['unmapped_programs']==0
        if self.backend=='cmmh':assert value['raw']['resident_pages']==0
        else:assert value['raw']['programs']==value['raw']['gc_programs']==value['raw']['erases']==0

    def timing(self,us):
        assert self.backend=='ssd'
        self.q.command('qom-set',{'path':self.path,'property':'page-femu','value':'timing:'+str(us*1000)})
        value=json.loads(self.q.command('qom-get',{'path':self.path,'property':'page-femu'}))
        assert (value['read_ns'],value['program_ns'],value['erase_ns'],value['channel_ns'])==(us*1000,200000,2000000,0)
        self.latency=us;return value

    def trace(self,action,path=None):
        if self.backend=='cmmh':return C.trace(self.q,action,path,2000000,quiesced=True)
        self.q.command('qom-set',{'path':self.path,'property':'page-femu','value':('start:'+str(path)) if action=='start' else action})
        return json.loads(self.q.command('qom-get',{'path':self.path,'property':'page-femu'}))

    def validate(self):
        C.AUTH.BINARY=Path(self.launch['qemu_argv'][0]);C.AUTH.authenticate_process(self.pid,os.getuid(),self.launch,self.pin)
        assert all(os.sched_getaffinity(int(t))==set(c) for t,c in self.pin['affinities'].items() if len(c)==1)
        assert int(Path('/proc/sys/kernel/tainted').read_text())==8196

    def close(self):
        self.validate();remote(['sync']);self.q.command('quit');self.q.close()
        if hasattr(self,'process'):assert self.process.wait(timeout=60)==0
        else:
            for _ in range(600):
                p=Path('/proc',str(self.pid))
                if not p.exists() or (p/'stat').read_text().split(') ',1)[1].split()[0]=='Z':break
                time.sleep(.1)
            else:raise RuntimeError('QEMU did not exit after quit')
        save(self.runtime/'closed.json',{'clean':True,'host_reboot':False})


def attach(backend):
    state=json.loads((OUT/(backend+'-boot.json')).read_text())
    assert state['status']=='ready'
    vm=VM.__new__(VM);vm.backend=backend;vm.latency=40;vm.runtime=Path(state['runtime'])
    vm.launch=json.loads((vm.runtime/'launch.json').read_text());vm.pin=json.loads((vm.runtime/'pinning.json').read_text())
    vm.pid=vm.pin['pid'];vm.name=vm.launch['name'];vm.socket=Path(vm.launch['qmp']);vm.tag=12000000
    vm.path='/machine/peripheral/'+('femu-cxlssd' if backend=='cmmh' else 'femu-ssd')
    C.AUTH.BINARY=Path(vm.launch['qemu_argv'][0]);vm.q=C.AuthenticatedQMP(vm.socket,vm.launch,vm.pin)
    assert vm.q.command('query-status')['status']=='running';vm.validate()
    return vm
