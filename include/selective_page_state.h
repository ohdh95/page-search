#pragma once

#include <algorithm>
#include <cstdint>
#include <stdexcept>
#include <unordered_set>
#include <utility>
#include <vector>

namespace diskann {
// Per-query state. Discovery (the existing Beam Search visited set) is not
// expansion. This class deliberately knows nothing about graph-record memory.
class SelectivePageState {
  unsigned budget_;
  std::unordered_set<unsigned> expanded_;
  std::unordered_set<uint64_t> pages_;
public:
  struct Selection {
    size_t eligible = 0;
    std::vector<unsigned> ids;
  };
  explicit SelectivePageState(unsigned budget) : budget_(budget) {}
  bool enabled() const { return budget_ != 0; }
  bool expanded(unsigned id) const { return expanded_.count(id) != 0; }
  void mark_expanded(unsigned id) {
    if (enabled() && !expanded_.insert(id).second)
      throw std::logic_error("selective search attempted duplicate expansion");
  }
  bool begin_page(uint64_t page) {
    return enabled() && pages_.insert(page).second;
  }
  // `members` is a host-only list of IDs, not a graph-record buffer.
  // Rank fills a vector of PQ scores in member order using the host PQ LUT.
  template<class Rank>
  Selection select(const std::vector<unsigned>& members,
                   const std::vector<unsigned>& current_targets, Rank rank) const {
    Selection out;
    if (!enabled()) return out;
    std::vector<unsigned> eligible;
    eligible.reserve(members.size());
    for (unsigned id : members) {
      if (expanded(id) || std::find(current_targets.begin(), current_targets.end(), id) != current_targets.end()) continue;
      eligible.push_back(id);
    }
    out.eligible = eligible.size();
    if (eligible.empty()) return out;
    std::vector<float> scores(eligible.size());
    rank(eligible.data(), eligible.size(), scores.data());
    std::vector<std::pair<float, unsigned>> ranked;
    ranked.reserve(eligible.size());
    for (size_t i = 0; i < eligible.size(); ++i) ranked.emplace_back(scores[i], eligible[i]);
    std::sort(ranked.begin(), ranked.end()); // deterministic PQ score, then ID
    const size_t n = std::min<size_t>(budget_, ranked.size());
    out.ids.reserve(n);
    for (size_t i = 0; i < n; ++i) out.ids.push_back(ranked[i].second);
    return out;
  }
};
} // namespace diskann
