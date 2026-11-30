# IV-A native device controller

This extension keeps the search loop and page reader unchanged. It connects the
existing H0/H1/HW application to the **preserved Cylon+ V2 and FEMU SSD binaries**.
The user authorized implementation, host regression checks, short actual-device
smoke tests, publication and a Slack completion notice. Full 10,000-query performance
runs are prepared as plans and are **not part of this execution**.

## Native counter semantics

`scripts/iv_a_native/counters.py` has distinct backends:

| Backend | Real interface | Measurement |
|---|---|---|
| Cylon+ V2 | Existing `C.window_stats(..., 'v2', ..., quiesced=True)` / guest `cxl read-labels` | Reads and resets a drained window; use its final value directly |
| FEMU SSD | QMP `page-femu` JSON, schema `page-femu-nand/v1` | Explicit reset at READY, nondestructive read at MEASURED |
| Generic cumulative firmware | Existing `run_gated.py` / `nand_delta()` | Separate original path; never used to reinterpret native windows |

Before GO, discard setup counters, establish a cold CMM-H cache/EPT using `C.clear`,
and verify zero counters and zero resident cache pages. For SSD, reset counters
without changing its graph or mapping; it has no data cache. At MEASURED, stop the
native trace and read the measurement window. There is no counter or cache reset
inside the query stream. Do not subtract two Cylon window values, invent cumulative
counters, or invent a generation. Raw native text/JSON and normalized output are
separate. Unknown helper/main/refetch attribution is null.

The count point was checked in the preserved device sources:

- Cylon V2 `CylonFEMU/hw/femu/bbssd/ftl.c`, mapped read path near line 1557:
  `cxl_mapped_nand_reads` counts model-issued mapped NAND reads. Device Next-N has
  its own counter. `hw/femu/cxlssd/cxlssd.c` near lines 496/513 atomically exchanges
  those counters with zero when the stats window is read.
- FEMU `CylonFEMU/hw/femu/bbssd/ftl.c` near line 654 increments `pf.demand` at the
  NAND read model path. `page-femu` near lines 1666–1746 exposes those counters,
  live timing/geometry, trace state and explicit reset. NVMe request count is not
  used as NAND count.

CMM-H's exposed total is mapped demand plus device-prefetch model reads. Native
trace/count reconciliation detects additional unmatched reads. This is not a CXL
miss-rate metric. IV-A requires Next-N0, mapped data, no FTL bypass and drained
windows; unsupported/missing fields fail. SSD read windows reject GC, writes,
unmapped reads, prefetch and dropped trace records.

## Research host dependency boundary

`iv_a_native/host.py` attaches to a **prepared** runtime. It verifies the QMP peer,
PID lifetime, executable/argv, owner, boot identity, pinned threads and VM name;
compares the actual device binary hash with supplied build/source provenance;
and checks the native device geometry. It does not substitute generic counter
properties or change a firmware build to obtain a different API.

The native controls are the existing research-server scripts under
`/home/ohdh95/graduate_work/scripts`. Their dependency closure is recorded in
[`iv-a-native-host-dependencies.json`](../configs/iv-a-native-host-dependencies.json)
and checked before importing. These files, the kernel's CXL control support and
SSH credentials/known-hosts file are external runtime dependencies. They are not
silently fetched, recreated or replaced by this repository. A changed dependency
requires review and a new manifest. The package itself imports no research-host
modules during dry run.

The opt-in `scripts/research_host/boot_smoke_vm.py` is a **host-specific bootstrap**
for the dated smoke cohort. It derives a new overlay/VM from the previous validated
launch, keeps existing device binaries and raw results, and deploys `build-native`.
It also checks the external dependency hashes in
[`iv-a-smoke-bootstrap-dependencies.json`](../configs/iv-a-smoke-bootstrap-dependencies.json).
It uses the existing `iv-a-page-search` tmux pane for the exact privileged CMM-H
pinning operation. Memlock/access preparation must already be valid for this boot.
It never renews sudo, changes host kernel/sudo policy, or enables a privileged
background service. SSD formats only the freshly created VM's explicitly attested
FEMU namespace, then stages and verifies the BNF graph. Previous namespaces/images
and source data are not formatted. This bootstrap is not a general VM launcher.

Required external inputs:

- Prepared kernel `6.4.6-cylon-dualslot-fix`, /dev/kvm and scoped /dev/mem access,
  existing 96 GiB reserved CMM-H range, 96 GiB memlock, and sufficient node0 RAM.
- The two preserved device binaries/build provenance; Cylon+ V2 base
  `4f6fbc42e829e19ee18e87f686f6b2e36171a321` plus its recorded patches.
- Recorded VM launch, pinning and source/patch/binary manifests; isolated OS overlay,
  guest kernel 6.4.6, validated read-only 9p input staging and SSH host identity.
- BIGANN360M BNF graph, matching partition and PQ32 data, uint8/128 queries and GT,
  and existing input provenance. No full graph/OS-image hash scan is performed.
- Python3, the original build dependencies, and Matplotlib for PDF reports.

## Retained-session execution

Use separate configs and VMs for SSD and CMM-H:

```bash
# Planning only: creates no VM and starts no workload.
python3 scripts/run_native_iv_a.py --config configs/iv-a-cmmh-w4.example.json \
  --phase performance --output results/cmmh-plan
python3 scripts/run_native_iv_a.py --config configs/iv-a-ssd-w4.example.json \
  --phase performance --output results/ssd-plan
```

