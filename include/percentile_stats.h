// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT license.

#pragma once

#include <cstddef>
#include <cstdint>
#include <fstream>
#include <functional>
#include <algorithm>
#ifdef _WINDOWS
#include <numeric>
#endif
#include <string>
#include <vector>

#include "distance.h"
#include "parameters.h"
#include "search_trace.h"
#include "graph_access_stats.h"

namespace diskann {
  struct QueryStats {
    float total_us = 0;  // total time to process query in micros
    float io_us = 0;     // total time spent in IO
    float cpu_us = 0;    // total time spent in CPU

    unsigned n_4k = 0;          // # of 4kB reads
    unsigned n_8k = 0;          // # of 8kB reads
    unsigned n_12k = 0;         // # of 12kB reads
    unsigned n_ios = 0;         // total # of IOs issued
    unsigned read_size = 0;     // total # of bytes read
    unsigned n_cmps_saved = 0;  // # cmps saved
    unsigned n_cmps = 0;        // # cmps
    unsigned n_cache_hits = 0;  // # cache_hits
    unsigned n_hops = 0;        // # search hops

    uint64_t query_id = 0, beam_id = 0;
    uint64_t logical_page_requests = 0, beam_count = 0;
    uint64_t frontier_candidates_scanned = 0, frontier_duplicates_skipped = 0,
             frontier_cursor_checks = 0;
    uint64_t exact_distance_count = 0, centroid_distance_count = 0;
    uint64_t pq_distance_count = 0, seed_expand_count = 0, extra_expand_count = 0;
    uint64_t cached_expand_count = 0;
    uint64_t page_touch_count = 0, remaining_node_count = 0;
    uint64_t algorithm_digest = 14695981039346656037ULL;
    double recall_percent = -1;
    uint64_t ssd_cache_requests = 0, ssd_cache_hits = 0, ssd_cache_misses = 0;
    uint64_t ssd_submitted_ios = 0, ssd_cache_fills = 0, ssd_cache_evictions = 0;
    bool ssd_cache_instrumented = false;
    double latency_us = 0, search_thread_cpu_us = 0, helper_cpu_us = 0;
    std::vector<double> helper_cpu_per_thread_us; // Persistent worker index order.
    double prepare_or_submit_us = 0, previous_page_us = 0, cached_node_us = 0;
    double wait_us = 0, seed_expand_us = 0;
    std::string search_cpu_affinity;
    std::shared_ptr<QueryTrace> trace;
    GraphAccessStats graph_access;
  };

  template<typename T>
  inline T get_percentile_stats(
      QueryStats *stats, uint64_t len, float percentile,
      const std::function<T(const QueryStats &)> &member_fn) {
    std::vector<T> vals(len);
    for (uint64_t i = 0; i < len; i++) {
      vals[i] = member_fn(stats[i]);
    }

    std::sort(vals.begin(), vals.end(),
              [](const T &left, const T &right) { return left < right; });

    auto retval = vals[(uint64_t)(percentile * len)];
    vals.clear();
    return retval;
  }

  template<typename T>
  inline double get_mean_stats(
      QueryStats *stats, uint64_t len,
      const std::function<T(const QueryStats &)> &member_fn) {
    double avg = 0;
    for (uint64_t i = 0; i < len; i++) {
      avg += (double) member_fn(stats[i]);
    }
    return avg / len;
  }

  // The following two functions are used when getting statistics while range searching on only queries with
  // non-zero gt lengths
  template<typename T>
  inline T get_percentile_stats_gt(
      QueryStats *stats, uint64_t len, float percentile,
      const std::function<T(const QueryStats &)> &member_fn, std::vector<std::vector<uint32_t>> &gt) {
    std::vector<T> vals;
    for (uint64_t i = 0; i < len; i++) {
      if (gt[i].size()) vals.push_back(member_fn(stats[i]));
    }

    std::sort(vals.begin(), vals.end(),
              [](const T &left, const T &right) { return left < right; });

    auto retval = vals[(uint64_t)(percentile * vals.size())];
    vals.clear();
    return retval;
  }

  template<typename T>
  inline double get_mean_stats_gt(
      QueryStats *stats, uint64_t len,
      const std::function<T(const QueryStats &)> &member_fn, std::vector<std::vector<uint32_t>> &gt) {
    uint32_t cnt = 0;
    double avg = 0;
    for (uint64_t i = 0; i < len; i++) {
      if (gt[i].size()) {
        ++cnt;
        avg += (double) member_fn(stats[i]);
      }
    }
    return avg / cnt;
  }
}  // namespace diskann
