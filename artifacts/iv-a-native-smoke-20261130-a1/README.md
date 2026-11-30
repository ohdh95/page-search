# Native IV-A controller: reproduction

Run ID: `iv-a-native-smoke-20261130-a1`, 2026-11-30. This cohort validates the native
controller and existing page search policies on actual Cylon+ V2 / FEMU SSD VMs.
It is separate from the historical H1 performance cohort and the earlier H=W
implementation-only validation. [Results and limitations](RESULT.md).

## Conditions and inputs

BIGANN360M Starling BNF, uint8/128, R31, 256 B records, PQ32; L300/W4/K10/sigma1,
one search thread. The first 32 queries of the existing 10k input are executed in
each of eight cells. Guest events sample queries 0–15; native NAND trace covers
all 32 queries. Each cell starts cold; no reset occurs within its query stream.

CMM-H: 96 GiB, guest DRAM 96 GiB, 4915 MiB 16-way FIFO device cache, 4 KiB NAND,
40 µs reads, 8 channels × 8 LUNs, Next-N0. Main vCPU0 and helpers vCPU1–4 map to
distinct host physical cores 2–6. FTL/pollers occupy separate physical cores.
SSD: preserved FEMU NVMe, O_DIRECT/Linux AIO, device data cache absent, host FIFO0,
same NAND latency/geometry. CPU/NUMA evidence is collected at every READY gate.

Device source/patch/binary provenance and exact launch/commands/configs are preserved
in each session and `environment/`. Both backends use the same search binary,
SHA256 `644190fae83fb1882e9163cae53e9ffb6428228e3a64fea2d6879f53ae02189b`.
Application sources are identified by [source hashes](source-sha256.json).
Parent Git commit is the previous implementation; these uncommitted controller
changes are identified by per-session source snapshots/hashes. The CMM-H snapshot
note explicitly records reconstruction of its loaded runner before the first GO;
later publication validators were also applied to preserved raw outputs.

## Reproduction

See [native controller instructions](../../docs/IV-A_NATIVE_CONTROLLER.md) for
the native counter semantics, required research-server dependencies and VM setup.
Build in a fresh directory; historical measured builds must remain intact:

```bash
cmake -S . -B build-native -DCMAKE_BUILD_TYPE=Release
cmake --build build-native -j4
ctest --test-dir build-native --output-on-failure
python3 scripts/run_native_iv_a.py --config prepared-cmmh.json --phase smoke --output results/new-cmmh-smoke --execute
python3 scripts/run_native_lun_probe.py --config prepared-probe.json --output results/new-lun-probe --execute
python3 scripts/run_native_iv_a.py --config prepared-ssd.json --phase smoke --output results/new-ssd-smoke --execute
python3 scripts/report_native_iv_a.py --input results/new-cmmh-smoke results/new-ssd-smoke --output results/new-report
```

The prepared JSON files require the current VM runtime, verified binary hashes,
input provenance and fresh host/guest output paths. Published configs retain the
original paths as execution evidence, not paths for reusing a completed runtime.
CMM-H runs six modes including `helper-immediate-wait`; SSD runs sync/async in a
separate VM. The LUN probe first maps 512 candidate pages, then uses actual PFNs
and native physical-LUN traces to choose independent and same-LUN sets.

Future full-performance plans are in `plans/`: five CMM-H modes ×3 plus two SSD
modes ×3 =21 cells, or24 with H1 immediate-wait. Guest trace plans run all10k queries
and sample offsets0/4992/9984. These plans were not executed as full performance.

## Evidence

- [Machine-readable validation](validation.json), [processed CSV/PDF report](processed/result.md).
- `cmmh-session-a1/` and `ssd-session-a2/`: native raw counter JSON/text, zero/cold
  records, actual placement/PFN/CPU evidence, metadata, query rows and Top-K binaries.
- `lun-probe-a1/`: physical selection, counters, placement and compressed complete
  probe traces. `gzip -dc file.csv.gz` reconstructs a probe CSV.
- `host-validation/`: original regression10/10, new cases2/2 and focused final checks.
- `failures/`: setup pin-script initialization error and SSD CLI-mode-list omission;
  both corrected before measuring the affected session. Original failed logs remain.
- Complete search traces and controller snapshots remain at
  `/home/ohdh95/graduate_work/results/raw/IV-A-PageSearch/iv-a-native-smoke-20261130-a1`.
  Per-session `raw-files-sha256.json` identifies them; no large index/OS hash scan was
  performed. Search traces are not duplicated here. Download/use the raw directory
  for full trace reanalysis; this compact publication is not a full raw archive.
  Published search summaries omit the large per-round overlap array and identify
  that omission explicitly; aggregate values are unchanged. Original complete
  summaries remain with the raw traces and are covered by the raw-file hashes.

Both VMs were cleanly closed. Existing device builds, graph inputs, historical
`result.md` and `artifacts/iv-a-20261129-a1` were preserved. Slack delivery evidence
is retained in the local raw cohort.
