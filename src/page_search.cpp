#include <immintrin.h>
#include <cstdlib>
#include <cstring>
#include "logger.h"
#include "percentile_stats.h"
#include "pq_flash_index.h"
#include "timer.h"
#include "search_instrumentation.h"

namespace diskann {
  template<typename T>
  void PQFlashIndex<T>::load_partition_data(const std::string &index_prefix,
      const _u64 nnodes_per_sector, const _u64 num_points) {
    std::ifstream part(index_prefix + "_partition.bin", std::ios::binary);
    part.exceptions(std::ios::badbit | std::ios::failbit);
    uint64_t C = 0, pages = 0, nd = 0;
    part.read(reinterpret_cast<char *>(&C), sizeof(C));
    part.read(reinterpret_cast<char *>(&pages), sizeof(pages));
    part.read(reinterpret_cast<char *>(&nd), sizeof(nd));
    if (!C || !nd || !pages || pages > nd || nd > UINT32_MAX ||
        (nnodes_per_sector && C != nnodes_per_sector) || (num_points && nd != num_points))
      throw std::runtime_error("invalid partition metadata");
    gp_layout_.resize(pages);
    gp_layout_.reserve_nodes(nd);
    uint64_t members = 0;
    for (uint64_t pid=0; pid<pages; ++pid) {
      auto page = gp_layout_[pid];
      uint32_t size = 0; part.read(reinterpret_cast<char *>(&size), sizeof(size));
      if (!size || size > C || (max_node_len && size * max_node_len > SECTOR_LEN))
        throw std::runtime_error("invalid partition page size");
      page.resize(size); part.read(reinterpret_cast<char *>(page.data()), size * sizeof(unsigned));
      members += size;
    }
    if (members != nd) throw std::runtime_error("partition member count mismatch");
    id2page_.resize(nd); part.read(reinterpret_cast<char *>(id2page_.data()), nd * sizeof(unsigned));
    // Temporary validation bitmap: one bit/node; released before queries.
    std::vector<bool> seen(nd, false);
    for (uint64_t pid = 0; pid < pages; ++pid) for (unsigned id : gp_layout_[pid]) {
      if (id >= nd || seen[id] || id2page_[id] != pid)
        throw std::runtime_error("partition node IDs/forward map are inconsistent");
      seen[id] = true;
    }
    diskann::cout << "Partition loaded: pages=" << pages << " nodes=" << nd
                  << " mapping_allocated_bytes=" << layout_mapping_bytes() << std::endl;
  }

