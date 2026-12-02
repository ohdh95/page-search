#include "selective_page_state.h"
#include "graph_access_stats.h"
#include <cassert>
#include <iostream>
#include <vector>
using namespace diskann;
int main() {
  const std::vector<unsigned> page{9,4,8,2,7,6};
  unsigned calls=0;
  auto rank=[&](const unsigned* ids,size_t n,float* scores){++calls;for(size_t i=0;i<n;++i)scores[i]=ids[i]%2;};
  SelectivePageState zero(0);
  assert(!zero.begin_page(1));assert(zero.select(page,{},rank).ids.empty());assert(calls==0);
  SelectivePageState state(2);
  state.mark_expanded(9);state.mark_expanded(4);
  assert(state.begin_page(10));assert(!state.begin_page(10));
  auto chosen=state.select(page,{8},rank);
  assert(chosen.eligible==3);assert((chosen.ids==std::vector<unsigned>{2,6}));
  state.mark_expanded(2);state.mark_expanded(6);
  bool duplicate=false;try{state.mark_expanded(2);}catch(const std::logic_error&){duplicate=true;}assert(duplicate);
  assert(state.begin_page(11));assert(state.select({8},{8},rank).ids.empty());assert(calls==1);
  SelectivePageState all(15);all.mark_expanded(9);assert(all.begin_page(1));assert(all.select(page,{4},rank).ids.size()==4);
  GraphAccessStats g;g.enabled=true;g.trace_ranges=true;
  g.record(1,0,0,4096,128,GraphRole::Target,GraphField::Vector,GraphPhase::Seed);
  g.record(1,0,0,4224,4,GraphRole::Target,GraphField::Degree,GraphPhase::Seed);
  g.record(1,0,0,4228,124,GraphRole::Target,GraphField::Neighbors,GraphPhase::Seed);
  assert(g.semantic_bytes()==256 && g.line_refs==5 && g.unique_lines==4);
  g.exact(0);g.exact(0);g.expand(0);g.expand(0);assert(g.exact_unique==1&&g.expanded_unique==1&&g.repeated_expansions==1);
  g.record(2,1,1,8192+63,2,GraphRole::Extra,GraphField::Vector,GraphPhase::Seed);
  assert(g.unique_lines==6&&g.line_refs==7&&g.ranges.size()==4);
  g.record(2,1,1,0,0,GraphRole::Extra,GraphField::Neighbors,GraphPhase::Seed);assert(g.ranges.size()==4);
  g.finish();assert(g.unique_lines==6&&g.ranges.size()==4);
  std::cout<<"selective policy and semantic cache-line accounting: PASS\n";
}
