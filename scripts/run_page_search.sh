#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD_DIR="${BUILD_DIR:-${ROOT_DIR}/build}"
BUILD_TYPE="${BUILD_TYPE:-Release}"
JOBS="${JOBS:-4}"

: "${DATA_TYPE:?set DATA_TYPE, e.g. float, uint8, or int8}"
: "${DIST_FN:?set DIST_FN, e.g. l2, mips, or cosine}"
: "${INDEX_PATH_PREFIX:?set INDEX_PATH_PREFIX}"
: "${DISK_FILE_PATH:?set DISK_FILE_PATH}"
: "${QUERY_FILE:?set QUERY_FILE}"
: "${RESULT_PATH:?set RESULT_PATH}"
: "${K:?set K}"

GT_FILE="${GT_FILE:-null}"
SEARCH_L="${SEARCH_L:-100}"
BEAMWIDTH="${BEAMWIDTH:-4}"
THREADS="${THREADS:-1}"
CACHE="${CACHE:-0}"
MEM_L="${MEM_L:-0}"
MEM_INDEX_PATH="${MEM_INDEX_PATH:-}"
PS_USE_RATIO="${PS_USE_RATIO:-1.0}"
SEARCH_IO_LIMIT="${SEARCH_IO_LIMIT:-4294967295}"
USE_SQ="${USE_SQ:-0}"
SEARCH_MODE="${SEARCH_MODE:-page}"
PAGE_PIPELINE="${PAGE_PIPELINE:-1}"
INDEX_LAYOUT="${INDEX_LAYOUT:-auto}"
STORAGE_BACKEND="${STORAGE_BACKEND:-cmmh}"
BACKEND_ARGS=(--storage_backend "${STORAGE_BACKEND}")
if [[ "${STORAGE_BACKEND}" == "cmmh" ]]; then
  : "${CMMH_NUMA_NODE:?set CMMH_NUMA_NODE to the verified CMM-H system-RAM node}"
  BACKEND_ARGS+=(--cmmh_numa_node "${CMMH_NUMA_NODE}"
    --cmmh_beam_workers "${CMMH_BEAM_WORKERS:--1}"
    --cmmh_beam_first_cpu "${CMMH_BEAM_FIRST_CPU:--1}"
    --cmmh_allocation_bytes "${CMMH_ALLOCATION_BYTES:-0}")
  if [[ "${CMMH_WAIT_FOR_GO:-0}" == "1" ]]; then BACKEND_ARGS+=(--cmmh_wait_for_go); fi
fi

if [[ "${SEARCH_MODE}" == "page" && ! -f "${INDEX_PATH_PREFIX}_partition.bin" ]]; then
  echo "Partition file not found: ${INDEX_PATH_PREFIX}_partition.bin" >&2
  echo "Run Starling graph partition/relayout first, then run this page-search project." >&2
  exit 1
fi

cmake -S "${ROOT_DIR}" -B "${BUILD_DIR}" -DCMAKE_BUILD_TYPE="${BUILD_TYPE}"
cmake --build "${BUILD_DIR}" -j"${JOBS}"

mkdir -p "$(dirname "${RESULT_PATH}")"
read -r -a SEARCH_L_VALUES <<< "${SEARCH_L}"

"${BUILD_DIR}/page_search" \
  "${BACKEND_ARGS[@]}" \
  --search_mode "${SEARCH_MODE}" \
  --page_pipeline "${PAGE_PIPELINE}" \
  --index_layout "${INDEX_LAYOUT}" \
  --search_first_cpu "${SEARCH_FIRST_CPU:--1}" \
  --data_type "${DATA_TYPE}" \
  --dist_fn "${DIST_FN}" \
  --index_path_prefix "${INDEX_PATH_PREFIX}" \
  --disk_file_path "${DISK_FILE_PATH}" \
  --query_file "${QUERY_FILE}" \
  --gt_file "${GT_FILE}" \
  -K "${K}" \
  -L "${SEARCH_L_VALUES[@]}" \
  -W "${BEAMWIDTH}" \
  -T "${THREADS}" \
  --num_nodes_to_cache "${CACHE}" \
  --search_io_limit "${SEARCH_IO_LIMIT}" \
  --mem_L "${MEM_L}" \
  --mem_index_path "${MEM_INDEX_PATH}" \
  --use_ratio "${PS_USE_RATIO}" \
  --use_sq "${USE_SQ}" \
  --result_path "${RESULT_PATH}"
