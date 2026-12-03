#!/usr/bin/env python3
"""Native retained-session IV-A runner. Dry-run default; attach to a prepared VM."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import subprocess
from iv_a_native.plan import plan,tsv,command,helper_count
from iv_a_native.counters import Adapter,save
from iv_a_native.host import ResearchHost
from analyze_iv_a import summarize,read,PHASES
from analyze_nand_overlap import analyze as analyze_nand
from analyze_search_trace import union
from iv_a_native.evidence import source_snapshot,frontier_loads
from selective_plan import EXTRA_MODES

LOGICAL_EVENTS = (
    'frontier_select', 'remaining_exact', 'extra_expand', 'seed_expand', 'topk',
    'selective_extra_expand', 'beam_candidate_insert', 'deferred_candidate_insert',
    'deferred_candidate_reject', 'deferred_candidate_expand',
)


def logical_trace(path):
    with Path(path).open() as f:
        return [(e['query_id'],e['beam_id'],e['event'],e['page_id'],e['node_id'],e['slot']) for e in csv.DictReader(f)
                if e['event'] in LOGICAL_EVENTS]


def ssd_trace(path,stop,expected,read_us):
    from analyze_iv_a import concurrency
    if stop['trace_enabled'] or stop['dropped'] or stop['trace_rows']!=expected:raise ValueError('incomplete FEMU trace')
    with Path(path).open() as f:rows=list(csv.DictReader(f))
    if len(rows)!=expected or [int(r['sequence']) for r in rows]!=list(range(expected)):raise ValueError('FEMU trace/counter count mismatch')
    by_lun={};intervals=[]
    for r in rows:
        start,end=int(r['service_start_ns']),int(r['service_end_ns'])
        if end-start!=round(read_us*1000):raise ValueError('wrong FEMU NAND service time')
        intervals.append((start,end));by_lun.setdefault((r['channel'],r['lun']),[]).append((start,end))
    for values in by_lun.values():
        ordered=sorted(values)
        if any(a[1]>b[0] for a,b in zip(ordered,ordered[1:])):raise ValueError('same-LUN overlap')
    cc=concurrency(intervals)
    return dict(status='PASS',reads=len(rows),mean_service_concurrency_active=cc['mean_active'],max_service_concurrency=cc['max_active'],
                same_lun_serialization_verified=True,guest_clock_calibrated=False,origin_scope='all issued reads in this short window')


def check_metadata(meta,cell,config):
    H=helper_count(cell['mode'],cell['W'])
    if any(meta[k]!=v for k,v in [('H',H),('W',cell['W']),('L',cell['L']),('K',10),('page_mode',cell['mode']),('query_count',cell['queries']),
                                  ('backend',config['backend']),('trace_enabled',bool(cell['trace_count']))]):
        raise ValueError('application metadata differs from executed plan')
    if meta['search_cpu_affinities']!=[str(config['main_cpu'])] or meta['helper_cpu_affinities']!=list(map(str,config.get('helper_cpus',[])[:H])):
        raise ValueError('metadata CPU pool mismatch')
    if config['backend']=='cmmh' and (meta['sector_scratch_bytes'] or meta['last_pages_bytes']):raise ValueError('unexpected CMM-H page buffers')
    if config['backend']=='ssd' and meta['ssd_host_cache_data_bytes']:raise ValueError('SSD host FIFO must be off')
    if meta['recall_percent'] is None:raise ValueError('ground truth missing')
    if 'search_mode' in cell:
        for k,v in [('search_mode',cell['search_mode']),('extra_k',cell['extra_k']),('graph_access_stats',True)]:
            if meta.get(k)!=v:raise ValueError('selective metadata mismatch: '+k)
    expected_ratio=cell.get('use_ratio',config.get('use_ratio',1.0))
    if meta['index_layout']!=config.get('index_layout','partition') or abs(meta['use_ratio']-expected_ratio)>1e-7:
        raise ValueError('layout/sigma differs from session configuration')


def execute(config,cells,out,host_factory=ResearchHost):
    host=None;stream=None;adapter=None;baselines={};backing_identity=None
    state=dict(status='RUNNING',completed=[],current=None)
    def status():
        temp=out/'status.json.tmp';temp.write_text(json.dumps(state,indent=2)+'\n');temp.replace(out/'status.json')
    status()
    try:
        host=host_factory(config,out);adapter=Adapter(host);guest=config['guest_output']
        host.remote(['mkdir','-m','700',guest]);host.upload(out/'plan.tsv',guest+'/plan.tsv')
        identity=json.loads(host.remote(['python3','-c',
            'import hashlib,json,struct,os,sys;paths=json.loads(sys.argv[1]);d={};'
            '\nfor k,p in paths.items():\n with open(p,"rb") as f:d[k]={"bytes":os.path.getsize(p),"header":list(struct.unpack("<II",f.read(8)))}'
            '\nprint(json.dumps(d))',json.dumps({k:config[k] for k in ['query_file','ground_truth']})]))
        if identity['query_file']['header']!=[config.get('query_count',10000),config.get('dimension',128)] or identity['ground_truth']['header'][0]!=config.get('query_count',10000) or identity['ground_truth']['header'][1]<10:
            raise ValueError('query/ground truth dimensions mismatch')
        save(out/'guest-inputs.json',identity)
        binary_hash=host.remote(['sha256sum',config['guest_binary']]).decode().split()[0]
        if binary_hash!=config['application_binary_sha256']:raise ValueError('guest application binary mismatch')
        save(out/'application-binary.json',dict(path=config['guest_binary'],sha256=binary_hash))
        args=command(config,cells,guest);save(out/'command.json',args)
        stream=host.stream(args,config['guest_binary'],out)
        for cell in cells:
            label=cell['label'];unit=out/'runs'/label;unit.mkdir(parents=True,exist_ok=False)
            save(unit/'plan.json',cell);state.update(current=label,phase='awaiting_LOAD');status()
            event=stream.expect('SESSION_NEXT',config.get('gate_timeout_seconds',14400))
            if event['pass']!=label:raise ValueError('unexpected SESSION_NEXT label')
            host.validate()
            if config['backend']=='cmmh':save(unit/'fast-staging.json',host.C.delay(True,quiesced=True))
            stream.send('LOAD');state['phase']='staging_and_initializing';status()
            ready=stream.expect('CMMH_READY' if config['backend']=='cmmh' else 'SSD_READY',config.get('gate_timeout_seconds',14400))
            if int(ready['L'])!=cell['L']:raise ValueError('READY list-size mismatch')
            save(unit/'ready-gate.json',ready)
            host.verify_configuration(unit)
            placement=host.placement(stream,cell,unit)
            if config['backend']=='cmmh':
                memory=placement['memory'];backing=memory['backing']
                current={k:backing[k] for k in ['address','active_bytes','generation','numa_node']}
                current['pfn_samples']=memory['pfn_samples']
                if backing_identity is not None and current!=backing_identity:raise ValueError('retained backing/PFN samples changed')
                backing_identity=current;save(unit/'retained-backing.json',current)
            adapter.begin(unit)
            if cell['device_trace']:adapter.start_trace(unit,config.get('trace_capacity',2000000))
            before=host.cpu();save(unit/'host-cpu-before.json',before)
            state['phase']='measuring';status();stream.send('GO')
            measured=stream.expect('SEARCH_MEASURED',config.get('gate_timeout_seconds',14400))
            if int(measured['L'])!=cell['L'] or int(measured['query_count'])!=cell['queries']:raise ValueError('MEASURED count/list-size mismatch')
            save(unit/'measured-gate.json',measured)
            after=host.cpu();save(unit/'host-cpu-after.json',after);save(unit/'host-cpu-delta.json',host.CPU.compare(before,after))
            nand=adapter.end(unit,cell['queries']);host.validate()
            state['phase']='saving';status();stream.send('SAVE')
            if stream.expect('SESSION_SAVED',180)['pass']!=label:raise ValueError('SESSION_SAVED label mismatch')
            stem=unit/'run'
            suffixes=['metadata.json','queries.csv','idx_uint32.bin','dists_float.bin']+(['trace.csv'] if cell['trace_count'] else [])
            if 'search_mode' in cell:
                suffixes+=['graph_access.csv']+(['graph_ranges.csv'] if cell['trace_count'] else [])
            for suffix in suffixes:
                host.fetch(f'{guest}/run_{label}_{cell["L"]}_{suffix}',Path(str(stem)+'_'+suffix))
            meta,rows=read(stem);check_metadata(meta,cell,config)
            key=(cell['W'],cell['L'],cell['queries'],cell['trace_first'],cell['trace_count'])
            if 'search_mode' in cell:
                # k=0 deliberately shares the Beam reference; all other
                # algorithms/parameters are different work, not regressions.
                algorithm=cell['search_mode']
                if algorithm in EXTRA_MODES and cell['extra_k']==0:algorithm='beam'
                key+= (algorithm,cell['extra_k'],cell['use_ratio'])
            reference=baselines.get(key);summary=summarize(stem,compare=reference)
            if reference and cell['trace_count'] and logical_trace(str(stem)+'_trace.csv')!=logical_trace(str(reference)+'_trace.csv'):
                raise ValueError('logical event sequence mismatch')
            if cell['trace_count'] and config['backend']=='cmmh':
                save(unit/'frontier-load-validation.json',frontier_loads(str(stem)+'_trace.csv',cell['mode'],cell['W']))
            baselines.setdefault(key,stem)
            summary.update(cell,backend=config['backend'],status='PASS',stem=str(stem.resolve()),nand=nand,
                           layout=config.get('index_layout','partition'),use_ratio=cell.get('use_ratio',config.get('use_ratio',1.0)),
                           equivalent_reference=str(reference.resolve()) if reference else None,
                           logical_trace_equal_reference=bool(reference and cell['trace_count']))
            if 'search_mode' in cell:
                from analyze_selective import graph_summary
                summary['graph_access']=graph_summary(stem,meta)
            summary['phase_mean_us']['other_us']=summary['latency_us']['mean']-sum(summary['phase_mean_us'][p] for p in PHASES)
            if config['backend']=='ssd':summary['guest_overlap_interpretation']='N/A: application load intervals do not measure SSD device I/O service'
            if cell['device_trace']:
                if config['backend']=='cmmh':analysis,_=analyze_nand(unit/'device-trace.csv',nand['nand_reads_total'],config['expected_device']['nand_read_us'])
                else:analysis=ssd_trace(unit/'device-trace.csv',json.loads((unit/'trace-stop.json').read_text()),nand['nand_reads_total'],config['expected_device']['nand_read_us'])
                save(unit/'nand-concurrency.json',analysis)
            save(unit/'summary.json',summary);state['completed'].append(label);status()
        stream.close(False);stream=None;state.update(status='COMPLETE',phase='complete');status()
    except BaseException as error:
        state.update(status='FAILED_OR_INTERRUPTED',error=repr(error));status();raise
    finally:
        if stream:stream.close(True)
        # Failed-window counters are never promoted to a completed cell. Stop a
        # trace only after terminating the exact guest executable via Stream.
        if adapter and adapter.trace_active:
            try:
                if config['backend']=='cmmh':host.C.trace(host.q,'stop',quiesced=True)
                else:host.q.command('qom-set',dict(host.property('page-femu'),value='stop'))
            except Exception:pass
        if host:host.close()
    return state


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--phase',choices=['performance','guest-trace','smoke'],default='performance')
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--execute',action='store_true');a=parser.parse_args()
    config=json.loads(a.config.read_text());cells=plan(config,a.phase);a.output.mkdir(parents=True,exist_ok=False)
    (a.output/'plan.tsv').write_text(tsv(cells))
    manifest=dict(status='PLANNED',config=config,cells=cells,command=command(config,cells,config['guest_output']),
        source_commit=subprocess.check_output(['git','-C',str(Path(__file__).resolve().parents[1]),'rev-parse','HEAD'],text=True).strip(),
        scope=a.phase,host_guest_clocks_calibrated=False,large_input_hashes_recomputed=False)
    save(a.output/'manifest.json',manifest)
    if a.execute:
        source_snapshot(a.output,Path(__file__).resolve().parents[1])
        save(a.output/'input-provenance.json',json.loads(Path(config['input_provenance']).read_text()))
        execute(config,cells,a.output.resolve())
    else:print(a.output/'manifest.json')
if __name__=='__main__':main()
