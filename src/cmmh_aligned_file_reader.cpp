#include "cmmh_aligned_file_reader.h"
#include "search_instrumentation.h"
#include <algorithm>
#include <cstring>
#include <limits>
#include <stdexcept>
#include <system_error>
#include <pthread.h>
#include <sched.h>
#include <sys/prctl.h>

CmmhAlignedFileReader::CmmhAlignedFileReader(
    std::shared_ptr<diskann::CmmhIndexBacking> backing, size_t helpers,
    int first_cpu, Copy copy, Touch touch)
    : backing_(std::move(backing)), copy_(std::move(copy)), touch_(std::move(touch)) {
  if (!backing_ || !backing_->active_bytes() || helpers > 256 || first_cpu < -1 ||
      (first_cpu >= 0 && static_cast<size_t>(first_cpu) + helpers > CPU_SETSIZE))
    throw std::invalid_argument("CMM-H reader: invalid backing/helper configuration");
  if (!copy_) copy_ = [](void *dst, const void *src, size_t len) { std::memcpy(dst, src, len); };
  if (!touch_) touch_ = [](const volatile uint8_t *address) { return *address; };
  threads_.reserve(helpers);
  helper_affinities_.resize(helpers);
  try {
    for (size_t i = 0; i < helpers; ++i)
      threads_.emplace_back(&CmmhAlignedFileReader::worker, this, i,
                           first_cpu < 0 ? -1 : first_cpu + static_cast<int>(i));
    std::unique_lock<std::mutex> lock(mutex_);
    ready_.wait(lock, [&] { return ready_workers_ == helpers; });
    if (startup_error_) std::rethrow_exception(startup_error_);
  } catch (...) { stop(); throw; }
}

CmmhAlignedFileReader::~CmmhAlignedFileReader() { stop(); }

void CmmhAlignedFileReader::stop() noexcept {
  { std::lock_guard<std::mutex> lock(mutex_); stopping_ = true; }
  work_.notify_all();
  for (auto &thread : threads_) if (thread.joinable()) thread.join();
}

void CmmhAlignedFileReader::open(const std::string &path) {
  backing_->require_staged_file(path);
  std::lock_guard<std::mutex> lock(mutex_);
  if (opened_) throw std::logic_error("CMM-H reader is already open");
  opened_ = true;
}

void CmmhAlignedFileReader::join(const std::shared_ptr<Batch> &batch) {
  if (!batch) return;
  std::unique_lock<std::mutex> lock(batch->mutex);
  batch->done.wait(lock, [&] { return batch->remaining == 0; });
  if (batch->error) std::rethrow_exception(batch->error);
}

void CmmhAlignedFileReader::close() {
  // Lifecycle operations are called after search callers have joined.
  std::vector<std::shared_ptr<Batch>> pending;
  {
    std::lock_guard<std::mutex> lock(mutex_);
    opened_ = false;
    for (auto &entry : contexts_) pending.push_back(entry.second->batch);
  }
  std::exception_ptr error;
  for (auto &batch : pending) {
    try { join(batch); } catch (...) { if (!error) error = std::current_exception(); }
  }
  { std::lock_guard<std::mutex> lock(mutex_); contexts_.clear(); by_thread_.clear(); }
  if (error) std::rethrow_exception(error);
}

void CmmhAlignedFileReader::register_thread() {
  std::lock_guard<std::mutex> lock(mutex_);
  if (!opened_) throw std::logic_error("CMM-H reader is closed");
  const auto tid = std::this_thread::get_id();
  if (by_thread_.count(tid)) return;
  auto ctx = std::make_shared<Context>();
  ctx->id = reinterpret_cast<IOContext>(ctx.get()); // opaque token, never a kernel AIO context
  contexts_.emplace(ctx->id, ctx);
  by_thread_.emplace(tid, ctx);
}

IOContext &CmmhAlignedFileReader::get_ctx() {
  std::lock_guard<std::mutex> lock(mutex_);
  auto found = by_thread_.find(std::this_thread::get_id());
  if (found == by_thread_.end()) throw std::logic_error("CMM-H reader: unregistered thread");
  return found->second->id;
}

std::shared_ptr<CmmhAlignedFileReader::Context> CmmhAlignedFileReader::context(IOContext id) {
  std::lock_guard<std::mutex> lock(mutex_);
  auto found = contexts_.find(id);
  if (!opened_ || found == contexts_.end()) throw std::logic_error("CMM-H reader: invalid context");
  return found->second;
}

