#!/usr/bin/env python3
"""After CMM-H collection, transition only the owned IV-A VM to the SSD model."""
from iv_a_device import *
from iv_a_stage_ssd import stage_ssd

def main():
    os.sched_setaffinity(0,{24});state=dict(status='waiting_for_cmmh',controller_pid=os.getpid())
    path=OUT/'ssd-followup.json';save(path,state);vm=None
    try:
        while True:
            predecessor=json.loads((OUT/'cmmh-collection.json').read_text())
            if predecessor['status']=='collection_complete':break
            if predecessor['status']=='stopped':raise RuntimeError('CMM-H collection stopped; refusing VM transition')
            time.sleep(5)
        assert len(list((OUT/'runs').glob('E4-*/summary.json')))==9
        assert len(list((OUT/'runs').glob('E2-*/summary.json')))==12
        assert len(list((OUT/'runs').glob('E3-*/summary.json')))>=6
        while (OUT/'HOLD_SSD_TRANSITION').exists():
            state['status']='waiting_for_additional_cmmh_controls';save(path,state);time.sleep(5)
        with Health(8196,Path(json.loads((OUT/'cmmh-boot.json').read_text())['runtime'])/'qemu.log') as health:
            health.check();vm=attach('cmmh')
            active=json.loads(remote(['python3','-c',"import pathlib,json; print(json.dumps([p.name for p in pathlib.Path('/proc').iterdir() if p.name.isdigit() and (p/'comm').exists() and (p/'comm').read_text().strip() in ('page_search','page_prepare_microbench')]))"]))
            assert active==[],active
            state['status']='closing_cmmh';save(path,state);vm.close();vm=None
        for _ in range(60):
            if not C.L.BASE.processes():break
            time.sleep(1)
        state['status']='starting_ssd';save(path,state)
        vm=VM('ssd',40,1).start()
        save(OUT/'ssd-boot.json',dict(status='ready',runtime=str(vm.runtime),pid=vm.pid,controller_pid=os.getpid()))
        with Health(8196,vm.runtime/'qemu.log') as health:
            state['status']='staging_ssd';save(path,state);stage_ssd(vm);health.check();vm.q.close()
            state['status']='measuring_ssd';save(path,state)
            with (OUT/'ssd-collection-session-a1.log').open('x') as log:
                subprocess.run([sys.executable,'-B',str(ROOT/'scripts/iv_a_collect.py'),'ssd','--session'],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT,check=True)
            health.check()
            result=json.loads((OUT/'ssd-collection.json').read_text());assert result['status']=='collection_complete'
            state['status']='all_required_collection_complete';save(path,state)
            # Keep the VM available for any evidence-driven W4 controls. The
            # supervisor publishes/announces completion only after analysis.
    except BaseException as exc:
        state.update(status='stopped',error=repr(exc));save(path,state)
        NOTICE(OUT,'ssd-followup-stopped-'+str(int(time.time())),
               '[IV-A SSD 후속 중단] '+type(exc).__name__+' 오류로 SSD 전환/수집을 멈췄습니다. 원자료를 보존했으며 전체 실험 완료가 아닙니다. run=iv-a-20261129-a1')
        raise
    finally:
        if vm and vm.q:
            with contextlib.suppress(Exception):vm.q.close()

if __name__=='__main__':main()
