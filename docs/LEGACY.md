# Page Search: SSD and direct CMM-H

Branch `page-search` in `ohdh95/cmm_h_ANNS`. This standalone project supports
Starling Page Search and Beam Search on the **same graph/PQ/partition layout**,
with a common Page Search pipeline switch and per-query measurements.

For the primary comparison use SSD Page Search with `--page_pipeline 1` and
CMM-H Page Search with `--page_pipeline 0`. The original partial-overlap CMM-H
implementation remains available with `1`, which is also the default for
backward compatibility. Experiment scripts always specify this option.

## Pipeline and readers

| Mode | Order after selecting the current beam |
|---|---|
| SSD page, pipeline 1 | submit → previous pages → cached nodes → collect → current seeds |
| SSD page, pipeline 0 | submit → collect → previous pages → cached nodes → current seeds |
| CMM-H page, pipeline 1 | start helpers + main load → previous pages → cached nodes → wait → current seeds |
| CMM-H page, pipeline 0 | start helpers + main load → wait → previous pages → cached nodes → current seeds |
| SSD/CMM-H beam | submit/prepare → wait → cached nodes → selected nodes |

Every nonempty beam is collected exactly once. Empty frontiers perform no wait.
Moving the completion wait does not change beam selection, candidate insertion,
visited filtering, sigma selection, cached-node order, or termination. In
particular, previous-page work is **not moved before the next beam selection**,
and the original terminal behavior (no extra drain of the last pages) is kept.
The common setting also applies to `page_search_sq()` and the internal
`page_search_interim()` implementation.

CMM-H W=4 uses **one main reader plus three helpers**. Helpers only load memory;
all distance/PQ calculations, neighbor expansion and queue updates stay on the
search thread. `--cmmh_beam_workers -1` selects W−1 automatically. An explicit
nonzero value must equal W−1; H=0 is a separate serial control. W4/H4 is rejected.
For T>1 the fixed W−1 helper pool is shared across query contexts.

Page Search prepares every cache line covering the valid records of each page
(`full_valid_span`), using a `volatile uint8_t` load per 64B line and `lfence`.
ON/OFF use identical addresses. There are no 4KiB page copies during CMM-H
queries. The search thread reads the original memory addresses; vector-only
scratch is used when SIMD alignment/padding or SQ decoding requires it.
Explicit node caches and initialization/staging may copy data into DRAM.

These preparation loads are not identical to a program using only ordinary
demand loads. Some touched neighbor data may not be used at sigma<1 or in the
last beam. SSD retains previous pages in buffers; CMM-H reaccesses their device
addresses and can miss again after eviction. Touch completion proves neither
device-cache residency nor a subsequent search-thread CPU cache hit.

## Layout and Beam Search

`--index_layout auto|partition|identity` separates data layout from search mode.
`auto` uses `${PREFIX}_partition.bin` if present. Page Search requires a
partition; Beam Search supports both layouts. Use `partition` explicitly for
same-layout comparisons. Original node/neighbor IDs remain unchanged.

The record address is `(id2page[id] + 1) * 4096 + slot * max_node_len`.
Slot lookup scans the small page member list; no additional node-to-slot array
is allocated. Retained mapping capacity is recorded in metadata. Partition
validation temporarily uses one bit per node and checks IDs, counts and maps.
Medoid fallback loading, explicit node caches and BFS caching use the same
mapping. SQ medoid fallback decodes its scalar-quantized coordinates.

Beam Search selects nodes, not unique pages. It preserves one request per
uncached selected node, including duplicate physical pages, and does not use
Page Search's `page_visited` restriction. SSD reads each selected node's page;
CMM-H directly prepares that node's record (`seed_record`) with the same
main+W−1 reader/barrier model. It does not route queries through buffered
`read()`. Page Search keeps its original distinct-page selection.

