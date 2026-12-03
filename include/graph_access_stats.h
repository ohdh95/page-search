#pragma once

#include <cstdint>
#include <limits>
#include <stdexcept>
#include <unordered_set>
#include <vector>

namespace diskann {
enum class GraphRole { Target, Remaining, Extra };
enum class GraphField { Vector, Degree, Neighbors };
enum class GraphPhase { Seed, Previous };
inline const char* graph_role_name(GraphRole role) {
  switch (role) { case GraphRole::Target: return "target"; case GraphRole::Remaining: return "remaining"; case GraphRole::Extra: return "extra"; }
  return "unknown";
}
inline const char* graph_field_name(GraphField field) {
  switch (field) { case GraphField::Vector: return "vector_read"; case GraphField::Degree: return "degree_read"; case GraphField::Neighbors: return "neighbors_read"; }
  return "unknown";
}
inline const char* graph_phase_name(GraphPhase phase) { return phase == GraphPhase::Seed ? "seed" : "previous"; }
struct GraphReadRange {
  uint64_t round, page, node, offset, bytes;
  GraphRole role;
  GraphField field;
  GraphPhase phase;
};
// Counts semantic source ranges, not physical transactions or actual CPU loads.
// Each query's sets are released at query exit; only counters and sampled ranges persist.
struct GraphAccessStats {
  static constexpr uint64_t line_bytes = 64;
  bool enabled = false, trace_ranges = false;
  uint64_t vector_bytes = 0, degree_bytes = 0, neighbors_bytes = 0;
  uint64_t line_refs = 0, unique_lines = 0;
  uint64_t exact_unique = 0, expanded_unique = 0, repeated_expansions = 0;
  uint64_t extra_rank_pq_count = 0, extra_pages_considered = 0;
  uint64_t extra_candidates_eligible = 0, extra_nodes_selected = 0;
  uint64_t deferred_pages_considered = 0, deferred_candidates_ranked = 0;
  uint64_t deferred_attempted = 0, deferred_rejected_by_distance = 0;
  uint64_t deferred_inserted_count = 0, deferred_expanded_count = 0;
  uint64_t ssd_read_payload_bytes = 0;
  std::vector<GraphReadRange> ranges;
private:
  std::unordered_set<uint64_t> lines_, exact_, expanded_;
public:
  uint64_t semantic_bytes() const { return vector_bytes + degree_bytes + neighbors_bytes; }
  void record(uint64_t round, uint64_t page, uint64_t node, uint64_t offset,
              uint64_t bytes, GraphRole role, GraphField field, GraphPhase phase) {
    if (!enabled || !bytes) return;
    if (offset > std::numeric_limits<uint64_t>::max() - (bytes - 1))
      throw std::overflow_error("graph range overflow");
    if (field == GraphField::Vector) vector_bytes += bytes;
    else if (field == GraphField::Degree) degree_bytes += bytes;
    else neighbors_bytes += bytes;
    const uint64_t first = offset / line_bytes, last = (offset + bytes - 1) / line_bytes;
    line_refs += last - first + 1;
    for (uint64_t line = first; line <= last; ++line)
      if (lines_.insert(line).second) ++unique_lines;
    if (trace_ranges) ranges.push_back({round, page, node, offset, bytes, role, field, phase});
  }
  void exact(uint64_t id) {
    if (enabled && exact_.insert(id).second) ++exact_unique;
  }
  void expand(uint64_t id) {
    if (!enabled) return;
    if (expanded_.insert(id).second) ++expanded_unique;
    else ++repeated_expansions;
  }
  void finish() noexcept {
    std::unordered_set<uint64_t>().swap(lines_);
    std::unordered_set<uint64_t>().swap(exact_);
    std::unordered_set<uint64_t>().swap(expanded_);
  }
};
} // namespace diskann
