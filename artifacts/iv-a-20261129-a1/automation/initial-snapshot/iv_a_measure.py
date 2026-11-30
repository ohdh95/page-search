"""IV-A measured gates: only a prepared, authenticated Cylon/FEMU VM."""
from iv_a_device import *
import csv
import struct
import statistics

sys.path.insert(0,str(ROOT/'page-search/scripts'))
import analyze_iv_a as ANALYZE

VERIFY=r'''
import json,os,pathlib,re,sys
pid=int(sys.argv[1]);backend=sys.argv[2];index=sys.argv[3];p=pathlib.Path('/proc')/str(pid)
assert (p/'exe').resolve()==pathlib.Path(sys.argv[4])
status=(p/'status').read_text();assert int(re.search(r'VmSwap:\s*(\d+)',status)[1])==0
assert os.sched_getaffinity(pid)=={0}
maps=(p/'numa_maps').read_text().splitlines();found=[]
if backend=='ssd':
 assert all(int(n)==0 for line in maps for n,count in re.findall(r'\bN(\d+)=(\d+)',line) if int(count)>0)
 for f in (p/'fd').iterdir():
  try:target=os.readlink(f)
  except FileNotFoundError:continue
  if target==index:
   flags=int(re.search(r'flags:\s*([0-7]+)',(p/'fdinfo'/f.name).read_text())[1],8)
   assert flags&os.O_DIRECT
   found.append({'fd':f.name,'flags':flags,'path':target})
 assert len(found)==1,found
print(json.dumps({'pid':pid,'backend':backend,'cpu':sorted(os.sched_getaffinity(pid)),
 'fds':found,'numa_maps':maps,'status':status,'vmstat':pathlib.Path('/proc/vmstat').read_text(),
 'meminfo':pathlib.Path('/proc/meminfo').read_text(),'pressure':pathlib.Path('/proc/pressure/memory').read_text()}))
'''

# Reuse the validated PFN/NUMA inspection, adapting only the new fixed helper name.
PIN=M.GUEST_PIN.replace("{int(m[1]):tid for tid,name in tasks.items() if (m:=re.fullmatch(r'cmmh-beam-(\\d+)',name))}","{0:tid for tid,name in tasks.items() if name=='ps-prefetch'}")
PIN=PIN.replace("root=pathlib.Path('/proc')/str(pid)","expected_node=int(sys.argv[8]);root=pathlib.Path('/proc')/str(pid)")
PIN=PIN.replace('assert 0x2290000000<=gpa<0x2290000000+(96<<30)',"assert (0x2290000000<=gpa<0x2290000000+(96<<30)) == (expected_node==1)")
PIN=PIN.replace("numa=[x for x in (root/'numa_maps').read_text().splitlines() if x.split()[0]==format(addr,'x')]","vma=next(int(x.split('-')[0],16) for x in (root/'maps').read_text().splitlines() if int(x.split('-')[0],16)<=addr<int(x.split('-')[1].split()[0],16))\n numa=[x for x in (root/'numa_maps').read_text().splitlines() if x.split()[0]==format(vma,'x')]")
PIN=PIN.replace('nodes.get(1,0)>0 and all(k==1 or v==0 for k,v in nodes.items())','nodes.get(expected_node,0)>0 and all(k==expected_node or v==0 for k,v in nodes.items())')


def pin_backing(stream,binary,H,backing,node,index,stage=False):
    return json.loads(remote(['python3','-c',PIN,str(stream.pid),binary,str(H),str(int(stage)),
                              backing['address'] if backing else '0',backing['active_bytes'] if backing else '0',index,str(node)],timeout=60))


