#include <immintrin.h>
#include "neighbor.h"
#include "selective_page_state.h"

#include <cassert>
#include <utility>
#include <vector>

using namespace diskann;

int main() {
  // A duplicate does not consume a slot. The page selection state belongs
  // to one beam, so the skipped A can be considered in the following beam.
  std::array<uint64_t, 4> selected_pages;
  const uint64_t pages[] = {10, 10, 20, 30, 40};
  std::vector<size_t> distinct;
  for (size_t i = 0; i < 5 && distinct.size() < 4; ++i) {
    if (admit_frontier_page(selected_pages, distinct.size(), pages[i])) distinct.push_back(i);
  }
  assert((distinct == std::vector<size_t>{0, 2, 3, 4}));
  assert(admit_frontier_page(selected_pages, 0, pages[1]));
  assert(!admit_frontier_page(selected_pages, 1, pages[0]));
  assert(admit_frontier_page(selected_pages, 1, pages[2]));

  SelectivePageState query(2);
  query.mark_expanded(4);
  assert(query.begin_page(0));
  assert(!query.begin_page(0));
  const auto ranked = query.rank_members(
      {1, 2, 3, 4, 5, 6, 8}, {1},
      [](unsigned id) { return id == 2; },
      [](const unsigned *ids, size_t count, float *scores) {
        for (size_t i = 0; i < count; ++i) scores[i] = ids[i] % 2;
      });
  assert(ranked.eligible == 4);
  assert((ranked.candidates == std::vector<std::pair<float, unsigned>>{{0, 6}, {0, 8}}));
  assert(!query.expanded(6) && !query.expanded(8));

  SelectivePageState new_query(2);
  assert(new_query.begin_page(0) && !new_query.expanded(4));

  Neighbor pool[4];
  unsigned size = 0;
  unsigned next = 3;
  assert(insert_deferred_candidate(pool, size, 3, Neighbor(1, 1, true), next) == DeferredAdmission::Inserted);
  assert(insert_deferred_candidate(pool, size, 3, Neighbor(2, 100, true), next) == DeferredAdmission::Inserted);
  assert(size == 2 && pool[1].id == 2 && pool[1].flag);
  assert(insert_deferred_candidate(pool, size, 3, Neighbor(3, 3, false), next) == DeferredAdmission::Inserted);
  assert(pool[1].id == 3 && !pool[1].flag);
  assert(insert_deferred_candidate(pool, size, 3, Neighbor(4, 2, true), next) == DeferredAdmission::Inserted);
  assert(size == 3 && pool[1].id == 4 && pool[1].flag && pool[2].distance == 3);
  assert(insert_deferred_candidate(pool, size, 3, Neighbor(5, 3, true), next) == DeferredAdmission::DistanceRejected);
  assert(insert_deferred_candidate(pool, size, 3, Neighbor(6, 4, true), next) == DeferredAdmission::DistanceRejected);
  assert(insert_deferred_candidate(pool, size, 3, Neighbor(4, 2, true), next) == DeferredAdmission::Duplicate);
  assert(size == 3 && pool[2].id == 3 && next == 0);
}
