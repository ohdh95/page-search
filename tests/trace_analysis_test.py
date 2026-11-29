import importlib.util
from pathlib import Path
import csv
import tempfile

path = Path(__file__).resolve().parents[1] / 'scripts/analyze_search_trace.py'
spec = importlib.util.spec_from_file_location('trace_analysis', path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
assert module.union([(0,10),(5,15),(20,21)]) == [[0,15],[20,21]]
assert module.intersection([(0,10),(5,15)], [(7,20)]) == 8
assert module.intersection([(0,4)], [(4,8)]) == 0
with tempfile.TemporaryDirectory() as tmp:
    p = Path(tmp) / 'trace.csv'
    # Two readers overlap each other: their contribution must be unioned.
    data = [('submit_start',1,0,-1), ('helper_read_start',2,1,0), ('main_read_start',1,2,1),
            ('main_read_end',1,5,1), ('previous_start',1,6,-1), ('helper_read_end',2,10,0),
            ('previous_end',1,12,-1), ('wait_end',1,13,-1)]
    with p.open('w') as f:
        writer = csv.writer(f)
        writer.writerow(['query_id','beam_id','event','thread_id','timestamp_ns','page_id','node_id'])
        writer.writerows((0,1,e,t,ns,page,-1) for e,t,ns,page in data)
    result = module.analyze(p, {'backend':'cmmh','page_pipeline':True})['rows'][0]
    assert result['preparation_compute_overlap_ns'] == 4
    assert result['preparation_union_ns'] == 9
    assert result['submit_collect_compute_upper_bound_ns'] == 6
    try:
        module.analyze(p, {'backend':'cmmh','page_pipeline':False})
    except ValueError:
        pass
    else:
        raise AssertionError('OFF overlap was accepted')
    ssd = module.analyze(p, {'backend':'ssd','page_pipeline':True})
    assert ssd['rows'][0]['preparation_compute_overlap_ns'] is None
    assert ssd['nand_service_overlap_ns'] is None
print('PASS interval unions, overlap, OFF rejection, SSD/NAND interpretation')
