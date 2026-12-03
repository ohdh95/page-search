#!/usr/bin/env python3
"""Extend a prepared native device config; never reuse the old guest output path."""
import argparse,json
from pathlib import Path
from selective_plan import plan
p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
p.add_argument('--guest-output',required=True);p.add_argument('--L',nargs='+',type=int,default=[300]);p.add_argument('--W',type=int,default=4);p.add_argument('--repetitions',type=int,default=1)
p.add_argument('--dataset',choices=['bigann','deep'],default='bigann');p.add_argument('--binary-sha256',required=True);p.add_argument('--original-sigma',nargs='+',type=float,default=[1.0])
p.add_argument('--deferred-k', nargs='+', type=int, help='Append Deferred Page Search cases with these budgets')
a=p.parse_args();c=json.loads(a.base.read_text())
if a.guest_output==c.get('guest_output'):p.error('new guest output directory required')
if len(a.binary_sha256)!=64 or any(x not in '0123456789abcdef' for x in a.binary_sha256):p.error('supply the verified newly built guest binary SHA256')
P=16 if a.dataset=='bigann' else 8;dtype,dim=('uint8',128) if P==16 else ('float',96)
c.update(schema='selective-page-v2' if a.deferred_k else 'selective-page-v1',data_type=dtype,dimension=dim,nodes_per_page=P,guest_output=a.guest_output,
         application_binary_sha256=a.binary_sha256,W=a.W,L=a.L,repetitions=a.repetitions,helper_cpus=[],K=10,T=1,next_n=0)
c.pop('modes',None);c.pop('use_ratio',None)
c['cases']=[{'label':'beam','search_mode':'beam'}]+[{'label':f'original-s{i}','search_mode':'page','use_ratio':s} for i,s in enumerate(a.original_sigma)]+[{'label':f'k{k}','search_mode':'selective','extra_k':k} for k in sorted({0,1,2,4,P-1}|({8} if P==16 else set()))]
for k in sorted(set(a.deferred_k or [])):
    c['cases'].append(dict(label=f'deferred-k{k}', search_mode='deferred', extra_k=k))
plan(c,'performance')
with a.output.open('x') as f:json.dump(c,f,indent=2);f.write('\n')
