// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT license.

#pragma once
#include <cassert>
#include <memory>
#include "page_layout.h"
#include <sstream>
#include <stack>
#include <string>
#include "tsl/robin_map.h"
#include "tsl/robin_set.h"

#include "aligned_file_reader.h"
#include "concurrent_queue.h"
#include "neighbor.h"
#include "parameters.h"
#include "percentile_stats.h"
#include "pq_table.h"
#include "utils.h"
#include "windows_customizations.h"
#include "index.h"
#include "pq_flash_index_utils.h"
#include "selective_page_state.h"

#define MAX_GRAPH_DEGREE 512
#define MAX_N_CMPS 16384
#define SECTOR_LEN (_u64) 4096
#define MAX_N_SECTOR_READS 128
#define MAX_PQ_CHUNKS 256

#define FULL_PRECISION_REORDER_MULTIPLIER 3

namespace diskann {
  // The query-independent RAM PQ data shared by search objects in a session.
  class InMemoryPQData {
    template<typename> friend class PQFlashIndex;
    std::string index_prefix;
    size_t dimensions = 0, points = 0, chunks = 0;
    std::unique_ptr<_u8[]> codes;
    FixedChunkPQTable table;
  };

  template<typename T>
  struct QueryScratch {
    T *  coord_scratch = nullptr;  // MUST BE AT LEAST [MAX_N_CMPS * data_dim]
    _u64 coord_idx = 0;            // index of next [data_dim] scratch to use

    char *sector_scratch =
        nullptr;          // MUST BE AT LEAST [MAX_N_SECTOR_READS * SECTOR_LEN]
    _u64 sector_idx = 0;  // index of next [SECTOR_LEN] scratch to use

    float *aligned_pqtable_dist_scratch =
        nullptr;  // MUST BE AT LEAST [256 * NCHUNKS]
    float *aligned_dist_scratch =
        nullptr;  // MUST BE AT LEAST diskann MAX_DEGREE
    _u8 *aligned_pq_coord_scratch =
        nullptr;  // MUST BE AT LEAST  [N_CHUNKS * MAX_DEGREE]
    T *    aligned_query_T = nullptr;
    float *aligned_query_float = nullptr;

    tsl::robin_set<_u64> *visited = nullptr;
    tsl::robin_set<unsigned> *page_visited = nullptr;

    void reset() {
      coord_idx = 0;
      sector_idx = 0;
      visited->clear();  // does not deallocate memory.
      page_visited->clear();
    }
  };

  template<typename T>
  struct ThreadData {
    QueryScratch<T> scratch;
    IOContext       ctx;
  };
  
  template<typename T>
  struct PageSearchPersistData {
    std::vector<Neighbor> ret_set;
    NeighborVec kicked;
    std::vector<Neighbor> full_ret_set;
    unsigned cur_list_size;
    ThreadData<T> thread_data;
    float query_norm;
  };

  template<typename T>
  class PQFlashIndex {
   public:
    DISKANN_DLLEXPORT PQFlashIndex(
        std::shared_ptr<AlignedFileReader> &fileReader,
        const bool use_page_search,
        diskann::Metric                     metric = diskann::Metric::L2, bool use_sq = false);
    DISKANN_DLLEXPORT ~PQFlashIndex();

    // Configure once before concurrent searches. Layout and search mode are independent.
    void set_page_pipeline(bool enabled) { page_pipeline_ = enabled; }
    // Configure after load; never mutate this during concurrent queries.
    void validate_graph_access_geometry() const {
      if (metric != diskann::Metric::L2 || use_sq_ || use_disk_index_pq ||
          !num_points || num_points > UINT32_MAX || !max_node_len || !nnodes_per_sector ||
          nnodes_per_sector > SECTOR_LEN/max_node_len ||
          disk_bytes_per_point != data_dim*sizeof(T) ||
          disk_bytes_per_point > max_node_len || max_node_len-disk_bytes_per_point < 4 ||
          max_degree > MAX_GRAPH_DEGREE || max_degree > (max_node_len-disk_bytes_per_point-4)/4)
        throw std::invalid_argument("selective/graph accounting requires valid L2 raw-vector record geometry");
    }
    void set_page_extra_policy(PageExtraPolicy policy, unsigned extra_k) {
      if (policy != PageExtraPolicy::None) {
        validate_graph_access_geometry();
        if (extra_k >= nnodes_per_sector || nnodes_per_sector > MAX_GRAPH_DEGREE)
          throw std::invalid_argument("extra_k must be in [0, records_per_page-1] and fit PQ scratch");
      }
      page_extra_policy_ = policy;
      selective_extra_k_ = policy == PageExtraPolicy::None ? 0 : extra_k;
    }
    void set_selective_extra_k(unsigned extra_k) {
      set_page_extra_policy(PageExtraPolicy::Immediate, extra_k);
    }
    void set_timing_only(bool enabled) { timing_only_ = enabled; }
    void set_frontier_policy(FrontierPolicy policy) { frontier_policy_ = policy; }
    uint64_t graph_record_bytes() const { return max_node_len; }
    uint64_t graph_nodes_per_page() const { return nnodes_per_sector; }
    uint64_t graph_vector_bytes() const { return disk_bytes_per_point; }
    void set_partition_layout(bool enabled) {
      if (load_flag) throw std::logic_error("configure layout before loading the index");
      partition_layout_ = enabled;
    }
    void set_identity_page_layout(bool enabled) {
      if (load_flag) throw std::logic_error("configure layout before loading the index");
      identity_page_layout_ = enabled;
    }
    uint64_t layout_mapping_bytes() const {
      return id2page_.capacity() * sizeof(unsigned) + gp_layout_.allocated_bytes();
    }