The historical “seed-node W4 / sigma1” experiment selected four nodes first,
then expanded all valid unexpanded nodes on their pages. Two seeds on the same
page consumed two W slots. That historical algorithm and H4 measurements are
not this branch's distinct-page Page Search or main+H3 reader model.

## Build and tests

Run from the repository root:

```bash
cmake -S page_search -B build/page_search -DCMAKE_BUILD_TYPE=Release
cmake --build build/page_search -j4
ctest --test-dir build/page_search --output-on-failure
```

Linux x86-64 dependencies: OpenMP, Boost program_options, Intel MKL, libaio,
tcmalloc, pthread and libnuma. ASan/UBSan reader checks:

```bash
cmake -S page_search -B build/page_search-asan -DCMAKE_BUILD_TYPE=Debug -DCMMH_READER_SANITIZERS=ON
cmake --build build/page_search-asan --target cmmh_reader_test -j4
ctest --test-dir build/page_search-asan -R cmmh_reader_contract --output-on-failure
```

`page_search_ssd_reference` retains the original CLI and original Page Search
and index/Beam Search source, separately compiled. The original source files
are pinned by SHA-256 in `source-provenance.json`. Its historical `CPU (s)`
column is not a valid whole-query CPU metric; use production CSV statistics.
See [validation](docs/VALIDATION.md) for coverage and recorded results.

## Run

Use original Starling PQ sidecars and `_partition.bin`, plus the matching graph
passed with `--disk_file_path`. The old CMM-H `_layout_map` format is not accepted
as a partition. This implementation does not rebuild or relabel a graph.

```bash
# SSD original pipeline (use the graph located on the comparison SSD).
./build/page_search/page_search \
  --storage_backend ssd --search_mode page --index_layout partition --page_pipeline 1 \
  --data_type uint8 --dist_fn l2 --index_path_prefix "$PREFIX" \
  --disk_file_path "$SSD_GRAPH" --query_file "$QUERIES" --gt_file "$GT" \
  --result_path results/ssd_page -T 1 -W 4 -K 10 -L 300 --use_ratio 1.0

# CMM-H read parallelism with an explicit barrier before computation.
./build/page_search/page_search \
  --storage_backend cmmh --search_mode page --index_layout partition --page_pipeline 0 \
  --cmmh_numa_node "$CMMH_NODE" --cmmh_beam_workers -1 \
  --search_first_cpu 0 --cmmh_beam_first_cpu 1 --measurement_wait_for_go \
  --data_type uint8 --dist_fn l2 --index_path_prefix "$PREFIX" \
  --disk_file_path "$CMMH_GRAPH" --query_file "$QUERIES" --gt_file "$GT" \
  --result_path results/cmmh_page -T 1 -W 4 -K 10 -L 300 --use_ratio 1.0
```

Create the output directory first. CPU0/helper CPUs1–3 are topology examples;
choose verified disjoint CPUs. Requested and observed affinities are recorded.
`--search_mode beam --page_pipeline 0` runs the matched Beam control on the same
partition. Beam has no page pipeline; explicitly requesting pipeline1 with
Beam is rejected. Beam+SQ and CMM-H reorder vectors remain unsupported and are
rejected. Page Search reorder-vector requests are also rejected rather than
silently ignored. Optional memory navigation uses the original `--mem_L` and
`--mem_index_path` options.

The graph is staged into `numa_alloc_onnode` memory before queries; inherited
staging threads are not query helpers. NUMA/PFN hooks and the requested node
are logged; allocation itself does not verify physical residency.
`--measurement_wait_for_go` works for both backends before every measured L.
The existing CMM-H-only `--cmmh_wait_for_go` is retained. An external controller
must verify placement, establish a consistent cache/EPT state and reset device
counters, record that evidence, then send `GO`. `--cmmh_allocation_bytes 0` uses
the graph file size. No host/VM settings are changed by the executable.

## Statistics and trace

For every L the executable writes existing ID/distance result files plus:

- `${RESULT_PREFIX}_${L}_queries.csv`: function-entry/exit wall latency, logical
  requests, beam count, graph exact comparisons, separate centroid comparisons,
  PQ lookup candidates (including initial seeds), seed/extra/cached expansions,
  submit/prepare, previous-page, cached-node, wait and seed phase wall times;
  search-thread CPU time and query-attributed active helper-task CPU time.
- `${RESULT_PREFIX}_${L}_metadata.json`: backend, mode, effective pipeline,
  W/H/T/L/K, sigma, paths, cache/navigation/SQ settings, mapping bytes, requested
  and observed CPU affinities, source revision, and counter/clock definitions.
- `${RESULT_PREFIX}_${L}_trace.csv` only with `--search_trace`: query/beam IDs,
  event, Linux thread ID, steady-clock timestamp, page and node IDs. Preparation
  start/end events distinguish main and helper threads. Other events cover
  submission, previous/cache phases, completion collection and seed expansion.

Legacy work counters retain their original definitions. Production `total_us`
is now the function-entry/exit latency and `cpu_us` is actual thread CPU time,
reported as **CPU (us)**. Phase wall time can include memory stalls; helper CPU
excludes idle/startup time. Kernel, emulator and staging CPU are not attributed
to these query counters. Trace collection has overhead and is OFF by default.
The always-on statistics also have cost; quantify it before performance claims.

```bash
python3 page_search/scripts/analyze_search_trace.py \
  --trace results/cmmh_page_300_trace.csv \
  --metadata results/cmmh_page_300_metadata.json \
  --output results/cmmh_page_300_overlap.json
```

The analyzer unions concurrent preparation intervals before intersecting them
with previous/cache computation. For SSD, submission-to-collection overlap is
an **upper bound** because the kernel completion timestamp is unknown. NAND
service overlap and NAND counts are not inferred from `n_ios` or preparation
latency. Device/FTL counters and synchronized device timestamps must be collected
externally; absent measurements are reported as null. Application OFF overlap
zero is not a claim that every internal hardware operation has zero overlap.

## A–F comparison procedure

`scripts/run_comparison.sh A|B|C|D|E|F [--dry-run]` prepares one T1 condition:
A SSD Beam; B SSD Page ON; C SSD Page OFF; D CMM-H Beam; E CMM-H Page OFF;
F CMM-H Page ON. It uses explicit pipeline/layout settings and main+W−1 readers,
waits for the external controller on both backends, and records the command,
binary hash and supplied input/device provenance. `INPUT_PROVENANCE` is an
existing JSON containing graph/PQ/partition/query checksums, matching input IDs,
VM/FTL/cache settings and placement evidence. Large inputs are not rehashed.
A unique result prefix is required for every condition/repetition.

Set `INDEX_PATH_PREFIX`, `QUERY_FILE`, `GT_FILE`, `RESULT_PATH`,
`INPUT_PROVENANCE`, `SEARCH_FIRST_CPU`, and `SSD_GRAPH` or
`CMMH_GRAPH/CMMH_NUMA_NODE/CMMH_BEAM_FIRST_CPU`. Optional settings include `BIN`,
`DATA_TYPE`, `SEARCH_L`, `BEAMWIDTH`, `K`, `PS_USE_RATIO`, and `SEARCH_TRACE`.
The simpler `run_page_search.sh` wrapper also accepts `PAGE_PIPELINE` and
`INDEX_LAYOUT`; explicitly set `PAGE_PIPELINE=0` for Beam.

Device counters, NUMA/PFN/cache validation and actual MARGO/BIGANN360M runs
remain an external experiment stage. No A–F device performance results have
been collected by this code change. Fixed-L equivalence is a correctness check;
Beam/Page performance comparisons need L tuning to matched recall. The helper
model uses multiple cores and does not establish what real single-core MLP or
out-of-order execution can hide.
