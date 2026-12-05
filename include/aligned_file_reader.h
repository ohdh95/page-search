// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT license.

#pragma once

#define MAX_IO_DEPTH 128

#include <vector>
#include <atomic>

#ifndef _WINDOWS
#include <fcntl.h>
#include <libaio.h>
#include <unistd.h>
typedef io_context_t IOContext;
#else
#include <Windows.h>
#include <minwinbase.h>

#ifndef USE_BING_INFRA
struct IOContext {
  HANDLE                  fhandle = NULL;
  HANDLE                  iocp = NULL;
  std::vector<OVERLAPPED> reqs;
};
#else
#include "IDiskPriorityIO.h"
#include <atomic>
// TODO: Caller code is very callous about copying IOContext objects
// all over the place. MUST verify that it won't cause leaks/logical
// errors.
// Because of such callous copying, we have to use ptr->atomic instead
// of atomic, as atomic is not copyable.
struct IOContext {
  enum Status { READ_WAIT = 0, READ_SUCCESS, READ_FAILED, PROCESS_COMPLETE };

  std::shared_ptr<ANNIndex::IDiskPriorityIO>               m_pDiskIO = nullptr;
  std::shared_ptr<std::vector<ANNIndex::AsyncReadRequest>> m_pRequests;
  std::shared_ptr<std::vector<Status>>                     m_pRequestsStatus;

  IOContext()
      : m_pRequestsStatus(new std::vector<Status>()),
        m_pRequests(new std::vector<ANNIndex::AsyncReadRequest>()) {
    (*m_pRequestsStatus).reserve(MAX_IO_DEPTH);
    (*m_pRequests).reserve(MAX_IO_DEPTH);
  }
};
#endif

#endif

#include <malloc.h>
#include <cstdio>
#include <mutex>
#include <thread>
#include "tsl/robin_map.h"
#include "utils.h"
#include "percentile_stats.h"

// NOTE :: all 3 fields must be 512-aligned
struct AlignedRead {
  uint64_t offset;  // where to read from
  uint64_t len;     // how much to read
  void*    buf;     // where to read into

  AlignedRead() : offset(0), len(0), buf(nullptr) {
  }

  AlignedRead(uint64_t offset, uint64_t len, void* buf)
      : offset(offset), len(len), buf(buf) {
    assert(IS_512_ALIGNED(offset));
    assert(IS_512_ALIGNED(len));
    assert(IS_512_ALIGNED(buf));
    // assert(malloc_usable_size(buf) >= len);
  }
};

// A page is a search/layout grouping, not a block-I/O request. `bytes` covers
// its valid records; a direct memory backend touches their cache lines.
struct MemoryPage {
  uint64_t offset;
  uint64_t bytes;
  uint64_t begin = 0; // Optional record offset within the page (Beam Search).
  int64_t target_id = -1, slot = -1; // Trace metadata; helpers never inspect graph nodes.
};

class AlignedFileReader {
 protected:
  tsl::robin_map<std::thread::id, IOContext> ctx_map;
  std::mutex                                 ctx_mut;

 public:
  // returns the thread-specific context
  // returns (io_context_t)(-1) if thread is not registered
  virtual IOContext& get_ctx() = 0;

  virtual ~AlignedFileReader(){};

  // register thread-id for a context
  virtual void register_thread() = 0;
  // de-register thread-id for a context
  virtual void deregister_thread() = 0;
  virtual void deregister_all_threads() = 0;

  // Open & close ops
  // Blocking calls
  virtual void open(const std::string& fname) = 0;
  virtual void close() = 0;

  // process batch of aligned requests in parallel
  // NOTE :: blocking call
  virtual void read(std::vector<AlignedRead>& read_reqs, IOContext& ctx,
                    bool async = false) = 0;
  virtual int submit_reqs(std::vector<AlignedRead>& read_reqs, IOContext& ctx) = 0;
  virtual void get_events(IOContext &ctx, int n_ops) = 0;

  virtual bool supports_direct_loads() const { return false; }
  virtual bool prepares_unique_frontier_pages() const { return false; }
  virtual bool needs_sector_scratch() const { return true; }
  virtual void drain_pending(IOContext &) noexcept {}
  virtual void set_query_stats(IOContext &, diskann::QueryStats *) {}
  virtual const char *memory_address(uint64_t, uint64_t) const {
    throw std::logic_error("reader does not expose direct memory");
  }
  virtual int prepare_beam(const std::vector<MemoryPage> &, IOContext &) {
    throw std::logic_error("reader does not support memory beam preparation");
  }
  virtual void wait_beam(IOContext &, int) {
    throw std::logic_error("reader does not support memory beam completion");
  }
};