    // load id to page id and graph partition layout
    DISKANN_DLLEXPORT void load_partition_data(const std::string &index_prefix,
        const _u64 nnodes_per_sector = 0, const _u64 num_points = 0);

#ifdef EXEC_ENV_OLS
    DISKANN_DLLEXPORT int load(diskann::MemoryMappedFiles &files,
                               uint32_t num_threads, const char *index_prefix);
#else
    // load compressed data, and obtains the handle to the disk-resident index
    DISKANN_DLLEXPORT int  load(uint32_t num_threads, const char *index_prefix,
        const std::string& disk_index_path);
    DISKANN_DLLEXPORT int load(uint32_t num_threads, const char *index_prefix,
        const std::string &disk_index_path,
        std::shared_ptr<const InMemoryPQData> *session_pq);
#endif

    DISKANN_DLLEXPORT void load_mem_index(Metric metric, const size_t query_dim,
        const std::string &mem_index_path, const _u32 num_threads,
        const _u32 mem_L);

    DISKANN_DLLEXPORT void load_cache_list(std::vector<uint32_t> &node_list);

#ifdef EXEC_ENV_OLS
    DISKANN_DLLEXPORT void generate_cache_list_from_sample_queries(
        MemoryMappedFiles &files, std::string sample_bin, _u64 l_search,
        _u64 beamwidth, _u64 num_nodes_to_cache, uint32_t nthreads,
        std::vector<uint32_t> &node_list);
#else
    DISKANN_DLLEXPORT void generate_cache_list_from_sample_queries(
        std::string sample_bin, _u64 l_search, _u64 beamwidth,
        _u64 num_nodes_to_cache, uint32_t num_threads,
        std::vector<uint32_t> &node_list, bool use_pagesearch, const _u32 mem_L);
#endif

    DISKANN_DLLEXPORT void cache_bfs_levels(_u64 num_nodes_to_cache,
                                            std::vector<uint32_t> &node_list);

    DISKANN_DLLEXPORT void cached_beam_search(
        const T *query, const _u64 k_search, const _u64 l_search, _u64 *res_ids,
        float *res_dists, const _u64 beam_width,
        const bool use_reorder_data = false, QueryStats *stats = nullptr, const _u32 mem_L = 0);

    DISKANN_DLLEXPORT void cached_beam_search(
        const T *query, const _u64 k_search, const _u64 l_search, _u64 *res_ids,
        float *res_dists, const _u64 beam_width, const _u32 io_limit,
        const bool use_reorder_data = false, QueryStats *stats = nullptr, const _u32 mem_L = 0);

    DISKANN_DLLEXPORT void generate_node_nbrs_freq(
        const std::string& freq_save_path,
        const size_t query_num,
        const T *query, const size_t query_aligned_dim,
        const _u64 k_search, const _u64 l_search, _u64 *res_ids,
        float *res_dists, const _u64 beam_width, const _u32 io_limit,
        const bool use_reorder_data = false, QueryStats *stats = nullptr, const _u32 mem_L = 0);

    DISKANN_DLLEXPORT void page_search(
        const T *query, const _u64 k_search, const _u32 mem_L, const _u64 l_search, _u64 *res_ids,
        float *res_dists, const _u64 beam_width, const _u32 io_limit,
        const bool use_reorder_data = false, const float use_ratio = 1.0f, QueryStats *stats = nullptr);
    DISKANN_DLLEXPORT void page_search_sq(
        const T *query, const _u64 k_search, const _u32 mem_L, const _u64 l_search, _u64 *res_ids,
        float *res_dists, const _u64 beam_width, const _u32 io_limit,
        const bool use_reorder_data = false, const float use_ratio = 1.0f, QueryStats *stats = nullptr);

