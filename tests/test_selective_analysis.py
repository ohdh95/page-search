import csv
import tempfile
import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from analyze_selective import cache_model,lines_for_range,graph_summary,FIELDS
from selective_plan import plan,command

class Tests(unittest.TestCase):
    def config(self):
        return dict(backend='cmmh',main_cpu=0,helper_cpus=[],allowed_guest_cpus=list(range(8)),
                    expected_device={'next_n':0},W=4,L=[100,300],query_count=10000,repetitions=1,
                    cases=[{'label':'beam','search_mode':'beam'},{'label':'original','search_mode':'page','use_ratio':1.0},{'label':'k0','search_mode':'selective','extra_k':0},{'label':'k4','search_mode':'selective','extra_k':4}],
                    guest_binary='/test/page_search',index_prefix='/test/bnf',graph='/test/graph',query_file='/test/q',ground_truth='/test/gt',cmmh_node=1)
    def test_range(self):
        self.assertEqual(list(lines_for_range(63,2)),[0,1]);self.assertEqual(list(lines_for_range(64,0)),[])
    def test_cache(self):
        rs=[dict(query_id=q,graph_offset=x,bytes=1) for q,x in [(0,0),(0,64),(0,0),(1,0),(1,64)]]
        self.assertEqual(cache_model(rs,128,1)['line_fills'],4)
        self.assertEqual(cache_model(rs,128,1,False)['line_fills'],2)
        self.assertEqual(cache_model(rs,64,1)['line_fills'],5)
    def test_summary_and_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            stem=Path(tmp)/'run'
            meta=dict(graph_access_stats=True,cache_line_bytes=64,H=0,query_count=1,search_mode='selective',
                      extra_k=0,record_bytes=256,vector_bytes=128,nodes_per_page=16,backend='cmmh',
                      trace_enabled=True,trace_count=1,trace_first=0)
            graph={k:0 for k in FIELDS}
            graph.update(round_count_all=1,expanded_unique_nodes=1,full_exact_unique_nodes=1,
                         vector_read_bytes=128,degree_read_bytes=4,neighbors_read_bytes=124,
                         graph_semantic_bytes=256,graph_line_refs=5,graph_unique_lines=4,
                         unique_line_payload_bytes=256,no_reuse_line_payload_bytes=320)
            def write(suffix,rows):
                with open(str(stem)+suffix,'w',newline='') as f:
                    w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
            write('_graph_access.csv',[dict(query_id=0,**graph)])
            write('_queries.csv',[dict(query_id=0,beam_count=1,exact_distance_count=1,seed_expand_count=1,extra_expand_count=0,logical_page_requests=1)])
            write('_graph_ranges.csv',[dict(query_id=0,round_id=1,phase='seed',role='target',page_id=0,node_id=0,event=event,graph_offset=offset,bytes=size,sequence=i)
                                      for i,(event,offset,size) in enumerate([('vector_read',4096,128),('degree_read',4224,4),('neighbors_read',4228,124)])])
            result=graph_summary(stem,meta)
            self.assertEqual(result['trace_queries'],1);self.assertEqual(result['mean']['unique_line_payload_bytes'],256)
            graph['prep_touch_count']=1;write('_graph_access.csv',[dict(query_id=0,**graph)])
            with self.assertRaises(ValueError):graph_summary(stem,meta)
    def test_plan(self):
        c=self.config();cells=plan(c,'performance');self.assertEqual(len(cells),8)
        self.assertTrue(all(not x['trace_count'] and not x['device_trace'] for x in cells))
        self.assertEqual(len(plan(c,'guest-trace')),24);self.assertEqual(len(plan(c,'smoke')),8)
        cmd=command(c,cells,'/test/out');self.assertIn('--graph_access_stats',cmd);self.assertNotIn('--extra_k',cmd)
        c['cases'][0]={'label':'bad','search_mode':'selective','extra_k':16}
        with self.assertRaises(ValueError):plan(c,'performance')
    def test_deferred_plan(self):
        c = self.config()
        c['cases'].insert(0, dict(label='deferred-k4', search_mode='deferred', extra_k=4))
        with self.assertRaises(ValueError):
            plan(dict(c, schema='selective-page-v1'), 'smoke')
        c['schema'] = 'selective-page-v2'
        cells = plan(c, 'smoke')
        args = command(c, cells, '/test/out')
        self.assertEqual(args[args.index('--search_mode') + 1], 'deferred')
        self.assertEqual(args[args.index('--extra_k') + 1], '4')
        c['backend'] = 'ssd'
        c['cases'][0]['page_mode'] = 'ssd-async'
        with self.assertRaises(ValueError):
            plan(c, 'smoke')

    def test_deep(self):
        c=self.config();c.update(data_type='float',dimension=96,nodes_per_page=8)
        self.assertEqual(len(plan(c,'performance')),8)
        c['cases'][-1]['extra_k']=8
        with self.assertRaises(ValueError):plan(c,'performance')
    def test_ssd(self):
        c=self.config();c['backend']='ssd';cells=plan(c,'performance')
        self.assertTrue(all(x['mode']=='ssd-sync' for x in cells))
        c['cases'][0]['page_mode']='ssd-async'
        with self.assertRaises(ValueError):plan(c,'performance')
if __name__=='__main__':unittest.main()
