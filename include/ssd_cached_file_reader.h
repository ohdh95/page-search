#pragma once
#include "linux_aligned_file_reader.h"
#include <array>
#include <cstring>
#include <stdexcept>

// T=1 experimental host cache. Hits copy to the caller's normal page buffers;
// those buffers remain valid independently of resident-cache replacement.
// No pending request merging. FIFO admission follows submission order after
// collecting the complete batch, independent of ON/OFF computation timing.
class SsdCachedFileReader final : public LinuxAlignedFileReader {
  static constexpr size_t page_bytes = 4096, ways = 16;
  struct Set { std::array<uint8_t, ways> queue{}; uint8_t head = 0, count = 0; };
  size_t pages_, sets_;
  char *data_ = nullptr;
  std::vector<uint64_t> tags_;
  std::vector<uint8_t> valid_;
  std::vector<Set> fifo_;
  std::vector<AlignedRead> misses_;
  std::vector<iocb> commands_;
  std::vector<iocb *> pointers_;
  std::vector<io_event> events_;
  diskann::QueryStats *stats_ = nullptr;
  IOContext active_context_ = 0;
  size_t logical_pending_ = 0;

  size_t lookup(uint64_t page) const {
    if (!pages_) return pages_;
    size_t first = (page % sets_) * ways;
    for (size_t slot = first; slot < first + ways; ++slot)
      if (valid_[slot] && tags_[slot] == page) return slot;
    return pages_;
  }
  void insert(const AlignedRead &request) {
    if (!pages_) return;
    uint64_t page = request.offset / page_bytes;
    if (lookup(page) != pages_) return; // duplicate miss: one resident copy
    size_t set_id = page % sets_, first = set_id * ways, slot = pages_;
    auto &set = fifo_[set_id];
    for (size_t i = first; i < first + ways; ++i)
      if (!valid_[i]) { slot = i; break; }
    if (slot == pages_) {
      if (set.count != ways) throw std::logic_error("FIFO occupancy mismatch");
      slot = first + set.queue[set.head];
      set.head = (set.head + 1) % ways;
      --set.count;
      if (stats_) ++stats_->ssd_cache_evictions;
    }
    std::memcpy(data_ + slot * page_bytes, request.buf, page_bytes);
    tags_[slot] = page; valid_[slot] = 1;
    set.queue[(set.head + set.count) % ways] = slot % ways;
    ++set.count;
    if (stats_) ++stats_->ssd_cache_fills;
  }
  void collect(IOContext &ctx, size_t count) {
    size_t done = 0;
    bool bad = false;
    events_.resize(count);
    while (done < count) {
      long n = io_getevents(ctx, count-done, count-done, events_.data()+done, nullptr);
      if (n == -EINTR) continue;
      if (n <= 0) throw std::runtime_error("SSD io_getevents failed");
      for (long i = 0; i < n; ++i)
        if (events_[done+i].res != page_bytes || events_[done+i].res2 != 0) bad = true;
      done += n;
    }
    if (bad) throw std::runtime_error("SSD short or failed4KiB read");
  }
 public:
  explicit SsdCachedFileReader(size_t pages)
      : pages_(pages), sets_(pages/ways), tags_(pages), valid_(pages), fifo_(sets_) {
    if (pages % ways) throw std::invalid_argument("cache pages must be divisible by16");
    if (pages && posix_memalign(reinterpret_cast<void **>(&data_), page_bytes, pages*page_bytes))
      throw std::bad_alloc();
    if (data_) std::memset(data_, 0, pages*page_bytes); // prefault before GO
  }
  ~SsdCachedFileReader() override { std::free(data_); }
  void reset_cache() {
    if (logical_pending_) throw std::logic_error("cache reset while batch pending");
    std::fill(valid_.begin(), valid_.end(), 0);
    std::fill(fifo_.begin(), fifo_.end(), Set{});
    stats_ = nullptr;
  }
  size_t cache_data_bytes() const { return pages_*page_bytes; }
  size_t cache_metadata_bytes() const {
    return tags_.capacity()*sizeof(uint64_t) + valid_.capacity() + fifo_.capacity()*sizeof(Set);
  }
  void set_query_stats(IOContext &, diskann::QueryStats *stats) override {
    if (logical_pending_) throw std::logic_error("new query with pending SSD batch");
    stats_ = stats;
    if (stats_) stats_->ssd_cache_instrumented = true;
  }
  int submit_reqs(std::vector<AlignedRead> &requests, IOContext &ctx) override {
    if (logical_pending_) throw std::logic_error("only one in-flight cache batch is supported");
    if (requests.size() > 1024) throw std::invalid_argument("SSD batch exceeds1024 requests");
    if (file_desc < 0) throw std::runtime_error("SSD graph is not open");
    for (const auto &r : requests)
      if (r.len != page_bytes || r.offset % page_bytes || reinterpret_cast<uintptr_t>(r.buf) % 512)
        throw std::invalid_argument("host cache requires aligned4KiB requests");
    misses_.clear();
    for (const auto &r : requests) {
      if (stats_) ++stats_->ssd_cache_requests;
      auto slot = lookup(r.offset/page_bytes);
      if (slot != pages_) {
        std::memcpy(r.buf, data_+slot*page_bytes, page_bytes);
        if (stats_) ++stats_->ssd_cache_hits;
      } else {
        misses_.push_back(r);
        if (stats_) ++stats_->ssd_cache_misses;
      }
    }
    commands_.resize(misses_.size()); pointers_.resize(misses_.size());
    for (size_t i = 0; i < misses_.size(); ++i) {
      const auto &r = misses_[i];
      io_prep_pread(&commands_[i], file_desc, r.buf, r.len, r.offset);
      pointers_[i] = &commands_[i];
    }
    if (!misses_.empty()) {
      long n;
      do { n = io_submit(ctx, pointers_.size(), pointers_.data()); } while (n == -EINTR);
      if (n != static_cast<long>(misses_.size())) {
        if (n > 0) collect(ctx, n);
        throw std::runtime_error("SSD io_submit did not accept complete batch");
      }
      if (stats_) stats_->ssd_submitted_ios += n;
    }
    active_context_ = ctx;
    logical_pending_ = requests.size();
    // Logical batch token: even an all-hit frontier has one matching wait.
    return requests.size();
  }
  void get_events(IOContext &ctx, int count) override {
    if (!count && !logical_pending_) return;
    if (count < 0 || static_cast<size_t>(count) != logical_pending_ || ctx != active_context_)
      throw std::logic_error("SSD cache completion token mismatch");
    try {
      collect(ctx, misses_.size());
      for (const auto &r : misses_) insert(r);
    } catch (...) {
      logical_pending_ = 0; misses_.clear(); throw;
    }
    logical_pending_ = 0; misses_.clear();
  }
  void read(std::vector<AlignedRead> &requests, IOContext &ctx, bool async=false) override {
    if (async) throw std::invalid_argument("use submit_reqs/get_events for asynchronous cache reads");
    int token = submit_reqs(requests, ctx);
    get_events(ctx, token);
  }
};
