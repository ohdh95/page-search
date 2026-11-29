#include "page_access.h"
#include "search_output.h"
#include <filesystem>
#include <fstream>
#include <iostream>
#include <pthread.h>

static void gate(bool enabled,const std::string &line,const char *reply){
  std::cout<<line<<std::endl;
  if(enabled){std::string input;if(!std::getline(std::cin,input)||input!=reply)throw std::runtime_error("expected controller "+std::string(reply));}
}
int main(int argc,char **argv){
  if(argc!=6 && argc!=7){std::cerr<<"Usage: page_prepare_microbench CMMH_NODE DRAM_NODE MAIN_CPU HELPER_CPU OUTPUT_STEM [--gated]\n";return 2;}
  try{
    const int cmmh_node=std::stoi(argv[1]),dram_node=std::stoi(argv[2]),main_cpu=std::stoi(argv[3]),helper_cpu=std::stoi(argv[4]);
    if(main_cpu<0||helper_cpu<0||main_cpu>=CPU_SETSIZE||helper_cpu>=CPU_SETSIZE||main_cpu==helper_cpu)
      throw std::invalid_argument("distinct valid main/helper CPUs required");
    const bool gated=argc==7 && std::string(argv[6])=="--gated";
    if(argc==7 && !gated)throw std::invalid_argument("unknown argument");
    const std::string stem=argv[5],file=stem+"_input.bin";
    if(std::filesystem::exists(file))throw std::runtime_error("output input file already exists");
    {std::ofstream out(file,std::ios::binary);out.exceptions(std::ios::failbit|std::ios::badbit);
      std::vector<char> bytes(8192,37);out.write(bytes.data(),bytes.size());}
    cpu_set_t mask;CPU_ZERO(&mask);CPU_SET(main_cpu,&mask);
    if(pthread_setaffinity_np(pthread_self(),sizeof(mask),&mask))throw std::runtime_error("main pin failed");
    auto report=diskann::output_file(stem+"_e0.jsonl");
    for(const std::string label:{"main","helper","dram"}){
      auto backing=std::make_shared<diskann::CmmhIndexBacking>(label=="dram"?dram_node:cmmh_node,8192);
      backing->stage_file(file);backing->emit_verification_hooks(std::cout,"E0-"+label);
      PageAccessReader reader(backing,label=="helper"?PageAccessMode::HelperPrefetch:PageAccessMode::SyncLoad,helper_cpu);
      reader.open(file);reader.register_thread();auto &ctx=reader.get_ctx();
      diskann::QueryStats stats;stats.beam_id=1;stats.trace=std::make_shared<diskann::QueryTrace>();reader.set_query_stats(ctx,&stats);
      gate(gated,"E0_READY case="+label,"GO"); // Controller verifies placement, resets device cache, snapshots counters.
      const auto start=diskann::monotonic_ns();
      const auto n=reader.prepare_beam({{4096,4096}},ctx);reader.wait_beam(ctx,n);
      const auto prepared=diskann::monotonic_ns();
      gate(gated,"E0_PREPARED case="+label,"PROBE"); // Snapshot first-touch NAND delta; do not reset cache here.
      const auto probe_start=diskann::monotonic_ns();
      const auto value=page_demand_touch(reinterpret_cast<const volatile uint8_t*>(reader.memory_address(4096+64,1)));
      const auto probe_end=diskann::monotonic_ns();
      gate(gated,"E0_MEASURED case="+label,"SAVE");
      report<<"{\"case\":"<<diskann::json_string(label)<<",\"prepare_ns\":"<<prepared-start
            <<",\"different_line_probe_ns\":"<<probe_end-probe_start<<",\"value\":"<<unsigned(value)
            <<",\"gated\":"<<(gated?"true":"false")<<",\"nand_delta\":null,\"residency_verified_by_app\":false}\n";
      reader.set_query_stats(ctx,nullptr);diskann::write_query_stats(stem+"_"+label,&stats,1);
    }
    std::filesystem::remove(file);
  }catch(const std::exception &e){std::cerr<<e.what()<<'\n';return 1;}
}
