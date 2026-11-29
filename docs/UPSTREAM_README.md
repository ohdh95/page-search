# Starling Page Search

This is a small standalone project extracted from `../final/starling`.
It builds one executable, `page_search`. The default mode runs Starling's
page-search path; `--search_mode beam` can be used for a baseline beam-search
run against an ordinary DiskANN disk index.

## Build

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j"$(nproc)"
```

## Modes

`page_search` has two runtime modes:

- `--search_mode page`: Starling page search. Requires
  `${INDEX_PATH_PREFIX}_partition.bin` and a graph-partitioned/relayout disk
  index passed with `--disk_file_path`.
- `--search_mode beam`: baseline beam search. Uses `cached_beam_search` against
  the disk index passed with `--disk_file_path`; the partition file is not
  required.

Both modes use the usual PQ sidecar files under `--index_path_prefix`, such as
`${INDEX_PATH_PREFIX}_pq_pivots.bin` and
`${INDEX_PATH_PREFIX}_pq_compressed.bin`.

## Run: Page Search

Page search needs a graph-partitioned disk index:

- `${INDEX_PATH_PREFIX}_partition.bin`
- the page-search disk index passed with `--disk_file_path`
- the usual Starling PQ/index sidecar files for `--index_path_prefix`

Example:

```bash
./build/page_search \
  --search_mode page \
  --data_type float \
  --dist_fn l2 \
  --index_path_prefix runs/example/index_prefix \
  --disk_file_path runs/example/index_prefix_disk.index \
  --query_file data/query.bin \
  --gt_file null \
  -K 10 \
  -L 100 \
  -W 4 \
  -T 16 \
  --num_nodes_to_cache 0 \
  --result_path results/page_search
```

## Run: Beam Search

Beam search can use an ordinary DiskANN disk index:

```bash
./build/page_search \
  --search_mode beam \
  --data_type float \
  --dist_fn l2 \
  --index_path_prefix runs/example/index_prefix \
  --disk_file_path runs/example/index_prefix_disk.index \
  --query_file data/query.bin \
  --gt_file null \
  -K 10 \
  -L 100 \
  -W 4 \
  -T 16 \
  --num_nodes_to_cache 0 \
  --result_path results/beam_search
```

You can also use `scripts/run_page_search.sh` with environment variables.
