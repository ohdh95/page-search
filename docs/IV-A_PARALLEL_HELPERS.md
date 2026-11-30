# IV-A parallel page preparation

This is the earlier implementation-only record. The subsequent native-controller
extension and actual Cylon+/FEMU smoke are documented in
[IV-A_NATIVE_CONTROLLER.md](IV-A_NATIVE_CONTROLLER.md) and its linked validation cohort.

2026-11-30 implementation cohort. User-approved scope: implementation, host functional
validation and GitHub push. **No new Cylon+ / SSD experiment was run.** Historical H1
measurements in `result.md` and `artifacts/iv-a-20261129-a1` remain separate and unchanged.

## Execution policies

All modes use the same `src/page_search.cpp`. This change leaves that file byte-for-byte
unchanged. Frontier choice, remaining exact distances and neighbor expansion, current
target processing, candidate updates, termination and Top-K order remain Starling's.

| Mode | Persistent read helpers | Concurrent frontier reads | Reads overlap previous remaining |
|---|---:|---|---|
| `ssd-async` | 0 | Linux AIO, up to W requests | Yes |
| `sync-load` | 0 | No; main loads sequentially | No |
| `helper-prefetch` | 1 | No; one worker loads sequentially | Yes |
| `parallel-load` | W | One selected page per worker | No; wait before remaining |
| `parallel-prefetch` | W | One selected page per worker | Yes; wait after remaining |

The overlap columns describe the permitted software schedule, not a guarantee of
overlapping NAND services or a speedup. Cache hits, host scheduling, short remaining
work and same-LUN serialization may eliminate useful overlap. `ssd-sync`,
`helper-immediate-wait`, `late-load`, `late-prepare` and the old `legacy` modes remain.
The new W4 modes have **four helpers plus one search thread**; main does not participate
in frontier preparation. This differs from the historical main + W−1 legacy reader.

`PageAccessReader` owns a pool created before any query and reused across iterations
and queries. Each generation publishes at most W distinct page addresses. Worker i
handles page i; when a frontier has fewer pages, other workers remain idle. Single-helper
mode instead assigns the entire ordered vector to one worker. A helper performs one
out-of-line volatile **1-byte demand load at the 4 KiB page start**. It does no search
or distance computation. No graph page is copied into a host page buffer; computation
uses the original backing addresses. Header/medoid initialization copies and vector
alignment scratch are unchanged and are not page preparation buffers.

Publication and completion use a mutex, generation tickets and an active-worker count.
No shared mutex is held during a demand load. The last active worker completes the
generation; main waits for every active worker before using a target. Completion from
an earlier generation cannot satisfy the next wait. Metadata construction precedes
publication. Worker exceptions are propagated only after all active workers finish;
query cleanup drains outstanding work, and the pool can serve another query. Shutdown
joins all issued jobs, including partially created pools after startup errors.

This models multiple asynchronous advance reads using independent demand loads.
It does not implement a physical CMM-H SW Prefetch API. Cylon+'s concurrent-vCPU miss
handling must be enabled in the measured device build; same-LUN serialization is kept.
No Cylon firmware or VM configuration is changed by this repository.

## Selection, layouts and CPU placement

Example substitutions in the README command:

```bash
# W4: five distinct guest vCPUs, four persistent read helpers
--page_mode parallel-load -W 4 --search_first_cpu 0 --page_helper_cpus 1,2,3,4
--page_mode parallel-prefetch -W 4 --search_first_cpu 0 --page_helper_cpus 1,2,3,4
```

`--page_helper_cpu N` also works: parallel modes use N through N+W−1, single-helper
modes use N only. The list option is a CPU pool: the first H entries are selected,
so one retained session can transition H0→H1→HW and vary W. An insufficient pool,
duplicates, main/helper conflicts or unavailable selected CPUs fail before graph staging.
Without an explicit pool, the app chooses distinct originally allowed CPUs. Measurements
must use explicit CPU selections and validate the host mapping, since distinct guest
CPUs alone do not establish distinct physical cores. Helper names are `ps-read-0`,
`ps-read-1`, etc.; H1 retains `ps-prefetch`.

`--index_layout identity` derives node/page maps from the DiskANN record geometry,
including a partial final page; no `_partition.bin` is required. Starling BNF and MARGO
use `--index_layout partition` with their matching `_partition.bin` and graph. All four
CMM-H modes use the same search implementation for both formats. `auto` uses a sidecar
if present; use explicit `identity` to ignore a stale sidecar. This change does not
generate BNF/MARGO layouts. Identity mapping still allocates the flat forward/reverse
maps in host memory; `mapping_allocated_bytes` reports their capacity.

