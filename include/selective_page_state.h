#pragma once

#include <algorithm>
#include <array>
#include <cstdint>
#include <stdexcept>
#include <unordered_set>
#include <utility>
#include <vector>

namespace diskann {
enum class PageExtraPolicy { None, Immediate, Deferred };
enum class FrontierPolicy { Node, DistinctPage };

template <size_t Capacity>
bool admit_frontier_page(std::array<uint64_t, Capacity>& pages, size_t selected, uint64_t page) {
  const auto end = pages.begin() + selected;
  if (std::find(pages.begin(), end, page) != end) return false;
  *end = page;
  return true;
}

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
  struct RankedSelection {
    size_t eligible = 0;
    std::vector<std::pair<float, unsigned>> candidates;
  };

  // The member IDs and the PQ lookup are both in host memory.
  template<class Discovered, class Rank>
  RankedSelection rank_members(const std::vector<unsigned>& members,
                               const std::vector<unsigned>& current_targets,
                               Discovered discovered, Rank rank) const {
    RankedSelection out;
    if (!enabled()) return out;
    std::vector<unsigned> eligible;
    eligible.reserve(members.size());
    for (unsigned id : members) {
      if (expanded(id) || discovered(id) ||
          std::find(current_targets.begin(), current_targets.end(), id) != current_targets.end())
        continue;
      eligible.push_back(id);
    }
    out.eligible = eligible.size();
    if (eligible.empty()) return out;
    std::vector<float> scores(eligible.size());
    rank(eligible.data(), eligible.size(), scores.data());
    out.candidates.reserve(eligible.size());
    for (size_t i = 0; i < eligible.size(); ++i)
      out.candidates.emplace_back(scores[i], eligible[i]);
    std::sort(out.candidates.begin(), out.candidates.end()); // PQ score, then ID
    out.candidates.resize(std::min<size_t>(budget_, out.candidates.size()));
    return out;
  }

  template<class Rank>
  Selection select(const std::vector<unsigned>& members,
                   const std::vector<unsigned>& current_targets, Rank rank) const {
    const auto ranked = rank_members(members, current_targets,
                                     [](unsigned) { return false; }, rank);
    Selection out;
    out.eligible = ranked.eligible;
    out.ids.reserve(ranked.candidates.size());
    for (const auto &candidate : ranked.candidates) out.ids.push_back(candidate.second);
    return out;
  }
};
} // namespace diskann
