// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT license.

#include <atomic>
#include <cstring>
#include <iomanip>
#include <immintrin.h>
#include <omp.h>
#include <pq_flash_index.h>
#include <set>
#include <string.h>
#include <time.h>
#include <boost/program_options.hpp>

#include "aux_utils.h"
#include "index.h"
#include "math_utils.h"
#include "memory_mapper.h"
#include "partition_and_pq.h"
#include "timer.h"
#include "utils.h"
#include "percentile_stats.h"

#ifndef _WINDOWS
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include "linux_aligned_file_reader.h"
#include "cmmh_aligned_file_reader.h"
#include "page_access.h"
#else
#ifdef USE_BING_INFRA
#include "bing_aligned_file_reader.h"
#else
#include "windows_aligned_file_reader.h"
#endif
#endif

#include "search_instrumentation.h"
#include "search_output.h"
#include "ssd_cached_file_reader.h"
#include <pthread.h>
#include <set>
#include <cctype>

namespace po = boost::program_options;
using diskann::PageExtraPolicy;
using diskann::FrontierPolicy;

static FrontierPolicy parse_frontier_policy(const std::string &value) {
  if (value == "node") return FrontierPolicy::Node;
  if (value == "distinct-page") return FrontierPolicy::DistinctPage;
  throw std::invalid_argument("frontier_policy must be node or distinct-page");
}

static const char *frontier_name(FrontierPolicy policy) {
  return policy == FrontierPolicy::DistinctPage ? "distinct-page" : "node";
}

static PageExtraPolicy page_extra_policy(const std::string &mode) {
  if (mode == "selective") return PageExtraPolicy::Immediate;
  if (mode == "deferred") return PageExtraPolicy::Deferred;
  return PageExtraPolicy::None;
}

struct BackendOptions {
  std::string storage = "cmmh", page_mode = "legacy";
  PageExtraPolicy extra_policy = PageExtraPolicy::None;
  FrontierPolicy frontier_policy = FrontierPolicy::Node;
  bool frontier_columns = false;
  bool graph_access_stats=false, timing_only=false, extra_k_explicit=false, ratio_explicit=false;
  unsigned extra_k=0;
  uint64_t trace_first = 0, trace_count = UINT64_MAX;
  bool legacy_workers_explicit = false;
  int numa_node = -1, first_cpu = -1;
  int helpers = -1; // Auto: W-1 helpers; the query thread loads the first page.
  uint64_t allocation_bytes = 0;
  uint64_t ssd_cache_mib = 0;
  bool measurement_wait_save = false;
  bool wait_for_go = false, measurement_wait = false;
  int page_pipeline = 1, search_first_cpu = -1;
  bool pipeline_explicit = false, trace = false, partition_layout = false;
  std::string layout = "auto", experiment_pass_plan;
  uint64_t query_limit = 0;
  std::string session_plan, ivh_session_plan;
  bool retain_pq_data = false;
  std::shared_ptr<diskann::CmmhIndexBacking> retained_backing;
  std::string helper_cpu_list;
  std::vector<int> helper_cpu_pool,helper_cpus,allowed_cpus;
};

bool immediate_page_wait(const std::string &mode) {
  return mode=="ssd-sync" || mode=="helper-immediate-wait" || mode=="parallel-load";
}
std::vector<int> select_page_helper_cpus(const BackendOptions &b,unsigned width) {
  const size_t count=b.storage=="cmmh"?page_mode_helper_count(parse_page_mode(b.page_mode),width):0;
  std::vector<int> result;
  if(!b.helper_cpu_pool.empty()) {
    if(b.helper_cpu_pool.size()<count)throw std::invalid_argument("page_helper_cpus has fewer CPUs than the required helper count");
    result.assign(b.helper_cpu_pool.begin(),b.helper_cpu_pool.begin()+count);
  } else if(b.first_cpu>=0) {
    for(size_t i=0;i<count;++i)result.push_back(b.first_cpu+int(i));
  } else {
    for(int cpu:b.allowed_cpus)if(cpu!=b.search_first_cpu && result.size()<count)result.push_back(cpu);
  }
  if(result.size()!=count)throw std::invalid_argument("not enough distinct CPUs for search plus helpers");
  std::set<int> used{b.search_first_cpu};
  for(int cpu:result)if(!used.insert(cpu).second || std::find(b.allowed_cpus.begin(),b.allowed_cpus.end(),cpu)==b.allowed_cpus.end())
    throw std::invalid_argument("search/helper CPUs must be distinct and inside the original process affinity");
  return result;
}

void print_stats(std::string category, std::vector<float> percentiles,
                 std::vector<float> results) {
  diskann::cout << std::setw(20) << category << ": " << std::flush;
  for (uint32_t s = 0; s < percentiles.size(); s++) {
    diskann::cout << std::setw(8) << percentiles[s] << "%";
  }
  diskann::cout << std::endl;
  diskann::cout << std::setw(22) << " " << std::flush;
  for (uint32_t s = 0; s < percentiles.size(); s++) {
    diskann::cout << std::setw(9) << results[s];
  }
  diskann::cout << std::endl;
}