def e0(vm,repeat):
    out=OUT/'e0'/f'r{repeat}';out.mkdir(parents=True);guest=GUEST+f'/e0-r{repeat}'
    remote(['mkdir','-m','700',guest]);binary=GUEST+'/page_prepare_microbench';scp(ROOT/'page-search/build/page_prepare_microbench',binary)
    cmd=['env','OMP_NUM_THREADS=1','OMP_DYNAMIC=FALSE','OMP_WAIT_POLICY=PASSIVE','KMP_BLOCKTIME=0','MKL_NUM_THREADS=1',
         'numactl','--physcpubind=0-11','--membind=0',binary,'1','0','0','1',guest+'/run','--gated']
    save(out/'command.json',cmd);stream=None;results=[]
    try:
        # Setup program/map writes are outside the measured windows.
        save(out/'staging-fast.json',C.delay(True,quiesced=True))
        stream=S.Stream(C,cmd,binary,out)
        for case in ['main','helper','dram']:
            ready=M.fields(stream.until('E0_READY',120));assert ready['case']==case
            unit=out/case;unit.mkdir();backing=M.latest(stream.lines,'CMMH_BACKING')
            save(unit/'backing.json',backing)
            placement=pin_backing(stream,binary,int(case=='helper'),backing,0 if case=='dram' else 1,guest+'/run_input.bin')
            save(unit/'placement.json',placement);save(unit/'normal40us.json',C.delay(False,quiesced=True))
            vm.cold(unit);save(unit/'trace-start.json',vm.trace('start',unit/'device-trace.csv'))
            stream.send('GO');assert M.fields(stream.until('E0_PREPARED',120))['case']==case
            first=vm.stats(unit,'first-touch-window');stream.send('PROBE')
            assert M.fields(stream.until('E0_MEASURED',120))['case']==case
            probe=vm.stats(unit,'different-line-window');save(unit/'trace-stop.json',vm.trace('stop'))
            for value in [first,probe]:assert value['prefetch']==value['unmapped_programs']==0,value
            expected=0 if case=='dram' else 1
            assert first['total']==expected and probe['total']==0,(case,first,probe)
            analysis,reads=M.A.analyze(unit/'device-trace.csv')
            assert len(reads)==expected
            assert all(r['model_service_duration_ns']==40000 for r in reads)
            if reads:
                lpn=next(r['lpn'] for r in placement['pfn_samples'] if r['file_page']==1)
                assert reads[0]['page_id']==lpn,(reads[0],lpn)
            save(unit/'device-analysis.json',analysis)
            results.append(dict(case=case,first_touch_nand_reads=first['total'],different_line_nand_reads=probe['total'],
                                expected=f'{expected}/0',status='PASS',counter_semantics='read-and-reset window counters; no reset within either measured interval'))
            stream.send('SAVE')
        stream.close(False);stream=None
        fetch(guest+'/run_e0.jsonl',out/'timings.jsonl')
        for case in ['main','helper','dram']:
            for suffix in ['queries.csv','trace.csv']:fetch(guest+'/run_'+case+'_'+suffix,out/(case+'_'+suffix))
        save(out/'summary.json',dict(status='PASS',results=results))
        print('E0_PASS',repeat,flush=True);return results
    finally:
        if stream:stream.close(True)


def logical_trace(path):
    with Path(path).open() as f:
        return [(e['query_id'],e['beam_id'],e['event'],e['page_id'],e['node_id'],e['slot']) for e in csv.DictReader(f)
                if e['event'] in ['frontier_select','remaining_exact','extra_expand','seed_expand','topk']]


