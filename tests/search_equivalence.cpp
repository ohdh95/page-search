#include "cmmh_aligned_file_reader.h"
#include "linux_aligned_file_reader.h"
#include "pq_flash_index.h"
#include <filesystem>
#include <iostream>
#include <numa.h>

using Trace = std::vector<std::vector<uint64_t>>;
class RecordingReader : public AlignedFileReader {
 public:
  explicit RecordingReader(std::shared_ptr<AlignedFileReader> inner) : inner_(std::move(inner)) {}
  Trace trace;
  IOContext &get_ctx() override { return inner_->get_ctx(); }
  void register_thread() override { inner_->register_thread(); }
  void deregister_thread() override { inner_->deregister_thread(); }
  void deregister_all_threads() override { inner_->deregister_all_threads(); }
  void open(const std::string &path) override { inner_->open(path); }
  void close() override { inner_->close(); }
  void read(std::vector<AlignedRead> &reqs, IOContext &ctx, bool async = false) override { inner_->read(reqs, ctx, async); }
  int submit_reqs(std::vector<AlignedRead> &reqs, IOContext &ctx) override {
    std::vector<uint64_t> offsets;
    for (auto &req : reqs) { offsets.push_back(req.offset); offsets.push_back(req.len); }
    trace.push_back(offsets);
    return inner_->submit_reqs(reqs, ctx);
  }
  void get_events(IOContext &ctx, int count) override { inner_->get_events(ctx, count); }
  void set_query_stats(IOContext &ctx, diskann::QueryStats *stats) override { inner_->set_query_stats(ctx, stats); }
  bool supports_direct_loads() const override { return inner_->supports_direct_loads(); }
  const char *memory_address(uint64_t offset, uint64_t bytes) const override {
    return inner_->memory_address(offset, bytes);
  }
  int prepare_beam(const std::vector<MemoryPage> &pages, IOContext &ctx) override {
    std::vector<uint64_t> offsets;
    for (const auto &page : pages) { offsets.push_back(page.offset); offsets.push_back(4096); }
    trace.push_back(offsets); // Compare logical pages, not physical transfer bytes.
    return inner_->prepare_beam(pages, ctx);
  }
  void wait_beam(IOContext &ctx, int count) override { inner_->wait_beam(ctx, count); }
 private:
  std::shared_ptr<AlignedFileReader> inner_;
};
struct Answer {
  std::vector<uint64_t> ids, work, metrics;
  std::vector<float> distances;
  Trace requests;
  std::vector<std::string> nodes;
  std::string original_record(bool pages = true) const {
    std::ostringstream out;
    for (auto id : ids) out << id << ',';
    for (float distance : distances) { uint32_t bits; std::memcpy(&bits, &distance, 4); out << bits << ','; }
    for (auto value : work) out << value << ',';
    if (pages) for (const auto &batch : requests) { out << ';'; for (auto value : batch) out << value << ','; }
    return out.str();
  }
  bool operator==(const Answer &other) const {
    return original_record() == other.original_record() && metrics == other.metrics && nodes == other.nodes;
  }
};
template<class T> void check(const std::string &prefix, bool beam, bool sq) {
  const std::string disk = prefix + "_disk.index";
  int node = 0;
  while (node <= numa_max_node() && !numa_bitmask_isbitset(numa_all_nodes_ptr, node)) ++node;
  auto backing = std::make_shared<diskann::CmmhIndexBacking>(node, std::filesystem::file_size(disk));
  backing->stage_file(disk);
  const std::vector<char> original(backing->data(), backing->data() + backing->active_bytes());
  T *queries = nullptr; size_t count, dim, aligned;
  diskann::load_aligned_bin<T>(prefix + "_query.bin", queries, count, dim, aligned);
#ifdef ORIGINAL_REFERENCE
  std::ofstream original_results(prefix + "_original.txt");
#else
  std::ifstream original_results(prefix + "_original.txt");
  if (!beam && !original_results) throw std::runtime_error("original reference output missing");
#endif
  std::ofstream beam_nodes;
  if (beam) beam_nodes.open(prefix + "_beam_nodes.txt");
  size_t total = 0;
  for (unsigned width : {1u, 2u, 4u, 8u}) {
    std::vector<Answer> reference;
#ifdef ORIGINAL_REFERENCE
    const std::vector<int> modes{-1};
#else
    const std::vector<int> modes = width == 1 ? std::vector<int>{-1, 0}
                                             : std::vector<int>{-1, 0, static_cast<int>(width - 1)};
#endif
    for (int helpers : modes) {
#ifdef ORIGINAL_REFERENCE
      const std::vector<bool> pipelines{true};
#else
      const std::vector<bool> pipelines = beam ? std::vector<bool>{false} : std::vector<bool>{true, false};
#endif
      for (bool pipeline : pipelines) {
        const bool baseline = helpers == -1 && pipeline == !beam;
        std::shared_ptr<AlignedFileReader> backend;
        if (helpers < 0) backend = std::make_shared<LinuxAlignedFileReader>();
        else backend = std::make_shared<CmmhAlignedFileReader>(backing, helpers);
        auto recorder = std::make_shared<RecordingReader>(backend);
        std::shared_ptr<AlignedFileReader> reader = recorder;
        diskann::PQFlashIndex<T> index(reader, !beam, diskann::Metric::L2, sq);
        index.set_page_pipeline(pipeline);
        index.set_partition_layout(true);
        if (index.load(1, prefix.c_str(), disk)) throw std::runtime_error("load failed");
        size_t case_id = 0;
        for (bool cached : {false, true}) {
          if (cached) { std::vector<uint32_t> nodes{0, 3, 17}; index.load_cache_list(nodes); }
          const std::vector<float> ratios = beam ? std::vector<float>{1} : std::vector<float>{0, 0.3f, 1};
          for (float sigma : ratios)
          for (unsigned L : {10u, 25u})
          for (unsigned limit : {1u, 4u, 100u})
          for (size_t q = 0; q < count; ++q) {
            Answer answer; answer.ids.resize(1); answer.distances.resize(1);
            diskann::QueryStats stats;
            stats.query_id = q;
            stats.trace = std::make_shared<diskann::QueryTrace>();
            recorder->trace.clear();
            auto *memory = dynamic_cast<CmmhAlignedFileReader *>(backend.get());
            const uint64_t copies_before = memory ? memory->copied_bytes() : 0;
            if (beam) index.cached_beam_search(queries + q * aligned, 1, L, answer.ids.data(), answer.distances.data(),
                                              width, limit, false, &stats);
            else if (sq) index.page_search_sq(queries + q * aligned, 1, 0, L, answer.ids.data(), answer.distances.data(),
                                              width, limit, false, sigma, &stats);
            else index.page_search(queries + q * aligned, 1, 0, L, answer.ids.data(), answer.distances.data(),
                                   width, limit, false, sigma, &stats);
            if (memory && memory->copied_bytes() != copies_before) throw std::runtime_error("direct query copied graph pages");
            answer.work = {stats.n_ios, stats.n_4k, stats.n_cmps, stats.n_hops, stats.n_cache_hits};
            answer.requests = recorder->trace;
#ifdef ORIGINAL_REFERENCE
            original_results << answer.original_record() << '\n';
#else
            answer.metrics = {stats.logical_page_requests, stats.beam_count, stats.exact_distance_count,
                              stats.centroid_distance_count, stats.pq_distance_count, stats.seed_expand_count,
                              stats.extra_expand_count, stats.cached_expand_count};
            for (const auto &event : stats.trace->events)
              if (event.node_id >= 0) answer.nodes.push_back(event.event + ":" + std::to_string(event.node_id));
            if (stats.n_ios != stats.logical_page_requests || stats.beam_count != answer.requests.size() ||
                !stats.exact_distance_count || !stats.pq_distance_count || stats.latency_us <= 0 ||
                stats.search_thread_cpu_us <= 0 || stats.search_thread_cpu_us > stats.latency_us * 1.1 + 10)
              throw std::runtime_error("invalid query counters/timing");
            if (stats.exact_distance_count < stats.seed_expand_count + stats.cached_expand_count + stats.extra_expand_count)
              throw std::runtime_error("expansions lack exact comparisons");
            if (helpers <= 0 && stats.helper_cpu_us != 0) throw std::runtime_error("unexpected helper CPU time");
            if (baseline) {
              if (!beam) {
                std::string expected; std::getline(original_results, expected);
                if (answer.original_record() != expected) throw std::runtime_error("original SSD reference mismatch");
              } else {
                // Node selection and result/work must be invariant under physical relayout.
                beam_nodes << answer.original_record(false);
                for (const auto &event : answer.nodes) beam_nodes << ';' << event;
                beam_nodes << '\n';
              }
              reference.push_back(answer);
            } else if (!(answer == reference.at(case_id)))
              throw std::runtime_error("backend/pipeline mismatch at case " + std::to_string(case_id));
            if (!beam || !baseline) ++total; // Do not count construction of a Beam reference as a comparison.
#endif
            ++case_id;
          }
        }
        std::cout << "EQUIVALENT mode=" << (beam ? "beam" : "page") << " width=" << width
                  << " helpers=" << helpers << " pipeline=" << pipeline << " cases=" << case_id << "\n";
      }
    }
  }
  if (std::memcmp(original.data(), backing->data(), original.size())) throw std::runtime_error("search mutated CMM-H backing");
  diskann::aligned_free(queries);
  std::cout << "TOTAL_COMPARISONS=" << total << '\n';
}
int main(int argc, char **argv) {
  if (argc < 3 || argc > 4) return 2;
  const std::string type = argv[2], mode = argc == 4 ? argv[3] : "page";
  if (type == "float") check<float>(argv[1], mode == "beam", mode == "sq");
  else if (type == "int8") check<int8_t>(argv[1], mode == "beam", false);
  else if (type == "uint8") check<uint8_t>(argv[1], mode == "beam", false);
  else return 2;
}
