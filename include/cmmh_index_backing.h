// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT license.

#pragma once

#include <cstddef>
#include <cstdint>
#include <iosfwd>
#include <string>

namespace diskann
{

// Owns the anonymous system-ram allocation used as the CMM-H backing store.
// The allocation is intentionally independent from PQFlashIndex so one set of
// virtual pages (and therefore one set of PFNs) can be reused for every layout
// cell in a single process.
class CmmhIndexBacking
{
  public:
    CmmhIndexBacking(int numa_node, uint64_t allocation_bytes);
    ~CmmhIndexBacking();

    CmmhIndexBacking(const CmmhIndexBacking &) = delete;
    CmmhIndexBacking &operator=(const CmmhIndexBacking &) = delete;
    CmmhIndexBacking(CmmhIndexBacking &&) = delete;
    CmmhIndexBacking &operator=(CmmhIndexBacking &&) = delete;

    // Copy a regular file into the existing allocation with exactly eight
    // workers and static 64 MiB positional-read chunks. Short reads, file
    // replacement/change during staging, capacity overflow, and receiving
    // fewer than eight OpenMP workers are fatal.
    void stage_file(const std::string &path);

    // Fail closed unless path is exactly the file most recently staged and
    // its current dev/inode/size/mtime identity still equals the post-stage
    // fstat snapshot (including active_bytes()). This is the only hand-off
    // accepted by PQFlashIndex; PQFlashIndex must never initiate staging.
    void require_staged_file(const std::string &path) const;

    char *data() noexcept;
    const char *data() const noexcept;
    uint64_t allocation_bytes() const noexcept;
    uint64_t active_bytes() const noexcept;
    uint64_t generation() const noexcept;
    int numa_node() const noexcept;
    const std::string &staged_path() const noexcept;

    // Machine-readable hooks for the controller. The controller can inspect
    // /proc/<pid>/numa_maps and /proc/<pid>/pagemap over this exact range while
    // the process is stopped at its READY/GO gate.
    void emit_verification_hooks(std::ostream &output, const std::string &cell_name) const;

  private:
    int numa_node_ = -1;
    uint64_t allocation_bytes_ = 0;
    uint64_t active_bytes_ = 0;
    uint64_t generation_ = 0;
    char *data_ = nullptr;
    std::string staged_path_;
    uint64_t staged_device_ = 0;
    uint64_t staged_inode_ = 0;
    int64_t staged_mtime_sec_ = 0;
    int64_t staged_mtime_nsec_ = 0;
    bool staged_identity_valid_ = false;
};

} // namespace diskann
