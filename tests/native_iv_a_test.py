import copy
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from iv_a_native.counters import normalize,Adapter
from iv_a_native.plan import plan,helper_count,tsv
from iv_a_native.host import Protocol
from run_native_lun_probe import select_pages,load_intervals
from run_native_iv_a import check_metadata,ssd_trace
from report_native_iv_a import report
ROOT=Path(__file__).resolve().parents[1]

class NativeTest(unittest.TestCase):
    def test_guest_affinity_cli_accepts_both_ssd_modes(self):
        import verify_page_cpu_map as cpu_map
        for mode in ['ssd-sync','ssd-async']:
            args=['verify_page_cpu_map.py','guest','--pid','123','--main-cpu','0','--mode',mode]
            with patch.object(sys,'argv',args),patch.object(cpu_map,'guest',return_value={}) as guest,patch('builtins.print'):
                cpu_map.main()
                guest.assert_called_once_with(123,mode,0,[],4,'page_search')
    def raw(self,backend):return json.loads((ROOT/'tests/native-fixtures'/f'{backend}-native.json').read_text())
    def cmmh(self,count):
        r=self.raw('cmmh');r['path']['mapped_nand_reads']=count;r['total_nand_reads']=count;r['resident_pages']=count;return r
    def test_native_counters_do_not_subtract_windows(self):
        c=normalize('cmmh',self.raw('cmmh'),32,'raw.json',True)
        self.assertEqual(c['nand_reads_total'],7713);self.assertIsNone(c['generation']);self.assertIsNone(c['helper_origin_reads'])
        s=normalize('ssd',self.raw('ssd'),32,'raw.json',True)
        self.assertEqual(s['nand_reads_total'],self.raw('ssd')['demand']);self.assertEqual(s['counter_semantics'],'native_explicit_reset_window')
        for backend,bad in [('cmmh',self.raw('cmmh')),('ssd',self.raw('ssd'))]:
            if backend=='cmmh':bad['path']['unmapped_read_alloc_writes']=1
            else:bad['unmapped_reads']=1
            with self.assertRaises(ValueError):normalize(backend,bad,32,'raw',True)
    def test_window_controls_are_only_at_boundaries(self):
        test=self
        class Control:
            def window_stats(self,*args,**kwargs):
                values=[99,0,7];self.calls=getattr(self,'calls',0)+1
                return {'raw':test.cmmh(values[self.calls-1])}
            def clear(self,**kwargs):self.clears=getattr(self,'clears',0)+1;return b'cold'
        class Host:backend='cmmh';C=Control();q=None;runtime='runtime'
        host=Host();adapter=Adapter(host)
        with tempfile.TemporaryDirectory() as tmp:
            adapter.begin(tmp)
            with self.assertRaises(RuntimeError):adapter.begin(tmp)
            result=adapter.end(tmp,1)
            self.assertEqual(result['nand_reads_total'],7);self.assertEqual(host.C.calls,3);self.assertEqual(host.C.clears,1)
            with self.assertRaises(RuntimeError):adapter.end(tmp,1)
    def test_plan_separates_backends_and_trace_windows(self):
        configs=[json.loads((ROOT/'configs'/f'iv-a-{b}-w4.example.json').read_text()) for b in ['ssd','cmmh']]
        self.assertEqual([len(plan(c,'performance')) for c in configs],[6,15])
        c=configs[1];rows=plan(c,'guest-trace');self.assertEqual(len(rows),15)
        self.assertEqual({r['trace_first'] for r in rows},{0,4992,9984});self.assertTrue(all(r['queries']==10000 and not r['device_trace'] for r in rows))
        self.assertTrue(all(r['queries']==32 and r['device_trace'] for r in plan(c,'smoke')))
        self.assertEqual(len(tsv(plan(c,'performance')).splitlines()),15)
        for w in [2,4,8]:
            self.assertEqual(helper_count('parallel-prefetch',w),w);self.assertEqual(helper_count('helper-prefetch',w),1)
        with self.assertRaises(ValueError):plan(dict(c,helper_cpus=[1]),'smoke')
        with self.assertRaises(ValueError):plan(dict(c,smoke_queries=10000),'smoke')
    def test_protocol_rejects_wrong_gate_and_early_exit(self):
        class Stream:pass
        s=Stream();s.queue=queue.Queue();s.lines=[];s.pid=None
        s.queue.put('PAPER06_GUEST_PID pid=55');s.queue.put('SESSION_NEXT pass=foo')
        p=Protocol(s);self.assertEqual(p.expect('SESSION_NEXT')['pass'],'foo');self.assertEqual(p.pid,55)
        s.queue.put('SESSION_SAVED pass=foo')
        with self.assertRaises(ValueError):p.expect('CMMH_READY')
        s.queue.put(None)
        with self.assertRaises(RuntimeError):p.expect('SEARCH_MEASURED')
    def test_selects_observed_physical_luns_not_logical_ids(self):
        samples=[dict(file_page=i+1,lpn=1000+17*i,gpa=(1000+17*i)*4096) for i in range(16)]
        reads=[dict(page_id=str(s['lpn']),channel_id=i%4,lun_id=3) for i,s in enumerate(samples)]
        result=select_pages(samples,reads,4)
        self.assertEqual(len({(p['channel_id'],p['lun_id']) for p in result['independent']}),4)
        self.assertEqual(len({(p['channel_id'],p['lun_id']) for p in result['same']}),1)
        with self.assertRaises(ValueError):select_pages(samples,reads[:-1],4)
    def test_femu_trace_count_and_same_lun(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'trace.csv';p.write_text('sequence,service_start_ns,service_end_ns,channel,lun\n0,0,40000,0,0\n1,1,40001,1,0\n')
            result=ssd_trace(p,dict(trace_enabled=False,dropped=0,trace_rows=2),2,40)
            self.assertEqual(result['max_service_concurrency'],2)
            p.write_text(p.read_text().replace('1,0\n','0,0\n'))
            with self.assertRaises(ValueError):ssd_trace(p,dict(trace_enabled=False,dropped=0,trace_rows=2),2,40)
    def test_report_uses_three_run_means_not_trace_latency(self):
        # Synthetic files exercise aggregation only, never published as observations.
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);session=root/'session';session.mkdir();cells=[]
            for mode,scale in [('ssd-sync',1),('ssd-async',.5)]:
                for rep in [1,2,3]:
                    cell=dict(label=f'{mode}-{rep}',phase='performance',mode=mode,W=4,L=300,queries=10000,repetition=rep,trace_first=0,trace_count=0,device_trace=False)
                    cells.append(cell);unit=session/'runs'/cell['label'];unit.mkdir(parents=True)
                    summary=dict(cell,status='PASS',backend='ssd',stem=str(unit/'run'),query_count=10000,recall_percent=91,
                        latency_us={'mean':rep*1000*scale},nand={'nand_reads_per_query':10},
                        phase_mean_us=dict(prepare_or_submit_us=0,previous_page_us=100,wait_us=100,cached_node_us=0,seed_expand_us=0,other_us=rep*1000*scale-200),
                        cpu_mean_us={'main':100,'helper':0})
                    (unit/'summary.json').write_text(json.dumps(summary))
            (session/'manifest.json').write_text(json.dumps(dict(config={'backend':'ssd'},scope='performance',cells=cells,source_commit='synthetic')))
            (session/'status.json').write_text(json.dumps(dict(status='COMPLETE',completed=[c['label'] for c in cells])))
            trace=root/'trace';trace.mkdir();traced=dict(cells[0],label='trace-only',phase='guest-trace',trace_count=16)
            unit=trace/'runs'/traced['label'];unit.mkdir(parents=True)
            (unit/'summary.json').write_text(json.dumps(dict(summary,**traced,latency_us={'mean':999999999})))
            (trace/'manifest.json').write_text(json.dumps(dict(config={'backend':'ssd'},scope='guest-trace',cells=[traced],source_commit='synthetic')))
            (trace/'status.json').write_text(json.dumps(dict(status='COMPLETE',completed=[traced['label']])))
            with patch('report_native_iv_a.summarize',return_value={'recall_percent':91}):rows,comp=report([session,trace],root/'report')
            baseline=next(r for r in rows if r['mode']=='ssd-sync')
            self.assertEqual((baseline['latency_ms_mean'],baseline['latency_ms_sd']),(2,1));self.assertEqual(comp[0]['latency_improvement_percent'],50)
            self.assertEqual(len(rows),2);self.assertEqual(len(list((root/'report/figures').glob('*.pdf'))),3)
            state=json.loads((session/'status.json').read_text());state['status']='FAILED';(session/'status.json').write_text(json.dumps(state))
            with self.assertRaises(ValueError):report([session],root/'bad-report')

if __name__=='__main__':unittest.main()