  template<typename T>
  void PQFlashIndex<T>::page_search(
      const T *query1, const _u64 k_search, const _u32 mem_L, const _u64 l_search, _u64 *indices,
      float *distances, const _u64 beam_width, const _u32 io_limit,
      const bool use_reorder_data, const float use_ratio, QueryStats *stats) {
    QueryMeasurement measurement(stats);
    const bool account = stats && stats->graph_access.enabled;
    if (account) {
      validate_graph_access_geometry();
      if (mem_L || !nhood_cache.empty() || use_reorder_data)
        throw std::invalid_argument("graph accounting requires no host node cache/mem_L/reorder");
    }
    ThreadData<T> data = this->thread_data.pop();
    while (data.scratch.coord_scratch == nullptr) {
      this->thread_data.wait_for_push_notify();
      data = this->thread_data.pop();
    }

    struct ScratchLease {
      AlignedFileReader &reader; ThreadData<T> &data; ConcurrentQueue<ThreadData<T>> &queue;
      ~ScratchLease() {
        reader.drain_pending(data.ctx);
        try { reader.set_query_stats(data.ctx, nullptr); } catch (...) {}
        queue.push(data); queue.push_notify_all();
      }
    } lease{*reader, data, this->thread_data};

    if (beam_width > MAX_N_SECTOR_READS)
      throw ANNException("Beamwidth can not be higher than MAX_N_SECTOR_READS",
                         -1, __FUNCSIG__, __FILE__, __LINE__);

    // copy query to thread specific aligned and allocated memory (for distance
    // calculations we need aligned data)
    float        query_norm = 0;
    const T *    query = data.scratch.aligned_query_T;
    const float *query_float = data.scratch.aligned_query_float;

    uint32_t query_dim = metric == diskann::Metric::INNER_PRODUCT ? this-> data_dim - 1: this-> data_dim;

    for (uint32_t i = 0; i < query_dim; i++) {
      data.scratch.aligned_query_float[i] = query1[i];
      data.scratch.aligned_query_T[i] = query1[i];
      query_norm += query1[i] * query1[i];
    }

    // if inner product, we also normalize the query and set the last coordinate
    // to 0 (this is the extra coordindate used to convert MIPS to L2 search)
    if (metric == diskann::Metric::INNER_PRODUCT) {
      query_norm = std::sqrt(query_norm);
      data.scratch.aligned_query_T[this->data_dim - 1] = 0;
      data.scratch.aligned_query_float[this->data_dim - 1] = 0;
      for (uint32_t i = 0; i < this->data_dim - 1; i++) {
        data.scratch.aligned_query_T[i] /= query_norm;
        data.scratch.aligned_query_float[i] /= query_norm;
      }
    }

    IOContext &ctx = data.ctx;
    reader->set_query_stats(ctx, stats);
    const bool direct_memory = reader->supports_direct_loads();
    std::vector<unsigned> filtered_neighbors(MAX_GRAPH_DEGREE);
    auto       query_scratch = &(data.scratch);

    // reset query
    query_scratch->reset();

    // pointers to buffers for data
    T *   data_buf = query_scratch->coord_scratch;
    _mm_prefetch((char *) data_buf, _MM_HINT_T1);

    // sector scratch
    char *sector_scratch = query_scratch->sector_scratch;
    _u64 &sector_scratch_idx = query_scratch->sector_idx;

    // query <-> PQ chunk centers distances
    float *pq_dists = query_scratch->aligned_pqtable_dist_scratch;
    search_pq_table().populate_chunk_distances(query_float, pq_dists);

    // query <-> neighbor list
    float *dist_scratch = query_scratch->aligned_dist_scratch;
    _u8 *  pq_coord_scratch = query_scratch->aligned_pq_coord_scratch;

    Timer                 query_timer, io_timer, cpu_timer;
    std::vector<Neighbor> retset(l_search + 1);
    tsl::robin_set<_u64> &visited = *(query_scratch->visited);
    tsl::robin_set<unsigned> &page_visited = *(query_scratch->page_visited);
    unsigned cur_list_size = 0;

    std::vector<Neighbor> full_retset;
    full_retset.reserve(4096);
    _u32                        best_medoid = 0;
    float                       best_dist = (std::numeric_limits<float>::max)();
    std::vector<SimpleNeighbor> medoid_dists;
    for (_u64 cur_m = 0; cur_m < num_medoids; cur_m++) {
      if (stats) ++stats->centroid_distance_count;
      float cur_expanded_dist = dist_cmp_float->compare(
          query_float, centroid_data + aligned_dim * cur_m,
          (unsigned) aligned_dim);
      if (cur_expanded_dist < best_dist) {
        best_medoid = medoids[cur_m];
        best_dist = cur_expanded_dist;
      }
    }

    // lambda to batch compute query<-> node distances in PQ space
    auto compute_pq_dists = [this, pq_coord_scratch, pq_dists, stats](const unsigned *ids,
                                                            const _u64 n_ids,
                                                            float *dists_out) {
      if (stats) stats->pq_distance_count += n_ids;
      pq_flash_index_utils::aggregate_coords(ids, n_ids, this->data, this->n_chunks,
                         pq_coord_scratch);
      pq_flash_index_utils::pq_dist_lookup(pq_coord_scratch, n_ids, this->n_chunks, pq_dists,
                       dists_out);
    };

    auto compute_extact_dists_and_push = [&](const char* node_buf, const unsigned id, GraphRole role, GraphPhase phase, bool graph=true) -> float {
      if (graph) account_graph_range(stats,id,role,GraphField::Vector,0,disk_bytes_per_point,phase);
      const T *node_fp_coords = reinterpret_cast<const T *>(node_buf);
      // Native fixed records (e.g. BIGANN128 / 256B) are consumed directly
      // from CMM-H. An unaligned or non-padded vector needs only a vector-sized
      // scratch for the original SIMD comparator; never copy a whole page.
      if (!direct_memory || disk_bytes_per_point != aligned_dim * sizeof(T) ||
          reinterpret_cast<uintptr_t>(node_buf) % 32 != 0) {
        memcpy(data_buf, node_buf, disk_bytes_per_point);
        node_fp_coords = data_buf;
      }
      float cur_expanded_dist = dist_cmp->compare(query, node_fp_coords,
                                            (unsigned) aligned_dim);
      if (stats) ++stats->exact_distance_count;
      if (account && graph) stats->graph_access.exact(id);
      full_retset.push_back(Neighbor(id, cur_expanded_dist, true));
      return cur_expanded_dist;
    };

    auto compute_and_push_nbrs = [&](const char *node_buf, unsigned& nk, unsigned id, GraphRole role, GraphPhase phase, bool graph=true) {
      if (graph) account_graph_range(stats,id,role,GraphField::Degree,disk_bytes_per_point,4,phase);
      unsigned *node_nbrs = OFFSET_TO_NODE_NHOOD(node_buf);
      unsigned nnbrs = *(node_nbrs++);
      if (account && graph) {
        validate_graph_degree(nnbrs);
        account_graph_range(stats,id,role,GraphField::Neighbors,disk_bytes_per_point+4,uint64_t(nnbrs)*4,phase);
        stats->graph_access.expand(id);
      }
      if (direct_memory && nnbrs > MAX_GRAPH_DEGREE)
        throw std::runtime_error("CMM-H node degree exceeds scratch capacity");
      // Keep the original visited-before-PQ filtering order, but write the
      // compacted neighbor IDs to query scratch, never to the shared graph.
      unsigned *accepted = direct_memory ? filtered_neighbors.data() : node_nbrs;
      unsigned nbors_cand_size = 0;
      for (unsigned m = 0; m < nnbrs; ++m) {
        const unsigned neighbor = node_nbrs[m];
        if (account && graph && neighbor>=num_points) throw std::runtime_error("neighbor ID outside graph");
        if (visited.find(neighbor) == visited.end()) {
          accepted[nbors_cand_size++] = neighbor;
          visited.insert(neighbor);
        }
      }
      if (nbors_cand_size) {
        compute_pq_dists(accepted, nbors_cand_size, dist_scratch);
        for (unsigned m = 0; m < nbors_cand_size; ++m) {
          const int nbor_id = accepted[m];
          const float nbor_dist = dist_scratch[m];
          if (stats != nullptr) {
            stats->n_cmps++;
          }
          if (nbor_dist >= retset[cur_list_size - 1].distance &&
              (cur_list_size == l_search))
            continue;
          Neighbor nn(nbor_id, nbor_dist, true);
          // Return position in sorted list where nn inserted
          auto     r = InsertIntoPool(retset.data(), cur_list_size, nn);
          if (cur_list_size < l_search) ++cur_list_size;
          // nk logs the best position in the retset that was updated due to neighbors of n.
          if (r < nk) nk = r;
        }
      }
    };

    auto compute_and_add_to_retset = [&](const unsigned *node_ids, const _u64 n_ids) {
      compute_pq_dists(node_ids, n_ids, dist_scratch);
      for (_u64 i = 0; i < n_ids; ++i) {
        retset[cur_list_size].id = node_ids[i];
        retset[cur_list_size].distance = dist_scratch[i];
        retset[cur_list_size++].flag = true;
        visited.insert(node_ids[i]);
      }
    };

    if (mem_L) {
      std::vector<unsigned> mem_tags(mem_L);
      std::vector<float> mem_dists(mem_L);
      std::vector<T*> res = std::vector<T*>();
      mem_index_->search_with_tags(query, mem_L, mem_L, mem_tags.data(), mem_dists.data(), nullptr, res);
      compute_and_add_to_retset(mem_tags.data(), std::min((unsigned)mem_L,(unsigned)l_search));
    } else {
      compute_and_add_to_retset(&best_medoid, 1);
    }

    std::sort(retset.begin(), retset.begin() + cur_list_size);

    unsigned num_ios = 0;
    unsigned k = 0;

    // cleared every iteration
    std::vector<unsigned> frontier;
    frontier.reserve(2 * beam_width);
    std::vector<std::pair<unsigned, char *>> frontier_nhoods;
    frontier_nhoods.reserve(2 * beam_width);
    std::vector<AlignedRead> frontier_read_reqs;
    frontier_read_reqs.reserve(2 * beam_width);
    std::vector<std::pair<unsigned, std::pair<unsigned, unsigned *>>>
        cached_nhoods;
    cached_nhoods.reserve(2 * beam_width);

    std::vector<unsigned> last_io_ids;
    last_io_ids.reserve(2 * beam_width);
    std::vector<char> last_pages(direct_memory ? 0 : SECTOR_LEN * beam_width * 2);
    std::vector<MemoryPage> beam_pages;
    beam_pages.reserve(beam_width);
    int n_ops = 0;

    while (k < cur_list_size && num_ios < io_limit) {
      if (stats) ++stats->beam_id;
      unsigned nk = cur_list_size;
      // clear iteration state
      frontier.clear();
      frontier_nhoods.clear();
      frontier_read_reqs.clear();
      beam_pages.clear();
      cached_nhoods.clear();
      sector_scratch_idx = 0;
      // find new beam
      _u32 marker = k;
      _u32 num_seen = 0;

      // distribute cache and disk-read nodes
      while (marker < cur_list_size && frontier.size() < beam_width &&
             num_seen < beam_width) {
        const unsigned pid = id2page_[retset[marker].id];
        if (page_visited.find(pid) == page_visited.end() && retset[marker].flag) {
          num_seen++;
          auto iter = nhood_cache.find(retset[marker].id);
          if (iter != nhood_cache.end()) {
            cached_nhoods.push_back(
                std::make_pair(retset[marker].id, iter->second));
            if (stats != nullptr) {
              stats->n_cache_hits++;
            }
          } else {
            frontier.push_back(retset[marker].id);
            page_visited.insert(pid);
          }
          retset[marker].flag = false;
        }
        marker++;
      }

      auto finish_beam = [&] {
        SearchPhase phase(stats, &QueryStats::wait_us, "wait_start", "wait_end");
        if (direct_memory) reader->wait_beam(ctx, n_ops);
        else {
          reader->get_events(ctx,n_ops);
          if (account) for (const auto &req:frontier_read_reqs) stats->graph_access.ssd_read_payload_bytes+=req.len;
        }
      };

      // read nhoods of frontier ids
      if (!frontier.empty()) {
        if (stats) { ++stats->beam_count; stats->logical_page_requests += frontier.size(); }
        if (stats != nullptr)
          stats->n_hops++;
        for (_u64 i = 0; i < frontier.size(); i++) {
          auto                    id = frontier[i];
          logical_event(stats, 1, "frontier_select", id2page_[id], id, node_slot(id));
          std::pair<_u32, char *> fnhood;
          fnhood.first = id;
          fnhood.second = direct_memory ? nullptr : sector_scratch + sector_scratch_idx * SECTOR_LEN;
          sector_scratch_idx++;
          frontier_nhoods.push_back(fnhood);
          const uint64_t page_offset = (static_cast<uint64_t>(id2page_[id]) + 1) * SECTOR_LEN;
          if (direct_memory) {
            beam_pages.push_back({page_offset, gp_layout_[id2page_[id]].size() * max_node_len, 0, id, static_cast<int64_t>(node_slot(id))});
          } else {
            frontier_read_reqs.emplace_back(page_offset, SECTOR_LEN, fnhood.second);
          }
          if (stats != nullptr) {
            stats->n_4k++;
            stats->n_ios++;
          }
          num_ios++;
        }
        // Reader policy selects synchronous loads or one async prefetch helper.
        // SSD: submit asynchronous block reads into the original page buffers.
        {
          SearchPhase phase(stats, &QueryStats::prepare_or_submit_us, "submit_start", "submit_end");
          n_ops = direct_memory ? reader->prepare_beam(beam_pages, ctx)
                                : reader->submit_reqs(frontier_read_reqs, ctx);
        }
        if (this->count_visited_nodes) {
#pragma omp critical
          {
            for (auto id : frontier) ++this->node_visit_counter[id].second;
          }
        }
      }

      if (!frontier.empty() && !page_pipeline_) finish_beam();

      {
      SearchPhase phase(stats, &QueryStats::previous_page_us, "previous_start", "previous_end");
      // compute remaining nodes in the pages that are fetched in the previous round
      for (size_t i = 0; i < last_io_ids.size(); ++i) {
        const unsigned last_io_id = last_io_ids[i];
        const unsigned pid = id2page_[last_io_id];
        const char *sector_buf = direct_memory
            ? reader->memory_address((static_cast<uint64_t>(pid) + 1) * SECTOR_LEN,
                                     gp_layout_[pid].size() * max_node_len)
            : last_pages.data() + i * SECTOR_LEN;
        const unsigned p_size = gp_layout_[pid].size();
        // minus one for the vector that is computed previously
        unsigned vis_size = use_ratio * (p_size - 1);
        std::vector<std::pair<float, const char*>> vis_cand;
        vis_cand.reserve(p_size);

        // compute exact distances of the vectors within the page
        for (unsigned j = 0; j < p_size; ++j) {
          const unsigned id = gp_layout_[pid][j];
          if (id == last_io_id) continue;
          const char* node_buf = sector_buf + j * max_node_len;
          if (stats) ++stats->remaining_node_count;
          logical_event(stats, 2, "remaining_exact", pid, id, j);
          float dist = compute_extact_dists_and_push(node_buf,id,GraphRole::Remaining,GraphPhase::Previous);
          vis_cand.emplace_back(dist, node_buf);
        }
        if (vis_size && vis_size != p_size) {
          std::sort(vis_cand.begin(), vis_cand.end());
        }

        // compute PQ distances for neighbours of the vectors in the page
        for (unsigned j = 0; j < vis_size; ++j) {
          if (stats) ++stats->extra_expand_count;
          logical_event(stats, 3, "extra_expand", pid,
                       gp_layout_[pid][(vis_cand[j].second - sector_buf) / max_node_len],
                       (vis_cand[j].second - sector_buf) / max_node_len);
          const unsigned extra_id=gp_layout_[pid][(vis_cand[j].second-sector_buf)/max_node_len];
          compute_and_push_nbrs(vis_cand[j].second,nk,extra_id,GraphRole::Extra,GraphPhase::Previous);
        }
      }
      last_io_ids.clear();
      }

      {
      SearchPhase phase(stats, &QueryStats::cached_node_us, "cached_start", "cached_end");
      // process cached nhoods
      for (auto &cached_nhood : cached_nhoods) {
        auto id = cached_nhood.first;
        auto  global_cache_iter = coord_cache.find(cached_nhood.first);
        T *   node_fp_coords_copy = global_cache_iter->second;
        unsigned nnr = cached_nhood.second.first;
        unsigned* cnhood = cached_nhood.second.second;
        char node_buf[max_node_len];
        memcpy(node_buf, node_fp_coords_copy, disk_bytes_per_point);
        memcpy((node_buf + disk_bytes_per_point), &nnr, sizeof(unsigned));
        memcpy((node_buf + disk_bytes_per_point + sizeof(unsigned)), cnhood, sizeof(unsigned)*nnr);
        if (stats) ++stats->cached_expand_count;
        search_event(stats, "cached_expand", id2page_[id], id);
        compute_extact_dists_and_push(node_buf,id,GraphRole::Target,GraphPhase::Seed,false);
        compute_and_push_nbrs(node_buf,nk,id,GraphRole::Target,GraphPhase::Seed,false);
      }

      } // cached-node phase
      if (!frontier.empty() && page_pipeline_) finish_beam();

      {
      SearchPhase phase(stats, &QueryStats::seed_expand_us, "seed_start", "seed_end");
      // compute only the desired vectors in the pages - one for each page
      // postpone remaining vectors to the next round
      for (auto &frontier_nhood : frontier_nhoods) {
        unsigned pid = id2page_[frontier_nhood.first];
        const char *sector_buf = direct_memory
            ? reader->memory_address((static_cast<uint64_t>(pid) + 1) * SECTOR_LEN,
                                     gp_layout_[pid].size() * max_node_len)
            : frontier_nhood.second;
        if (!direct_memory)
          memcpy(last_pages.data() + last_io_ids.size() * SECTOR_LEN, sector_buf, SECTOR_LEN);
        last_io_ids.emplace_back(frontier_nhood.first);

        for (unsigned j = 0; j < gp_layout_[pid].size(); ++j) {
          unsigned id = gp_layout_[pid][j];
          if (id == frontier_nhood.first) {
            const char *node_buf = sector_buf + j * max_node_len;
            if (stats) ++stats->seed_expand_count;
            logical_event(stats, 4, "seed_expand", pid, id, j);
            compute_extact_dists_and_push(node_buf,id,GraphRole::Target,GraphPhase::Seed);
            compute_and_push_nbrs(node_buf,nk,id,GraphRole::Target,GraphPhase::Seed);
          }
        }
      }

      } // current seed phase
      // update best inserted position
      if (nk <= k)
        k = nk;  // k is the best position in retset updated in this round.
      else
        ++k;
    }

    // re-sort by distance
    std::sort(full_retset.begin(), full_retset.end(),
              [](const Neighbor &left, const Neighbor &right) {
                return left.distance < right.distance;
              });

    // copy k_search values
    _u64 t = 0;
    for (_u64 i = 0; i < full_retset.size() && t < k_search; i++) {
      if(i > 0 && full_retset[i].id == full_retset[i-1].id){
        continue;
      }
      logical_event(stats, 5, "topk", id2page_[full_retset[i].id], full_retset[i].id, t);
      indices[t] = full_retset[i].id;
      if (distances != nullptr) {
        distances[t] = full_retset[i].distance;
        if (metric == diskann::Metric::INNER_PRODUCT) {
          // flip the sign to convert min to max
          distances[t] = (-distances[t]);
          // rescale to revert back to original norms (cancelling the effect of
          // base and query pre-processing)
          if (max_base_norm != 0)
            distances[t] *= (max_base_norm * query_norm);
        }
      }
      t++;
    }

    if (t < k_search) {
      diskann::cerr << "The number of unique ids is less than topk" << std::endl;
      exit(1);
    }


    if (stats != nullptr) {
      stats->total_us = (double) query_timer.elapsed();
    }
  }

