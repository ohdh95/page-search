#pragma once
#include "search_instrumentation.h"
#include <algorithm>
#include <fstream>
#include <iomanip>
#include <set>
#include <sstream>

#ifndef PAGE_SEARCH_SOURCE_REVISION
#define PAGE_SEARCH_SOURCE_REVISION "unknown"
#endif

namespace diskann {
inline std::string json_string(const std::string &value) {
  std::ostringstream out; out << '"';
  for (unsigned char c : value) {
    if (c == '"' || c == '\\') out << '\\' << c;
    else if (c < 32) out << "\\u" << std::hex << std::setw(4) << std::setfill('0') << unsigned(c) << std::dec;
    else out << c;
  }
  out << '"'; return out.str();
}
inline std::ofstream output_file(const std::string &path) {
  std::ofstream out(path);
  if (!out) throw std::runtime_error("cannot create output: " + path);
  out.exceptions(std::ios::badbit | std::ios::failbit);
  out << std::setprecision(12);
  return out;
}
inline void write_query_stats(const std::string &stem, QueryStats *stats, size_t count) {
  auto out = output_file(stem + "_queries.csv");
  out << "query_id,latency_us,logical_page_requests,beam_count,exact_distance_count,centroid_distance_count,pq_distance_count,seed_expand_count,extra_expand_count,cached_expand_count,prepare_or_submit_us,previous_page_us,cached_node_us,wait_us,seed_expand_us,search_thread_cpu_us,helper_cpu_us,n_ios,n_cmps,n_hops,n_cache_hits,search_cpu_affinity,ssd_cache_requests,ssd_cache_hits,ssd_cache_misses,ssd_submitted_ios,ssd_cache_fills,ssd_cache_evictions,page_touch_count,remaining_node_count,algorithm_digest,recall_percent,helper_cpu_per_thread_us\n";
  for (size_t i = 0; i < count; ++i) {
    const auto &q = stats[i];
    out << q.query_id << ',' << q.latency_us << ',' << q.logical_page_requests << ',' << q.beam_count
        << ',' << q.exact_distance_count << ',' << q.centroid_distance_count << ',' << q.pq_distance_count
        << ',' << q.seed_expand_count << ',' << q.extra_expand_count << ',' << q.cached_expand_count
        << ',' << q.prepare_or_submit_us << ',' << q.previous_page_us << ',' << q.cached_node_us
        << ',' << q.wait_us << ',' << q.seed_expand_us << ',' << q.search_thread_cpu_us << ',' << q.helper_cpu_us
        << ',' << q.n_ios << ',' << q.n_cmps << ',' << q.n_hops << ',' << q.n_cache_hits
        << ',' << q.search_cpu_affinity;
    if (q.ssd_cache_instrumented)
      out << ',' << q.ssd_cache_requests << ',' << q.ssd_cache_hits << ',' << q.ssd_cache_misses
          << ',' << q.ssd_submitted_ios << ',' << q.ssd_cache_fills << ',' << q.ssd_cache_evictions;
    else out << ",,,,,,";
    out << ',' << q.page_touch_count << ',' << q.remaining_node_count << ',' << q.algorithm_digest << ',';
    if (q.recall_percent >= 0) out << q.recall_percent;
    out << ',';
    for (size_t j=0;j<q.helper_cpu_per_thread_us.size();++j) { if(j) out << ';'; out << q.helper_cpu_per_thread_us[j]; }
    out << '\n';
  }
  bool any_trace=false;
  for(size_t i=0;i<count;++i) any_trace |= bool(stats[i].trace);
  if (!any_trace) return;
  auto trace = output_file(stem + "_trace.csv");
  trace << "query_id,beam_id,event,thread_id,timestamp_ns,page_id,node_id,batch_seq,vcpu,slot\n";
  for (size_t i = 0; i < count; ++i) {
    if (!stats[i].trace) continue;
    auto &events = stats[i].trace->events; // All query/helper tasks have completed.
    std::stable_sort(events.begin(), events.end(), [](const SearchEvent &a, const SearchEvent &b) {
      return a.timestamp_ns < b.timestamp_ns;
    });
    for (const auto &e : events)
      trace << stats[i].query_id << ',' << e.beam_id << ',' << e.event << ',' << e.thread_id
            << ',' << e.timestamp_ns << ',' << e.page_id << ',' << e.node_id << ',' << e.batch_seq << ',' << e.vcpu << ',' << e.slot << '\n';
  }
}
struct RunMetadata {
  std::string backend, search_mode, layout, index_prefix, graph, queries, page_mode="legacy";
  uint64_t sector_scratch_bytes=0,last_pages_bytes=0,trace_first=0,trace_count=UINT64_MAX;
  bool pipeline = true, trace = false, has_ground_truth = false, sq = false;
  unsigned width = 0, helpers = 0, search_threads = 0, K = 0, mem_L = 0;
  uint64_t L = 0, mapping_bytes = 0, query_count = 0, node_cache_size = 0, io_limit = 0;
  int numa_node = -1, main_first_cpu = -1, helper_first_cpu = -1;
  uint64_t ssd_cache_bytes = 0, ssd_cache_metadata_bytes = 0;
  float sigma = 1, recall = 0;
  std::vector<std::string> helper_affinities;
};
inline void write_run_metadata(const std::string &stem, const RunMetadata &m, const QueryStats *stats, size_t count) {
  auto out = output_file(stem + "_metadata.json");
  out << std::boolalpha << "{\n"
      << "  \"schema_version\": 1,\n  \"source_revision\": " << json_string(PAGE_SEARCH_SOURCE_REVISION)
      << ",\n  \"backend\": " << json_string(m.backend) << ",\n  \"search_mode\": " << json_string(m.search_mode)
      << ",\n  \"page_pipeline\": " << m.pipeline << ",\n  \"index_layout\": " << json_string(m.layout)
      << ",\n  \"W\": " << m.width << ",\n  \"H\": " << m.helpers << ",\n  \"T\": " << m.search_threads
      << ",\n  \"L\": " << m.L << ",\n  \"K\": " << m.K << ",\n  \"use_ratio\": " << m.sigma
      << ",\n  \"query_count\": " << m.query_count << ",\n  \"num_nodes_to_cache\": " << m.node_cache_size
      << ",\n  \"mem_L\": " << m.mem_L << ",\n  \"use_sq\": " << m.sq << ",\n  \"search_io_limit\": " << m.io_limit
      << ",\n  \"numa_node_requested\": " << m.numa_node << ",\n  \"numa_residency_verified\": false"
      << ",\n  \"mapping_allocated_bytes\": " << m.mapping_bytes
      << ",\n  \"search_first_cpu\": " << m.main_first_cpu << ",\n  \"helper_first_cpu\": " << m.helper_first_cpu
      << ",\n  \"index_prefix\": " << json_string(m.index_prefix) << ",\n  \"graph\": " << json_string(m.graph)
      << ",\n  \"query_file\": " << json_string(m.queries) << ",\n  \"recall_percent\": ";
  if (m.has_ground_truth) out << m.recall; else out << "null";
  out << ",\n  \"page_mode\": " << json_string(m.page_mode)
      << ",\n  \"sector_scratch_bytes\": " << m.sector_scratch_bytes
      << ",\n  \"last_pages_bytes\": " << m.last_pages_bytes
      << ",\n  \"trace_first\": " << m.trace_first << ",\n  \"trace_count\": " << m.trace_count;
  out << ",\n  \"trace_enabled\": " << m.trace
      << ",\n  \"trace_clock\": \"steady_clock_ns; not synchronized with device clocks\""
      << ",\n  \"latency_boundary\": \"search function entry to exit, including scratch acquisition\""
      << ",\n  \"pq_distance_count_scope\": \"lookup candidates including initial seeds; excludes centroid comparisons\""
      << ",\n  \"exact_distance_count_scope\": \"graph-vector comparator calls; centroid comparisons counted separately\""
      << ",\n  \"helper_cpu_scope\": " << json_string(m.page_mode=="legacy" ? "query-attributed active reader tasks; excludes idle/startup time" : "sum of helper thread CPU clock deltas over query; per-thread values follow helper affinity order; includes mailbox/wakeup work; excludes host vCPU/FTL CPU")
      << ",\n  \"preparation_policy\": " << json_string(m.backend=="ssd" ? "4KiB block read" : m.page_mode=="legacy" ? (m.search_mode=="page"?"full_valid_span":"seed_record") : m.page_mode=="late-load" ? "none" : "one volatile byte demand load at page start")
      << ",\n  \"logical_page_request_policy\": " << json_string(m.search_mode == "page" ? "distinct uncached frontier pages" : "one per uncached node; duplicate physical pages retained")
      << ",\n  \"logical_requests_are_nand_reads\": false,\n  \"nand_counters\": null"
      << ",\n  \"ssd_completion_trace\": \"collection time only; submit-to-wait is an upper bound\""
      << ",\n  \"search_cpu_affinities\": [";
  std::set<std::string> masks;
  for (size_t i = 0; i < count; ++i) masks.insert(stats[i].search_cpu_affinity);
  bool comma = false;
  for (const auto &mask : masks) { if (comma) out << ','; out << json_string(mask); comma = true; }
  out << "],\n  \"helper_cpu_affinities\": [";
  for (size_t i = 0; i < m.helper_affinities.size(); ++i) {
    if (i) out << ',';
    out << json_string(m.helper_affinities[i]);
  }
  out << "],\n  \"ssd_host_cache_data_bytes\": " << m.ssd_cache_bytes
      << ",\n  \"ssd_host_cache_metadata_bytes\": " << m.ssd_cache_metadata_bytes
      << ",\n  \"ssd_cache_metrics_available\": " << bool(m.ssd_cache_bytes)
      << ",\n  \"ssd_host_cache_policy\": \"16-way FIFO; file_page_id modulo set_count; no hit promotion\""
      << ",\n  \"ssd_host_cache_fill_order\": \"submission order after complete batch collection; duplicate misses are not merged\""
      << ",\n  \"ssd_host_cache_start_state\": \"empty before each L, excludes medoid/setup reads\""
      << ",\n  \"ssd_host_cache_buffer_ownership\": \"hit/miss data copied to caller scratch; scratch and in-flight buffers excluded from resident cache capacity\""
      << ",\n  \"ssd_cache_set_key_limitation\": \"file page ID is not Cylon physical LPN; compare capacity/policy, not identical cache contents\""
      << "\n}\n";
}
} // namespace diskann
