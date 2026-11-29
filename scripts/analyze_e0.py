#!/usr/bin/env python3
"""Validate E0 first-touch/different-line NAND deltas from a gated microbench."""
import argparse
import json
from pathlib import Path
from analyze_iv_a import nand_delta

def analyze(directory):
    directory=Path(directory);state=json.loads((directory/'status.json').read_text())
    if state['status']!='COMPLETE':raise ValueError('E0 did not complete')
    groups={}
    for gate in state['gates']:
        case=gate['line'].split('case=',1)[1].split()[0]
        groups.setdefault(case,{})[gate['phase']]=gate['evidence']
    if set(groups)!={'main','helper','dram'}:raise ValueError('all three E0 cases required')
    results=[]
    for case,events in groups.items():
        first=nand_delta(events['ready'],events['prepared'],1,'cmmh')
        probe=nand_delta(events['prepared'],events['measured'],1,'cmmh')
        expected=0 if case=='dram' else 1
        results.append(dict(case=case,first_touch_nand_reads=first['total'],different_line_nand_reads=probe['total'],
                            expectation_matched=first['total']==expected and probe['total']==0))
    return dict(cases=results,status='PASS' if all(r['expectation_matched'] for r in results) else 'EXPECTATION_MISMATCH',
                scope='external model-issued NAND counters; CPU cache hit alone is not evidence of device cache hit')

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--control-directory',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    a.output.write_text(json.dumps(analyze(a.control_directory),indent=2)+'\n')
if __name__=='__main__':main()
