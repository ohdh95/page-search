// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT license.

#include "cmmh_index_backing.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <iostream>
#include <stdexcept>

#ifndef _WINDOWS

#include <numa.h>
#include <omp.h>

#include <cerrno>
#include <cstring>
#include <fcntl.h>
#include <iomanip>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

namespace diskann
{
namespace
{

std::string errno_message(const std::string &operation, const std::string &path = std::string())
{
    std::ostringstream message;
    message << "CmmhIndexBacking: " << operation;
    if (!path.empty())
    {
        message << " " << path;
    }
    message << ": " << std::strerror(errno);
    return message.str();
}

bool same_file_identity(const struct stat &left, const struct stat &right)
{
    return left.st_dev == right.st_dev && left.st_ino == right.st_ino && left.st_size == right.st_size &&
           left.st_mtim.tv_sec == right.st_mtim.tv_sec && left.st_mtim.tv_nsec == right.st_mtim.tv_nsec;
}

class ScopedFd
{
  public:
    explicit ScopedFd(int fd) : fd_(fd)
    {
    }
    ~ScopedFd()
    {
        if (fd_ >= 0)
        {
            ::close(fd_);
        }
    }
    int get() const noexcept
    {
        return fd_;
    }

  private:
    int fd_;
};

} // namespace

CmmhIndexBacking::CmmhIndexBacking(int numa_node, uint64_t allocation_bytes)
    : numa_node_(numa_node), allocation_bytes_(allocation_bytes)
{
    if (numa_available() < 0)
    {
        throw std::runtime_error("CmmhIndexBacking: NUMA is unavailable");
    }
    if (numa_node < 0 || numa_node > numa_max_node() ||
        numa_bitmask_isbitset(numa_all_nodes_ptr, static_cast<unsigned int>(numa_node)) == 0)
    {
        std::ostringstream message;
        message << "CmmhIndexBacking: requested NUMA node " << numa_node << " is not an online node";
        throw std::invalid_argument(message.str());
    }
    if (allocation_bytes == 0 || allocation_bytes > static_cast<uint64_t>(std::numeric_limits<size_t>::max()))
    {
        throw std::invalid_argument("CmmhIndexBacking: allocation_bytes must fit a positive size_t");
    }

    data_ = static_cast<char *>(numa_alloc_onnode(static_cast<size_t>(allocation_bytes), numa_node));
    if (data_ == nullptr)
    {
        std::ostringstream message;
        message << "CmmhIndexBacking: NUMA allocation of " << allocation_bytes << " bytes on node " << numa_node
                << " failed";
        throw std::runtime_error(message.str());
    }
}

CmmhIndexBacking::~CmmhIndexBacking()
{
    if (data_ != nullptr)
    {
        numa_free(data_, static_cast<size_t>(allocation_bytes_));
    }
}

void CmmhIndexBacking::stage_file(const std::string &path)
{
    const int raw_fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
    if (raw_fd < 0)
    {
        throw std::runtime_error(errno_message("unable to open", path));
    }
    ScopedFd fd(raw_fd);

    struct stat before
    {
    };
    if (::fstat(fd.get(), &before) != 0)
    {
        throw std::runtime_error(errno_message("fstat failed for", path));
    }
    if (!S_ISREG(before.st_mode))
    {
        throw std::invalid_argument("CmmhIndexBacking: staged index is not a regular file: " + path);
    }
    if (before.st_size <= 0)
    {
        throw std::invalid_argument("CmmhIndexBacking: staged index is empty: " + path);
    }
    const uint64_t file_bytes = static_cast<uint64_t>(before.st_size);
    if (file_bytes > allocation_bytes_)
    {
        std::ostringstream message;
        message << "CmmhIndexBacking: index has " << file_bytes << " bytes but the persistent allocation has only "
                << allocation_bytes_ << " bytes";
        throw std::length_error(message.str());
    }

    constexpr int STAGING_THREADS = 8;
    constexpr size_t STAGING_CHUNK_BYTES = 64ULL * 1024ULL * 1024ULL;
    const int64_t staging_chunks = static_cast<int64_t>(1 + (file_bytes - 1) / STAGING_CHUNK_BYTES);
    std::atomic<int> staging_error{0};
    int actual_staging_threads = 0;

    std::cout << "CMMH_STAGE_BEGIN bytes=" << file_bytes << " requested_threads=" << STAGING_THREADS
              << " chunk_bytes=" << STAGING_CHUNK_BYTES << " numa_node=" << numa_node_ << std::endl;
    const auto staging_start = std::chrono::steady_clock::now();
#pragma omp parallel num_threads(STAGING_THREADS)
    {
#pragma omp single
        actual_staging_threads = omp_get_num_threads();

#pragma omp for schedule(static)
        for (int64_t chunk_index = 0; chunk_index < staging_chunks; ++chunk_index)
        {
            if (staging_error.load(std::memory_order_relaxed) != 0)
            {
                continue;
            }

            const uint64_t offset = static_cast<uint64_t>(chunk_index) * STAGING_CHUNK_BYTES;
            const size_t chunk_bytes =
                static_cast<size_t>(std::min<uint64_t>(STAGING_CHUNK_BYTES, file_bytes - offset));
            size_t completed = 0;
            while (completed < chunk_bytes)
            {
                const ssize_t got = ::pread(fd.get(), data_ + offset + completed, chunk_bytes - completed,
                                            static_cast<off_t>(offset + completed));
                if (got < 0 && errno == EINTR)
                {
                    continue;
                }
                if (got <= 0)
                {
                    int expected = 0;
                    staging_error.compare_exchange_strong(expected, got < 0 ? errno : EIO,
                                                          std::memory_order_relaxed);
                    break;
                }
                completed += static_cast<size_t>(got);
            }
        }
    }
    const auto staging_end = std::chrono::steady_clock::now();

    const int staging_errno = staging_error.load(std::memory_order_relaxed);
    if (staging_errno != 0)
    {
        std::ostringstream message;
        message << "CmmhIndexBacking: failed to stage " << path << ", errno=" << staging_errno << " ("
                << std::strerror(staging_errno) << ")";
        throw std::runtime_error(message.str());
    }
    if (actual_staging_threads != STAGING_THREADS)
    {
        std::ostringstream message;
        message << "CmmhIndexBacking: staging required " << STAGING_THREADS << " threads but received "
                << actual_staging_threads;
        throw std::runtime_error(message.str());
    }

    struct stat after
    {
    };
    if (::fstat(fd.get(), &after) != 0)
    {
        throw std::runtime_error(errno_message("post-read fstat failed for", path));
    }
    if (!same_file_identity(before, after))
    {
        throw std::runtime_error("CmmhIndexBacking: staged index changed while it was being copied: " + path);
    }

    const double staging_seconds = std::chrono::duration<double>(staging_end - staging_start).count();
    const double staging_gib = static_cast<double>(file_bytes) / (1024.0 * 1024.0 * 1024.0);
    std::cout << "CMMH_STAGE_RESULT status=ok bytes=" << file_bytes << " requested_threads=" << STAGING_THREADS
              << " actual_threads=" << actual_staging_threads << " chunk_bytes=" << STAGING_CHUNK_BYTES
              << " elapsed_seconds=" << staging_seconds << " gib_per_second=" << staging_gib / staging_seconds
              << std::endl;

    active_bytes_ = file_bytes;
    staged_path_ = path;
    staged_device_ = static_cast<uint64_t>(after.st_dev);
    staged_inode_ = static_cast<uint64_t>(after.st_ino);
    staged_mtime_sec_ = static_cast<int64_t>(after.st_mtim.tv_sec);
    staged_mtime_nsec_ = static_cast<int64_t>(after.st_mtim.tv_nsec);
    staged_identity_valid_ = true;
    ++generation_;
}

void CmmhIndexBacking::require_staged_file(const std::string &path) const
{
    if (generation_ == 0 || active_bytes_ == 0 || staged_path_.empty() || !staged_identity_valid_)
        throw std::logic_error("CmmhIndexBacking: PQFlashIndex requested an unstaged backing");
    if (path != staged_path_)
        throw std::logic_error("CmmhIndexBacking: PQFlashIndex path does not match the app-staged path: " + path);

    struct stat status
    {
    };
    if (::stat(path.c_str(), &status) != 0)
        throw std::runtime_error(errno_message("unable to stat staged path", path));
    if (!S_ISREG(status.st_mode) || status.st_size <= 0 || static_cast<uint64_t>(status.st_size) != active_bytes_ ||
        static_cast<uint64_t>(status.st_dev) != staged_device_ ||
        static_cast<uint64_t>(status.st_ino) != staged_inode_ ||
        static_cast<int64_t>(status.st_mtim.tv_sec) != staged_mtime_sec_ ||
        static_cast<int64_t>(status.st_mtim.tv_nsec) != staged_mtime_nsec_)
        throw std::logic_error("CmmhIndexBacking: app-staged path/byte validation failed: " + path);
}

char *CmmhIndexBacking::data() noexcept
{
    return data_;
}

const char *CmmhIndexBacking::data() const noexcept
{
    return data_;
}

uint64_t CmmhIndexBacking::allocation_bytes() const noexcept
{
    return allocation_bytes_;
}

uint64_t CmmhIndexBacking::active_bytes() const noexcept
{
    return active_bytes_;
}

uint64_t CmmhIndexBacking::generation() const noexcept
{
    return generation_;
}

int CmmhIndexBacking::numa_node() const noexcept
{
    return numa_node_;
}

const std::string &CmmhIndexBacking::staged_path() const noexcept
{
    return staged_path_;
}

void CmmhIndexBacking::emit_verification_hooks(std::ostream &output, const std::string &cell_name) const
{
    if (active_bytes_ == 0 || staged_path_.empty())
    {
        throw std::logic_error("CmmhIndexBacking: cannot emit hooks before staging an index");
    }
    const auto address = reinterpret_cast<uintptr_t>(data_);
    output << "CMMH_BACKING"
           << " cell=" << cell_name << " pid=" << static_cast<long long>(::getpid()) << " numa_node=" << numa_node_
           << " address=0x" << std::hex << address << std::dec << " allocation_bytes=" << allocation_bytes_
           << " active_bytes=" << active_bytes_ << " generation=" << generation_
           << " staged_path=" << std::quoted(staged_path_) << '\n';
    output << "CMMH_NUMA_RESIDENCY_HOOK"
           << " cell=" << cell_name << " numa_maps=/proc/" << static_cast<long long>(::getpid())
           << "/numa_maps address=0x" << std::hex << address << std::dec << " bytes=" << active_bytes_
           << " expected_node=" << numa_node_ << '\n';
    output << "CMMH_PFN_DIGEST_HOOK"
           << " cell=" << cell_name << " pagemap=/proc/" << static_cast<long long>(::getpid()) << "/pagemap address=0x"
           << std::hex << address << std::dec << " bytes=" << active_bytes_
           << " page_size=" << static_cast<long long>(::sysconf(_SC_PAGESIZE)) << '\n';
}

} // namespace diskann