void CmmhAlignedFileReader::deregister_thread() {
  const IOContext id = get_ctx();
  auto ctx = context(id);
  join(ctx->batch);
  std::lock_guard<std::mutex> lock(mutex_);
  contexts_.erase(id);
  by_thread_.erase(std::this_thread::get_id());
}

void CmmhAlignedFileReader::deregister_all_threads() {
  std::vector<std::shared_ptr<Context>> contexts;
  { std::lock_guard<std::mutex> lock(mutex_);
    for (auto &entry : contexts_) contexts.push_back(entry.second); }
  for (auto &ctx : contexts) join(ctx->batch);
  std::lock_guard<std::mutex> lock(mutex_);
  contexts_.clear(); by_thread_.clear();
}

int CmmhAlignedFileReader::submit_reqs(std::vector<AlignedRead> &requests, IOContext &id) {
  auto ctx = context(id);
  if (ctx->batch) throw std::logic_error("CMM-H reader: collect previous beam before submitting");
  if (requests.size() > static_cast<size_t>(std::numeric_limits<int>::max()))
    throw std::length_error("CMM-H reader: too many requests");
  for (const auto &req : requests) {
    if (!req.buf || !req.len || req.offset > backing_->active_bytes() ||
        req.len > backing_->active_bytes() - req.offset ||
        (req.offset % 512) || (req.len % 512) || (reinterpret_cast<uintptr_t>(req.buf) % 512))
      throw std::invalid_argument("CMM-H reader: unaligned/out-of-bounds read");
  }
  auto batch = std::make_shared<Batch>();
  batch->requests = requests;  // Caller may reuse its request vector after submit.
  return dispatch(batch, ctx, requests.size());
}

const char *CmmhAlignedFileReader::memory_address(uint64_t offset, uint64_t bytes) const {
  if (offset > backing_->active_bytes() || bytes > backing_->active_bytes() - offset)
    throw std::out_of_range("CMM-H address outside staged graph");
  return backing_->data() + offset;
}

void CmmhAlignedFileReader::set_query_stats(IOContext &id, diskann::QueryStats *stats) {
  context(id)->stats = stats;
}

int CmmhAlignedFileReader::prepare_beam(const std::vector<MemoryPage> &pages, IOContext &id) {
  auto ctx = context(id);
  if (ctx->batch) throw std::logic_error("CMM-H: previous beam is still pending");
  if (pages.size() > 256) throw std::length_error("CMM-H: oversized beam");
  if (!threads_.empty() && pages.size() > threads_.size() + 1)
    throw std::invalid_argument("CMM-H: a parallel beam needs one caller plus W-1 helpers");
  for (const auto &page : pages) {
    if ((page.offset % 4096) || !page.bytes || page.bytes > 4096 || page.begin > 4096 - page.bytes)
      throw std::invalid_argument("CMM-H: invalid page-contained record span");
    memory_address(page.offset, page.begin + page.bytes);
  }
  auto batch = std::make_shared<Batch>();
  batch->pages = pages;
  batch->direct = true;
  batch->stats = ctx->stats;
  batch->beam_id = ctx->stats ? ctx->stats->beam_id : 0;
  return dispatch(batch, ctx, pages.size());
}

int CmmhAlignedFileReader::dispatch(const std::shared_ptr<Batch> &batch,
                                   const std::shared_ptr<Context> &ctx, size_t count) {
  batch->remaining = count;
  if (threads_.empty()) {
    ctx->batch = batch;
    for (size_t i = 0; i < count; ++i) execute({batch, i});
  } else {
    {
      std::lock_guard<std::mutex> lock(mutex_);
      if (stopping_) throw std::logic_error("CMM-H reader is stopping");
      const auto old_size = tasks_.size();
      try {
        // Direct page 0 belongs to the caller. Page i belongs to helper i-1,
        // so even fast helpers cannot consume another helper's beam page.
        for (size_t i = batch->direct ? 1 : 0; i < count; ++i)
          tasks_.push_back({batch, i});
      } catch (...) {
        while (tasks_.size() > old_size) tasks_.pop_back();
        throw;
      }
      ctx->batch = batch;
    }
    work_.notify_all();
    // Publish the other pages first, then load one page on the search thread.
    // Returning does not join the helpers: previous-page computation can run.
    if (batch->direct && count) execute({batch, 0});
  }
  return static_cast<int>(count);
}

