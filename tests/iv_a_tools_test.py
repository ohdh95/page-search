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

    def test_matrix_pins_exactly_one_helper(self):
        config=dict(binary='page_search',data_type='uint8',index_prefix='idx',cmmh_graph='graph',query_file='q',ground_truth='gt',
                    main_cpu=0,helper_cpu=1,cmmh_node=1,repetitions=1)
        matrix=list(commands(config,Path('out')));self.assertEqual(len(matrix),4)
        for _,_,cmd in matrix:
            self.assertNotIn('--cmmh_beam_workers',cmd)
            self.assertEqual('--page_helper_cpu' in cmd,cmd[cmd.index('--page_mode')+1]=='helper-prefetch')
if __name__=='__main__':unittest.main()
