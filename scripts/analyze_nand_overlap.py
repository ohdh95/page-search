#!/usr/bin/env python3
"""Cylon ispass-events-v2 NAND model service intervals, independently of guest clocks."""
import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path
from analyze_iv_a import concurrency

UNKNOWN=(1<<64)-1

def analyze(path,expected_reads=None,expected_read_us=None,*,require_full_ppa=False):
    starts={};ends={};issued=0;issue_pages={}
    with Path(path).open() as stream:
        first=stream.readline()
        if not first.startswith('# '):raise ValueError('Cylon trace metadata header required')
        meta=json.loads(first[2:])
        if meta.get('schema')!='ispass-events-v2' or meta.get('clock_domain')!='host' or meta.get('complete') is not True or meta.get('dropped')!=0 or meta.get('clock_errors')!=0:
            raise ValueError('incomplete, dropped, invalid-clock or unsupported device trace')
        if require_full_ppa and (meta.get('engine')!='v2' or meta.get('model_clock')!='QEMU_CLOCK_REALTIME'):
            raise ValueError('unexpected model clock or Cylon engine')
        count=0
        for row in csv.DictReader(stream):
            count+=1;kind=row['event_type']
            if require_full_ppa and (row['read_type']!='cxl_demand_read' or row['merged_request']!='0'):
                raise ValueError('non-demand event or merged fill in demand-only trace')
            if kind=='nand_issued':
                issued+=1
                if require_full_ppa:
                    issue=(row['request_id'],row['fill_id'])
                    if issue in issue_pages:raise ValueError('duplicate NAND issue')
                    issue_pages[issue]=row['page_id']
            if kind not in ['nand_service_start','nand_completed']:continue
            start,end=int(row['model_start_ns']),int(row['model_end_ns'])
            scheduled='1' if kind=='nand_service_start' else '0'
            if start==UNKNOWN or end==UNKNOWN or end<start or row['scheduled_event']!=scheduled:
                raise ValueError('missing/invalid scheduled NAND interval')
            # Cylon's nand_completed marker retains model endpoints but may
            # leave observer time UNKNOWN; observer delay is not service time.
            if kind=='nand_completed' and int(row['model_observed_ns'])!=UNKNOWN and int(row['model_observed_ns'])<end:
                raise ValueError('completion observed before model service end')
            if expected_read_us is not None and end-start!=round(expected_read_us*1000):
                raise ValueError('NAND service duration differs from requested latency')
            channel,lun=int(row['channel_id']),int(row['lun_id'])
            if min(channel,lun)<0:raise ValueError('missing physical channel/LUN identity')
            key=(row['request_id'],row['fill_id'],channel,lun,start,end)
            target=starts if kind=='nand_service_start' else ends
            if key in target:raise ValueError('duplicate NAND service marker')
            target[key]=dict(request_id=row['request_id'],fill_id=row['fill_id'],page_id=row['page_id'],
                channel_id=channel,lun_id=lun,start_ns=start,end_ns=end,read_type=row['read_type'])
            if require_full_ppa:
                ppa=int(row['aux'])
                block,page,plane=ppa&65535,(ppa>>16)&65535,(ppa>>40)&255
                if (not ppa>>63 or not 0<=channel<8 or not 0<=lun<8
                        or ((ppa>>56)&127,(ppa>>48)&255)!=(channel,lun)
                        or plane!=0 or block>=1536 or page>=256):
                    raise ValueError('NAND marker lacks a valid full PPA')
                target[key].update(plane_id=plane,block_id=block,physical_page_id=page)
        if count!=meta.get('recorded'):raise ValueError('trace row count mismatch')
    if starts.keys()!=ends.keys() or len(starts)!=issued:raise ValueError('unpaired service markers or issued/read count mismatch')
    if expected_reads is not None and len(starts)!=expected_reads:raise ValueError('trace disagrees with NAND counter')
    if require_full_ppa:
        service_pages={(r['request_id'],r['fill_id']):r['page_id'] for r in starts.values()}
        if len(service_pages)!=len(starts) or issue_pages!=service_pages:
            raise ValueError('issue and service markers disagree on request, fill or LPN')
    reads=sorted(starts.values(),key=lambda r:(r['start_ns'],r['end_ns'],r['request_id']))
    for key in starts:
        if starts[key]!=ends[key]:raise ValueError('service endpoint metadata mismatch')
    per_lun=defaultdict(list)
    for r in reads:per_lun[r['channel_id'],r['lun_id']].append((r['start_ns'],r['end_ns']))
    for intervals in per_lun.values():
        previous=None
        for start,end in sorted(intervals):
            if previous is not None and start<previous:raise ValueError('overlapping services on the same LUN')
            previous=end
    cc=concurrency([(r['start_ns'],r['end_ns']) for r in reads])
    span=max((r['end_ns'] for r in reads),default=0)-min((r['start_ns'] for r in reads),default=0)
    return dict(status='PASS',reads=len(reads),clock_domain=meta['model_clock'],
        service_sum_ns=cc['interval_sum_ns'],service_union_ns=cc['interval_union_ns'],
        mean_service_concurrency_active=cc['mean_active'],max_service_concurrency=cc['max_active'],
        mean_service_concurrency_span=cc['interval_sum_ns']/span if span else None,
        mean_scope='sum of modeled NAND service durations / union of service intervals; excludes idle',
        completion_scope='paired NAND model endpoints; host completion observer delay is excluded',
        same_lun_serialization_verified=True,nand_guest_compute_overlap=None,
        origin_scope='all model-issued reads in this trace; frontier/main/helper origin not inferred',
        guest_clock_calibrated=False,full_ppa_verified=require_full_ppa,trace_metadata=meta),reads

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--trace',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--intervals',type=Path)
    p.add_argument('--expected-reads',type=int);p.add_argument('--expected-read-us',type=float)
    p.add_argument('--require-overlap',action='store_true');a=p.parse_args()
    result,reads=analyze(a.trace,a.expected_reads,a.expected_read_us)
    if a.require_overlap and result['max_service_concurrency']<2:raise ValueError('NAND service overlap not observed')
    a.output.write_text(json.dumps(result,indent=2)+'\n')
    if a.intervals:
        with a.intervals.open('w',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=['request_id','fill_id','page_id','channel_id','lun_id','start_ns','end_ns','read_type'])
            writer.writeheader();writer.writerows(reads)
if __name__=='__main__':main()
