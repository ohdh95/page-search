#include "ssd_cached_file_reader.h"
#include "cmmh_aligned_file_reader.h"
#include "cmmh_index_backing.h"
#include <algorithm>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <numeric>
#include <random>

using Clock = std::chrono::steady_clock;
static double us(Clock::time_point a, Clock::time_point b) {
  return std::chrono::duration<double,std::micro>(b-a).count();
}
static void gate(const char *expected) {
  std::string line;
  if (!std::getline(std::cin,line) || line!=expected) throw std::runtime_error("microbench gate mismatch");
}
int main(int argc,char **argv) {
  try {
    if(argc!=8) throw std::runtime_error("backend file node W main_cpu rounds output_prefix");
    const std::string backend=argv[1],file=argv[2],output=argv[7];
    const int node=std::stoi(argv[3]),cpu=std::stoi(argv[5]);
    const unsigned width=std::stoul(argv[4]),rounds=std::stoul(argv[6]);
    // SSD reads the original full graph, while CMM-H stages its exact 16-MiB
    // prefix. Restrict both paths to identical file offsets and random order.
    const size_t bytes=std::filesystem::file_size(file),pages=std::min<size_t>(bytes/4096,4096);
    if((backend!="ssd" && backend!="cmmh") || !width || width>8 || !rounds || width*rounds>pages)
      throw std::runtime_error("microbench bounds");
    std::shared_ptr<diskann::CmmhIndexBacking> backing;
    std::shared_ptr<AlignedFileReader> reader;
    if(backend=="cmmh") {
      backing=std::make_shared<diskann::CmmhIndexBacking>(node,bytes);
      backing->stage_file(file);backing->emit_verification_hooks(std::cout,"microbench");
      reader=std::make_shared<CmmhAlignedFileReader>(backing,width-1,cpu+1);
    } else reader=std::make_shared<SsdCachedFileReader>(0);
    reader->open(file);reader->register_thread();auto &ctx=reader->get_ctx();
    cpu_set_t mask;CPU_ZERO(&mask);CPU_SET(cpu,&mask);
    if(pthread_setaffinity_np(pthread_self(),sizeof(mask),&mask))throw std::runtime_error("microbench CPU pin");
    void *buffer=nullptr;if(posix_memalign(&buffer,4096,width*4096))throw std::bad_alloc();
    std::vector<uint64_t> order(pages);std::iota(order.begin(),order.end(),0);
    std::mt19937_64 generator(20261127);std::shuffle(order.begin(),order.end(),generator);
    struct Result { double prepare,wait,total,helper; };
    for(const std::string phase:{"cold","warm"}) {
      if(backing) {
        // Outside timing: cold reset follows this gate; warm retains device
        // entries while evicting CPU cache lines for the same unique pages.
        for(size_t i=0;i<width*rounds;++i) {
          auto *address=reader->memory_address(order[i]*4096,4096);
          for(size_t j=0;j<4096;j+=64)_mm_clflush(address+j);
        }
        _mm_mfence();
      }
      std::cout<<"MICRO_READY phase="<<phase<<" W="<<width<<" rounds="<<rounds<<std::endl;
      gate("GO");
      std::vector<Result> results;results.reserve(rounds);
      for(unsigned i=0;i<rounds;++i) {
        diskann::QueryStats stats;stats.query_id=i;stats.beam_id=i;
        reader->set_query_stats(ctx,&stats);
        std::vector<MemoryPage> memory;
        std::vector<AlignedRead> reads;
        for(unsigned j=0;j<width;++j) {
          uint64_t offset=order[size_t(i)*width+j]*4096;
          memory.push_back({offset,4096});reads.emplace_back(offset,4096,static_cast<char *>(buffer)+4096*j);
        }
        auto begin=Clock::now();
        int token=backing?reader->prepare_beam(memory,ctx):reader->submit_reqs(reads,ctx);
        auto prepared=Clock::now();
        if(backing)reader->wait_beam(ctx,token);else reader->get_events(ctx,token);
        auto end=Clock::now();
        results.push_back({us(begin,prepared),us(prepared,end),us(begin,end),stats.helper_cpu_us});
      }
      std::cout<<"MICRO_DONE phase="<<phase<<" W="<<width<<" rounds="<<rounds<<std::endl;
      gate("SAVE");
      std::ofstream data(output+"_"+phase+".csv");
      data<<std::setprecision(12)<<"sample,prepare_us,wait_us,batch_us,helper_cpu_us\n";
      for(size_t i=0;i<results.size();++i){auto &r=results[i];data<<i<<','<<r.prepare<<','<<r.wait<<','<<r.total<<','<<r.helper<<'\n';}
      data.close();
      std::cout<<"MICRO_SAVED phase="<<phase<<std::endl;
    }
    reader->deregister_all_threads();reader->close();std::free(buffer);
  } catch(const std::exception &error) {std::cerr<<error.what()<<'\n';return 1;}
}
