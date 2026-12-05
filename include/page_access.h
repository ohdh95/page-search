#pragma once
#include "aligned_file_reader.h"
#include "cmmh_index_backing.h"
#include <condition_variable>
#include <exception>
#include <functional>
#include <memory>

enum class PageAccessMode { SyncLoad, HelperPrefetch, HelperImmediateWait, LateLoad, LatePrepare, ParallelLoad, ParallelPrefetch };
PageAccessMode parse_page_mode(const std::string &name);
const char *page_mode_name(PageAccessMode mode);
bool page_mode_has_helper(PageAccessMode mode);
bool page_mode_is_parallel(PageAccessMode mode);
size_t page_mode_helper_count(PageAccessMode mode, size_t width);

// An actual volatile demand load, deliberately out of line for disassembly
// verification. Touches exactly the first byte of the selected4KiB page.
uint8_t page_demand_touch(const volatile uint8_t *address) noexcept;

// One search context, one in-flight generation. Single-helper modes assign the
// whole batch to one worker; parallel modes assign one page to each of up to W
// persistent workers. Only metadata is copied; graph pages remain in CMM-H.
class PageAccessReader final : public AlignedFileReader {
 public:
  using Touch=std::function<uint8_t(const volatile uint8_t *)>;
  PageAccessReader(std::shared_ptr<diskann::CmmhIndexBacking>,PageAccessMode,int helper_cpu=-1,Touch touch={});
  PageAccessReader(std::shared_ptr<diskann::CmmhIndexBacking>,PageAccessMode,std::vector<int> helper_cpus,Touch touch={});
  ~PageAccessReader() override;
  IOContext &get_ctx() override;
  void register_thread() override;
  void deregister_thread() override;
  void deregister_all_threads() override;
  void open(const std::string &) override;
  void close() override;
  void read(std::vector<AlignedRead> &,IOContext &,bool=false) override;
  int submit_reqs(std::vector<AlignedRead> &,IOContext &) override;
  void get_events(IOContext &,int) override;
  bool supports_direct_loads() const override { return true; }
  bool prepares_unique_frontier_pages() const override { return mode_==PageAccessMode::ParallelLoad; }
  bool needs_sector_scratch() const override { return false; }
  void set_query_stats(IOContext &,diskann::QueryStats *) override;
  const char *memory_address(uint64_t,uint64_t) const override;
  int prepare_beam(const std::vector<MemoryPage> &,IOContext &) override;
  void wait_beam(IOContext &,int) override;
  void drain_pending(IOContext &) noexcept override;
  size_t helper_count() const { return jobs_.size(); }
  const std::vector<std::string> &helper_affinities() const { return affinities_; }
  uint64_t touched_pages() const { return touches_; } // Read after drain.
 private:
  struct Job {
    std::vector<MemoryPage> pages;
    uint64_t ticket=0,beam=0;
    bool trace=false;
    std::vector<diskann::SearchEvent> events;
    uint64_t cpu_ns=0,touches=0;
    std::exception_ptr error;
  };
  void validate(IOContext &) const;
  void execute(Job &) noexcept;
  void worker(size_t,int) noexcept;
  void shutdown() noexcept;
  void collect();
  std::shared_ptr<diskann::CmmhIndexBacking> backing_;
  PageAccessMode mode_;
  Touch touch_;
  IOContext ctx_=nullptr;
  bool opened_=false,registered_=false,pending_=false,buffered_=false;
  std::thread::id owner_;
  diskann::QueryStats *stats_=nullptr;
  std::vector<clockid_t> helper_clocks_;
  std::vector<uint64_t> helper_query_start_;
  std::mutex mutex_;
  std::condition_variable work_,done_;
  bool stopping_=false;
  size_t ready_=0,remaining_=0,active_=0,batch_size_=0;
  uint64_t issued_=0,completed_=0,touches_=0;
  Job job_;
  std::vector<Job> jobs_;
  std::exception_ptr startup_error_;
  std::vector<std::string> affinities_;
  std::vector<std::thread> helpers_; // All shared state initialized first.
};
