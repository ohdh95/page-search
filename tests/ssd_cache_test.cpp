#include "ssd_cached_file_reader.h"
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <iostream>

static void require(bool condition, const char *message) {
  if (!condition) throw std::runtime_error(message);
}

int main() {
  const auto path = std::filesystem::temp_directory_path() /
      ("page-cache-contract-" + std::to_string(getpid()) + ".bin");
  try {
    std::array<unsigned char, 4096> page;
    {
      std::ofstream file(path, std::ios::binary);
      for (unsigned p = 0; p < 64; ++p) {
        page.fill(static_cast<unsigned char>(p));
        file.write(reinterpret_cast<char *>(page.data()), page.size());
      }
    }
    void *buffer = nullptr;
    if (posix_memalign(&buffer, 4096, 4*4096)) throw std::bad_alloc();
    {
      SsdCachedFileReader reader(16); // one set: force eviction
      reader.open(path.string()); reader.register_thread();
      auto &ctx = reader.get_ctx();
      diskann::QueryStats stats;
      auto read = [&](std::initializer_list<unsigned> pages, size_t first_buffer=0) {
        reader.set_query_stats(ctx, &stats);
        std::vector<AlignedRead> reqs;
        size_t pos = first_buffer;
        for (unsigned p : pages) reqs.emplace_back(p*4096ULL, 4096, static_cast<char *>(buffer)+4096*pos++);
        int token = reader.submit_reqs(reqs, ctx);
        require(token == static_cast<int>(reqs.size()), "logical completion token");
        reader.get_events(ctx, token);
        pos = first_buffer;
        for (unsigned p : pages) {
          const auto *bytes = static_cast<unsigned char *>(buffer)+4096*pos++;
          for (size_t i = 0; i < 4096; ++i) require(bytes[i] == p, "read content mismatch");
        }
      };
      for (unsigned p = 0; p < 16; ++p) read({p});
      require(stats.ssd_submitted_ios == 16 && stats.ssd_cache_fills == 16, "cold capacity fill");
      read({0});
      require(stats.ssd_cache_hits == 1 && stats.ssd_submitted_ios == 16, "all-hit batch");
      read({16}, 1);
      read({0}, 1); // FIFO hit did not promote page0
      require(stats.ssd_submitted_ios == 18 && stats.ssd_cache_evictions == 2, "FIFO no hit promotion");
      for (size_t i=0; i<4096; ++i)
        require(static_cast<unsigned char *>(buffer)[i] == 0, "previous-page caller ownership");
      auto misses_before = stats.ssd_cache_misses, fills_before = stats.ssd_cache_fills;
      read({20,20});
      require(stats.ssd_cache_misses == misses_before+2 && stats.ssd_cache_fills == fills_before+1,
              "duplicate requests retained; one cache entry");
      auto ios_before = stats.ssd_submitted_ios;
      read({20,21,20});
      require(stats.ssd_submitted_ios == ios_before+1, "mixed hit/miss batch");
      require(stats.ssd_cache_requests == stats.ssd_cache_hits+stats.ssd_cache_misses, "request accounting");
      require(stats.ssd_cache_misses == stats.ssd_submitted_ios, "submission accounting");
      bool short_read = false;
      try { read({64}); } catch (const std::runtime_error &) { short_read = true; }
      require(short_read, "EOF read rejected");
      read({21}); // recover after collecting the failed batch
      reader.reset_cache();
      diskann::QueryStats fresh; stats = fresh;
      read({21});
      require(stats.ssd_cache_hits == 0 && stats.ssd_submitted_ios == 1, "cold reset");
      std::vector<AlignedRead> empty;
      require(reader.submit_reqs(empty,ctx)==0, "empty token"); reader.get_events(ctx,0);
      require(reader.cache_data_bytes()==16*4096, "resident data capacity");
      reader.deregister_all_threads(); reader.close();
    }
    std::free(buffer);
    std::filesystem::remove(path);
    std::cout << "SSD_CACHE_CONTRACT_PASS\n";
  } catch (const std::exception &error) {
    std::filesystem::remove(path);
    std::cerr << error.what() << '\n';
    return 1;
  }
}