L, W (1..128), and `--use_ratio` (sigma) remain configurable. W helpers require W+1
available guest CPUs. Device Next-N is configured by the device controller independently
of `--page_mode`; the app never changes it. The runner's `next_n` and analyzer's
`--expected-next-n` attest the requested setting. IV-A uses zero. Selecting nonzero
Next-N does not add support to a device build that lacks it; the original V2 helper
baseline rejects legacy Next-N and needs a separately versioned integration.

## Measurement and interpretation

Query CSV retains preparation/submit, completion wait, previous remaining, target and
search latency timings. `helper_cpu_us` sums worker CPU clocks over query boundaries;
`helper_cpu_per_thread_us` is a semicolon-separated list in metadata affinity order.
Main CPU time is `search_thread_cpu_us`. These exclude host QEMU/FTL CPU, which the
controller must collect separately. Timing runs have tracing OFF.

In separate trace runs, each worker emits load start/end with page, thread ID, vCPU
and generation. Events are stored per worker and merged after completion; CSV file
order across workers is not a wall-clock ordering. The analyzer sorts timestamps.

```bash
python3 scripts/analyze_iv_a.py --stem results/parallel-prefetch_300 \
  --compare results/sync-load_300 --output results/parallel-summary.json
python3 scripts/analyze_nand_overlap.py --trace results/device-trace.csv \
  --expected-read-us 40 --expected-reads ACTUAL_COUNTER_DELTA \
  --require-overlap --output results/nand-overlap.json --intervals results/nand-services.csv
```

Use actual counter values in place of the placeholder. Application analysis reports
load interval union, simultaneous load count, and
`|union(load intervals) ∩ union(remaining intervals)| / |union(load intervals)|`.
The denominator-zero result is null. `parallel-load` must have zero load–remaining
overlap. Remaining wall time includes demand stalls; this is not pure compute overlap.

The NAND analyzer consumes native Cylon `ispass-events-v2` metadata and pairs
`nand_service_start` with `nand_completed` using request/fill, physical channel/LUN,
and model endpoints. It rejects dropped/incomplete traces, unmatched markers,
counter/count mismatches and overlapping services on the same LUN. The completion
marker's optional observer timestamp may be unknown; host observation delay does not
extend modeled service. Mean active NAND overlap is summed service duration divided
by the service union (idle time excluded); maximum concurrency and span-based mean
are also reported. `--require-overlap` fails unless maximum concurrency exceeds one.

Analyze NAND intervals in `QEMU_CLOCK_REALTIME` separately from guest load/remaining
intervals. No host/guest clock calibration or request-origin attribution is inferred.
The aggregate NAND trace includes all reads, not only frontier preparation. Keep
logical page requests, demand touches and actual model-issued NAND reads distinct.
Equal logical searches need not have equal NAND counts because scheduling can alter
cache eviction/re-fetch. Never use SSD/CMM-H absolute latency here to claim device superiority.

## Prepared W4 experiment, not executed

[`iv-a-parallel-w4.example.json`](../configs/iv-a-parallel-w4.example.json) generates
12 cells: BIGANN360M BNF, L300/W4/K10/sigma1/T1, 10,000 queries, four CMM-H modes ×3.
It specifies Next-N0, 4,915 MiB, 16-way FIFO, NAND40µs. Edit paths and CPU IDs, retain
input provenance, and supply validated external hooks before execution. Device
configuration is an attested requirement, not a setting applied by the runner.

```bash
# Dry run only; writes a manifest, starts no search or VM.
python3 scripts/run_iv_a.py --config configs/iv-a-parallel-w4.example.json \
  --output results/parallel-w4-plan
```

Hooks must verify actual Cylon+ commit/patches/binary/launch options, cold-start cache/EPT,
backing PFN residency and physical CPU placement before GO; see [DEVICE_RUNS.md](DEVICE_RUNS.md).
Use a separate output cohort, preserving all three repetitions and any failures.
Collect sampled guest and native NAND traces in separate executions; do not substitute
trace-enabled latency for the primary measurement. Compare sync-load↔helper-prefetch,
sync-load↔parallel-load, helper-prefetch↔parallel-prefetch, and parallel-load↔parallel-prefetch.

Host tests establish bit-exact results, logical processing/work counts, partial-frontier
reuse, independent workers, wait placement and recovery. Actual NAND concurrency,
load–remaining overlap on Cylon+, and the full 10k ×12 latency comparison remain
**unmeasured** for these two new modes. See [VALIDATION.md](VALIDATION.md).
