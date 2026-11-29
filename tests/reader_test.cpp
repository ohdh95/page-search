#include "cmmh_aligned_file_reader.h"
#include <array>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <set>
#include <numa.h>

static void require(bool ok, const char *message) {
  if (!ok) throw std::runtime_error(message);
}
template<class F> static void rejects(F f) {
  bool rejected = false;
  try { f(); } catch (const std::exception &) { rejected = true; }
  require(rejected, "invalid operation accepted");
}
int main() {
  char name[] = "/tmp/cmmh-reader-test-XXXXXX";
  const int fd = mkstemp(name);
  require(fd >= 0, "temporary file"); close(fd);
  struct Cleanup { const char *path; ~Cleanup() { unlink(path); } } cleanup{name};
  std::array<char, 4096 * 5> data{};
  for (size_t i = 0; i < data.size(); ++i) data[i] = static_cast<char>((i / 4096) * 17 + i % 251);
  { std::ofstream file(name, std::ios::binary); file.write(data.data(), data.size()); }
  int node = 0;
  while (node <= numa_max_node() && !numa_bitmask_isbitset(numa_all_nodes_ptr, node)) ++node;
  auto backing = std::make_shared<diskann::CmmhIndexBacking>(node, data.size());
  backing->stage_file(name);
  alignas(4096) std::array<char, 4096 * 4> output{};
  const auto main_thread = std::this_thread::get_id();
  std::mutex mutex;
  std::condition_variable condition;
  std::set<std::thread::id> workers;
  size_t entered = 0;
  bool release = false, inject_error = false;
  auto copy = [&](void *dst, const void *src, size_t bytes) {
    std::unique_lock<std::mutex> lock(mutex);
    workers.insert(std::this_thread::get_id());
    ++entered; condition.notify_all();
    if (!condition.wait_for(lock, std::chrono::seconds(5), [&] { return release; }))
      throw std::runtime_error("main-thread pipeline did not run while reads were pending");
    if (inject_error) throw std::runtime_error("injected read error");
    lock.unlock();
    std::memcpy(dst, src, bytes);
  };
  {
    CmmhAlignedFileReader reader(backing, 4, -1, copy);
    reader.open(name); reader.register_thread();
    IOContext ctx = reader.get_ctx();
    std::vector<AlignedRead> reqs;
    for (size_t i = 0; i < 4; ++i) reqs.emplace_back((i + 1) * 4096, 4096, output.data() + i * 4096);
    require(reader.submit_reqs(reqs, ctx) == 4, "submit count");
    // Main-thread previous-page work must be possible before joining. All four
    // beam workers are held here; no timing/latency threshold asserts overlap.
    {
      std::unique_lock<std::mutex> lock(mutex);
      require(condition.wait_for(lock, std::chrono::seconds(5), [&] { return entered == 4; }), "beam concurrency");
      require(workers.size() == 4 && !workers.count(main_thread), "only beam workers perform parallel reads");
    }
    rejects([&] { reader.submit_reqs(reqs, ctx); });
    rejects([&] { reader.get_events(ctx, 3); });
    reqs.clear(); // The reader must own request metadata until completion.
    { std::lock_guard<std::mutex> lock(mutex); release = true; }
    condition.notify_all(); reader.get_events(ctx, 4);
    require(!std::memcmp(output.data(), data.data() + 4096, output.size()), "parallel page content");
    rejects([&] { reader.get_events(ctx, 4); });
    reqs.emplace_back(4096, 4096, output.data());
    { std::lock_guard<std::mutex> lock(mutex); inject_error = true; }
    reader.submit_reqs(reqs, ctx);
    rejects([&] { reader.get_events(ctx, 1); });
    { std::lock_guard<std::mutex> lock(mutex); inject_error = false; }
    reader.read(reqs, ctx);
    reqs[0].offset = data.size();
    rejects([&] { reader.submit_reqs(reqs, ctx); });
    reqs.clear(); require(reader.submit_reqs(reqs, ctx) == 0, "empty batch"); reader.get_events(ctx, 0);
    reader.deregister_all_threads(); reader.close();
  }
  workers.clear();
  {
    CmmhAlignedFileReader reader(backing, 0, -1, copy);
    reader.open(name); reader.register_thread(); IOContext ctx = reader.get_ctx();
    std::vector<AlignedRead> reqs{{4096, 4096, output.data()}};
    reader.read(reqs, ctx);
    require(reader.helper_count() == 0 && workers == std::set<std::thread::id>{main_thread}, "H0 must not create workers");
    reader.deregister_thread(); reader.close();
  }
  {
    std::set<uint64_t> offsets;
    std::map<std::thread::id, std::set<uint64_t>> pages_by_thread;
    bool check_concurrency = true;
    uint64_t error_offset = UINT64_MAX;
    workers.clear(); entered = 0; release = false;
    auto touch = [&](const volatile uint8_t *address) -> uint8_t {
      std::unique_lock<std::mutex> lock(mutex);
      workers.insert(std::this_thread::get_id());
      const uint64_t offset = address - reinterpret_cast<const volatile uint8_t *>(backing->data());
      offsets.insert(offset);
      pages_by_thread[std::this_thread::get_id()].insert(offset / 4096);
      if (offset % 4096 == 0) { ++entered; condition.notify_all(); }
      if (check_concurrency) {
        if (std::this_thread::get_id() == main_thread) {
          if (!condition.wait_for(lock, std::chrono::seconds(5), [&] { return entered == 4; }))
            throw std::runtime_error("helpers were not dispatched before the caller load");
        } else if (!condition.wait_for(lock, std::chrono::seconds(5), [&] { return release; })) {
          throw std::runtime_error("direct beam submission blocked main computation");
        }
      }
      if (offset == error_offset) throw std::runtime_error("injected byte-load error");
      return *address;
    };
    auto forbidden_copy = [](void *, const void *, size_t) { throw std::runtime_error("direct beam copied a page"); };
    CmmhAlignedFileReader reader(backing, 3, -1, forbidden_copy, touch);
    reader.open(name); reader.register_thread(); IOContext ctx = reader.get_ctx();
    require(reader.memory_address(4099, 7) == backing->data() + 4099, "byte-addressable access");
    rejects([&] { reader.memory_address(UINT64_MAX, 7); });
    std::vector<MemoryPage> pages{{4096, 65}, {8192, 128}, {12288, 192}, {16384, 256}};
    require(reader.prepare_beam(pages, ctx) == 4, "direct beam count");
    {
      std::unique_lock<std::mutex> lock(mutex);
      require(entered == 4 && reader.helper_count() == 3, "one caller plus three simultaneous helpers");
      require(workers.size() == 4 && workers.count(main_thread), "caller must participate in beam loads");
      require(pages_by_thread.at(main_thread) == std::set<uint64_t>{1}, "caller owns only the first page");
      for (const auto &entry : pages_by_thread)
        require(entry.second.size() == 1, "each helper must own exactly one beam page");
    }
    rejects([&] { reader.prepare_beam(pages, ctx); });
    rejects([&] { reader.get_events(ctx, 4); });
    { std::lock_guard<std::mutex> lock(mutex); release = true; }
    condition.notify_all(); reader.wait_beam(ctx, 4);
    std::set<uint64_t> expected;
    for (auto page : pages) for (uint64_t line = 0; line < page.bytes; line += 64) expected.insert(page.offset + line);
    require(offsets == expected && reader.touched_lines() == 11 && !reader.copied_bytes(), "one byte per required line, no page copy");
    check_concurrency = false;
    // Short beams keep the same assignment; an empty beam has no loads.
    workers.clear(); pages_by_thread.clear();
    reader.prepare_beam({{4096, 65}, {8192, 128}}, ctx); reader.wait_beam(ctx, 2);
    require(workers.size() == 2 && pages_by_thread.at(main_thread) == std::set<uint64_t>{1}, "short beam assignment");
    workers.clear(); pages_by_thread.clear();
    reader.prepare_beam({{4096, 65}}, ctx); reader.wait_beam(ctx, 1);
    require(workers == std::set<std::thread::id>{main_thread}, "singleton beam only uses caller");
    workers.clear();
    reader.prepare_beam({}, ctx); reader.wait_beam(ctx, 0);
    require(workers.empty(), "empty beam performed a load");
    // Both caller-side and helper-side errors must be joined and recoverable.
    for (uint64_t failed : {4096u, 8192u}) {
      error_offset = failed;
      reader.prepare_beam(pages, ctx);
      rejects([&] { reader.wait_beam(ctx, 4); });
    }
    error_offset = UINT64_MAX;
    reader.prepare_beam(pages, ctx); reader.wait_beam(ctx, 4);
    offsets.clear();
    reader.prepare_beam({{4096, 65, 252}}, ctx); reader.wait_beam(ctx, 1);
    require(offsets == std::set<uint64_t>{4096+192,4096+256}, "unaligned beam record line coverage");
    rejects([&] { reader.prepare_beam({{4096, 65, 4090}}, ctx); });
    rejects([&] { reader.prepare_beam({{4097, 64}}, ctx); });
    rejects([&] { reader.prepare_beam({{4096, 4097}}, ctx); });
    rejects([&] { reader.prepare_beam({{4096, 0}}, ctx); });
    rejects([&] { reader.prepare_beam({{data.size(), 64}}, ctx); });
    reader.deregister_thread(); reader.close();
    workers.clear();
    CmmhAlignedFileReader synchronous(backing, 0, -1, forbidden_copy, touch);
    synchronous.open(name); synchronous.register_thread(); IOContext zero = synchronous.get_ctx();
    synchronous.prepare_beam(pages, zero); synchronous.wait_beam(zero, 4);
    require(workers == std::set<std::thread::id>{main_thread}, "H0 direct loads only on caller");
    require(!synchronous.copied_bytes(), "H0 direct page copy");
    synchronous.deregister_thread(); synchronous.close();
    CmmhAlignedFileReader too_small(backing, 1);
    too_small.open(name); too_small.register_thread(); IOContext small = too_small.get_ctx();
    rejects([&] { too_small.prepare_beam(pages, small); });
    too_small.deregister_thread(); too_small.close();
  }
  require(!std::memcmp(backing->data(), data.data(), data.size()), "backing changed");
  std::cout << "PASS direct byte loads, caller1+helpers3, one page per thread, short/empty/serial beams, overlap, errors, bounds, lifecycle\n";
}