Defaults generate 15 CMM-H and 6 SSD cells: each of five/two modes × three
repetitions, W4/L300/K10/sigma1/T1, 10,000 queries. Mode order reverses on even
repetitions. Add `helper-immediate-wait` to the CMM-H modes for 24 total cells;
`late-load` is optional. Set actual paths, binary hashes, runtime, device/input
provenance and CPU pools in a copied config. `--execute` is explicit:

```bash
python3 scripts/run_native_iv_a.py --config prepared-cmmh.json \
  --phase smoke --output results/cmmh-smoke --execute
python3 scripts/run_native_iv_a.py --config prepared-ssd.json \
  --phase smoke --output results/ssd-smoke --execute
```

The native controller handles and validates this order per cell:

1. `SESSION_NEXT pass=label`: check the label; enable setup timing if applicable;
   reply LOAD. The first CMM-H cell stages the graph once.
2. READY: restore normal NAND timing; verify live/configured device settings,
   actual search/helper affinities, host physical cores, FTL/poller separation,
   NUMA residency and sampled PFNs; establish cold state and a zero counter window.
3. Optional short native trace start, host CPU snapshot, then GO.
4. `SEARCH_MEASURED`: validate L/query count; collect host CPU, stop trace, capture
   native window. Then SAVE.
5. `SESSION_SAVED pass=label`: fetch output; verify metadata, bit-exact IDs/distances,
   Recall/work/digest and sampled logical processing sequence; preserve summary.

For a retained CMM-H session, address, allocation generation, NUMA node and PFN
samples must match every cell. Sampling is explicitly not a complete PFN walk.
Other allocations must reside on ordinary DRAM; SSD's graph FD must be O_DIRECT
and extra host FIFO cache must be zero. The same CPU pool supplies H0/H1/HW;
H=W is selected from its first W entries. Search/helper affinity is set by the
application. The controller parks auxiliary staging/library threads on spare guest
CPUs, then uses `verify_page_cpu_map.py` and fresh QMP `query-cpus-fast` results to
verify actual guest→host placement, including SMT physical-core identity and FTL/
poller exclusion. W2/W8 require correspondingly sized configured pools.

The controller requires a fresh host and guest output directory. Timeouts, unexpected
gates, labels, early exits, mismatched outputs or file failures record a failed cell.
A failure terminates only the exact owned search executable and preserves its VM
for diagnosis. It never silently resumes at a different backing or overwrites a
cohort. Retry into a new session directory. Full-stream native traces are prohibited
by the short smoke plan (≤64 queries); performance and sampled guest traces use no
native ring. Code snapshots, hashes, commands, raw gates/counters and host CPU
boundaries are retained with each executed session.

## Physical LUN microprobe

`page_parallel_probe` reuses the production persistent `PageAccessReader` pool.
It stages a bounded candidate region, maps it with serial page-start demand loads,
then runs W simultaneous helper touches for two sets of selected pages. Selection
joins **actual guest PFNs→device LPNs** with the native NAND trace's physical
channel/LUN. Logical file-page modulo is never used to infer a LUN.

```bash
python3 scripts/run_native_lun_probe.py --config prepared-probe.json \
  --output results/lun-probe --execute
```

`prepared-probe.json` uses the CMM-H config fields plus `guest_probe_binary`, its
verified `probe_binary_sha256`, `probe_pages` (default512), and a fresh `guest_output`.
The script checks mapping stability after each cold reset. Independent-LUN reads
must target W different observed physical LUNs; same-LUN reads must share one. Each
must issue exactly W cold NAND reads and use W distinct helpers. Same-LUN service
concurrency must be1. If independent reads show no NAND overlap, the status is
`NEEDS_INVESTIGATION`; no speedup or overlap is fabricated. Host-RAM tests validate
this protocol but cannot establish NAND mapping/concurrency.

## Trace and postprocessing

```bash
# Full query order/warming retained; guest events sampled separately.
python3 scripts/run_native_iv_a.py --config prepared-cmmh.json \
  --phase guest-trace --output results/cmmh-trace --execute
python3 scripts/report_native_iv_a.py \
  --input results/cmmh-performance results/ssd-performance results/cmmh-trace \
  --output results/processed
```

Guest trace plans record 16 queries at offsets0/4992/9984 while running the full
10,000-query sequence. Native traces instead cover a separate short32-query smoke
stream and are reconciled with counters for that **same** stream. NAND service
and guest load–remaining intervals remain different clock domains. Remaining wall
time includes memory stalls; there is no pure-compute or helper/main NAND origin
attribution. SSD's missing guest demand-load intervals mean N/A, not zero I/O overlap.

Reports write aggregate/comparison/equivalence/overlap/NAND CSVs, provenance, PDF
figures and `result.md`. Primary statistics are the mean and **sample SD of three
run-level query means**, never30,000 independent query samples. Trace and smoke
latency are excluded. A second performance session for the same backend is rejected
rather than silently pooled. CV>5% flags review; no extra runs are automatically
added. The paired normalized graph uses per-repetition test/baseline ratios; the
comparison table uses `(mean_baseline - mean_test)/mean_baseline*100` as specified.
Phase stacks contain only search-thread wall time and its residual; helper CPU/load
intervals are not added to the wall-time stack.

Compare SSD-Sync→Async, LatePrepare→SyncLoad, SyncLoad→HelperPrefetch,
ParallelLoad→ParallelPrefetch and optional H1 immediate-wait→prefetch; also report
serial/parallel preparation effects. LatePrepare and SyncLoad are both explicit
preparation–remaining overlap OFF. Report CPU resource differences when H changes.
No absolute SSD-versus-CMM-H device superiority or interface-only causality is claimed.
