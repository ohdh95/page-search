#include "page_access.h"
#include <atomic>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <numa.h>

void require(bool ok,const char *message){if(!ok)throw std::runtime_error(message);}
template<class F> void rejects(F f){bool caught=false;try{f();}catch(const std::exception&){caught=true;}require(caught,"expected exception");}
int main(){
  const std::string file="/tmp/iv-a-reader-"+std::to_string(getpid());
  {std::ofstream out(file,std::ios::binary);std::vector<char> data(5*4096,37);out.write(data.data(),data.size());}
  int node=0;while(node<=numa_max_node() && !numa_bitmask_isbitset(numa_all_nodes_ptr,node))++node;
  auto backing=std::make_shared<diskann::CmmhIndexBacking>(node,5*4096);backing->stage_file(file);
  for(auto mode:{PageAccessMode::SyncLoad,PageAccessMode::HelperPrefetch,PageAccessMode::LateLoad,PageAccessMode::LatePrepare}){
    std::atomic<unsigned> touches{0};
    PageAccessReader reader(backing,mode,-1,[&](const volatile uint8_t *p){
      require((reinterpret_cast<uintptr_t>(p)-reinterpret_cast<uintptr_t>(backing->data()))%4096==0,"not page start");
      ++touches;return page_demand_touch(p);
    });
    reader.open(file);reader.register_thread();auto &ctx=reader.get_ctx();
    diskann::QueryStats stats;stats.trace=std::make_shared<diskann::QueryTrace>();reader.set_query_stats(ctx,&stats);
    uint64_t expected=0;
    for(unsigned i=0;i<2000;++i){
      std::vector<MemoryPage> pages;for(unsigned j=0;j<(i%2?4u:1u);++j)pages.push_back({(j+1)*4096ULL,256});
      const auto n=reader.prepare_beam(pages,ctx);rejects([&]{reader.prepare_beam(pages,ctx);});
      rejects([&]{reader.wait_beam(ctx,n+1);});reader.wait_beam(ctx,n);
      rejects([&]{reader.wait_beam(ctx,n);});expected+=mode==PageAccessMode::LateLoad?0:n;
    }
    require(touches==expected && stats.page_touch_count==expected && reader.touched_pages()==expected,"lost/duplicate touch");
    rejects([&]{reader.prepare_beam({{UINT64_MAX-4095,1}},ctx);});
    rejects([&]{reader.prepare_beam({{4097,1}},ctx);});
    rejects([&]{reader.prepare_beam({},ctx);});
    reader.set_query_stats(ctx,nullptr);reader.close();
  }
  std::atomic<bool> fail{true};
  PageAccessReader reader(backing,PageAccessMode::HelperPrefetch,-1,[&](const volatile uint8_t *p){
    if(fail.exchange(false))throw std::runtime_error("injected helper read failure");return page_demand_touch(p);
  });
  reader.open(file);reader.register_thread();auto &ctx=reader.get_ctx();
  auto n=reader.prepare_beam({{4096,256}},ctx);rejects([&]{reader.wait_beam(ctx,n);});
  n=reader.prepare_beam({{8192,256}},ctx);reader.wait_beam(ctx,n);reader.close();
  std::atomic<unsigned> drained{0};
  {
    PageAccessReader pending(backing,PageAccessMode::HelperPrefetch,-1,[&](const volatile uint8_t *p){++drained;return page_demand_touch(p);});
    pending.open(file);pending.register_thread();pending.prepare_beam({{4096,256},{8192,256}},pending.get_ctx());
  }
  require(drained==2,"shutdown did not drain issued batch");
  rejects([&]{PageAccessReader invalid(backing,PageAccessMode::HelperPrefetch,CPU_SETSIZE);});
  if(sysconf(_SC_NPROCESSORS_CONF)<CPU_SETSIZE)
    rejects([&]{PageAccessReader pin_failure(backing,PageAccessMode::HelperPrefetch,CPU_SETSIZE-1);});
  std::filesystem::remove(file);std::cout<<"PASS IV-A mailbox, errors, one-byte touch, rapid reuse, shutdown and affinity failure\n";
}
