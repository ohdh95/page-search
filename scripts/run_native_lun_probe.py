#!/usr/bin/env python3
"""Select real PFN/LPN/PPA-observed LUNs, then exercise the persistent PageAccessReader pool."""
import argparse
import csv
import json
from pathlib import Path
from collections import defaultdict
from iv_a_native.host import ResearchHost
from iv_a_native.counters import Adapter,save
from analyze_nand_overlap import analyze
from analyze_iv_a import concurrency
from iv_a_native.evidence import source_snapshot


def select_pages(samples,reads,width):
    by_lpn={int(r['page_id']):r for r in reads}
    if len(by_lpn)!=len(reads):raise ValueError('mapping phase must read each physical page once')
    groups=defaultdict(list)
    for sample in samples:
        if sample['file_page']==0:continue
        if sample['lpn'] not in by_lpn:raise ValueError('PFN sample lacks native NAND mapping')
        r=by_lpn[sample['lpn']]
        groups[r['channel_id'],r['lun_id']].append(dict(sample,channel_id=r['channel_id'],lun_id=r['lun_id']))
    if len(groups)<width:raise ValueError('not enough observed independent physical LUNs')
    same=next((values[:width] for _,values in sorted(groups.items()) if len(values)>=width),None)
    if same is None:raise ValueError('not enough candidate pages on one observed LUN')
    return dict(independent=[values[0] for _,values in sorted(groups.items())][:width],same=same)


def load_intervals(path,width):
    with Path(path).open() as f:events=list(csv.DictReader(f))
    starts={};intervals=[];threads=set()
    for e in events:
        if e['event']=='helper_read_start':
            key=(e['thread_id'],e['page_id'])
            if key in starts:raise ValueError('duplicate load start')
            starts[key]=int(e['timestamp_ns']);threads.add(e['thread_id'])
        elif e['event']=='helper_read_end':intervals.append((starts.pop((e['thread_id'],e['page_id'])),int(e['timestamp_ns'])))
    if starts or len(intervals)!=width or len(threads)!=width:raise ValueError('probe did not use exactly W independent helpers')
    return concurrency(intervals)


def run(config,out):
    if config['backend']!='cmmh':raise ValueError('Cylon+ LUN probe only')
    W=config.get('W',4);pages=config.get('probe_pages',512);guest=config['guest_output']
    config=dict(config,guest_binary=config['guest_probe_binary'],graph=guest+'/probe_input.bin',sample_all_pages=True)
    host=ResearchHost(config,out);adapter=Adapter(host);stream=None;selection=None;identity=None
    status=dict(status='RUNNING',scope='short native LUN microprobe, not search performance',completed=[])
    try:
        host.remote(['mkdir','-m','700',guest])
        actual=host.remote(['sha256sum',config['guest_binary']]).decode().split()[0]
        if actual!=config['probe_binary_sha256']:raise ValueError('probe binary differs from configured build')
        save(out/'probe-binary.json',dict(path=config['guest_binary'],sha256=actual))
        save(out/'fast-staging.json',host.C.delay(True,quiesced=True))
        args=['env','OMP_NUM_THREADS=1','OMP_DYNAMIC=FALSE','numactl','--physcpubind='+','.join(map(str,config['allowed_guest_cpus'])),
              '--membind='+str(config['dram_node']),config['guest_binary'],str(config['cmmh_node']),str(config['main_cpu']),
              ','.join(map(str,config['helper_cpus'][:W])),str(pages),guest+'/probe']
        save(out/'command.json',args);stream=host.stream(args,config['guest_binary'],out)
        for case in ['map','independent','same']:
            unit=out/case;unit.mkdir()
            ready=stream.expect('PROBE_READY',180)
            if ready['case']!=case or int(ready['W'])!=W:raise ValueError('probe gate mismatch')
            host.verify_configuration(unit);placement=host.placement(stream,dict(mode='parallel-prefetch',W=W),unit)
            samples=placement['memory']['pfn_samples']
            if identity is not None and identity!=samples:raise ValueError('probe backing PFNs changed')
            identity=samples;adapter.begin(unit);adapter.start_trace(unit)
            stream.send('GO' if case=='map' else 'GO '+','.join(str(p['file_page']) for p in selection[case]))
            measured=stream.expect('PROBE_MEASURED',180)
            if measured['case']!=case or int(measured['touches'])!=(pages if case=='map' else W):raise ValueError('probe touch count mismatch')
            nand=adapter.end(unit,1);analysis,reads=analyze(unit/'device-trace.csv',nand['nand_reads_total'],40)
            if len(reads)!=(pages if case=='map' else W):raise ValueError('probe is not one cold NAND read per selected page')
            if case=='map':selection=select_pages(samples,reads,W);save(out/'physical-selection.json',selection)
            else:
                expected={(p['lpn'],p['channel_id'],p['lun_id']) for p in selection[case]}
                if {(int(r['page_id']),r['channel_id'],r['lun_id']) for r in reads}!=expected:raise ValueError('physical LUN mapping changed')
                if case=='same' and analysis['max_service_concurrency']!=1:raise ValueError('same-LUN serialization violated')
                analysis['independent_overlap_observed']=analysis['max_service_concurrency']>1 if case=='independent' else None
            save(unit/'nand-concurrency.json',analysis);stream.send('SAVE')
            # Files are written after SAVE; fetch after the following gate, or exit.
            status['completed'].append(case)
        stream.close(False);stream=None
        for case in ['map','independent','same']:
            for suffix in ['queries.csv','trace.csv']:host.fetch(f'{guest}/probe_{case}_{suffix}',out/case/suffix)
            if case!='map':save(out/case/'load-concurrency.json',load_intervals(out/case/'trace.csv',W))
        status['status']='PASS'
        independent=json.loads((out/'independent/nand-concurrency.json').read_text())
        status['independent_overlap_observed']=independent['max_service_concurrency']>1
        if not status['independent_overlap_observed']:status['status']='NEEDS_INVESTIGATION'
    except BaseException as e:status.update(status='FAILED',error=repr(e));raise
    finally:
        if stream:stream.close(True)
        if adapter.trace_active:
            try:host.C.trace(host.q,'stop',quiesced=True)
            except Exception:pass
        host.close();save(out/'status.json',status)
    return status


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--execute',action='store_true');a=p.parse_args();config=json.loads(a.config.read_text());a.output.mkdir(parents=True,exist_ok=False)
    save(a.output/'plan.json',dict(status='PLANNED',config=config,cases=['map','independent','same'],physical_selection='native trace joined to actual guest PFN samples'))
    if a.execute:
        source_snapshot(a.output,Path(__file__).resolve().parents[1]);run(config,a.output.resolve())
if __name__=='__main__':main()
