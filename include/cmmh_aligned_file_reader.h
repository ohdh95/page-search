#pragma once

#include <immintrin.h>
#include "aligned_file_reader.h"
#include "cmmh_index_backing.h"
#include <condition_variable>
#include <deque>
#include <exception>
#include <functional>
#include <map>
#include <memory>

// Direct-memory CMM-H backend: prepare_beam/wait_beam perform one-byte loads
// per required cache line, while memory_address exposes the immutable backing
// to the search thread. Buffered reader methods remain for initialization and
// explicit node-cache construction, not the CMM-H page-search query path.
// Parallel beams use the caller for page 0 and one fixed helper per remaining
// page. Construct with W-1 helpers; zero helpers is the serial baseline.
class CmmhAlignedFileReader final : public AlignedFileReader {
 public:
  using Copy = std::function<void(void *, const void *, size_t)>;
  using Touch = std::function<uint8_t(const volatile uint8_t *)>;
  CmmhAlignedFileReader(std::shared_ptr<diskann::CmmhIndexBacking> backing,
                       size_t helpers, int first_cpu = -1, Copy copy = {}, Touch touch = {});
  ~CmmhAlignedFileReader() override;
  IOContext &get_ctx() override;
  void register_thread() override;
  void deregister_thread() override;
  void deregister_all_threads() override;
  void open(const std::string &path) override;
  void close() override;
  void read(std::vector<AlignedRead> &requests, IOContext &ctx, bool async = false) override;
  int submit_reqs(std::vector<AlignedRead> &requests, IOContext &ctx) override;
  void get_events(IOContext &ctx, int count) override;
  size_t helper_count() const noexcept { return threads_.size(); }
  bool supports_direct_loads() const override { return true; }
  void set_query_stats(IOContext &ctx, diskann::QueryStats *stats) override;
  const std::vector<std::string> &helper_affinities() const { return helper_affinities_; }
  const char *memory_address(uint64_t offset, uint64_t bytes) const override;
  int prepare_beam(const std::vector<MemoryPage> &pages, IOContext &ctx) override;
  void wait_beam(IOContext &ctx, int count) override;
  uint64_t copied_bytes() const { return copied_bytes_.load(); }
  uint64_t touched_lines() const { return touched_lines_.load(); }

 private:
  struct Batch {
    std::mutex mutex;
    std::condition_variable done;
    std::vector<AlignedRead> requests;
    std::vector<MemoryPage> pages;
    bool direct = false;
    diskann::QueryStats *stats = nullptr;
    uint64_t beam_id = 0;
    double helper_cpu_us = 0;
    size_t remaining = 0;
    std::exception_ptr error;
  };
  struct Context {
    IOContext id = 0;
    std::shared_ptr<Batch> batch;
    diskann::QueryStats *stats = nullptr;
  };
  struct Task { std::shared_ptr<Batch> batch; size_t index; };
  std::shared_ptr<Context> context(IOContext id);
  void execute(const Task &task, bool helper = false) noexcept;
  void worker(size_t id, int cpu) noexcept;
  static void join(const std::shared_ptr<Batch> &batch);
  int dispatch(const std::shared_ptr<Batch> &batch, const std::shared_ptr<Context> &ctx, size_t count);
  void stop() noexcept;

  std::shared_ptr<diskann::CmmhIndexBacking> backing_;
  Copy copy_;
  Touch touch_;
  std::atomic<uint64_t> copied_bytes_{0}, touched_lines_{0};
  std::mutex mutex_;
  std::condition_variable work_, ready_;
  std::map<std::thread::id, std::shared_ptr<Context>> by_thread_;
  std::map<IOContext, std::shared_ptr<Context>> contexts_;
  std::deque<Task> tasks_;
  std::vector<std::thread> threads_;
  std::vector<std::string> helper_affinities_;
  size_t ready_workers_ = 0;
  std::exception_ptr startup_error_;
  bool stopping_ = false, opened_ = false;
};
