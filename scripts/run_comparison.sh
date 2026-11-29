#!/usr/bin/env bash
# One explicitly selected A-F condition. Device preparation/reset is external.
set -euo pipefail
condition="${1:?usage: run_comparison.sh A|B|C|D|E|F [--dry-run]}"
case "$condition" in
  A) backend=ssd; mode=beam; pipeline=0;;
  B) backend=ssd; mode=page; pipeline=1;;
  C) backend=ssd; mode=page; pipeline=0;;
  D) backend=cmmh; mode=beam; pipeline=0;;
  E) backend=cmmh; mode=page; pipeline=0;;
  F) backend=cmmh; mode=page; pipeline=1;;
  *) echo 'Condition must be A, B, C, D, E, or F' >&2; exit 2;;
esac
: "${INDEX_PATH_PREFIX:?set Starling graph/PQ/partition prefix}"
: "${QUERY_FILE:?set query file}"
: "${GT_FILE:?set ground truth}"
: "${RESULT_PATH:?set a unique result prefix for this condition/repetition}"
: "${INPUT_PROVENANCE:?set existing JSON with graph/PQ/partition/query checksums and device/VM/cache settings}"
: "${SEARCH_FIRST_CPU:?set the search CPU for T1}"
width="${BEAMWIDTH:-4}"
if [[ ! "$width" =~ ^[0-9]+$ ]] || (( width < 1 || width > 128 )); then echo "BEAMWIDTH must be in 1..128" >&2; exit 2; fi
if [[ "$backend" == ssd ]]; then
  : "${SSD_GRAPH:?set graph on the actual comparison SSD}"
  graph="$SSD_GRAPH"
  extra=()
else
  : "${CMMH_GRAPH:?set the identical graph to stage}"
  : "${CMMH_NUMA_NODE:?set verified CMM-H system-RAM NUMA node}"
  : "${CMMH_BEAM_FIRST_CPU:?set helper CPU start, disjoint from search CPU}"
  graph="$CMMH_GRAPH"
  extra=(--cmmh_numa_node "$CMMH_NUMA_NODE" --cmmh_beam_workers "$((width-1))" --cmmh_beam_first_cpu "$CMMH_BEAM_FIRST_CPU")
fi
read -r -a lists <<< "${SEARCH_L:-300}"
command=("${BIN:-./build/page_search/page_search}" --data_type "${DATA_TYPE:-uint8}" --dist_fn l2
  --storage_backend "$backend" --search_mode "$mode" --page_pipeline "$pipeline" --index_layout partition
  --index_path_prefix "$INDEX_PATH_PREFIX" --disk_file_path "$graph" --query_file "$QUERY_FILE" --gt_file "$GT_FILE"
  -T 1 -W "$width" -K "${K:-10}" -L "${lists[@]}" --use_ratio "${PS_USE_RATIO:-1.0}"
  --num_nodes_to_cache 0 --mem_L 0 --use_sq 0 --search_first_cpu "$SEARCH_FIRST_CPU"
  --measurement_wait_for_go --result_path "$RESULT_PATH" "${extra[@]}")
if [[ "${SEARCH_TRACE:-0}" == 1 ]]; then command+=(--search_trace); fi
if [[ "${2:-}" == --dry-run ]]; then printf '%q ' "${command[@]}"; printf '\n'; exit 0; fi
mkdir -p "$(dirname "$RESULT_PATH")"
python3 - "$INPUT_PROVENANCE" "${RESULT_PATH}_run.json" "$condition" "${command[@]}" <<'PY'
import hashlib,json,subprocess,sys
from pathlib import Path
provenance=Path(sys.argv[1]); output=Path(sys.argv[2]); command=sys.argv[4:]
if output.exists(): raise SystemExit('Result prefix already exists; use a new repetition prefix')
inputs=json.loads(provenance.read_text())
record={'condition':sys.argv[3],'command':command,'input_provenance':inputs,
        'binary_sha256':hashlib.sha256(Path(command[0]).read_bytes()).hexdigest(),
        'device_counters':None,'device_counter_collection':'external before/after each gated measurement',
        'input_hashes_recomputed':False}
try: record['checkout_commit']=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
except subprocess.CalledProcessError: record['checkout_commit']=None
output.write_text(json.dumps(record,indent=2)+'\n')
PY
# At each *_READY L=... prompt, the external controller verifies placement,
# resets/warms device+EPT caches and counters, records evidence, then sends GO.
"${command[@]}" 2>&1 | tee "${RESULT_PATH}_stdout.log"