    DISKANN_DLLEXPORT _u32 range_search_iter_knn(const T *query1, const double range,
                                        const _u32          mem_L,
                                        const _u64          min_l_search,
                                        const _u64          max_l_search,
                                        std::vector<_u64> & indices,
                                        std::vector<float> &distances,
                                        const _u64          min_beam_width,
                                        const float         page_search_use_ratio = 1.0f,
                                        QueryStats *        stats = nullptr);

    DISKANN_DLLEXPORT _u32 custom_range_search(const T *query1,
                                        const double range,
                                        const _u32          mem_L,
                                        const _u64          knn_min_l_search,
                                        const _u64          max_l_search,
                                        std::vector<_u64> & indices,
                                        std::vector<float> &distances,
                                        const _u32          beam_width,
                                        const float         page_search_use_ratio,
                                        const _u32          kicked_size,
                                        const _u32          custom_round_num,
                                        QueryStats *        stats = nullptr);

    DISKANN_DLLEXPORT _u32 custom_range_search_iter_page_search(
                                     const T *query1, const double range,
                                     const _u32          mem_L,
                                     std::vector<unsigned> &upper_mem_tags,
                                     std::vector<float> &upper_mem_dis,
                                     const _u64          min_l_search,
                                     const _u64          max_l_search,
                                     std::vector<_u64> & indices,
                                     std::vector<float> &distances,
                                     const _u64          min_beam_width,
                                     const float         page_search_use_ratio,
                                     const _u32          kicked_size,
                                     QueryStats *        stats = nullptr);

    std::shared_ptr<AlignedFileReader> &reader;

   protected:
    DISKANN_DLLEXPORT void use_medoids_data_as_centroids();
    DISKANN_DLLEXPORT void setup_thread_data(_u64 nthreads);
    DISKANN_DLLEXPORT void destroy_thread_data();

   private:
    // index info
    // nhood of node `i` is in sector: [i / nnodes_per_sector]
    // offset in sector: [(i % nnodes_per_sector) * max_node_len]
    // nnbrs of node `i`: *(unsigned*) (buf)
    // nbrs of node `i`: ((unsigned*)buf) + 1
    _u64 max_node_len = 0, nnodes_per_sector = 0, max_degree = 0;

    // Data used for searching with re-order vectors
    _u64 ndims_reorder_vecs = 0, reorder_data_start_sector = 0,
         nvecs_per_sector = 0;

    diskann::Metric metric = diskann::Metric::L2;

    // used only for inner product search to re-scale the result value
    // (due to the pre-processing of base during index build)
    float max_base_norm = 0.0f;

    // data info
    _u64 num_points = 0;
    _u64 num_frozen_points = 0;
    _u64 frozen_location = 0;
    _u64 data_dim = 0;
    _u64 disk_data_dim = 0;  // will be different from data_dim only if we use
                             // PQ for disk data (very large dimensionality)
    _u64 aligned_dim = 0;
    _u64 disk_bytes_per_point = 0;

    std::string                        disk_index_file;
    std::vector<std::pair<_u32, _u32>> node_visit_counter;

    // PQ data
    // n_chunks = # of chunks ndims is split into
    // data: _u8 * n_chunks
    // chunk_size = chunk size of each dimension chunk
    // pq_tables = float* [[2^8 * [chunk_size]] * n_chunks]
    _u8 *             data = nullptr;
    _u64              n_chunks;
    FixedChunkPQTable pq_table;
    std::shared_ptr<const InMemoryPQData> in_memory_pq_;

    const FixedChunkPQTable &search_pq_table() const {
      return in_memory_pq_ ? in_memory_pq_->table : pq_table;
    }

    // distance comparator
    std::shared_ptr<Distance<T>>     dist_cmp;
    std::shared_ptr<Distance<float>> dist_cmp_float;

    // for very large datasets: we use PQ even for the disk resident index
    bool              use_disk_index_pq = false;
    _u64              disk_pq_n_chunks = 0;
    FixedChunkPQTable disk_pq_table;

    // medoid/start info

    // graph has one entry point by default,
    // we can optionally have multiple starting points
    uint32_t *medoids = nullptr;
    // defaults to 1
    size_t num_medoids;
    // by default, it is empty. If there are multiple
    // centroids, we pick the medoid corresponding to the
    // closest centroid as the starting point of search
    float *centroid_data = nullptr;

    // nhood_cache
    unsigned *                                    nhood_cache_buf = nullptr;
    tsl::robin_map<_u32, std::pair<_u32, _u32 *>> nhood_cache;