void CmmhAlignedFileReader::wait_beam(IOContext &id, int count) {
  auto ctx = context(id);
  if (!ctx->batch || !ctx->batch->direct || count < 0 ||
      static_cast<size_t>(count) != ctx->batch->pages.size())
    throw std::logic_error("CMM-H: beam completion count mismatch");
  auto batch = ctx->batch;
  try { join(batch); } catch (...) { ctx->batch.reset(); throw; }
  if (batch->stats) batch->stats->helper_cpu_us += batch->helper_cpu_us;
  ctx->batch.reset();
}

void CmmhAlignedFileReader::get_events(IOContext &id, int count) {
  auto ctx = context(id);
  if (!ctx->batch || ctx->batch->direct || count < 0 || static_cast<size_t>(count) != ctx->batch->requests.size())
    throw std::logic_error("CMM-H reader: completion count mismatch");
  auto batch = ctx->batch;
  try { join(batch); } catch (...) { ctx->batch.reset(); throw; }
  ctx->batch.reset();
}

void CmmhAlignedFileReader::read(std::vector<AlignedRead> &requests, IOContext &id, bool async) {
  const int count = submit_reqs(requests, id);
  if (!async) get_events(id, count);
}

void CmmhAlignedFileReader::execute(const Task &task, bool helper) noexcept {
  std::exception_ptr error;
  const uint64_t cpu_start = helper && task.batch->stats ? diskann::thread_cpu_ns() : 0;
  try {
    if (task.batch->direct) {
      const auto &page = task.batch->pages[task.index];
      const auto *address = reinterpret_cast<const volatile uint8_t *>(backing_->data() + page.offset);
      auto trace = task.batch->stats ? task.batch->stats->trace : nullptr;
      if (trace) trace->emit(task.batch->beam_id, helper ? "helper_read_start" : "main_read_start", page.offset / 4096 - 1);
      // One actual byte load per cache line containing valid page records.
      // Both the caller and beam helpers use the same direct-load operation.
      const uint64_t first = page.begin & ~uint64_t(63);
      for (uint64_t line = first; line < page.begin + page.bytes; line += 64) (void)touch_(address + line);
      asm volatile("lfence" ::: "memory");
      if (trace) trace->emit(task.batch->beam_id, helper ? "helper_read_end" : "main_read_end", page.offset / 4096 - 1);
      touched_lines_.fetch_add((page.begin + page.bytes - first + 63) / 64, std::memory_order_relaxed);
    } else {
      // Compatibility for initialization and explicitly cached nodes only.
      const auto &req = task.batch->requests[task.index];
      copy_(req.buf, backing_->data() + req.offset, static_cast<size_t>(req.len));
      copied_bytes_.fetch_add(req.len, std::memory_order_relaxed);
    }
  } catch (...) { error = std::current_exception(); }
  std::lock_guard<std::mutex> lock(task.batch->mutex);
  if (cpu_start) task.batch->helper_cpu_us += (diskann::thread_cpu_ns() - cpu_start) / 1000.0;
  if (error && !task.batch->error) task.batch->error = error;
  --task.batch->remaining;
  if (!task.batch->remaining) task.batch->done.notify_all();
}

void CmmhAlignedFileReader::worker(size_t id, int cpu) noexcept {
  std::exception_ptr error;
  try {
    const std::string name = "cmmh-beam-" + std::to_string(id);
    prctl(PR_SET_NAME, name.c_str(), 0, 0, 0);
    if (cpu >= 0) {
      cpu_set_t set; CPU_ZERO(&set); CPU_SET(cpu, &set);
      const int code = pthread_setaffinity_np(pthread_self(), sizeof(set), &set);
      if (code) throw std::system_error(code, std::generic_category(), "CMM-H beam affinity");
    }
    helper_affinities_[id] = diskann::current_cpu_affinity();
  } catch (...) { error = std::current_exception(); }
  std::unique_lock<std::mutex> lock(mutex_);
  if (error && !startup_error_) startup_error_ = error;
  ++ready_workers_; ready_.notify_all();
  auto next_task = [&] {
    return std::find_if(tasks_.begin(), tasks_.end(), [&](const Task &task) {
      return !task.batch->direct || task.index == id + 1;
    });
  };
  for (;;) {
    work_.wait(lock, [&] { return stopping_ || next_task() != tasks_.end(); });
    const auto found = next_task();
    if (found == tasks_.end() && stopping_) return;
    const Task task = *found; tasks_.erase(found);
    lock.unlock(); execute(task, true); lock.lock();
  }
}