template<typename T>
int search_disk_index(
    diskann::Metric& metric, const BackendOptions& backend, const std::string& index_path_prefix,
    const std::string& mem_index_path,
    const std::string& result_output_prefix, const std::string& query_file,
    const std::string& gt_file, 
    const std::string& disk_file_path,
    const unsigned num_threads, const unsigned recall_at,
    const unsigned beamwidth, const unsigned num_nodes_to_cache,
    const _u32 search_io_limit, const std::vector<unsigned>& Lvec,
    const _u32 mem_L,
    const bool use_page_search,
    const float use_ratio=1.0,
    const bool use_reorder_data = false,
    const bool use_sq = false,
    std::shared_ptr<const diskann::InMemoryPQData> *session_pq = nullptr) {
  // A session re-enters this function with a fresh reader/search object while
  // retaining the graph allocation and, when requested, the immutable PQ data.
  if (beamwidth == 0) {
    diskann::cerr << "This executable requires an explicit beamwidth "
                  << "(-W/--beamwidth > 0)." << std::endl;
    return -1;
  }
  diskann::cout << "Search parameters: #threads: " << num_threads << ", ";
  diskann::cout << " beamwidth: " << beamwidth << std::flush;
  if (search_io_limit == std::numeric_limits<_u32>::max())
    diskann::cout << "." << std::endl;
  else
    diskann::cout << ", io_limit: " << search_io_limit << "." << std::endl;

  std::string warmup_query_file = index_path_prefix + "_sample_data.bin";
  std::string partition_file = index_path_prefix + "_partition.bin";
  if (backend.partition_layout && !file_exists(partition_file)) {
    diskann::cerr << "Partition file not found: " << partition_file
                  << std::endl;
    diskann::cerr << "Page search requires a graph-partitioned index."
                  << std::endl;
    return -1;
  }

  // load query bin
  T*        query = nullptr;
  unsigned* gt_ids = nullptr;
  float*    gt_dists = nullptr;
  size_t    query_num, query_dim, query_aligned_dim, gt_num, gt_dim;
  diskann::load_aligned_bin<T>(query_file, query, query_num, query_dim,
                               query_aligned_dim);

  bool calc_recall_flag = false;
  if (gt_file != std::string("null") && gt_file != std::string("NULL") &&
      file_exists(gt_file)) {
    diskann::load_truthset(gt_file, gt_ids, gt_dists, gt_num, gt_dim);
    if (gt_num != query_num) {
      throw std::runtime_error("Mismatch in query and ground-truth counts");
    }
    if (gt_dim < recall_at) throw std::runtime_error("Ground truth has fewer than K neighbors");
    calc_recall_flag = true;
  }
  if (backend.page_mode != "legacy" && gt_file != "null" && gt_file != "NULL" && !calc_recall_flag)
    throw std::runtime_error("Requested ground truth file does not exist");

  std::shared_ptr<AlignedFileReader> reader = nullptr;
#ifdef _WINDOWS
#ifndef USE_BING_INFRA
  reader.reset(new WindowsAlignedFileReader());
#else
  reader.reset(new diskann::BingAlignedFileReader());
#endif
#else
  std::shared_ptr<diskann::CmmhIndexBacking> backing;
  if (backend.storage == "cmmh") {
    struct stat status {};
    if (::stat(disk_file_path.c_str(), &status) || status.st_size <= 0)
      throw std::runtime_error("Cannot stat CMM-H index: " + disk_file_path);
    backing = backend.retained_backing;
    if (!backing) {
      backing = std::make_shared<diskann::CmmhIndexBacking>(backend.numa_node,
          backend.allocation_bytes ? backend.allocation_bytes : static_cast<uint64_t>(status.st_size));
      backing->stage_file(disk_file_path);
    } else backing->require_staged_file(disk_file_path);
    backing->emit_verification_hooks(std::cout, "starling-page-pipeline");
    if (backend.page_mode != "legacy")
      reader = std::make_shared<PageAccessReader>(backing, parse_page_mode(backend.page_mode), backend.helper_cpus);
    else reader = std::make_shared<CmmhAlignedFileReader>(backing, backend.helpers, backend.first_cpu);
    if (backend.page_mode == "legacy") std::cout << "CMMH_PAGE_PIPELINE helpers=" << backend.helpers
              << " main_beam_reader=1 pipeline_workers=0 page_copy=0 byte_touch_per_line=1 search_threads=" << num_threads << std::endl;
  } else {
    if (backend.ssd_cache_mib)
      reader = std::make_shared<SsdCachedFileReader>(backend.ssd_cache_mib * 256);
    else reader.reset(new LinuxAlignedFileReader());
  }
#endif

  if(use_sq && !std::is_same<T, float>::value){
    std::cout << "erro, only support float sq" << std::endl;
    exit(-1);
  }
  std::unique_ptr<diskann::PQFlashIndex<T>> _pFlashIndex(
      new diskann::PQFlashIndex<T>(reader, use_page_search, metric, use_sq));

  _pFlashIndex->set_page_pipeline(backend.page_pipeline != 0);
  _pFlashIndex->set_timing_only(backend.timing_only);
  _pFlashIndex->set_frontier_policy(backend.frontier_policy);
  _pFlashIndex->set_partition_layout(backend.partition_layout);
  _pFlashIndex->set_identity_page_layout(use_page_search && !backend.partition_layout);
  int res = _pFlashIndex->load(num_threads, index_path_prefix.c_str(), disk_file_path, session_pq);

  if (res != 0) {
    return res;
  }

  if (backend.graph_access_stats) _pFlashIndex->validate_graph_access_geometry();
  if (backend.extra_policy != PageExtraPolicy::None)
    _pFlashIndex->set_page_extra_policy(backend.extra_policy, backend.extra_k);
  size_t load_mem = getCurrentRSS();

  // load in-memory navigation graph
  if (mem_L) {
    _pFlashIndex->load_mem_index(metric, query_dim, mem_index_path, num_threads, mem_L);
  }

  // cache bfs levels
  std::vector<uint32_t> node_list;
  diskann::cout << "Caching " << num_nodes_to_cache
                << " BFS nodes around medoid(s)" << std::endl;
  //_pFlashIndex->cache_bfs_levels(num_nodes_to_cache, node_list);
  if (num_nodes_to_cache > 0){
    if(use_sq && !use_page_search){
      std::cout << "not support sq cache with beam search, please use mem index" << std::endl;
      exit(-1);
    }
    _pFlashIndex->generate_cache_list_from_sample_queries(
        warmup_query_file, 15, beamwidth, num_nodes_to_cache, num_threads, node_list, use_page_search, mem_L);
    _pFlashIndex->load_cache_list(node_list);
  }
  
  node_list.clear();
  node_list.shrink_to_fit();

  size_t cache_mem = getCurrentRSS();

  omp_set_num_threads(num_threads);
  omp_set_dynamic(0);
  // Pin the query team before the per-L controller gate, so its placement can
  // be inspected before GO. Reader helpers have already been created/pinned.
  std::atomic<int> affinity_error{0};
#pragma omp parallel num_threads(num_threads)
  {
    if (backend.search_first_cpu >= 0) {
      cpu_set_t mask; CPU_ZERO(&mask);
      CPU_SET(backend.search_first_cpu + omp_get_thread_num(), &mask);
      const int error = pthread_setaffinity_np(pthread_self(), sizeof(mask), &mask);
      if (error) affinity_error.store(error);
    }
  }
  if (affinity_error.load()) throw std::runtime_error("cannot pin search team: " + std::to_string(affinity_error.load()));

  diskann::cout.setf(std::ios_base::fixed, std::ios_base::floatfield);
  diskann::cout.precision(2);

  std::string recall_string = "Recall@" + std::to_string(recall_at);
  diskann::cout << std::setw(6) << "L" << std::setw(12) << "Beamwidth"
                << std::setw(16) << "Mean Latency"
                << std::setw(16) << "99.9 Latency" << std::setw(16)
                << "Mean IOs" << std::setw(16) << "CPU (us)"
                << std::setw(20) << "B4 Load In-Mem"
                << std::setw(20) << "After Load Cache"
                << std::setw(15) << "Peak Mem(MB)";
  if (calc_recall_flag) {
    diskann::cout << std::setw(16) << recall_string << std::endl;
  } else
    diskann::cout << std::endl;
  diskann::cout
      << "==============================================================="
         "======================================================="
      << std::endl;

  struct ExperimentPass {
    std::string label;
    bool page, pipeline, trace;
    unsigned L;
    size_t queries;
    float sigma;
  };
  std::vector<ExperimentPass> passes;
  if (backend.query_limit) {
    if (backend.query_limit>query_num) throw std::runtime_error("session query count exceeds input");
    query_num=backend.query_limit;
  }
  const size_t available_queries = query_num;
  if (backend.experiment_pass_plan.empty()) {
    for (unsigned L : Lvec)
      if (L >= recall_at) passes.push_back({"",use_page_search,bool(backend.page_pipeline),backend.trace,L,query_num,use_ratio});
  } else {
    std::ifstream input(backend.experiment_pass_plan);
    if (!input) throw std::runtime_error("cannot open experiment pass plan");
    std::set<std::string> labels;
    std::string line;
    while (std::getline(input,line)) {
      if (line.empty()) continue;
      std::istringstream fields(line);
      ExperimentPass pass{};
      std::string mode,extra;
      int pipeline,trace;
      if (!(fields >> pass.label >> mode >> pipeline >> pass.L >> pass.queries >> trace >> pass.sigma) || fields >> extra)
        throw std::runtime_error("pass format: label beam|page pipeline L query_count trace sigma");
      if (pass.label.empty() || pass.label.size()>80 || !std::all_of(pass.label.begin(),pass.label.end(),
          [](unsigned char c){return std::isalnum(c)||c=='-'||c=='_';}) || !labels.insert(pass.label).second ||
          (mode!="beam" && mode!="page") || (pipeline!=0 && pipeline!=1) || (trace!=0 && trace!=1) ||
          (mode=="beam" && pipeline) || pass.L<recall_at || !pass.queries || pass.queries>available_queries ||
          !std::isfinite(pass.sigma) || pass.sigma<0 || pass.sigma>1)
        throw std::runtime_error("invalid or duplicate experiment pass");
      pass.page=mode=="page";pass.pipeline=pipeline;pass.trace=trace;
      passes.push_back(pass);
    }
    if (passes.empty()) throw std::runtime_error("empty experiment pass plan");
  }
  std::vector<std::vector<uint32_t>> query_result_ids(passes.size());
  std::vector<std::vector<float>> query_result_dists(passes.size());
  uint32_t optimized_beamwidth = 2;

  for (uint32_t test_id = 0; test_id < passes.size(); test_id++) {
    const auto &pass = passes[test_id];
    const bool active_page = pass.page, active_trace = pass.trace;
    const float active_ratio = pass.sigma;
    query_num = pass.queries;
    _u64 L = pass.L;
    _pFlashIndex->set_page_pipeline(pass.pipeline);
    const std::string stem = result_output_prefix + (pass.label.empty()?"":"_"+pass.label) + "_" + std::to_string(L);

    if (L < recall_at) {
      diskann::cout << "Ignoring search with L:" << L
                    << " since it's smaller than K:" << recall_at << std::endl;
      continue;
    }

    optimized_beamwidth = beamwidth;
    if (auto *cache = dynamic_cast<SsdCachedFileReader *>(reader.get())) cache->reset_cache();
    if (backend.wait_for_go || backend.measurement_wait) {
      std::cout << (backend.storage == "cmmh" ? "CMMH_READY L=" : "SSD_READY L=") << L;
      if (!pass.label.empty()) std::cout << " pass=" << pass.label << " query_count=" << query_num
          << " mode=" << (active_page?"page":"beam") << " pipeline=" << pass.pipeline;
      std::cout << std::endl;
      std::string go;
      if (!std::getline(std::cin, go) || go != "GO")
        throw std::runtime_error("Expected GO after controller NUMA/cache verification");
    }

    query_result_ids[test_id].resize(recall_at * query_num);
    query_result_dists[test_id].resize(recall_at * query_num);

    auto stats = new diskann::QueryStats[query_num];
    for (size_t i = 0; i < query_num; ++i) {
      stats[i].query_id = i;
      if (active_trace && i >= backend.trace_first && i-backend.trace_first < backend.trace_count) stats[i].trace = std::make_shared<diskann::QueryTrace>();
      stats[i].graph_access.enabled=backend.graph_access_stats;
      stats[i].graph_access.trace_ranges=backend.graph_access_stats && bool(stats[i].trace);
    }


    std::vector<uint64_t> query_result_ids_64(recall_at * query_num);
    auto                  s = std::chrono::steady_clock::now();

    if (active_page && use_sq) {
#pragma omp parallel for schedule(dynamic, 1)
      for (_s64 i = 0; i < (int64_t) query_num; i++) {
        _pFlashIndex->page_search_sq(
            query + (i * query_aligned_dim), recall_at, mem_L, L,
            query_result_ids_64.data() + (i * recall_at),
            query_result_dists[test_id].data() + (i * recall_at),
            optimized_beamwidth, search_io_limit, use_reorder_data, active_ratio, stats + i);
      }
    } else if (active_page && backend.page_mode != "legacy") {
      for (size_t i=0; i<query_num; ++i)
        _pFlashIndex->page_search(query+i*query_aligned_dim, recall_at, mem_L, L,
            query_result_ids_64.data()+i*recall_at, query_result_dists[test_id].data()+i*recall_at,
            optimized_beamwidth, search_io_limit, use_reorder_data, active_ratio, stats+i);
    } else if (active_page) {
#pragma omp parallel for schedule(dynamic, 1)
      for (_s64 i = 0; i < (int64_t) query_num; i++) {
        _pFlashIndex->page_search(
            query + (i * query_aligned_dim), recall_at, mem_L, L,
            query_result_ids_64.data() + (i * recall_at),
            query_result_dists[test_id].data() + (i * recall_at),
            optimized_beamwidth, search_io_limit, use_reorder_data, active_ratio, stats + i);
      }
    } else if (backend.page_mode != "legacy") {
      for (size_t i=0;i<query_num;++i)
        _pFlashIndex->cached_beam_search(query+i*query_aligned_dim,recall_at,L,
            query_result_ids_64.data()+i*recall_at,query_result_dists[test_id].data()+i*recall_at,
            optimized_beamwidth,search_io_limit,use_reorder_data,stats+i,mem_L);
    } else {
#pragma omp parallel for schedule(dynamic, 1)
      for (_s64 i = 0; i < (int64_t) query_num; i++) {
        _pFlashIndex->cached_beam_search(
            query + (i * query_aligned_dim), recall_at, L,
            query_result_ids_64.data() + (i * recall_at),
            query_result_dists[test_id].data() + (i * recall_at),
            optimized_beamwidth, search_io_limit, use_reorder_data, stats + i, mem_L);
      }
    }
    auto                          e = std::chrono::steady_clock::now();
    if (backend.measurement_wait_save) {
      std::cout << "SEARCH_MEASURED L=" << L << " query_count=" << query_num
                << " elapsed_ns=" << std::chrono::duration_cast<std::chrono::nanoseconds>(e-s).count();
      if (!pass.label.empty()) std::cout << " pass=" << pass.label;
      std::cout << std::endl;
      std::string save;
      if (!std::getline(std::cin, save) || save != "SAVE")
        throw std::runtime_error("Expected SAVE after external counter collection");
    }

    diskann::convert_types<uint64_t, uint32_t>(query_result_ids_64.data(),
                                               query_result_ids[test_id].data(),
                                               query_num, recall_at);

    auto mean_latency = diskann::get_mean_stats<float>(
        stats, query_num,
        [](const diskann::QueryStats& stats) { return stats.total_us; });

    auto latency_999 = diskann::get_percentile_stats<float>(
        stats, query_num, 0.999,
        [](const diskann::QueryStats& stats) { return stats.total_us; });

    auto mean_ios = diskann::get_mean_stats<unsigned>(
        stats, query_num,
        [](const diskann::QueryStats& stats) { return stats.n_ios; });

    auto mean_cpus = diskann::get_mean_stats<float>(
        stats, query_num,
        [](const diskann::QueryStats& stats) { return stats.cpu_us; });

    float recall = 0;
    if (calc_recall_flag) {
      recall = diskann::calculate_recall(query_num, gt_ids, gt_dists, gt_dim,
                                         query_result_ids[test_id].data(),
                                         recall_at, recall_at);
    }

    diskann::cout << std::setw(6) << L << std::setw(12) << optimized_beamwidth
                  << std::setw(16) << mean_latency
                  << std::setw(16) << latency_999 << std::setw(16) << mean_ios
                  << std::setw(16) << mean_cpus
                  << std::setw(20) << load_mem
                  << std::setw(20) << cache_mem
                  << std::setw(15) << getProcessPeakRSS();
    if (calc_recall_flag) {
      diskann::cout << std::setw(16) << recall << std::endl;
    } else
      diskann::cout << std::endl;
    if (calc_recall_flag) for (size_t i=0;i<query_num;++i)
      stats[i].recall_percent = diskann::calculate_recall(1, gt_ids+i*gt_dim, gt_dists ? gt_dists+i*gt_dim : nullptr, gt_dim,
          query_result_ids[test_id].data()+i*recall_at, recall_at, recall_at);
    diskann::write_query_stats(stem, stats, query_num, backend.frontier_columns,
                               backend.frontier_policy == FrontierPolicy::DistinctPage && beamwidth > 1);
    diskann::RunMetadata meta;
    meta.backend = backend.storage;
    if (active_page) meta.search_mode = "page";
    else if (backend.extra_policy == PageExtraPolicy::Immediate) meta.search_mode = "selective";
    else if (backend.extra_policy == PageExtraPolicy::Deferred) meta.search_mode = "deferred";
    else meta.search_mode = "beam";
    meta.extra_k = backend.extra_policy == PageExtraPolicy::None ? 0 : backend.extra_k;
    meta.graph_access_stats=backend.graph_access_stats;
    meta.timing_only=backend.timing_only;
    meta.frontier_policy=frontier_name(backend.frontier_policy);
    meta.record_bytes=_pFlashIndex->graph_record_bytes();
    meta.nodes_per_page=_pFlashIndex->graph_nodes_per_page();
    meta.vector_bytes=_pFlashIndex->graph_vector_bytes();
    meta.page_mode = backend.page_mode;
    meta.sector_scratch_bytes = reader->needs_sector_scratch() ? num_threads*MAX_N_SECTOR_READS*SECTOR_LEN : 0;
    meta.last_pages_bytes = (reader->supports_direct_loads() || !active_page) ? 0 : num_threads*2*beamwidth*SECTOR_LEN;
    meta.trace_first = backend.trace_first; meta.trace_count = backend.trace_count;
    meta.pipeline = active_page && pass.pipeline;
    meta.layout = backend.partition_layout ? "partition" : "identity";
    meta.width = beamwidth; meta.helpers = backend.storage == "cmmh" ? backend.helpers : 0;
    meta.search_threads = num_threads; meta.L = L; meta.K = recall_at; meta.sigma = active_ratio;
    meta.numa_node = backend.numa_node; meta.trace = active_trace;
    meta.mapping_bytes = _pFlashIndex->layout_mapping_bytes();
    meta.index_prefix = index_path_prefix; meta.graph = disk_file_path; meta.queries = query_file;
    meta.query_count = query_num; meta.recall = recall; meta.has_ground_truth = calc_recall_flag;
    meta.node_cache_size = num_nodes_to_cache; meta.mem_L = mem_L; meta.sq = use_sq;
    meta.io_limit = search_io_limit; meta.main_first_cpu = backend.search_first_cpu;
    meta.helper_first_cpu = backend.page_mode=="legacy"?backend.first_cpu:backend.helper_cpus.empty()?-1:backend.helper_cpus.front();
    if (auto *cache = dynamic_cast<SsdCachedFileReader *>(reader.get())) {
      meta.ssd_cache_bytes = cache->cache_data_bytes();
      meta.ssd_cache_metadata_bytes = cache->cache_metadata_bytes();
    }
    if (auto *memory = dynamic_cast<CmmhAlignedFileReader *>(reader.get()))
      meta.helper_affinities = memory->helper_affinities();
    if (auto *memory = dynamic_cast<PageAccessReader *>(reader.get()))
      meta.helper_affinities = memory->helper_affinities();
    diskann::write_run_metadata(stem, meta, stats, query_num);
    diskann::write_graph_access_stats(stem, stats, query_num, meta.search_mode == "deferred");
    delete[] stats;
    diskann::save_bin<_u32>(stem + "_idx_uint32.bin",query_result_ids[test_id].data(),query_num,recall_at);
    diskann::save_bin<float>(stem + "_dists_float.bin",query_result_dists[test_id].data(),query_num,recall_at);
    query_result_ids[test_id].clear(); query_result_ids[test_id].shrink_to_fit();
    query_result_dists[test_id].clear(); query_result_dists[test_id].shrink_to_fit();
    if (!pass.label.empty()) std::cout << "PASS_SAVED pass=" << pass.label << " L=" << L << std::endl;
  }
  diskann::cout << "Done searching. Results saved." << std::endl;

  diskann::aligned_free(query);
  delete[] gt_ids;
  delete[] gt_dists;
  return 0;
}