#else

namespace diskann
{
CmmhIndexBacking::CmmhIndexBacking(int, uint64_t)
{
    throw std::runtime_error("CmmhIndexBacking is supported only on Linux");
}
CmmhIndexBacking::~CmmhIndexBacking() = default;
void CmmhIndexBacking::stage_file(const std::string &)
{
    throw std::runtime_error("CmmhIndexBacking is supported only on Linux");
}
void CmmhIndexBacking::require_staged_file(const std::string &) const
{
    throw std::runtime_error("CmmhIndexBacking is supported only on Linux");
}
char *CmmhIndexBacking::data() noexcept
{
    return nullptr;
}
const char *CmmhIndexBacking::data() const noexcept
{
    return nullptr;
}
uint64_t CmmhIndexBacking::allocation_bytes() const noexcept
{
    return 0;
}
uint64_t CmmhIndexBacking::active_bytes() const noexcept
{
    return 0;
}
uint64_t CmmhIndexBacking::generation() const noexcept
{
    return 0;
}
int CmmhIndexBacking::numa_node() const noexcept
{
    return -1;
}
const std::string &CmmhIndexBacking::staged_path() const noexcept
{
    return staged_path_;
}
void CmmhIndexBacking::emit_verification_hooks(std::ostream &, const std::string &) const
{
    throw std::runtime_error("CmmhIndexBacking is supported only on Linux");
}
} // namespace diskann

#endif
