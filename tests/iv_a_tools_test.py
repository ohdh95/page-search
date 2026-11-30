import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from analyze_iv_a import overlap,nand_delta
from run_gated import run
from run_iv_a import commands
from analyze_nand_overlap import analyze as analyze_nand
from verify_page_cpu_map import distinct_physical_cores

class ToolsTest(unittest.TestCase):
    def test_union_and_empty_denominator(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'trace.csv'
            with path.open('w') as f:
                out=csv.writer(f);out.writerow(['query_id','beam_id','event','thread_id','timestamp_ns','page_id'])
                for event,tid,t,pid in [('helper_read_start',2,10,1),('helper_read_start',3,15,2),('helper_read_end',2,30,1),
                        ('helper_read_end',3,40,2),('previous_start',1,20,-1),('previous_end',1,50,-1),('wait_end',1,60,-1),('seed_start',1,61,-1)]:
                    out.writerow([0,1,event,tid,t,pid])
                out.writerow([0,2,'previous_start',1,80,-1]);out.writerow([0,2,'previous_end',1,90,-1])
            rows=overlap(path);self.assertEqual(rows[0]['load_union_ns'],30)
            self.assertEqual(rows[0]['load_remaining_overlap_ns'],20);self.assertIsNone(rows[1]['overlap_fraction'])
            self.assertEqual(rows[0]['max_active_loads'],2)
            self.assertAlmostEqual(rows[0]['mean_active_loads'],45/30)

    def test_counter_generation_and_origin(self):
        snapshot=dict(schema='femu-nand-reads-v2',generation=1,page_bytes=4096,count_point='model_issue',device_prefetch_degree=0,
                      femu_mode=6,cxl_skip_ftl=0,total=0,cxl_demand_read=0,cxl_write_fetch=0,nvme_read=0,nvme_write_fetch=0,
                      prefetch=0,gc=0,other=0,cxl_read_unmapped_programs=0)
        with tempfile.TemporaryDirectory() as tmp:
            a,b=Path(tmp)/'a.json',Path(tmp)/'b.json';a.write_text(json.dumps({'nand_snapshot':snapshot}))
            after=dict(snapshot,total=9,cxl_demand_read=9);b.write_text(json.dumps({'nand_snapshot':after}))
            result=nand_delta(a,b,3,'cmmh');self.assertEqual(result['total_per_query'],3);self.assertIsNone(result['helper_origin'])
            after['generation']=2;b.write_text(json.dumps({'nand_snapshot':after}))
            with self.assertRaises(ValueError):nand_delta(a,b,3,'cmmh')

    def test_next_n_is_independent(self):
        snapshot=dict(schema='femu-nand-reads-v2',generation=1,page_bytes=4096,count_point='model_issue',device_prefetch_degree=2,
                      femu_mode=6,cxl_skip_ftl=0,total=0,cxl_demand_read=0,cxl_write_fetch=0,nvme_read=0,nvme_write_fetch=0,
                      prefetch=0,gc=0,other=0,cxl_read_unmapped_programs=0)
        with tempfile.TemporaryDirectory() as tmp:
            a,b=Path(tmp)/'a.json',Path(tmp)/'b.json';a.write_text(json.dumps(snapshot))
            b.write_text(json.dumps(dict(snapshot,total=5,cxl_demand_read=2,prefetch=3)))
            with self.assertRaises(ValueError):nand_delta(a,b,1,'cmmh')
            result=nand_delta(a,b,1,'cmmh',expected_next_n=2)
            self.assertEqual(result['total'],5);self.assertEqual(result['categories']['prefetch'],3)

    def test_nand_services_and_lun_serialization(self):
        def trace(path,services,dropped=0,remove_end=False,unknown_observer=False):
            rows=[]
            for i,(start,end,lun) in enumerate(services):
                for event in ['nand_issued','nand_service_start','nand_completed']:
                    rows.append(dict(event_type=event,model_start_ns=start,model_end_ns=end,model_observed_ns=(1<<64)-1 if unknown_observer else end+1,scheduled_event=int(event=='nand_service_start'),
                        channel_id=0,lun_id=lun,request_id=i,fill_id=i,page_id=i+10,read_type='cxl_demand_read'))
            if remove_end:rows.pop()
            with path.open('w') as stream:
                stream.write('# '+json.dumps(dict(schema='ispass-events-v2',clock_domain='host',complete=True,dropped=dropped,clock_errors=0,recorded=len(rows),model_clock='QEMU_CLOCK_REALTIME'))+'\n')
                writer=csv.DictWriter(stream,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'device.csv';trace(path,[(0,40000,i) for i in range(4)])
            result,_=analyze_nand(path,4,40)
            self.assertEqual(result['mean_service_concurrency_active'],4);self.assertEqual(result['max_service_concurrency'],4)
            self.assertIsNone(result['nand_guest_compute_overlap'])
            trace(path,[(0,40000,i) for i in range(4)],unknown_observer=True)
            self.assertEqual(analyze_nand(path,4,40)[0]['max_service_concurrency'],4)
            trace(path,[(0,40000,0),(40000,80000,0)])
            self.assertEqual(analyze_nand(path)[0]['max_service_concurrency'],1)
            for opts in [dict(services=[(0,40000,0),(1,40001,0)]),dict(services=[(0,40000,0)],dropped=1),dict(services=[(0,40000,0)],remove_end=True)]:
                trace(path,**opts)
                with self.assertRaises(ValueError):analyze_nand(path)

    def test_distinct_host_physical_cores(self):
        rows=[dict(vcpu=i,host_cpu=i+2,physical_core=[0,i+2]) for i in range(5)]
        distinct_physical_cores(rows)
        rows[-1]['physical_core']=rows[0]['physical_core']
        with self.assertRaises(ValueError):distinct_physical_cores(rows)

    def test_parallel_matrix_and_layouts(self):
        config=dict(binary='page_search',data_type='uint8',index_prefix='idx',cmmh_graph='graph',query_file='q',ground_truth='gt',
                    main_cpu=0,helper_cpus=[1,3,5,7,9,11,13,15],cmmh_node=1,repetitions=3,
                    modes=['sync-load','helper-prefetch','parallel-load','parallel-prefetch'],widths=[4],index_layout='identity',next_n=0)
        matrix=list(commands(config,Path('out')));self.assertEqual(len(matrix),12)
        for _,_,cmd in matrix:
            mode=cmd[cmd.index('--page_mode')+1]
            self.assertEqual(cmd[cmd.index('--index_layout')+1],'identity')
            if mode=='helper-prefetch':self.assertEqual(cmd[cmd.index('--page_helper_cpus')+1],'1')
            if mode.startswith('parallel-'):self.assertEqual(cmd[cmd.index('--page_helper_cpus')+1],'1,3,5,7')
        self.assertEqual(len(list(commands(dict(config,widths=[2,8],next_n=2),Path('out')))),24)
        with self.assertRaises(ValueError):list(commands(dict(config,helper_cpus=[1]),Path('out')))

    def test_gates_fail_before_go(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);marker=root/'got-go'
            child=[sys.executable,'-u','-c',
                   'import sys;from pathlib import Path;print("CMMH_READY L=10");assert input()=="GO";'
                   'Path(sys.argv[1]).write_text("GO");print("SEARCH_MEASURED L=10");assert input()=="SAVE"',str(marker)]
            snapshot=dict(schema='femu-nand-reads-v1',generation=1,page_bytes=4096,count_point='model_issue',device_prefetch_degree=0,
                          femu_mode=6,cxl_skip_ftl=0,total=0,cxl_demand_read=0,cxl_write_fetch=0,nvme_read=0,nvme_write_fetch=0,
                          prefetch=0,gc=0,other=0,cxl_read_unmapped_programs=0)
            evidence=dict(status='ok',next_n=0,next_n_verified=True,page_bytes=4096,cpu_pinning_verified=True,residency_verified=True,nand_snapshot=snapshot)
            hook=lambda e:[sys.executable,'-c','import sys;print(sys.argv[1])',json.dumps(e)]
            hooks=dict(ready=hook(dict(evidence,next_n=1)),measured=hook(evidence))
            with self.assertRaises(ValueError):run(child,hooks,root/'bad','cmmh',10)
            self.assertFalse(marker.exists())
            hooks['ready']=hook(evidence);state=run(child,hooks,root/'ok','cmmh',10)
            self.assertEqual(state['status'],'COMPLETE');self.assertTrue(marker.exists())

    def test_parallel_gate_requires_run_specific_physical_placement(self):
        # Synthetic hook evidence exercises the gate; this is not device evidence.
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);marker=root/'got-go'
            child=[sys.executable,'-u','-c',
                'import sys;from pathlib import Path;print("CMMH_READY L=10");assert input()=="GO";'
                'Path(sys.argv[1]).write_text("GO");print("SEARCH_MEASURED L=10");assert input()=="SAVE"',str(marker),
                '--page_mode','parallel-prefetch','-W','4','--search_first_cpu','0','--page_helper_cpus','1,2,3,4']
            snapshot=dict(schema='femu-nand-reads-v2',generation=1,page_bytes=4096,count_point='model_issue',device_prefetch_degree=0,
                femu_mode=6,cxl_skip_ftl=0,total=0,cxl_demand_read=0,cxl_write_fetch=0,nvme_read=0,nvme_write_fetch=0,
                prefetch=0,gc=0,other=0,cxl_read_unmapped_programs=0)
            base=dict(status='ok',next_n=0,next_n_verified=True,page_bytes=4096,cpu_pinning_verified=True,residency_verified=True,nand_snapshot=snapshot)
            snapshot.update(prefetch_page_count_point='cache_admission',prefetch_new_pages=0,prefetch_resident_skips=0)
            host=dict(status='ok',domain='host',rows=[dict(vcpu=i,host_cpu=i,physical_core=[0,i]) for i in range(5)])
            guest=dict(status='ok',domain='guest',mode='parallel-prefetch',W=4,H=4,main_vcpu=0,
                       helpers=[dict(vcpu=i) for i in range(1,5)])
            good=dict(base,page_host_cpu_map=host,page_guest_cpu_map=guest)
            def hook(e,wrong_pid=False):
                script='import os,sys,json;e=json.loads(sys.argv[1]);'
                if 'page_guest_cpu_map' in e:script+='e["page_guest_cpu_map"]["pid"]=int(os.environ["IV_A_PID"])+int(sys.argv[2]);'
                return [sys.executable,'-c',script+'print(json.dumps(e))',json.dumps(e),str(int(wrong_pid))]
            sibling=json.loads(json.dumps(good));sibling['page_host_cpu_map']['rows'][4]['physical_core']=[0,0]
            missing=json.loads(json.dumps(good));missing['page_guest_cpu_map']['helpers'].pop()
            for label,e,stale in [('missing',base,False),('sibling',sibling,False),('incomplete',missing,False),('stale',good,True)]:
                with self.assertRaises(ValueError):run(child,dict(ready=hook(e,stale),measured=hook(base)),root/label,'cmmh',10)
                self.assertFalse(marker.exists())
            state=run(child,dict(ready=hook(good),measured=hook(base)),root/'good','cmmh',10)
            self.assertEqual(state['status'],'COMPLETE');self.assertTrue(marker.exists())
            marker.unlink();device=dict(engine='v2',cache_mib=4915,cache_ways=16,cache_policy='FIFO',nand_read_us=40)
            with self.assertRaises(ValueError):
                run(child,dict(ready=hook(good),measured=hook(base)),root/'missing-device','cmmh',10,expected_device=device)
            self.assertFalse(marker.exists())
            configured=dict(good,device_configuration_verified=True,device_configuration=device)
            state=run(child,dict(ready=hook(configured),measured=hook(base)),root/'device','cmmh',10,expected_device=device)
            self.assertEqual(state['status'],'COMPLETE')

    def test_matrix_pins_exactly_one_helper(self):
        config=dict(binary='page_search',data_type='uint8',index_prefix='idx',cmmh_graph='graph',query_file='q',ground_truth='gt',
                    main_cpu=0,helper_cpu=1,cmmh_node=1,repetitions=1)
        matrix=list(commands(config,Path('out')));self.assertEqual(len(matrix),4)
        for _,_,cmd in matrix:
            self.assertNotIn('--cmmh_beam_workers',cmd)
            self.assertEqual('--page_helper_cpu' in cmd,cmd[cmd.index('--page_mode')+1]=='helper-prefetch')
if __name__=='__main__':unittest.main()