def measure(vm,item,reference=None,session=None):
    label=item['label'];out=OUT/'runs'/label;out.mkdir(parents=True)
    guest=GUEST+'/'+label
    if session:guest=session['guest']
    else:remote(['mkdir','-m','700',guest])
    save(out/'plan.json',item)
    binary=GUEST+'/page_search';prefix=GUEST+'/bnf';mode=item['mode'];H=int(mode.startswith('helper-'))
    count=item['queries'];assert count in (32,10000)
    command=['env','OMP_NUM_THREADS=1','OMP_DYNAMIC=FALSE','OMP_WAIT_POLICY=PASSIVE','MKL_NUM_THREADS=1',
        'MKL_DYNAMIC=FALSE','OPENBLAS_NUM_THREADS=1','KMP_BLOCKTIME=0','numactl','--physcpubind=0-11','--membind=0',binary,
        '--storage_backend',vm.backend,'--data_type','uint8','--dist_fn','l2','--index_path_prefix',prefix,
        '--disk_file_path',prefix+'_disk.index','--query_file',GUEST+f'/q{count}-query.u8bin','--gt_file',GUEST+f'/q{count}-gt.bin',
        '--index_layout','partition','--search_mode','page','--page_mode',mode,'--result_path',guest+'/run',
        '--search_first_cpu','0','--num_nodes_to_cache','0','--mem_L','0','--use_sq','0','--use_ratio','1.0',
        '--measurement_wait_for_go','--measurement_wait_for_save','-T','1','-W',str(item['W']),'-K','10','-L','300']
    if vm.backend=='cmmh':command+=['--cmmh_numa_node','1']
    else:command+=['--ssd_cache_mib','0']
    if H:command+=['--page_helper_cpu','1']
    if item.get('trace_count'):command+=['--search_trace','--trace_first',str(item.get('trace_first',0)),'--trace_count',str(item['trace_count'])]
    if session:command=session['command']
    save(out/'command.json',command)
    state=dict(status='running',phase='loading',plan=item,controller_pid=os.getpid(),runtime=str(vm.runtime))
    save(out/'STATUS.json',state);stream=None;trace_active=False
    try:
        with Health(8196,vm.runtime/'qemu.log') as health:
            vm.validate();health.check()
            if vm.backend=='cmmh':save(out/'fast-staging.json',C.delay(True,quiesced=True))
            if session:
                stream=session['stream']
                assert M.fields(stream.until('SESSION_NEXT',600))['pass']==label
                stream.send('LOAD')
            else:stream=S.Stream(C,command,binary,out)
            if vm.backend=='cmmh' and (not session or session['first']):
                stream.until('CMMH_STAGE_BEGIN',300)
                save(out/'stage-affinity.json',pin_backing(stream,binary,H,None,1,prefix+'_disk.index',stage=True))
            ready=M.fields(stream.until('CMMH_READY' if vm.backend=='cmmh' else 'SSD_READY',14400));assert int(ready['L'])==300
            health.check();vm.validate()
            if vm.backend=='cmmh':
                backing=M.latest(stream.lines,'CMMH_BACKING');save(out/'backing.json',backing)
                assert backing['numa_node']=='1'
                placement=pin_backing(stream,binary,H,backing,1,prefix+'_disk.index');save(out/'placement.json',placement)
                if session:
                    if 'pfns' in session:assert session['pfns']==placement['pfn_samples']
                    session['pfns']=placement['pfn_samples']
                    assert backing['generation']=='1'
                save(out/'normal40us.json',C.delay(False,quiesced=True))
            else:
                pin=r'import os,pathlib,sys; p=int(sys.argv[1]); others=sorted(int(t.name) for t in pathlib.Path(f"/proc/{p}/task").iterdir() if int(t.name)!=p); assert len(others)<=7; os.sched_setaffinity(p,{0}); [(os.sched_setaffinity(t,{i+5})) for i,t in enumerate(others)]'
                remote(['python3','-c',pin,str(stream.pid)])
                save(out/'normal40us.json',vm.timing(40))
            actual_index=prefix+'_disk.index' if vm.backend=='cmmh' else '/mnt/page-femu/bnf_disk.index'
            verify=lambda:json.loads(remote(['python3','-c',VERIFY,str(stream.pid),vm.backend,actual_index,binary]))
            save(out/'guest-before.json',verify());vm.cold(out)
            if item.get('device_trace'):
                save(out/'trace-start.json',vm.trace('start',out/'device-trace.csv'));trace_active=True
            before=M.host_cpu(vm.pid);save(out/'host-before.json',before)
            state['phase']='measuring';save(out/'STATUS.json',state)
            print('MEASURING',label,flush=True);stream.send('GO')
            end=M.fields(stream.until('SEARCH_MEASURED',14400));assert int(end['L'])==300 and int(end['query_count'])==count
            save(out/'measurement-end.json',end)
            after=M.host_cpu(vm.pid);save(out/'host-after.json',after);save(out/'host-cpu-delta.json',M.CPU.compare(before,after))
            if trace_active:save(out/'trace-stop.json',vm.trace('stop'));trace_active=False
            nand=vm.stats(out,'nand-window',clear=True);save(out/'nand-common.json',nand)
            assert nand['prefetch']==nand['unmapped_programs']==0
            if vm.backend=='ssd':
                assert all(nand['raw'][k]==0 for k in ['gc_reads','programs','gc_programs','erases','nvme_writes'])
                assert nand['raw']['read_ns']==40000
            save(out/'guest-after.json',verify());health.check()
            stream.send('SAVE')
            if session:
                assert M.fields(stream.until('SESSION_SAVED',180))['pass']==label
                session['first']=False
            else:stream.close(False)
            stream=None
            stem=out/'run_300'
            for suffix in ['queries.csv','metadata.json','idx_uint32.bin','dists_float.bin']+(['trace.csv'] if item.get('trace_count') else []):
                fetch(guest+('/run_'+label if session else '/run')+'_300_'+suffix,Path(str(stem)+'_'+suffix))
            summary=ANALYZE.summarize(stem,compare=reference)
            meta,rows=ANALYZE.read(stem)
            assert meta['H']==H and meta['W']==item['W'] and meta['page_mode']==mode and meta['search_cpu_affinities']==['0']
            assert meta['helper_cpu_affinities']==(['1'] if H else [])
            if vm.backend=='cmmh':assert meta['sector_scratch_bytes']==meta['last_pages_bytes']==0
            assert len(rows)==count and meta['recall_percent'] is not None
            summary['phase_mean_us']['other_us']=statistics.mean(float(r['latency_us'])-sum(float(r[k]) for k in ANALYZE.PHASES) for r in rows)
            summary['nand']=dict(total=nand['total'],total_per_query=nand['total']/count,demand=nand['demand'],prefetch=0,
                helper_origin=None,main_origin=None,refetch=None,
                scope='model-issued reads; CMM-H window counters read and reset at boundaries' if vm.backend=='cmmh' else 'FEMU FTL model-issued demand reads',
                generation_counter_exposed=False,no_reset_within_query_stream=True,source=str(out/'nand-common.json'))
            if reference and item.get('phase')=='E1':
                assert logical_trace(str(stem)+'_trace.csv')==logical_trace(str(reference)+'_trace.csv')
                summary['logical_trace_equal_reference']=True
            if item.get('device_trace'):
                if vm.backend=='cmmh':
                    analysis,reads=M.A.analyze(out/'device-trace.csv')
                    assert len(reads)==nand['total'] and all(r['model_service_duration_ns']==40000 for r in reads)
                    save(out/'device-analysis.json',analysis)
                else:
                    with (out/'device-trace.csv').open() as f:events=list(csv.DictReader(f))
                    assert len(events)==nand['total'] and all(int(e['service_end_ns'])-int(e['service_start_ns'])==40000 for e in events)
            summary.update(item,backend=vm.backend,stem=str(stem),status='PASS')
            save(out/'summary.json',summary);state.update(status='complete',phase='complete');save(out/'STATUS.json',state)
            print('PASS',label,'latency_ms',summary['latency_us']['mean']/1000,'nand_per_query',summary['nand']['total_per_query'],flush=True)
            return summary
    except BaseException as exc:
        state.update(status='stopped',error=repr(exc));save(out/'STATUS.json',state);raise
    finally:
        if stream:stream.close(True)
        if trace_active:
            with contextlib.suppress(Exception):save(out/'trace-abort.json',vm.trace('stop'))
