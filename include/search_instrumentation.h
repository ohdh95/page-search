#pragma once
#include "percentile_stats.h"
#include <sched.h>

namespace diskann {
inline std::string current_cpu_affinity() {
  cpu_set_t mask; CPU_ZERO(&mask);
  if (sched_getaffinity(0, sizeof(mask), &mask)) return "unavailable";
  std::string result;
  for (int i = 0; i < CPU_SETSIZE; ++i) if (CPU_ISSET(i, &mask)) {
    if (!result.empty()) result += ';';
    result += std::to_string(i);
  }
  return result;
}
inline void search_event(QueryStats *stats, const char *event, int64_t page = -1, int64_t node = -1, int64_t slot = -1) {
  if (stats && stats->trace) stats->trace->emit(stats->beam_id, event, page, node, slot);
}
// Timing-independent FNV-1a digest of logical decisions; full trace in E1 is
// still required since a digest alone is not a collision-free equivalence proof.
inline void logical_event(QueryStats *stats, uint64_t tag, const char *event, int64_t page, int64_t node, int64_t slot = -1) {
  if (!stats) return;
  for (uint64_t value : {tag, stats->beam_id, uint64_t(page), uint64_t(node), uint64_t(slot)})
    for (unsigned i=0;i<8;++i) { stats->algorithm_digest ^= (value>>(8*i))&255; stats->algorithm_digest *= 1099511628211ULL; }
  search_event(stats,event,page,node,slot);
}
class QueryMeasurement {
  QueryStats *stats_;
  uint64_t wall_, cpu_;
 public:
  explicit QueryMeasurement(QueryStats *stats) : stats_(stats),
      wall_(stats ? monotonic_ns() : 0), cpu_(stats ? thread_cpu_ns() : 0) {
    if (stats_) {
      stats_->search_cpu_affinity = current_cpu_affinity();
      search_event(stats_, "query_start");
    }
  }
  ~QueryMeasurement() {
    if (!stats_) return;
    search_event(stats_, "query_end");
    stats_->latency_us += (monotonic_ns() - wall_) / 1000.0;
    stats_->search_thread_cpu_us += (thread_cpu_ns() - cpu_) / 1000.0;
    stats_->total_us = stats_->latency_us;
    // Retain legacy fields with explicit, consistent microsecond units.
    stats_->cpu_us = stats_->search_thread_cpu_us;
    stats_->io_us = stats_->prepare_or_submit_us + stats_->wait_us;
    if (stats_->graph_access.enabled) stats_->graph_access.finish();
  }
};
class SearchPhase {
  QueryStats *stats_;
  double QueryStats::*field_;
  const char *end_;
  uint64_t start_;
 public:
  SearchPhase(QueryStats *stats, double QueryStats::*field, const char *begin, const char *end)
      : stats_(stats), field_(field), end_(end), start_(stats ? monotonic_ns() : 0) {
    search_event(stats_, begin);
  }
  ~SearchPhase() {
    if (stats_) { stats_->*field_ += (monotonic_ns() - start_) / 1000.0; search_event(stats_, end_); }
  }
};
} // namespace diskann
