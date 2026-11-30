#include "page_access.h"
#include "search_output.h"
#include <filesystem>
#include <fstream>
#include <iostream>
#include <set>
#include <sstream>
#include <pthread.h>

int main(int argc,char **argv) {
  try {
    if(argc!=6)throw std::invalid_argument("Usage: page_parallel_probe NODE MAIN_CPU HELPER_CPUS CANDIDATE_PAGES OUTPUT_STEM");
    const int node=std::stoi(argv[1]),main_cpu=std::stoi(argv[2]);
    const unsigned pages=std::stoul(argv[4]);const std::string stem=argv[5],file=stem+"_input.bin";
    std::vector<int> cpus;std::istringstream input(argv[3]);std::string token;std::set<int> unique{main_cpu};
    while(std::getline(input,token,',')){int cpu=std::stoi(token);if(cpu<0||cpu>=CPU_SETSIZE||!unique.insert(cpu).second)throw std::invalid_argument("distinct CPUs required");cpus.push_back(cpu);}
    if(main_cpu<0||main_cpu>=CPU_SETSIZE||cpus.empty()||cpus.size()>128||pages<cpus.size()||pages>4096)
      throw std::invalid_argument("invalid probe geometry/CPU pool");
    if(std::filesystem::exists(file))throw std::runtime_error("probe output exists");
    {std::ofstream out(file,std::ios::binary);out.exceptions(std::ios::badbit|std::ios::failbit);
     std::vector<char> bytes((pages+1)*4096,37);out.write(bytes.data(),bytes.size());}
    auto backing=std::make_shared<diskann::CmmhIndexBacking>(node,(pages+1)*4096);
    backing->stage_file(file);backing->emit_verification_hooks(std::cout,"parallel-probe");
    cpu_set_t mask;CPU_ZERO(&mask);CPU_SET(main_cpu,&mask);
    if(pthread_setaffinity_np(pthread_self(),sizeof(mask),&mask))throw std::runtime_error("main pin failed");
    PageAccessReader reader(backing,PageAccessMode::ParallelPrefetch,cpus);reader.open(file);reader.register_thread();auto &ctx=reader.get_ctx();
    unsigned query=0;
    for(const std::string label:{"map","independent","same"}) {
      std::cout<<"PROBE_READY case="<<label<<" W="<<cpus.size()<<" pages="<<pages<<std::endl;
      std::string line;if(!std::getline(std::cin,line))throw std::runtime_error("missing GO");
      diskann::QueryStats stats;stats.query_id=query++;stats.beam_id=1;stats.trace=std::make_shared<diskann::QueryTrace>();
      reader.set_query_stats(ctx,&stats);
      if(label=="map"){
        if(line!="GO")throw std::runtime_error("map expects GO");
        for(unsigned i=1;i<=pages;++i){page_demand_touch(reinterpret_cast<const volatile uint8_t*>(reader.memory_address(uint64_t(i)*4096,1)));++stats.page_touch_count;}
      } else {
        if(line.rfind("GO ",0)!=0)throw std::runtime_error("expected GO followed by actual mapped file pages");
        std::istringstream selected(line.substr(3));std::vector<MemoryPage> batch;std::set<unsigned> seen;
        while(std::getline(selected,token,',')){unsigned p=std::stoul(token);if(!p||p>pages||!seen.insert(p).second)throw std::invalid_argument("invalid/duplicate file page");batch.push_back({uint64_t(p)*4096,4096});}
        if(batch.size()!=cpus.size())throw std::invalid_argument("one selected page per helper required");
        int n=reader.prepare_beam(batch,ctx);reader.wait_beam(ctx,n);
      }
      reader.set_query_stats(ctx,nullptr);
      std::cout<<"PROBE_MEASURED case="<<label<<" touches="<<stats.page_touch_count<<std::endl;
      if(!std::getline(std::cin,line)||line!="SAVE")throw std::runtime_error("expected SAVE");
      diskann::write_query_stats(stem+"_"+label,&stats,1);
    }
    std::filesystem::remove(file);
  } catch(const std::exception &e){std::cerr<<e.what()<<std::endl;return 1;}
}
