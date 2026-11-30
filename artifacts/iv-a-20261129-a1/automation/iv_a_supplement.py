#!/usr/bin/env python3
"""Decide W4 controls from the completed core repetitions, then release SSD handoff."""
from iv_a_device import *
import statistics

def main():
    os.sched_setaffinity(0,{24});state=dict(status='waiting_for_core',controller_pid=os.getpid())
    path=OUT/'supplement-followup.json';save(path,state)
    try:
        while True:
            s=json.loads((OUT/'cmmh-collection.json').read_text())
            if s['status']=='stopped':raise RuntimeError('base CMM-H controller stopped')
            groups={}
            for W,phase in [(1,'E2'),(4,'E3')]:
                for mode in ['sync-load','helper-prefetch']:
                    paths=[OUT/'runs'/f'{phase}-W{W}-{mode}-r{r}'/'summary.json' for r in [1,2,3]]
                    if all(p.exists() for p in paths):groups[W,mode]=[json.loads(p.read_text()) for p in paths]
            if len(groups)==4:break
            time.sleep(5)
        reductions={W:100*(1-statistics.mean(s['latency_us']['mean'] for s in groups[W,'helper-prefetch'])/statistics.mean(s['latency_us']['mean'] for s in groups[W,'sync-load'])) for W in [1,4]}
        needed=abs(reductions[1]-reductions[4])>10 or reductions[1]*reductions[4]<0
        decision=dict(needed=needed,reduction_percent=reductions,criterion='difference >10 percentage points or sign change',
            cmmh_control='helper-immediate-wait W4 x3 in a separate retained backing session' if needed else None,
            ssd_control='ssd-sync W4 x3 interleaved with SSD-Async' if needed else None,
            late_prepare_real_index_e1='W1/W4 first32 queries; no optional LatePrepare performance cohort')
        save(OUT/'w4-control-decision.json',decision)
        # Preserve the original 3-run cohort, including slow runs. Extra runs
        # use a new backing session and are reported separately as diagnostics.
        all_groups={}
        for p in (OUT/'runs').glob('*/summary.json'):
            v=json.loads(p.read_text())
            if v['backend']=='cmmh' and v['phase'] in ['E2','E3']:all_groups.setdefault((v['W'],v['mode']),[]).append(v)
        variable=[];variability=[]
        for (W,mode),values in sorted(all_groups.items()):
            assert len(values)==3
            means=[s['latency_us']['mean'] for s in values];cv=100*statistics.stdev(means)/statistics.mean(means)
            variability.append(dict(W=W,mode=mode,mean_latency_us=means,cv_percent=cv))
            if cv>5:variable.append((W,mode))
        checks=[dict(label=f'VAR-W{W}-{mode}-r{rep}',phase='variability-check',W=W,mode=mode,queries=10000,repetition=rep)
                for rep in [4,5] for W,mode in (variable if rep==4 else variable[::-1])]
        save(OUT/'variance-check-plan.json',checks)
        save(OUT/'variability-review.json',dict(conditions=variability,criterion='sample CV >5% of the original three per-run means',
             additional_runs=len(checks),original_runs_preserved=True,extra_runs_pooled_into_primary=False))
        state.update(status='waiting_for_cmmh_trace_completion',decision=decision);save(path,state)
        while True:
            s=json.loads((OUT/'cmmh-collection.json').read_text())
            if s['status']=='collection_complete':break
            if s['status']=='stopped':raise RuntimeError('base CMM-H controller stopped')
            time.sleep(5)
        assert (OUT/'HOLD_SSD_TRANSITION').exists()
        args=[sys.executable,'-B',str(ROOT/'scripts/iv_a_collect.py'),'cmmh','--session','--late-prepare-e1','--variance-checks']
        if needed:args+=['--w4-controls']
        state['status']='collecting_supplemental';save(path,state)
        with (OUT/'cmmh-supplemental-session.log').open('x') as log:
            subprocess.run(args,cwd=ROOT,stdout=log,stderr=subprocess.STDOUT,check=True)
        s=json.loads((OUT/'cmmh-supplemental-collection.json').read_text());assert s['status']=='collection_complete'
        state['status']='complete';save(path,state)
        (OUT/'HOLD_SSD_TRANSITION').unlink()
    except BaseException as exc:
        state.update(status='stopped',error=repr(exc));save(path,state)
        NOTICE(OUT,'supplement-stopped-'+str(int(time.time())),
            '[IV-A 추가 검증 중단] '+type(exc).__name__+' 오류로 추가 검증을 중단하고 SSD 전환을 보류했습니다. 원자료를 보존했으며 전체 실험 완료가 아닙니다. run=iv-a-20261129-a1')
        raise

if __name__=='__main__':main()
