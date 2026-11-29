"""Instrument a build-tree copy of pinned Starling; do not change its decisions."""
from pathlib import Path
import sys

s = Path(sys.argv[1]).read_text()
a, b = s.split('  template<typename T>\n  void PQFlashIndex<T>::page_search_interim(', 1)
def replace(old, new):
    global a
    assert a.count(old) == 1, (old, a.count(old))
    a = a.replace(old, new)
replace('    while (k < cur_list_size && num_ios < io_limit) {',
        '    while (k < cur_list_size && num_ios < io_limit) {\n      if (stats) ++stats->beam_id;')
replace('          auto                    id = frontier[i];',
        '          auto                    id = frontier[i];\n          logical_event(stats,1,"frontier_select",id2page_[id],id,node_slot(id));')
replace('          float dist = compute_extact_dists_and_push(node_buf, id);',
        '          logical_event(stats,2,"remaining_exact",pid,id,j);\n          float dist = compute_extact_dists_and_push(node_buf, id);')
replace('          compute_and_push_nbrs(vis_cand[j].second, nk);',
        '          const auto slot=(vis_cand[j].second-sector_buf)/max_node_len;\n          logical_event(stats,3,"extra_expand",pid,gp_layout_[pid][slot],slot);\n          compute_and_push_nbrs(vis_cand[j].second, nk);')
replace('            compute_extact_dists_and_push(node_buf, id);',
        '            logical_event(stats,4,"seed_expand",pid,id,j);\n            compute_extact_dists_and_push(node_buf, id);')
replace('      indices[t] = full_retset[i].id;',
        '      logical_event(stats,5,"topk",id2page_[full_retset[i].id],full_retset[i].id,t);\n      indices[t] = full_retset[i].id;')
Path(sys.argv[2]).write_text('#include "search_instrumentation.h"\n'+a+'  template<typename T>\n  void PQFlashIndex<T>::page_search_interim('+b)
