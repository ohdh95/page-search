#include "page_access.h"
#include "linux_aligned_file_reader.h"
#include "pq_flash_index.h"
#include <filesystem>
#include <fstream>
#include <iostream>
#include <numa.h>
#include <atomic>

template<class T> void check(const std::string &prefix) {
  const std::string disk=prefix+"_disk.index";
  int node=0; while(node<=numa_max_node() && !numa_bitmask_isbitset(numa_all_nodes_ptr,node)) ++node;
  auto backing=std::make_shared<diskann::CmmhIndexBacking>(node,std::filesystem::file_size(disk));
  backing->stage_file(disk);
  std::vector<char> original(backing->data(),backing->data()+backing->active_bytes());
  T *queries=nullptr;size_t count,dim,aligned;
  diskann::load_aligned_bin<T>(prefix+"_query.bin",queries,count,dim,aligned);
#ifdef ORIGINAL_REFERENCE
  std::ofstream expected(prefix+"_iv_a_reference.txt");
  const std::vector<std::string> modes{"ssd-async"};
#else
  const std::vector<std::string> modes{"ssd-async","ssd-sync","sync-load","helper-prefetch","helper-immediate-wait","late-load","late-prepare","parallel-load","parallel-prefetch"};
#endif
  size_t cases=0;
  for(const auto &mode:modes) {
#ifndef ORIGINAL_REFERENCE
    std::ifstream expected(prefix+"_iv_a_reference.txt");
    if(!expected)throw std::runtime_error("missing reference");
#endif
    for(unsigned W:{1u,2u,4u,8u}) {
    std::shared_ptr<AlignedFileReader> reader;
    if(mode.rfind("ssd-",0)==0) reader=std::make_shared<LinuxAlignedFileReader>();
    else reader=std::make_shared<PageAccessReader>(backing,parse_page_mode(mode),std::vector<int>(page_mode_helper_count(parse_page_mode(mode),W),-1));
    diskann::PQFlashIndex<T> index(reader,true);
    index.set_page_pipeline(mode!="ssd-sync" && mode!="helper-immediate-wait" && mode!="parallel-load");
    if(index.load(1,prefix.c_str(),disk))throw std::runtime_error("load failed");
    for(float sigma:{0.f,.3f,1.f}) for(unsigned L:{10u,25u})
    for(unsigned limit:{1u,4u,UINT32_MAX}) for(size_t q=0;q<count;++q) {
      const unsigned K=limit==UINT32_MAX?10:1;
      std::vector<uint64_t> ids(K);std::vector<float> distances(K);
      diskann::QueryStats stats;stats.query_id=q;stats.trace=std::make_shared<diskann::QueryTrace>();
      index.page_search(queries+q*aligned,K,0,L,ids.data(),distances.data(),W,limit,false,sigma,&stats);
      std::ostringstream out;
      out<<W<<','<<sigma<<','<<L<<','<<limit<<','<<q<<':';
      for(size_t i=0;i<K;++i){uint32_t bits;std::memcpy(&bits,&distances[i],4);out<<ids[i]<<','<<bits<<';';}
      out<<stats.n_ios<<','<<stats.n_4k<<','<<stats.n_cmps<<','<<stats.n_hops<<','<<stats.algorithm_digest<<':';
      size_t frontier=0,remaining=0,targets=0,expands=0;
      for(const auto &e:stats.trace->events) {
        if(e.event=="frontier_select")++frontier;
        else if(e.event=="remaining_exact")++remaining;
        else if(e.event=="seed_expand")++targets;
        else if(e.event=="extra_expand")++expands;
        else if(e.event!="topk")continue;
        out<<e.beam_id<<','<<e.event<<','<<e.page_id<<','<<e.node_id<<','<<e.slot<<';';
      }
#ifdef ORIGINAL_REFERENCE
      expected<<out.str()<<'\n';
#else
      std::string ref;std::getline(expected,ref);
      if(ref!=out.str())throw std::runtime_error("original logical trace/TopK mismatch mode="+mode+" case="+std::to_string(cases));
      if(frontier!=stats.logical_page_requests || targets!=stats.seed_expand_count || remaining!=stats.remaining_node_count ||
         remaining+targets!=stats.exact_distance_count || expands!=stats.extra_expand_count)
        throw std::runtime_error("inconsistent work counters");
      if(reader->supports_direct_loads() && stats.page_touch_count!=(mode=="late-load"?0:frontier))
        throw std::runtime_error("preparation must touch exactly one byte per page");
      if(reader->supports_direct_loads() && reader->needs_sector_scratch())throw std::runtime_error("unexpected sector scratch");
#endif
      ++cases;
    }
    }
  }
  if(std::memcmp(original.data(),backing->data(),original.size()))throw std::runtime_error("backing mutated");
#ifndef ORIGINAL_REFERENCE
  // A helper exception must return query scratch and drain the ticket so the
  // same index can serve the next query (not merely survive reader teardown).
  for(auto mode:{PageAccessMode::HelperPrefetch,PageAccessMode::ParallelLoad,PageAccessMode::ParallelPrefetch}) {
    std::atomic<bool> fail{true};
    std::shared_ptr<AlignedFileReader> reader=std::make_shared<PageAccessReader>(backing,mode,std::vector<int>(page_mode_helper_count(mode,4),-1),
        [&](const volatile uint8_t *p){if(fail.exchange(false)){throw std::runtime_error("injected query read failure");}return page_demand_touch(p);});
    diskann::PQFlashIndex<T> index(reader,true);
    index.set_page_pipeline(mode!=PageAccessMode::ParallelLoad);
    if(index.load(1,prefix.c_str(),disk))throw std::runtime_error("load failed");
    uint64_t id;float distance;diskann::QueryStats failed,recovered;bool caught=false;
    try{index.page_search(queries,1,0,25,&id,&distance,4,UINT32_MAX,false,1,&failed);}
    catch(const std::runtime_error&){caught=true;}
    if(!caught)throw std::runtime_error("injected error not propagated");
    index.page_search(queries,1,0,25,&id,&distance,4,UINT32_MAX,false,1,&recovered);
    if(!recovered.seed_expand_count || recovered.helper_cpu_us<=0)throw std::runtime_error("query did not recover");
  }
#endif
  diskann::aligned_free(queries);
  std::cout<<"IV_A_COMPARISONS="<<cases<<'\n';
}
int main(int argc,char **argv) {
  if(argc!=3)return 2;
  if(std::string(argv[2])=="float")check<float>(argv[1]);else check<uint8_t>(argv[1]);
}