int main(int argc, char** argv) {
  BackendOptions backend;
  std::string data_type, dist_fn, index_path_prefix, result_path_prefix,
      query_file, gt_file, disk_file_path, mem_index_path;
  unsigned              num_threads, K, W, num_nodes_to_cache, search_io_limit;
  unsigned              mem_L;
  std::vector<unsigned> Lvec;
  bool                  use_reorder_data = false;
  bool                  use_page_search = true;
  std::string           search_mode = "page";
  std::string           frontier_policy_option = "node";
  float                 use_ratio = 1.0;
  bool use_sq = false;

  po::options_description desc{"Arguments"};
  try {
    desc.add_options()("help,h", "Print information on arguments");
    desc.add_options()("storage_backend", po::value<std::string>(&backend.storage)->default_value("cmmh"),
                       "Read backend <cmmh/ssd>; both use the original Starling search loop");
    desc.add_options()("cmmh_numa_node", po::value<int>(&backend.numa_node)->default_value(-1),
                       "Explicit CMM-H system-RAM NUMA node (required for cmmh)");
    desc.add_options()("cmmh_allocation_bytes", po::value<uint64_t>(&backend.allocation_bytes)->default_value(0),
                       "Persistent backing capacity; 0 uses the index file size");
    desc.add_options()("cmmh_beam_workers", po::value<int>(&backend.helpers)->default_value(-1),
                       "-1: W-1 helpers plus caller; 0: serial baseline; explicit value must equal W-1");
    desc.add_options()("cmmh_beam_first_cpu", po::value<int>(&backend.first_cpu)->default_value(-1),
                       "Pin beam helpers to consecutive CPUs, or -1 to inherit affinity");
    desc.add_options()("cmmh_wait_for_go", po::bool_switch(&backend.wait_for_go),
                       "Wait for controller GO before each measured L");
    desc.add_options()("measurement_wait_for_go", po::bool_switch(&backend.measurement_wait), "Both backends: wait for GO before each measured L");
    desc.add_options()("measurement_wait_for_save", po::bool_switch(&backend.measurement_wait_save),
                       "Wait for SAVE after queries, before output or graph teardown");
    desc.add_options()("ssd_cache_mib", po::value<uint64_t>(&backend.ssd_cache_mib)->default_value(0),
                       "T1 SSD host4KiB16-way FIFO data capacity; reset before each L;0 disabled");
    desc.add_options()("page_pipeline", po::value<int>(&backend.page_pipeline)->default_value(1),
                       "Page read/compute overlap: 0 wait before computation; 1 original order");
    desc.add_options()("index_layout", po::value<std::string>(&backend.layout)->default_value("auto"),
                       "auto/identity/partition; layout is independent of page/beam search");
    desc.add_options()("experiment_pass_plan", po::value<std::string>(&backend.experiment_pass_plan),
                       "Experimental T1 retained index: label mode pipeline L query_count trace sigma per line");
    desc.add_options()("iv_a_session_plan", po::value<std::string>(&backend.session_plan),
                       "Gated session: label page_mode W L query_count trace_first trace_count [algorithm extra_k sigma]");
    desc.add_options()("iv_h_session_plan", po::value<std::string>(&backend.ivh_session_plan),
                       "Gated IV-H session: label page_mode W L query_count trace_first trace_count algorithm extra_k sigma accounting [frontier_policy]");
    desc.add_options()("retain_pq_data", po::bool_switch(&backend.retain_pq_data),
                       "Keep immutable PQ codes and pivots loaded for a gated session");
    desc.add_options()("page_mode", po::value<std::string>(&backend.page_mode)->default_value("legacy"),
                       "IV-A: sync-load/helper-prefetch/parallel-load/parallel-prefetch/helper-immediate-wait/late-load/late-prepare/ssd-async/ssd-sync");
    desc.add_options()("page_helper_cpu", po::value<int>(&backend.first_cpu), "First IV-A helper CPU; parallel modes use W consecutive CPUs");
    desc.add_options()("page_helper_cpus", po::value<std::string>(&backend.helper_cpu_list), "Explicit comma-separated helper CPU pool; first H CPUs used, disjoint from search CPU");
    desc.add_options()("trace_first", po::value<uint64_t>(&backend.trace_first)->default_value(0), "First traced query ID");
    desc.add_options()("trace_count", po::value<uint64_t>(&backend.trace_count)->default_value(UINT64_MAX), "Number of traced queries");
    desc.add_options()("search_trace", po::bool_switch(&backend.trace), "Write application event trace CSV");
    desc.add_options()("search_first_cpu", po::value<int>(&backend.search_first_cpu)->default_value(-1),
                       "Pin search threads to consecutive CPUs; -1 inherits affinity");
    desc.add_options()("data_type",
                       po::value<std::string>(&data_type)->required(),
                       "data type <int8/uint8/float>");
    desc.add_options()("dist_fn", po::value<std::string>(&dist_fn)->required(),
                       "distance function <l2/mips/cosine>");
    desc.add_options()("index_path_prefix",
                       po::value<std::string>(&index_path_prefix)->required(),
                       "Path prefix to the index");
    desc.add_options()("result_path",
                       po::value<std::string>(&result_path_prefix)->required(),
                       "Path prefix for saving results of the queries");
    desc.add_options()("query_file",
                       po::value<std::string>(&query_file)->required(),
                       "Query file in binary format");
    desc.add_options()(
        "gt_file",
        po::value<std::string>(&gt_file)->default_value(std::string("null")),
        "ground truth file for the queryset");
    desc.add_options()("recall_at,K", po::value<uint32_t>(&K)->required(),
                       "Number of neighbors to be returned");
    desc.add_options()("search_list,L",
                       po::value<std::vector<unsigned>>(&Lvec)->multitoken(),
                       "List of L values of search");
    desc.add_options()("beamwidth,W", po::value<uint32_t>(&W)->default_value(2),
                       "Beamwidth for search. Must be greater than 0.");
    desc.add_options()("search_mode",
                       po::value<std::string>(&search_mode)->default_value("page"),
                       "Search mode <page/beam/selective/deferred>. Default: page");
    desc.add_options()("extra_k", po::value<unsigned>(&backend.extra_k)->default_value(0),
                       "Selective/deferred: maximum extra nodes considered on each first-visited target page");
    desc.add_options()("frontier_policy", po::value<std::string>(&frontier_policy_option)->default_value("node"),
                       "Node or distinct-page frontier. Distinct-page requires CMM-H Deferred and extra_k > 0");
    desc.add_options()("graph_access_stats", po::bool_switch(&backend.graph_access_stats),
                       "Record semantic graph ranges and cache-line estimates; use separate diagnostic runs");
    desc.add_options()("timing_only", po::bool_switch(&backend.timing_only),
                       "Measure CMM-H Beam/Deferred or Original sigma=1 parallel-load without graph accounting");
    desc.add_options()(
        "num_nodes_to_cache",
        po::value<uint32_t>(&num_nodes_to_cache)->default_value(0),
        "Number of nodes to cache from sample page-search queries");
    desc.add_options()("search_io_limit",
                       po::value<uint32_t>(&search_io_limit)
                           ->default_value(std::numeric_limits<_u32>::max()),
                       "Max #IOs for search");
    desc.add_options()(
        "num_threads,T",
        po::value<uint32_t>(&num_threads)->default_value(1),
        "Number of search threads (default 1)");
    desc.add_options()("use_reorder_data",
                       po::bool_switch(&use_reorder_data)->default_value(false),
                       "Include full precision data in the index. Use only in "
                       "conjuction with compressed data on SSD.");
    desc.add_options()("use_sq",
                       po::value<bool>(&use_sq)->default_value(0),
                       "Use SQ-compressed disk vector.");
    desc.add_options()("mem_L", po::value<unsigned>(&mem_L)->default_value(0),
                       "The L of the in-memory navigation graph while searching. Use 0 to disable");
    desc.add_options()("use_ratio", po::value<float>(&use_ratio)->default_value(1.0f),
                       "The percentage of how many vectors in a page to search each time");
    desc.add_options()("disk_file_path", po::value<std::string>(&disk_file_path)->required(),
                       "The path of the disk file (_disk.index in the original DiskANN)");
    desc.add_options()("mem_index_path", po::value<std::string>(&mem_index_path)->default_value(""),
                       "The prefix path of the mem_index");

    po::variables_map vm;
    po::store(po::parse_command_line(argc, argv, desc), vm);
    if (vm.count("help")) {
      std::cout << desc;
      return 0;
    }
    po::notify(vm);
    backend.frontier_policy = parse_frontier_policy(frontier_policy_option);
    backend.frontier_columns = !vm["frontier_policy"].defaulted();
    backend.pipeline_explicit = !vm["page_pipeline"].defaulted();
    backend.extra_k_explicit = !vm["extra_k"].defaulted();
    backend.ratio_explicit = !vm["use_ratio"].defaulted();
    backend.legacy_workers_explicit = !vm["cmmh_beam_workers"].defaulted();
    if (vm.count("page_helper_cpu")) backend.first_cpu = vm["page_helper_cpu"].as<int>();
    if (vm.count("page_helper_cpus")) {
      if(backend.page_mode=="legacy" || backend.first_cpu!=-1 || backend.helper_cpu_list.empty())
        throw std::invalid_argument("page_helper_cpus needs an IV-A mode and cannot be combined with a first-helper CPU");
      std::istringstream in(backend.helper_cpu_list);std::string token;std::set<int> seen;
      if(backend.helper_cpu_list.back()==',')throw std::invalid_argument("empty helper CPU");
      while(std::getline(in,token,',')) {
        if(token.empty() || !std::all_of(token.begin(),token.end(),[](unsigned char c){return std::isdigit(c);}))
          throw std::invalid_argument("invalid helper CPU list");
        const int cpu=std::stoi(token);
        if(cpu>=CPU_SETSIZE || !seen.insert(cpu).second)throw std::invalid_argument("invalid or duplicate helper CPU");
        backend.helper_cpu_pool.push_back(cpu);
      }
    }
  } catch (const std::exception& ex) {
    std::cerr << ex.what() << '\n';
    return -1;
  }

  backend.extra_policy = page_extra_policy(search_mode);
  const bool page_extras = backend.extra_policy != PageExtraPolicy::None;
  const bool ivh_session = !backend.ivh_session_plan.empty();
  if (backend.frontier_policy == FrontierPolicy::DistinctPage &&
      (backend.extra_policy != PageExtraPolicy::Deferred || !backend.extra_k || backend.storage != "cmmh" ||
       (backend.page_mode != "late-load" && backend.page_mode != "parallel-load") ||
       !backend.session_plan.empty() || ivh_session)) {
    std::cerr << "distinct-page requires standalone CMM-H Deferred with extra_k > 0 and late-load or parallel-load; "
                 "set the policy on individual IV-H plan rows for sessions\n";
    return -1;
  }
  const bool ivh_algorithm = search_mode=="beam" || search_mode=="deferred" ||
      (search_mode=="page" && backend.page_mode=="parallel-load" && use_ratio==1.f &&
       search_io_limit==UINT32_MAX);
  if (backend.timing_only &&
      (!ivh_algorithm || backend.storage!="cmmh" || backend.graph_access_stats ||
       (backend.page_mode!="late-load" && backend.page_mode!="parallel-load") ||
       !backend.session_plan.empty() || ivh_session)) {
    std::cerr << "timing_only requires CMM-H Beam/Deferred late-load or parallel-load, or "
                 "Original Page Search (sigma=1) parallel-load with unlimited I/O, without graph accounting or a plan\n";
    return -1;
  }
  if (ivh_session && (!backend.session_plan.empty() || backend.graph_access_stats ||
                      backend.storage!="cmmh" || search_mode!="beam" || backend.page_mode!="late-load")) {
    std::cerr << "IV-H session requires a CMM-H Beam late-load launcher and per-cell accounting\n";
    return -1;
  }
  if (ivh_session) backend.session_plan = backend.ivh_session_plan;
  if (backend.retain_pq_data && backend.session_plan.empty()) {
    std::cerr << "retain_pq_data requires an IV-A or IV-H session plan\n";
    return -1;
  }
  if (page_extras && !backend.timing_only) backend.graph_access_stats = true;
  if ((backend.extra_k_explicit && !page_extras) || (page_extras && backend.ratio_explicit)) {
    std::cerr << "extra_k requires selective or deferred mode, and use_ratio is page-only\n"; return -1;
  }
  if (backend.graph_access_stats &&
      (backend.page_mode=="legacy" || backend.ssd_cache_mib || (page_extras && search_io_limit!=UINT32_MAX))) {
    std::cerr << "graph accounting requires explicit access mode and no SSD host cache; selective and deferred require unlimited I/O\n"; return -1;
  }
  if (backend.page_mode != "legacy") {
    try {
      if (num_threads!=1 || (search_mode!="page" && search_mode!="beam" && !page_extras) || mem_L || num_nodes_to_cache || use_sq || use_reorder_data ||
          !backend.experiment_pass_plan.empty() || backend.legacy_workers_explicit || dist_fn!="l2")
        throw std::invalid_argument("IV-A requires T1, Page Search, L2, mem_L0, node cache0, SQ/reorder off, no legacy worker/pass options");
      const bool ssd = backend.page_mode=="ssd-async" || backend.page_mode=="ssd-sync";
      if (ssd) { backend.storage="ssd"; backend.helpers=0; }
      else {
        if (backend.storage!="cmmh") throw std::invalid_argument("CMM-H page_mode requires cmmh backend");
        backend.helpers=page_mode_helper_count(parse_page_mode(backend.page_mode),W);
      }
      if (search_mode!="page" && backend.page_mode!="late-load" && backend.page_mode!="ssd-sync" &&
          !(backend.timing_only && backend.page_mode=="parallel-load"))
        throw std::invalid_argument("beam, selective and deferred require late-load or ssd-sync");
      if (backend.graph_access_stats && backend.page_mode!="late-load" && !ssd)
        throw std::invalid_argument("graph accounting excludes explicit preparation touches; use late-load");
      const int pipeline = search_mode=="page" && !immediate_page_wait(backend.page_mode)?1:0;
      if (backend.pipeline_explicit && backend.page_pipeline!=pipeline)
        throw std::invalid_argument("page_pipeline contradicts page_mode");
      backend.page_pipeline=pipeline;
      cpu_set_t allowed; CPU_ZERO(&allowed);
      if (sched_getaffinity(0,sizeof(allowed),&allowed)) throw std::runtime_error("cannot read allowed CPUs");
      for(int cpu=0;cpu<CPU_SETSIZE;++cpu)if(CPU_ISSET(cpu,&allowed))backend.allowed_cpus.push_back(cpu);
      auto choose=[&](int avoid){ for(int c=0;c<CPU_SETSIZE;++c) if(CPU_ISSET(c,&allowed) && c!=avoid)return c; return -1; };
      if (backend.search_first_cpu==-1) backend.search_first_cpu=choose(-1);
      if(backend.search_first_cpu<0 || backend.search_first_cpu>=CPU_SETSIZE || !CPU_ISSET(backend.search_first_cpu,&allowed))
        throw std::invalid_argument("IV-A needs an available pinned search CPU");
      backend.helper_cpus=select_page_helper_cpus(backend,W);
    } catch(const std::exception &e) { std::cerr << e.what() << '\n'; return -1; }
  }
  if (!backend.experiment_pass_plan.empty() && (num_threads!=1 || num_nodes_to_cache || mem_L || use_sq ||
      use_reorder_data || !backend.measurement_wait || !backend.measurement_wait_save || backend.layout!="partition")) {
    std::cerr << "Retained experiment plan requires T1,partition,node cache0,mem_L0,no SQ/reorder,and GO/SAVE gates\n";
    return -1;
  }
  if (backend.helpers == -1 && W > 0 && W <= MAX_N_SECTOR_READS)
    backend.helpers = static_cast<int>(W - 1);
  if (backend.ssd_cache_mib && (backend.storage != "ssd" || num_threads != 1 || backend.ssd_cache_mib > 8192)) {
    std::cerr << "Experimental host cache requires SSD,T1,and at most8192MiB\n"; return -1;
  }
  if ((backend.storage != "cmmh" && backend.storage != "ssd") ||
      (backend.storage == "cmmh" && backend.numa_node < 0) ||
      !num_threads || !W || W > MAX_N_SECTOR_READS || !K || Lvec.empty() ||
      backend.helpers < 0 || backend.helpers > 256 || backend.first_cpu < -1 ||
      (backend.page_mode=="legacy" && backend.first_cpu >= 0 && static_cast<size_t>(backend.first_cpu) + backend.helpers > CPU_SETSIZE)) {
    std::cerr << "Require backend cmmh/ssd, positive T/K, W in 1..128, H in 0..256, valid helper CPU range, search_list, and explicit NUMA node for cmmh\n";
    return -1;
  }
  if (backend.page_mode == "legacy" && backend.storage == "cmmh" && backend.helpers != 0 &&
      static_cast<unsigned>(backend.helpers) != W - 1) {
    std::cerr << "CMM-H parallel beam requires W-1 helpers plus the main reader; use -1 (auto), 0 (serial), or W-1\n";
    return -1;
  }
  if (backend.storage == "ssd" && (backend.numa_node != -1 || backend.wait_for_go ||
                                  backend.allocation_bytes || backend.first_cpu != -1 || !backend.helper_cpu_pool.empty())) {
    std::cerr << "CMM-H placement/gate options require --storage_backend cmmh\n";
    return -1;
  }
  diskann::Metric metric;
  if (dist_fn == std::string("mips")) {
    metric = diskann::Metric::INNER_PRODUCT;
  } else if (dist_fn == std::string("l2")) {
    metric = diskann::Metric::L2;
  } else if (dist_fn == std::string("cosine")) {
    metric = diskann::Metric::COSINE;
  } else {
    std::cout << "Unsupported distance function. Currently only L2/ Inner "
                 "Product/Cosine are supported."
              << std::endl;
    return -1;
  }

  if (!std::isfinite(use_ratio) || use_ratio < 0 || use_ratio > 1.0f) {
    std::cout << "use_ratio should be in the range [0, 1] (inclusive)." << std::endl;
    return -1;
  }
  if (search_mode == "page") {
    use_page_search = true;
  } else if (search_mode == "beam" || page_extras) {
    use_page_search = false;
  } else {
    std::cout << "search_mode should be page, beam, selective or deferred." << std::endl;
    return -1;
  }

  if (backend.page_pipeline != 0 && backend.page_pipeline != 1) {
    std::cerr << "page_pipeline must be 0 or 1\n"; return -1;
  }
  if (!use_page_search && backend.pipeline_explicit && backend.page_pipeline != 0) {
    std::cerr << "Beam Search always waits before computation; use --page_pipeline 0 or omit it\n"; return -1;
  }
  if (backend.layout != "auto" && backend.layout != "identity" && backend.layout != "partition") {
    std::cerr << "index_layout must be auto, identity, or partition\n"; return -1;
  }
  backend.partition_layout = backend.layout == "partition" ||
      (backend.layout == "auto" && file_exists(index_path_prefix + "_partition.bin"));
  if (use_reorder_data && (use_page_search || backend.storage == "cmmh")) {
    std::cerr << "Reorder vectors are supported only by SSD Beam Search\n"; return -1;
  }
  if (backend.search_first_cpu < -1 ||
      (backend.search_first_cpu >= 0 && uint64_t(backend.search_first_cpu) + num_threads > CPU_SETSIZE)) {
    std::cerr << "Invalid search CPU range\n"; return -1;
  }
  if (backend.page_mode=="legacy" && backend.storage == "cmmh" && backend.helpers && backend.first_cpu >= 0 && backend.search_first_cpu >= 0 &&
      backend.first_cpu < backend.search_first_cpu + int(num_threads) &&
      backend.search_first_cpu < backend.first_cpu + backend.helpers) {
    std::cerr << "Search and helper CPU ranges must not overlap\n"; return -1;
  }
  std::cout << "SEARCH_CONFIG backend=" << backend.storage << " mode=" << search_mode;
  if (backend.extra_policy == PageExtraPolicy::Deferred) std::cout << " extra_k=" << backend.extra_k;
  std::cout << " page_mode=" << backend.page_mode << " page_pipeline=" << (use_page_search && backend.page_pipeline)
            << " frontier_policy=" << frontier_name(backend.frontier_policy)
            << " W=" << W << " H=" << (backend.storage == "cmmh" ? backend.helpers : 0)
            << " T=" << num_threads << " layout=" << (backend.partition_layout ? "partition" : "identity")
            << " process_affinity=" << diskann::current_cpu_affinity()
            << " search_first_cpu=" << backend.search_first_cpu << " helper_first_cpu=" << backend.first_cpu
            << " trace=" << backend.trace << std::endl;

  if ((data_type != std::string("float")) &&
      (metric == diskann::Metric::INNER_PRODUCT)) {
    std::cout << "Currently support only floating point data for Inner Product."
              << std::endl;
    return -1;
  }
  if ((data_type != std::string("float")) &&
      (use_sq)) {
    std::cout << "Currently support only float sq"
              << std::endl;
    return -1;
  }

  if (use_reorder_data && data_type != std::string("float")) {
    std::cout << "Error: Reorder data for reordering currently only "
                 "supported for float data type."
              << std::endl;
    return -1;
  }
  if (!use_page_search && use_sq) {
    std::cout << "Currently not support beam search + sq" << std::endl;
    return -1;
  }
  try {
    if (!backend.session_plan.empty()) {
      if (backend.page_mode=="legacy" || !backend.measurement_wait || !backend.measurement_wait_save ||
          !backend.experiment_pass_plan.empty() || backend.ssd_cache_mib)
        throw std::invalid_argument("IV-A session requires explicit IV-A mode, GO/SAVE, no legacy plan or host cache");
      struct Cell {std::string label,mode;unsigned W,L;uint64_t count,first,trace;
                   std::string algorithm="page";unsigned extra_k=0;float sigma=1;
                   bool extended=false,timing=false,frontier_columns=false;
                   FrontierPolicy frontier=FrontierPolicy::Node;};
      std::vector<Cell> cells;std::set<std::string> names;std::ifstream input(backend.session_plan);
      if (!input) throw std::runtime_error("cannot open IV-A session plan");
      std::string line;
      while (std::getline(input,line)) {
        if (line.empty()) continue;
        Cell c{};std::string extra;std::istringstream fields(line);
        if (!(fields>>c.label>>c.mode>>c.W>>c.L>>c.count>>c.first>>c.trace) ||
            c.label.empty() || c.label.size()>80 || !std::all_of(c.label.begin(),c.label.end(),
              [](unsigned char x){return std::isalnum(x)||x=='-'||x=='_';}) || !names.insert(c.label).second ||
            !c.W || c.W>MAX_N_SECTOR_READS || c.L<K || !c.count || c.first>c.count || c.trace>c.count-c.first)
          throw std::invalid_argument("invalid or duplicate IV-A session cell");
        c.sigma=use_ratio;
        if (ivh_session) {
          std::string accounting, frontier;
          if (!(fields>>c.algorithm>>c.extra_k>>c.sigma>>accounting))
            throw std::invalid_argument("invalid IV-H cell fields");
          if (fields >> frontier) {
            c.frontier = parse_frontier_policy(frontier);
            c.frontier_columns = true;
          }
          if (fields>>extra ||
              (c.algorithm!="beam" && c.algorithm!="deferred" && c.algorithm!="page") ||
              (c.algorithm!="deferred" && c.extra_k) || c.sigma!=1.f || search_io_limit!=UINT32_MAX ||
              (c.frontier==FrontierPolicy::DistinctPage && (c.algorithm!="deferred" || !c.extra_k)) ||
              (accounting!="graph" && accounting!="timing") ||
              (c.algorithm=="page" && !(accounting=="timing" && c.mode=="parallel-load")) ||
              (c.mode!="late-load" && !(accounting=="timing" && c.mode=="parallel-load")))
            throw std::invalid_argument("invalid IV-H cell: use unit ratio and a supported accounting/preparation policy; "
                                        "Original Page Search requires parallel-load timing");
          c.timing=accounting=="timing";
        } else if (fields>>c.algorithm) {
          c.extended=true;
          const bool cell_extras = page_extra_policy(c.algorithm) != PageExtraPolicy::None;
          if (!(fields>>c.extra_k>>c.sigma) || fields>>extra ||
              (c.algorithm!="beam" && c.algorithm!="page" && !cell_extras) ||
              (!cell_extras && c.extra_k) ||
              !std::isfinite(c.sigma) || c.sigma<0 || c.sigma>1 ||
              (c.algorithm!="page" && c.sigma!=1.f) ||
              (c.algorithm!="page" && c.mode!="late-load" && c.mode!="ssd-sync") ||
              !backend.graph_access_stats ||
              (cell_extras && search_io_limit!=UINT32_MAX))
            throw std::invalid_argument("invalid selective session cell: algorithm extra_k sigma");
        } else if (!fields.eof() || backend.graph_access_stats || search_mode!="page") {
          throw std::invalid_argument("graph-accounted/non-page sessions require extended plan rows");
        }
        const bool ssd=c.mode=="ssd-async"||c.mode=="ssd-sync";
        if (c.extended && !ssd && c.mode!="late-load")
          throw std::invalid_argument("selective session requires demand-only CMM-H");
        if (ssd!=(backend.storage=="ssd")) throw std::invalid_argument("session backend mismatch");
        BackendOptions check=backend;check.page_mode=c.mode;
        select_page_helper_cpus(check,c.W); // Validate every cell before staging.
        cells.push_back(c);
      }
      if (cells.empty()) throw std::invalid_argument("empty IV-A session plan");
      std::shared_ptr<const diskann::InMemoryPQData> pq_data;
      auto *session_pq = backend.retain_pq_data ? &pq_data : nullptr;
      for (const auto &c:cells) {
        std::cout<<"SESSION_NEXT pass="<<c.label;
        if (c.frontier_columns) std::cout<<" frontier_policy="<<frontier_name(c.frontier);
        std::cout<<std::endl;
        std::string token;if (!std::getline(std::cin,token)||token!="LOAD") throw std::runtime_error("expected LOAD");
        if (backend.storage=="cmmh" && !backend.retained_backing) {
          struct stat st{};if (::stat(disk_file_path.c_str(),&st)||st.st_size<=0) throw std::runtime_error("cannot stat session graph");
          backend.retained_backing=std::make_shared<diskann::CmmhIndexBacking>(backend.numa_node,
              backend.allocation_bytes?backend.allocation_bytes:static_cast<uint64_t>(st.st_size));
          backend.retained_backing->stage_file(disk_file_path);
        }
        backend.page_mode=c.mode;backend.helper_cpus=select_page_helper_cpus(backend,c.W);
        backend.helpers=backend.helper_cpus.size();
        backend.extra_policy = page_extra_policy(c.algorithm);
        backend.extra_k = c.extra_k;
        if (ivh_session) {
          backend.timing_only = c.timing;
          backend.graph_access_stats = !c.timing;
          backend.frontier_policy = c.frontier;
          backend.frontier_columns = c.frontier_columns;
        }
        backend.page_pipeline=c.algorithm=="page" && !immediate_page_wait(c.mode)?1:0;
        backend.query_limit=c.count;backend.trace=c.trace!=0;backend.trace_first=c.first;backend.trace_count=c.trace;
        const std::string result=result_path_prefix+"_"+c.label;const std::vector<unsigned> levels{c.L};
        int rc;
        if (data_type=="uint8") rc=search_disk_index<uint8_t>(metric,backend,index_path_prefix,mem_index_path,result,query_file,gt_file,disk_file_path,num_threads,K,c.W,num_nodes_to_cache,search_io_limit,levels,mem_L,c.algorithm=="page",c.sigma,false,false,session_pq);
        else if (data_type=="float") rc=search_disk_index<float>(metric,backend,index_path_prefix,mem_index_path,result,query_file,gt_file,disk_file_path,num_threads,K,c.W,num_nodes_to_cache,search_io_limit,levels,mem_L,c.algorithm=="page",c.sigma,false,false,session_pq);
        else if (data_type=="int8") rc=search_disk_index<int8_t>(metric,backend,index_path_prefix,mem_index_path,result,query_file,gt_file,disk_file_path,num_threads,K,c.W,num_nodes_to_cache,search_io_limit,levels,mem_L,c.algorithm=="page",c.sigma,false,false,session_pq);
        else throw std::invalid_argument("unsupported session data type");
        if (rc) return rc;
        std::cout<<"SESSION_SAVED pass="<<c.label<<std::endl;
      }
      return 0;
    }
    if (data_type == std::string("float"))
      return search_disk_index<float>(metric, backend, index_path_prefix,
                                      mem_index_path,
                                      result_path_prefix, query_file, gt_file,
                                      disk_file_path,
                                      num_threads, K, W, num_nodes_to_cache,
                                      search_io_limit, Lvec, mem_L, use_page_search, use_ratio, use_reorder_data, use_sq);
    else if (data_type == std::string("int8"))
      return search_disk_index<int8_t>(metric, backend, index_path_prefix,
                                       mem_index_path,
                                       result_path_prefix, query_file, gt_file,
                                       disk_file_path,
                                       num_threads, K, W, num_nodes_to_cache,
                                       search_io_limit, Lvec, mem_L, use_page_search, use_ratio, use_reorder_data);
    else if (data_type == std::string("uint8"))
      return search_disk_index<uint8_t>(
          metric, backend, index_path_prefix, mem_index_path, result_path_prefix, query_file, gt_file,
          disk_file_path, num_threads, K, W, num_nodes_to_cache, search_io_limit, Lvec, mem_L,
          use_page_search, use_ratio, use_reorder_data);
    else {
      std::cerr << "Unsupported data type. Use float or int8 or uint8"
                << std::endl;
      return -1;
    }
  } catch (const std::exception& e) {
    std::cout << std::string(e.what()) << std::endl;
    diskann::cerr << "Index search failed." << std::endl;
    return -1;
  }
}