    // coord_cache
    T *                       coord_cache_buf = nullptr;
    tsl::robin_map<_u32, T *> coord_cache;

    // thread-specific scratch
    ConcurrentQueue<ThreadData<T>> thread_data;
    _u64                           max_nthreads;
    bool                           load_flag = false;
    bool                           count_visited_nodes = false;
    bool                           count_visited_nbrs = false;
    bool                           reorder_data_exists = false;
    _u64                           reoreder_data_offset = 0;

    // in-memory navigation graph
    std::unique_ptr<Index<T, uint32_t>> mem_index_;
    std::vector<unsigned> memid2diskid_;

    // page search
    bool use_page_search_ = true;
    bool partition_layout_ = false;
    bool identity_page_layout_ = false;
    bool page_pipeline_ = true;
    PageExtraPolicy page_extra_policy_ = PageExtraPolicy::None;
    FrontierPolicy frontier_policy_ = FrontierPolicy::Node;
    unsigned selective_extra_k_ = 0;
    std::vector<unsigned> id2page_;
    FlatPageLayout gp_layout_;

    uint64_t node_page(unsigned id) const {
      return id2page_.empty() ? id / nnodes_per_sector : id2page_.at(id);
    }
    uint64_t node_slot(unsigned id) const {
      if (id2page_.empty()) return id % nnodes_per_sector;
      const auto &page = gp_layout_.at(id2page_.at(id));
      auto found = std::find(page.begin(), page.end(), id);
      if (found == page.end()) throw std::runtime_error("node missing from partition page");
      return found - page.begin();
    }

    // The identity layout does not need a second full page-to-ID map.
    std::vector<unsigned> selective_page_members(uint64_t pid) const {
      if (!id2page_.empty()) {
        const auto page = gp_layout_.at(pid);
        return std::vector<unsigned>(page.begin(), page.end());
      }
      if (!nnodes_per_sector || pid > (num_points-1)/nnodes_per_sector)
        throw std::out_of_range("selective logical page outside graph");
      const uint64_t first = pid*nnodes_per_sector;
      const uint64_t count = std::min<uint64_t>(nnodes_per_sector,num_points-first);
      std::vector<unsigned> ids;
      ids.reserve(count);
      for (uint64_t slot=0; slot<count; ++slot) ids.push_back(static_cast<unsigned>(first+slot));
      return ids;
    }
    void validate_graph_degree(uint64_t nnbrs) const {
      if (disk_bytes_per_point > max_node_len || max_node_len-disk_bytes_per_point < 4 ||
          nnbrs > max_degree || nnbrs > MAX_GRAPH_DEGREE ||
          nnbrs > (max_node_len-disk_bytes_per_point-4)/4)
        throw std::runtime_error("invalid graph record degree");
    }
    bool timing_only_ = false;
    void account_graph_range(QueryStats *stats, unsigned id, GraphRole role, GraphField field,
                             uint64_t begin, uint64_t bytes, GraphPhase phase) const {
      if (!stats || !stats->graph_access.enabled || !bytes) return;
      if (id>=num_points || begin>max_node_len || bytes>max_node_len-begin)
        throw std::out_of_range("semantic read outside record");
      const uint64_t pid=node_page(id), slot=node_slot(id);
      stats->graph_access.record(stats->beam_id,pid,id,(pid+1)*SECTOR_LEN+slot*max_node_len+begin,
                                 bytes,role,field,phase);
    }

    bool use_sq_ = false;
    float* mins = nullptr;
    float* frac = nullptr;
    // tsl::robin_map<_u32, char*> page_cache_;
    // tsl::robin_map<_u32, char*> node_cache_;

    // count the visit frequency of the neighbors
    // the length of the vector is equal to the total number of vectors in the base
    // idx = node_id, the key represents the neighbor id, value is its count
    std::vector<std::unordered_map<_u32, _u32>> nbrs_freq_counter_;

    void init_node_visit_counter();

    void page_search_interim(
      const _u64 k_search, const _u32 mem_L, const _u64 l_search, _u64 *indices,
      float *distances, const _u64 beam_width, const _u32 io_limit,
      const bool use_reorder_data = false, const float use_ratio = 1.0f, QueryStats *stats = nullptr,
      PageSearchPersistData<T>* persist_data = nullptr);

#ifdef EXEC_ENV_OLS
    // Set to a larger value than the actual header to accommodate
    // any additions we make to the header. This is an outer limit
    // on how big the header can be.
    static const int HEADER_SIZE = SECTOR_LEN;
    char *           getHeaderBytes();
#endif
  };
}  // namespace diskann
