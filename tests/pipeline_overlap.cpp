#include "cmmh_aligned_file_reader.h"
#include "page_access.h"
#include "linux_aligned_file_reader.h"
#include "pq_flash_index.h"
#include <chrono>
#include <filesystem>
#include <iostream>
#include <numa.h>

struct Observation {
  std::mutex mutex;
  std::condition_variable ready;
  bool asynchronous = false, pending = false, waiting = false, release = false, stop = false, pipeline = true;
  bool helper_started = false;
  size_t phases_pending = 0, distances_pending = 0, submits = 0, waits = 0;
  std::thread::id search_thread = std::this_thread::get_id();
} observed;
namespace diskann {
void test_pipeline_phase(const char *) {
  std::lock_guard<std::mutex> lock(observed.mutex);
  if (std::this_thread::get_id() != observed.search_thread) throw std::runtime_error("compute helper introduced");
  if (observed.pending) {
    if (!observed.pipeline) throw std::runtime_error("OFF entered previous/cache computation before completion");
    if (observed.asynchronous) ++observed.phases_pending;
  }
}
void test_pipeline_distance(unsigned) {
  std::lock_guard<std::mutex> lock(observed.mutex);
  if (observed.pending) {
    if (!observed.pipeline) throw std::runtime_error("OFF computed distance before completion");
    if (observed.asynchronous) ++observed.distances_pending;
  }
}
}
class DelayedReader : public AlignedFileReader {
  std::shared_ptr<AlignedFileReader> inner_;
  void begin(bool asynchronous) {
    std::lock_guard<std::mutex> lock(observed.mutex);
    if (observed.pending) throw std::runtime_error("uncollected beam");
    observed.asynchronous = asynchronous; observed.pending = true; observed.release = false; observed.helper_started = false; ++observed.submits;
  }
  void before_wait() {
    std::unique_lock<std::mutex> lock(observed.mutex);
    if (!observed.pending) throw std::runtime_error("empty/duplicate wait");
    observed.waiting = true; ++observed.waits; observed.ready.notify_all();
    if (!observed.ready.wait_for(lock, std::chrono::seconds(5), [] { return observed.release; }))
      throw std::runtime_error("test controller failed to release reads");
  }
  void after_wait() { std::lock_guard<std::mutex> lock(observed.mutex); observed.pending = false; }
 public:
  explicit DelayedReader(std::shared_ptr<AlignedFileReader> inner) : inner_(std::move(inner)) {}
  IOContext &get_ctx() override { return inner_->get_ctx(); }
  void register_thread() override { inner_->register_thread(); }
  void deregister_thread() override { inner_->deregister_thread(); }
  void deregister_all_threads() override { inner_->deregister_all_threads(); }
  void open(const std::string &path) override { inner_->open(path); }
  void close() override { inner_->close(); }
  void read(std::vector<AlignedRead> &r, IOContext &c, bool a = false) override { inner_->read(r,c,a); }
  int submit_reqs(std::vector<AlignedRead> &r, IOContext &c) override { begin(true); return inner_->submit_reqs(r,c); }
  void get_events(IOContext &c, int n) override { before_wait(); inner_->get_events(c,n); after_wait(); }
  bool needs_sector_scratch() const override { return inner_->needs_sector_scratch(); }
  void drain_pending(IOContext &c) noexcept override { inner_->drain_pending(c); }
  bool supports_direct_loads() const override { return inner_->supports_direct_loads(); }
  void set_query_stats(IOContext &c, diskann::QueryStats *s) override { inner_->set_query_stats(c,s); }
  const char *memory_address(uint64_t o, uint64_t n) const override { return inner_->memory_address(o,n); }
  int prepare_beam(const std::vector<MemoryPage> &p, IOContext &c) override {
#ifdef IV_A_PROBE
    begin(true); auto n=inner_->prepare_beam(p,c);
    std::unique_lock<std::mutex> lock(observed.mutex);
    if(!observed.ready.wait_for(lock,std::chrono::seconds(5),[]{return observed.helper_started;}))
      throw std::runtime_error("helper did not enter load");
    return n;
#else
    begin(p.size()>1); return inner_->prepare_beam(p,c);
#endif
  }
  void wait_beam(IOContext &c, int n) override { before_wait(); inner_->wait_beam(c,n); after_wait(); }
};
int main(int argc, char **argv) {
  if (argc != 2) return 2;
  const std::string prefix = argv[1], disk = prefix + "_disk.index";
  int node = 0;
  while (node <= numa_max_node() && !numa_bitmask_isbitset(numa_all_nodes_ptr, node)) ++node;
  auto backing = std::make_shared<diskann::CmmhIndexBacking>(node, std::filesystem::file_size(disk));
  backing->stage_file(disk);
#ifdef IV_A_PROBE
  for (unsigned width : {1u,4u}) for (bool parallel : {false,true}) for (bool memory : {true}) for (bool pipeline : {true,false}) {
#else
  const unsigned width=4;
  for (bool memory : {false, true}) for (bool pipeline : {true, false}) {
#endif
    observed.pending = observed.waiting = observed.release = observed.stop = false;
    observed.pipeline = pipeline;
    observed.phases_pending = observed.distances_pending = observed.submits = observed.waits = 0;
    // A distinct test controller releases the reads even in OFF mode. It never
    // performs search computation and is not part of the production scheduler.
    std::thread controller([] {
      std::unique_lock<std::mutex> lock(observed.mutex);
      for (;;) {
        observed.ready.wait(lock, [] { return observed.stop || observed.waiting; });
        if (observed.stop) return;
        observed.waiting = false; observed.release = true; observed.ready.notify_all();
      }
    });
    try {
      auto touch = [](const volatile uint8_t *address) -> uint8_t {
        if (std::this_thread::get_id() != observed.search_thread) {
          std::unique_lock<std::mutex> lock(observed.mutex);
          observed.helper_started=true; observed.ready.notify_all();
          if (!observed.ready.wait_for(lock, std::chrono::seconds(5), [] { return observed.release; }))
            throw std::runtime_error("helper was not released");
        }
        return *address;
      };
      std::shared_ptr<AlignedFileReader> backend;
#ifdef IV_A_PROBE
      if (memory) backend = std::make_shared<PageAccessReader>(backing,parallel ? (pipeline?PageAccessMode::ParallelPrefetch:PageAccessMode::ParallelLoad) : PageAccessMode::HelperPrefetch,std::vector<int>(parallel?width:1,-1),touch);
#else
      if (memory) backend = std::make_shared<CmmhAlignedFileReader>(backing,3,-1,CmmhAlignedFileReader::Copy{},touch);
#endif
      else backend = std::make_shared<LinuxAlignedFileReader>();
      std::shared_ptr<AlignedFileReader> reader = std::make_shared<DelayedReader>(backend);
      diskann::PQFlashIndex<float> index(reader,true);
      index.set_page_pipeline(pipeline);
      if (index.load(1,prefix.c_str(),disk)) throw std::runtime_error("load failed");
      float *queries = nullptr; size_t count,dim,aligned;
      diskann::load_aligned_bin<float>(prefix+"_query.bin",queries,count,dim,aligned);
      for (bool cached : {false,true}) {
        if (cached) { std::vector<uint32_t> ids{0,3,17}; index.load_cache_list(ids); }
        for (size_t i=0;i<count;++i) {
          uint64_t ids[1]; float distances[1];
          index.page_search(queries+i*aligned,1,0,25,ids,distances,width,100,false,0.3f);
        }
      }
      diskann::aligned_free(queries);
      if (observed.submits != observed.waits || !observed.submits || observed.pending)
        throw std::runtime_error("completion must be collected exactly once per nonempty beam");
      if (pipeline && (!observed.phases_pending || !observed.distances_pending))
        throw std::runtime_error("ON did not overlap previous-page computation with pending reads");
      std::cout << "PASS forced delay backend=" << (memory ? "cmmh" : "ssd") << " pipeline=" << pipeline
                << " W=" << width << " submits=" << observed.submits << " waits=" << observed.waits
                << " pending_phases=" << observed.phases_pending << " pending_distances=" << observed.distances_pending << '\n';
    } catch (...) {
      { std::lock_guard<std::mutex> lock(observed.mutex); observed.stop = observed.release = true; }
      observed.ready.notify_all(); controller.join(); throw;
    }
    { std::lock_guard<std::mutex> lock(observed.mutex); observed.stop = true; }
    observed.ready.notify_all(); controller.join();
  }
}