  template<typename T>
  void PQFlashIndex<T>::page_search_interim(
      const _u64 k_search, const _u32 mem_L, const _u64 l_search, _u64 *indices,
      float *distances, const _u64 beam_width, const _u32 io_limit,
      const bool use_reorder_data, const float use_ratio, QueryStats *stats, PageSearchPersistData<T>* persist_data) {
    QueryMeasurement measurement(stats);

    if (persist_data == nullptr) {
      std::cerr << "this function needs persistent data" << std::endl;
      exit(1);
    }

    std::vector<Neighbor>& retset = persist_data->ret_set;
    NeighborVec& kicked = persist_data->kicked;
    std::vector<Neighbor>& full_retset= persist_data->full_ret_set;
    ThreadData<T>& data = persist_data->thread_data;
    unsigned cur_list_size = persist_data->cur_list_size;
    auto query_scratch = &(data.scratch);
    float *pq_dists = query_scratch->aligned_pqtable_dist_scratch;
    T *data_buf = query_scratch->coord_scratch;
    _mm_prefetch((char *) data_buf, _MM_HINT_T1);
    const T *query = data.scratch.aligned_query_T;
    IOContext &ctx = data.ctx;
    reader->set_query_stats(ctx, stats);
    const bool direct_memory = reader->supports_direct_loads();
    std::vector<unsigned> filtered_neighbors(MAX_GRAPH_DEGREE);

    char *sector_scratch = query_scratch->sector_scratch;
    _u64 &sector_scratch_idx = query_scratch->sector_idx;
    float *dist_scratch = query_scratch->aligned_dist_scratch;
    _u8 *  pq_coord_scratch = query_scratch->aligned_pq_coord_scratch;
    tsl::robin_set<_u64> &visited = *(query_scratch->visited);
    tsl::robin_set<unsigned> &page_visited = *(query_scratch->page_visited);

    if (beam_width > MAX_N_SECTOR_READS)
      throw ANNException("Beamwidth can not be higher than MAX_N_SECTOR_READS",
                         -1, __FUNCSIG__, __FILE__, __LINE__);

    // lambda to batch compute query<-> node distances in PQ space
    auto compute_pq_dists = [this, pq_coord_scratch, pq_dists, stats](const unsigned *ids,
                                                            const _u64 n_ids,
                                                            float *dists_out) {
      if (stats) stats->pq_distance_count += n_ids;
      pq_flash_index_utils::aggregate_coords(ids, n_ids, this->data, this->n_chunks,
                         pq_coord_scratch);
      pq_flash_index_utils::pq_dist_lookup(pq_coord_scratch, n_ids, this->n_chunks, pq_dists,
                       dists_out);
    };

    auto compute_extact_dists_and_push = [&](const char* node_buf, const unsigned id) -> float {
      const T *node_fp_coords = reinterpret_cast<const T *>(node_buf);
      // Native fixed records (e.g. BIGANN128 / 256B) are consumed directly
      // from CMM-H. An unaligned or non-padded vector needs only a vector-sized
      // scratch for the original SIMD comparator; never copy a whole page.
      if (!direct_memory || disk_bytes_per_point != aligned_dim * sizeof(T) ||
          reinterpret_cast<uintptr_t>(node_buf) % 32 != 0) {
        memcpy(data_buf, node_buf, disk_bytes_per_point);
        node_fp_coords = data_buf;
      }
      float cur_expanded_dist = dist_cmp->compare(query, node_fp_coords,
                                            (unsigned) aligned_dim);
      if (stats) ++stats->exact_distance_count;
      full_retset.push_back(Neighbor(id, cur_expanded_dist, true));
      return cur_expanded_dist;
    };

    auto compute_and_push_nbrs = [&](const char *node_buf, unsigned& nk) {
      unsigned *node_nbrs = OFFSET_TO_NODE_NHOOD(node_buf);
      unsigned nnbrs = *(node_nbrs++);
      if (direct_memory && nnbrs > MAX_GRAPH_DEGREE)
        throw std::runtime_error("CMM-H node degree exceeds scratch capacity");
      // Keep the original visited-before-PQ filtering order, but write the
      // compacted neighbor IDs to query scratch, never to the shared graph.
      unsigned *accepted = direct_memory ? filtered_neighbors.data() : node_nbrs;
      unsigned nbors_cand_size = 0;
      for (unsigned m = 0; m < nnbrs; ++m) {
        if (visited.find(node_nbrs[m]) == visited.end()) {
          accepted[nbors_cand_size++] = node_nbrs[m];
          visited.insert(node_nbrs[m]);
        }
      }
      if (nbors_cand_size) {
        compute_pq_dists(accepted, nbors_cand_size, dist_scratch);
        for (unsigned m = 0; m < nbors_cand_size; ++m) {
          const int nbor_id = accepted[m];
          const float nbor_dist = dist_scratch[m];
          if (stats != nullptr) {
            stats->n_cmps++;
          }
          if (nbor_dist >= retset[cur_list_size - 1].distance &&
              (cur_list_size == l_search)) {
            kicked.insert(Neighbor(nbor_id, nbor_dist, true));
            continue;
          }
          Neighbor nn(nbor_id, nbor_dist, true);
          // Return position in sorted list where nn inserted
          auto     r = InsertIntoPool(retset.data(), cur_list_size, nn, kicked, l_search);
          if (cur_list_size < l_search) ++cur_list_size;
          // nk logs the best position in the retset that was updated due to neighbors of n.
          if (r < nk) nk = r;
        }
      }
    };

    unsigned num_ios = 0;
    unsigned k = 0;

    // cleared every iteration
    std::vector<unsigned> frontier;
    frontier.reserve(2 * beam_width);
    std::vector<std::pair<unsigned, char *>> frontier_nhoods;
    frontier_nhoods.reserve(2 * beam_width);
    std::vector<AlignedRead> frontier_read_reqs;
    frontier_read_reqs.reserve(2 * beam_width);
    std::vector<std::pair<unsigned, std::pair<unsigned, unsigned *>>>
        cached_nhoods;
    cached_nhoods.reserve(2 * beam_width);

    std::vector<unsigned> last_io_ids;
    last_io_ids.reserve(2 * beam_width);
    std::vector<char> last_pages(direct_memory ? 0 : SECTOR_LEN * beam_width * 2);
    std::vector<MemoryPage> beam_pages;
    beam_pages.reserve(beam_width);
    int n_ops = 0;

    while (k < cur_list_size && num_ios < io_limit) {
      if (stats) ++stats->beam_id;
      unsigned nk = cur_list_size;
      // clear iteration state
      frontier.clear();
      frontier_nhoods.clear();
      frontier_read_reqs.clear();
      beam_pages.clear();
      cached_nhoods.clear();
      sector_scratch_idx = 0;
      // find new beam
      _u32 marker = k;
      _u32 num_seen = 0;

      // distribute cache and disk-read nodes
      while (marker < cur_list_size && frontier.size() < beam_width &&
             num_seen < beam_width) {
        const unsigned pid = id2page_[retset[marker].id];
        if (page_visited.find(pid) == page_visited.end() && retset[marker].flag) {
          num_seen++;
          auto iter = nhood_cache.find(retset[marker].id);
          if (iter != nhood_cache.end()) {
            cached_nhoods.push_back(
                std::make_pair(retset[marker].id, iter->second));
            if (stats != nullptr) {
              stats->n_cache_hits++;
            }
          } else {
            frontier.push_back(retset[marker].id);
            page_visited.insert(pid);
          }
          retset[marker].flag = false;
        }
        marker++;
      }

      auto finish_beam = [&] {
        SearchPhase phase(stats, &QueryStats::wait_us, "wait_start", "wait_end");
        if (direct_memory) reader->wait_beam(ctx, n_ops);
        else reader->get_events(ctx, n_ops);
      };

      // read nhoods of frontier ids
      if (!frontier.empty()) {
        if (stats) { ++stats->beam_count; stats->logical_page_requests += frontier.size(); }
        if (stats != nullptr)
          stats->n_hops++;
        for (_u64 i = 0; i < frontier.size(); i++) {
          auto                    id = frontier[i];
          search_event(stats, "frontier_select", id2page_[id], id);
          std::pair<_u32, char *> fnhood;
          fnhood.first = id;
          fnhood.second = sector_scratch + sector_scratch_idx * SECTOR_LEN;
          sector_scratch_idx++;
          frontier_nhoods.push_back(fnhood);
          const uint64_t page_offset = (static_cast<uint64_t>(id2page_[id]) + 1) * SECTOR_LEN;
          if (direct_memory) {
            beam_pages.push_back({page_offset, gp_layout_[id2page_[id]].size() * max_node_len});
          } else {
            frontier_read_reqs.emplace_back(page_offset, SECTOR_LEN, fnhood.second);
          }
          if (stats != nullptr) {
            stats->n_4k++;
            stats->n_ios++;
          }
          num_ios++;
        }
        // CMM-H: start W-1 helpers, then load the first page on this thread.
        // SSD: submit asynchronous block reads into the original page buffers.
        {
          SearchPhase phase(stats, &QueryStats::prepare_or_submit_us, "submit_start", "submit_end");
          n_ops = direct_memory ? reader->prepare_beam(beam_pages, ctx)
                                : reader->submit_reqs(frontier_read_reqs, ctx);
        }
        if (this->count_visited_nodes) {
#pragma omp critical
          {
            for (auto id : frontier) ++this->node_visit_counter[id].second;
          }
        }
      }

      if (!frontier.empty() && !page_pipeline_) finish_beam();

      {
      SearchPhase phase(stats, &QueryStats::previous_page_us, "previous_start", "previous_end");
      // compute remaining nodes in the pages that are fetched in the previous round
      for (size_t i = 0; i < last_io_ids.size(); ++i) {
        const unsigned last_io_id = last_io_ids[i];
        const unsigned pid = id2page_[last_io_id];
        const char *sector_buf = direct_memory
            ? reader->memory_address((static_cast<uint64_t>(pid) + 1) * SECTOR_LEN,
                                     gp_layout_[pid].size() * max_node_len)
            : last_pages.data() + i * SECTOR_LEN;
        const unsigned p_size = gp_layout_[pid].size();
        // minus one for the vector that is computed previously
        unsigned vis_size = use_ratio * (p_size - 1);
        std::vector<std::pair<float, const char*>> vis_cand;
        vis_cand.reserve(p_size);

        // compute exact distances of the vectors within the page
        for (unsigned j = 0; j < p_size; ++j) {
          const unsigned id = gp_layout_[pid][j];
          if (id == last_io_id) continue;
          const char* node_buf = sector_buf + j * max_node_len;
          float dist = compute_extact_dists_and_push(node_buf, id);
          vis_cand.emplace_back(dist, node_buf);
        }
        if (vis_size && vis_size != p_size) {
          std::sort(vis_cand.begin(), vis_cand.end());
        }

        // compute PQ distances for neighbours of the vectors in the page
        for (unsigned j = 0; j < vis_size; ++j) {
          if (stats) ++stats->extra_expand_count;
          search_event(stats, "extra_expand", pid,
                       gp_layout_[pid][(vis_cand[j].second - sector_buf) / max_node_len]);
          compute_and_push_nbrs(vis_cand[j].second, nk);
        }
      }
      last_io_ids.clear();
      }

      {
      SearchPhase phase(stats, &QueryStats::cached_node_us, "cached_start", "cached_end");
      // process cached nhoods
      for (auto &cached_nhood : cached_nhoods) {
        auto id = cached_nhood.first;
        auto  global_cache_iter = coord_cache.find(cached_nhood.first);
        T *   node_fp_coords_copy = global_cache_iter->second;
        unsigned nnr = cached_nhood.second.first;
        unsigned* cnhood = cached_nhood.second.second;
        char node_buf[max_node_len];
        memcpy(node_buf, node_fp_coords_copy, disk_bytes_per_point);
        memcpy((node_buf + disk_bytes_per_point), &nnr, sizeof(unsigned));
        memcpy((node_buf + disk_bytes_per_point + sizeof(unsigned)), cnhood, sizeof(unsigned)*nnr);
        if (stats) ++stats->cached_expand_count;
        search_event(stats, "cached_expand", id2page_[id], id);
        compute_extact_dists_and_push(node_buf, id);
        compute_and_push_nbrs(node_buf, nk);
      }

      } // cached-node phase
      if (!frontier.empty() && page_pipeline_) finish_beam();

      {
      SearchPhase phase(stats, &QueryStats::seed_expand_us, "seed_start", "seed_end");
      // compute only the desired vectors in the pages - one for each page
      // postpone remaining vectors to the next round
      for (auto &frontier_nhood : frontier_nhoods) {
        unsigned pid = id2page_[frontier_nhood.first];
        const char *sector_buf = direct_memory
            ? reader->memory_address((static_cast<uint64_t>(pid) + 1) * SECTOR_LEN,
                                     gp_layout_[pid].size() * max_node_len)
            : frontier_nhood.second;
        if (!direct_memory)
          memcpy(last_pages.data() + last_io_ids.size() * SECTOR_LEN, sector_buf, SECTOR_LEN);
        last_io_ids.emplace_back(frontier_nhood.first);

        for (unsigned j = 0; j < gp_layout_[pid].size(); ++j) {
          unsigned id = gp_layout_[pid][j];
          if (id == frontier_nhood.first) {
            const char *node_buf = sector_buf + j * max_node_len;
            if (stats) ++stats->seed_expand_count;
            search_event(stats, "seed_expand", pid, id);
            compute_extact_dists_and_push(node_buf, id);
            compute_and_push_nbrs(node_buf, nk);
          }
        }
      }

      } // current seed phase
      // update best inserted position
      if (nk <= k)
        k = nk;  // k is the best position in retset updated in this round.
      else
        ++k;
    }

    // re-sort by distance
    std::sort(full_retset.begin(), full_retset.end(),
              [](const Neighbor &left, const Neighbor &right) {
                return left.distance < right.distance;
              });

    // copy k_search values
    _u64 t = 0;
    for (_u64 i = 0; i < full_retset.size() && t < k_search; i++) {
      if(i > 0 && full_retset[i].id == full_retset[i-1].id){
        std::cout << "has replica" << std::endl;
        continue;
      }
      indices[t] = full_retset[i].id;
      if (distances != nullptr) {
        distances[t] = full_retset[i].distance;
        if (metric == diskann::Metric::INNER_PRODUCT) {
          // flip the sign to convert min to max
          distances[t] = (-distances[t]);
          // rescale to revert back to original norms (cancelling the effect of
          // base and query pre-processing)
          if (max_base_norm != 0)
            distances[t] *= (max_base_norm * persist_data->query_norm);
        }
      }
      t++;
    }

    if (t < k_search) {
      diskann::cerr << "The number of unique ids is less than topk" << std::endl;
      exit(1);
    }

    reader->set_query_stats(ctx, nullptr);
    persist_data->cur_list_size = cur_list_size;
  }
  template<typename T>
  void PQFlashIndex<T>::page_search_sq(
      const T *query1, const _u64 k_search, const _u32 mem_L, const _u64 l_search, _u64 *indices,
      float *distances, const _u64 beam_width, const _u32 io_limit,
      const bool use_reorder_data, const float use_ratio, QueryStats *stats) {
    QueryMeasurement measurement(stats);
    ThreadData<T> data = this->thread_data.pop();
    while (data.scratch.coord_scratch == nullptr) {
      this->thread_data.wait_for_push_notify();
      data = this->thread_data.pop();
    }

    if (beam_width > MAX_N_SECTOR_READS)
      throw ANNException("Beamwidth can not be higher than MAX_N_SECTOR_READS",
                         -1, __FUNCSIG__, __FILE__, __LINE__);

    // copy query to thread specific aligned and allocated memory (for distance
    // calculations we need aligned data)
    float        query_norm = 0;
    const float *    query = data.scratch.aligned_query_float;
    const float *query_float = data.scratch.aligned_query_float;

    uint32_t query_dim = metric == diskann::Metric::INNER_PRODUCT ? this-> data_dim - 1: this-> data_dim;

    for (uint32_t i = 0; i < query_dim; i++) {
      data.scratch.aligned_query_float[i] = query1[i];
      query_norm += query1[i] * query1[i];
    }

    // if inner product, we also normalize the query and set the last coordinate
    // to 0 (this is the extra coordindate used to convert MIPS to L2 search)
    if (metric == diskann::Metric::INNER_PRODUCT) {
      query_norm = std::sqrt(query_norm);
      data.scratch.aligned_query_T[this->data_dim - 1] = 0;
      data.scratch.aligned_query_float[this->data_dim - 1] = 0;
      for (uint32_t i = 0; i < this->data_dim - 1; i++) {
        data.scratch.aligned_query_T[i] /= query_norm;
        data.scratch.aligned_query_float[i] /= query_norm;
      }
    }

    // if sq table not find, return
    if(! this-> frac){
      std::cout << "need first load max min table." << std::endl;
      exit(-1);
    }
    IOContext &ctx = data.ctx;
    reader->set_query_stats(ctx, stats);
    const bool direct_memory = reader->supports_direct_loads();
    std::vector<unsigned> filtered_neighbors(MAX_GRAPH_DEGREE);
    auto       query_scratch = &(data.scratch);

    // reset query
    query_scratch->reset();

    // pointers to buffers for data
    T *   data_buf = query_scratch->coord_scratch;
    _mm_prefetch((char *) data_buf, _MM_HINT_T1);

    // sector scratch
    char *sector_scratch = query_scratch->sector_scratch;
    _u64 &sector_scratch_idx = query_scratch->sector_idx;

    // query <-> PQ chunk centers distances
    float *pq_dists = query_scratch->aligned_pqtable_dist_scratch;
    search_pq_table().populate_chunk_distances(query_float, pq_dists);

    // query <-> neighbor list
    float *dist_scratch = query_scratch->aligned_dist_scratch;
    _u8 *  pq_coord_scratch = query_scratch->aligned_pq_coord_scratch;

    Timer                 query_timer, io_timer, cpu_timer;
    std::vector<Neighbor> retset(l_search + 1);
    tsl::robin_set<_u64> &visited = *(query_scratch->visited);
    tsl::robin_set<unsigned> &page_visited = *(query_scratch->page_visited);
    unsigned cur_list_size = 0;

    std::vector<Neighbor> full_retset;
    full_retset.reserve(4096);
    _u32                        best_medoid = 0;
    float                       best_dist = (std::numeric_limits<float>::max)();
    std::vector<SimpleNeighbor> medoid_dists;
    for (_u64 cur_m = 0; cur_m < num_medoids; cur_m++) {
      if (stats) ++stats->centroid_distance_count;
      float cur_expanded_dist = dist_cmp_float->compare(
          query_float, centroid_data + aligned_dim * cur_m,
          (unsigned) aligned_dim);
      if (cur_expanded_dist < best_dist) {
        best_medoid = medoids[cur_m];
        best_dist = cur_expanded_dist;
      }
    }

    // lambda to batch compute query<-> node distances in PQ space
    auto compute_pq_dists = [this, pq_coord_scratch, pq_dists, stats](const unsigned *ids,
                                                            const _u64 n_ids,
                                                            float *dists_out) {
      if (stats) stats->pq_distance_count += n_ids;
      pq_flash_index_utils::aggregate_coords(ids, n_ids, this->data, this->n_chunks,
                         pq_coord_scratch);
      pq_flash_index_utils::pq_dist_lookup(pq_coord_scratch, n_ids, this->n_chunks, pq_dists,
                       dists_out);
    };

    auto compute_extact_dists_and_push = [&](const char* node_buf, const unsigned id) -> float {
      float *node_fp_coords_copy = (float*) data_buf;
      uint8_t* node_sq_data = (uint8_t*)node_buf;
      /* memcpy(node_fp_coords_copy, node_buf, disk_bytes_per_point); */
      for(uint32_t i = 0; i < aligned_dim; i+=8){
        __m128i sq_vec = _mm_loadl_epi64((__m128i*) (node_sq_data + i));
        __m256 frac_vec = _mm256_load_ps(this->frac + i);
        __m256 min_vec = _mm256_load_ps(this->mins + i);
        __m256i sq_vec_i = _mm256_cvtepu8_epi32(sq_vec);
        __m256 sq_vec_f = _mm256_cvtepi32_ps(sq_vec_i);
        sq_vec_f = _mm256_mul_ps(sq_vec_f, frac_vec);
        sq_vec_f = _mm256_add_ps(sq_vec_f, min_vec);
        _mm256_storeu_ps(node_fp_coords_copy + i, sq_vec_f);
      }
      float cur_expanded_dist = dist_cmp_float->compare(query, node_fp_coords_copy,
                                            (unsigned) aligned_dim);
      if (stats) ++stats->exact_distance_count;
      full_retset.push_back(Neighbor(id, cur_expanded_dist, true));
      return cur_expanded_dist;
    };

    auto compute_and_push_nbrs = [&](const char *node_buf, unsigned& nk) {
      unsigned *node_nbrs = OFFSET_TO_NODE_NHOOD(node_buf);
      unsigned nnbrs = *(node_nbrs++);
      if (direct_memory && nnbrs > MAX_GRAPH_DEGREE)
        throw std::runtime_error("CMM-H node degree exceeds scratch capacity");
      // Keep the original visited-before-PQ filtering order, but write the
      // compacted neighbor IDs to query scratch, never to the shared graph.
      unsigned *accepted = direct_memory ? filtered_neighbors.data() : node_nbrs;
      unsigned nbors_cand_size = 0;
      for (unsigned m = 0; m < nnbrs; ++m) {
        if (visited.find(node_nbrs[m]) == visited.end()) {
          accepted[nbors_cand_size++] = node_nbrs[m];
          visited.insert(node_nbrs[m]);
        }
      }
      if (nbors_cand_size) {
        compute_pq_dists(accepted, nbors_cand_size, dist_scratch);
        for (unsigned m = 0; m < nbors_cand_size; ++m) {
          const int nbor_id = accepted[m];
          const float nbor_dist = dist_scratch[m];
          if (stats != nullptr) {
            stats->n_cmps++;
          }
          if (nbor_dist >= retset[cur_list_size - 1].distance &&
              (cur_list_size == l_search))
            continue;
          Neighbor nn(nbor_id, nbor_dist, true);
          // Return position in sorted list where nn inserted
          auto     r = InsertIntoPool(retset.data(), cur_list_size, nn);
          if (cur_list_size < l_search) ++cur_list_size;
          // nk logs the best position in the retset that was updated due to neighbors of n.
          if (r < nk) nk = r;
        }
      }
    };

    auto compute_and_add_to_retset = [&](const unsigned *node_ids, const _u64 n_ids) {
      compute_pq_dists(node_ids, n_ids, dist_scratch);
      for (_u64 i = 0; i < n_ids; ++i) {
        retset[cur_list_size].id = node_ids[i];
        retset[cur_list_size].distance = dist_scratch[i];
        retset[cur_list_size++].flag = true;
        visited.insert(node_ids[i]);
      }
    };

    if (mem_L) {
      std::vector<unsigned> mem_tags(mem_L);
      std::vector<float> mem_dists(mem_L);
      std::vector<T*> res = std::vector<T*>();
      mem_index_->search_with_tags((T*)query, mem_L, mem_L, mem_tags.data(), mem_dists.data(), nullptr, res);
      compute_and_add_to_retset(mem_tags.data(), std::min((unsigned)mem_L,(unsigned)l_search));
    } else {
      compute_and_add_to_retset(&best_medoid, 1);
    }

    std::sort(retset.begin(), retset.begin() + cur_list_size);

    unsigned num_ios = 0;
    unsigned k = 0;

    // cleared every iteration
    std::vector<unsigned> frontier;
    frontier.reserve(2 * beam_width);
    std::vector<std::pair<unsigned, char *>> frontier_nhoods;
    frontier_nhoods.reserve(2 * beam_width);
    std::vector<AlignedRead> frontier_read_reqs;
    frontier_read_reqs.reserve(2 * beam_width);
    std::vector<std::pair<unsigned, std::pair<unsigned, unsigned *>>>
        cached_nhoods;
    cached_nhoods.reserve(2 * beam_width);

    std::vector<unsigned> last_io_ids;
    last_io_ids.reserve(2 * beam_width);
    std::vector<char> last_pages(direct_memory ? 0 : SECTOR_LEN * beam_width * 2);
    std::vector<MemoryPage> beam_pages;
    beam_pages.reserve(beam_width);
    int n_ops = 0;

    while (k < cur_list_size && num_ios < io_limit) {
      if (stats) ++stats->beam_id;
      unsigned nk = cur_list_size;
      // clear iteration state
      frontier.clear();
      frontier_nhoods.clear();
      frontier_read_reqs.clear();
      beam_pages.clear();
      cached_nhoods.clear();
      sector_scratch_idx = 0;
      // find new beam
      _u32 marker = k;
      _u32 num_seen = 0;

      // distribute cache and disk-read nodes
      while (marker < cur_list_size && frontier.size() < beam_width &&
             num_seen < beam_width) {
        const unsigned pid = id2page_[retset[marker].id];
        if (page_visited.find(pid) == page_visited.end() && retset[marker].flag) {
          num_seen++;
          auto iter = nhood_cache.find(retset[marker].id);
          if (iter != nhood_cache.end()) {
            cached_nhoods.push_back(
                std::make_pair(retset[marker].id, iter->second));
            if (stats != nullptr) {
              stats->n_cache_hits++;
            }
          } else {
            frontier.push_back(retset[marker].id);
            page_visited.insert(pid);
          }
          retset[marker].flag = false;
        }
        marker++;
      }

      auto finish_beam = [&] {
        SearchPhase phase(stats, &QueryStats::wait_us, "wait_start", "wait_end");
        if (direct_memory) reader->wait_beam(ctx, n_ops);
        else reader->get_events(ctx, n_ops);
      };

      // read nhoods of frontier ids
      if (!frontier.empty()) {
        if (stats) { ++stats->beam_count; stats->logical_page_requests += frontier.size(); }
        if (stats != nullptr)
          stats->n_hops++;
        for (_u64 i = 0; i < frontier.size(); i++) {
          auto                    id = frontier[i];
          search_event(stats, "frontier_select", id2page_[id], id);
          std::pair<_u32, char *> fnhood;
          fnhood.first = id;
          fnhood.second = sector_scratch + sector_scratch_idx * SECTOR_LEN;
          sector_scratch_idx++;
          frontier_nhoods.push_back(fnhood);
          const uint64_t page_offset = (static_cast<uint64_t>(id2page_[id]) + 1) * SECTOR_LEN;
          if (direct_memory) {
            beam_pages.push_back({page_offset, gp_layout_[id2page_[id]].size() * max_node_len});
          } else {
            frontier_read_reqs.emplace_back(page_offset, SECTOR_LEN, fnhood.second);
          }
          if (stats != nullptr) {
            stats->n_4k++;
            stats->n_ios++;
          }
          num_ios++;
        }
        // CMM-H: start W-1 helpers, then load the first page on this thread.
        // SSD: submit asynchronous block reads into the original page buffers.
        {
          SearchPhase phase(stats, &QueryStats::prepare_or_submit_us, "submit_start", "submit_end");
          n_ops = direct_memory ? reader->prepare_beam(beam_pages, ctx)
                                : reader->submit_reqs(frontier_read_reqs, ctx);
        }
        if (this->count_visited_nodes) {
#pragma omp critical
          {
            for (auto id : frontier) ++this->node_visit_counter[id].second;
          }
        }
      }

      if (!frontier.empty() && !page_pipeline_) finish_beam();

      {
      SearchPhase phase(stats, &QueryStats::previous_page_us, "previous_start", "previous_end");
      // compute remaining nodes in the pages that are fetched in the previous round
      for (size_t i = 0; i < last_io_ids.size(); ++i) {
        const unsigned last_io_id = last_io_ids[i];
        const unsigned pid = id2page_[last_io_id];
        const char *sector_buf = direct_memory
            ? reader->memory_address((static_cast<uint64_t>(pid) + 1) * SECTOR_LEN,
                                     gp_layout_[pid].size() * max_node_len)
            : last_pages.data() + i * SECTOR_LEN;
        const unsigned p_size = gp_layout_[pid].size();
        // minus one for the vector that is computed previously
        unsigned vis_size = use_ratio * (p_size - 1);
        std::vector<std::pair<float, const char*>> vis_cand;
        vis_cand.reserve(p_size);

        // compute exact distances of the vectors within the page
        for (unsigned j = 0; j < p_size; ++j) {
          const unsigned id = gp_layout_[pid][j];
          if (id == last_io_id) continue;
          const char* node_buf = sector_buf + j * max_node_len;
          float dist = compute_extact_dists_and_push(node_buf, id);
          vis_cand.emplace_back(dist, node_buf);
        }
        if (vis_size && vis_size != p_size) {
          std::sort(vis_cand.begin(), vis_cand.end());
        }

        // compute PQ distances for neighbours of the vectors in the page
        for (unsigned j = 0; j < vis_size; ++j) {
          if (stats) ++stats->extra_expand_count;
          search_event(stats, "extra_expand", pid,
                       gp_layout_[pid][(vis_cand[j].second - sector_buf) / max_node_len]);
          compute_and_push_nbrs(vis_cand[j].second, nk);
        }
      }
      last_io_ids.clear();
      }

      {
      SearchPhase phase(stats, &QueryStats::cached_node_us, "cached_start", "cached_end");
      // process cached nhoods
      for (auto &cached_nhood : cached_nhoods) {
        auto id = cached_nhood.first;
        auto  global_cache_iter = coord_cache.find(cached_nhood.first);
        T *   node_fp_coords_copy = global_cache_iter->second;
        unsigned nnr = cached_nhood.second.first;
        unsigned* cnhood = cached_nhood.second.second;
        char node_buf[max_node_len];
        memcpy(node_buf, node_fp_coords_copy, disk_bytes_per_point);
        memcpy((node_buf + disk_bytes_per_point), &nnr, sizeof(unsigned));
        memcpy((node_buf + disk_bytes_per_point + sizeof(unsigned)), cnhood, sizeof(unsigned)*nnr);
        if (stats) ++stats->cached_expand_count;
        search_event(stats, "cached_expand", id2page_[id], id);
        compute_extact_dists_and_push(node_buf, id);
        compute_and_push_nbrs(node_buf, nk);
      }

      } // cached-node phase
      if (!frontier.empty() && page_pipeline_) finish_beam();

      {
      SearchPhase phase(stats, &QueryStats::seed_expand_us, "seed_start", "seed_end");
      // compute only the desired vectors in the pages - one for each page
      // postpone remaining vectors to the next round
      for (auto &frontier_nhood : frontier_nhoods) {
        unsigned pid = id2page_[frontier_nhood.first];
        const char *sector_buf = direct_memory
            ? reader->memory_address((static_cast<uint64_t>(pid) + 1) * SECTOR_LEN,
                                     gp_layout_[pid].size() * max_node_len)
            : frontier_nhood.second;
        if (!direct_memory)
          memcpy(last_pages.data() + last_io_ids.size() * SECTOR_LEN, sector_buf, SECTOR_LEN);
        last_io_ids.emplace_back(frontier_nhood.first);

        for (unsigned j = 0; j < gp_layout_[pid].size(); ++j) {
          unsigned id = gp_layout_[pid][j];
          if (id == frontier_nhood.first) {
            const char *node_buf = sector_buf + j * max_node_len;
            if (stats) ++stats->seed_expand_count;
            search_event(stats, "seed_expand", pid, id);
            compute_extact_dists_and_push(node_buf, id);
            compute_and_push_nbrs(node_buf, nk);
          }
        }
      }

      } // current seed phase
      // update best inserted position
      if (nk <= k)
        k = nk;  // k is the best position in retset updated in this round.
      else
        ++k;
    }

    // re-sort by distance
    std::sort(full_retset.begin(), full_retset.end(),
              [](const Neighbor &left, const Neighbor &right) {
                return left.distance < right.distance;
              });

    // copy k_search values
    _u64 t = 0;
    for (_u64 i = 0; i < full_retset.size() && t < k_search; i++) {
      if(i > 0 && full_retset[i].id == full_retset[i-1].id){
        continue;
      }
      indices[t] = full_retset[i].id;
      if (distances != nullptr) {
        distances[t] = full_retset[i].distance;
        if (metric == diskann::Metric::INNER_PRODUCT) {
          // flip the sign to convert min to max
          distances[t] = (-distances[t]);
          // rescale to revert back to original norms (cancelling the effect of
          // base and query pre-processing)
          if (max_base_norm != 0)
            distances[t] *= (max_base_norm * query_norm);
        }
      }
      t++;
    }

    if (t < k_search) {
      diskann::cerr << "The number of unique ids is less than topk" << std::endl;
      exit(1);
    }

    reader->set_query_stats(ctx, nullptr);
    this->thread_data.push(data);
    this->thread_data.push_notify_all();

    if (stats != nullptr) {
      stats->total_us = (double) query_timer.elapsed();
    }
  }
  template class PQFlashIndex<_u8>;
  template class PQFlashIndex<_s8>;
  template class PQFlashIndex<float>;

} // namespace diskann
