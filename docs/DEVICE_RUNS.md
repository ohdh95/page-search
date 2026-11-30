# IV-A device execution

Use [the native controller](IV-A_NATIVE_CONTROLLER.md) for the preserved Cylon+ V2
and FEMU SSD builds: it supports their real counter interfaces, retained sessions,
H0/H1/HW placement verification, physical-LUN probes and separate performance/trace
plans. Actual 32-query smoke tests passed for six CMM-H modes and both SSD modes;
see [the separate validation cohort](../artifacts/iv-a-native-smoke-20261130-a1/RESULT.md).
Full 10k performance measurements for the new modes have not been run.
Historical H0/H1/SSD performance remains in [result.md](../result.md).

The general hook-based tools below remain available for compatible cumulative-counter
firmware. They do not boot VMs. An optional, dated research-host smoke bootstrap is
documented separately in the native guide; it is not a general launcher.

## Boundary and environment

Use the same partitioned graph, query order/ground truth, L, W, use_ratio, NAND
geometry/latency, cache capacity/policy, main vCPU/host pCPU across modes. The plan's
primary configuration is T1, W1, R31, use_ratio1, K10, mem_L0, node cache0,
SQ/reorder OFF, Next-N OFF; W4 is a second cohort. Use the plan's 4 KiB NAND pages
and 4,915 MiB cache when reproducing that configuration. Record the actual settings.

Pin the helper vCPU to a different physical host CPU. `page_helper_cpu` only pins
the guest thread; the host mapping is an external validation responsibility.
Do not infer NUMA residency from a successful `numa_alloc_onnode`: inspect the
exact backing range printed as `CMMH_BACKING`. Preserve PFN/NUMA and VM configuration
evidence. The executable records `numa_residency_verified=false` deliberately.

The current emulation assumption is that a page-start demand load may admit a
whole NAND page to the device cache. This does not fill the whole page in CPU cache.
Later target/remaining accesses can miss again after eviction. E0 must establish
the relevant behavior before interpreting latency. No x86 prefetch instruction or
address-targeted CMM-H prefetch API is used by the new preparation path.

The research Cylon V2.0 helper-support baseline is
`42c976883d407c11bc2c7aef881d9739d1e1c85c`; it is distinct from upstream
`4c5e196c09676db18114f4d09509b290c7385978` and from later Next-N variants.
Record the actual device commit, patches, binary hash and launch arguments for
new measurements. This package does not attest that a running VM uses any of them.
The included QMP counter client requires `nand-read-stats`/`nand-read-reset`
properties with the `femu-nand-reads-v1` or `v2` schema; unsupported builds fail.
It counts model-issued NAND reads. A helper demand load is not a Next-N prefetch.

## E0

```bash
build/page_prepare_microbench CMMH_NODE DRAM_NODE MAIN_CPU HELPER_CPU results/e0 --gated
```

Use actual integer IDs. The program creates an 8 KiB temporary input, stages it
outside measurement, and runs three cases: main touch, helper touch+wait, ordinary
DRAM control. The probe reads a different 64 B line in the same 4 KiB page.
The DRAM node must be verified ordinary host DRAM, separate from the CMM-H range.
The microbench itself never resets device cache/EPT state or asserts NAND counts.

Each case has gates:

1. `E0_READY case=...`: verify backing/pinning, drain setup work, establish cold
   cache/EPT state with the validated device method, snapshot NAND/host CPU, send GO.
2. `E0_PREPARED case=...`: snapshot after the first touch; **do not reset cache**;
   send PROBE.
3. `E0_MEASURED case=...`: snapshot after main's different-line probe; send SAVE.

Use `scripts/run_gated.py` with the hook protocol below to capture these boundaries.
`analyze_e0.py --control-directory DIR --output FILE` reports each NAND delta and
whether first-touch=1/probe=0 (DRAM 0/0) was observed. A mismatch is evidence to
investigate device mapping/cache behavior, not a license to substitute touch count.
Same/different-LUN and conflicting-cache-set device tests need the actual PFN→LPN/PPA
mapping and remain separate hardware validation; application page IDs are not LPNs.

## Controller hooks

Run `run_gated.py` in the same environment as the executable (usually the guest),
and arrange the hooks to access the prepared host controller as appropriate.
Hooks are operator-supplied executable argv arrays. They may use existing host
control scripts; no shell strings or inferred sudo credentials are used here.
An example hooks JSON:

```json
{
  "ready": ["/path/to/verified-controller", "ready"],
  "prepared": ["/path/to/verified-controller", "e0-after-first-touch"],
  "measured": ["/path/to/verified-controller", "after-search"]
}
```

Environment passed to each hook: `IV_A_PID`, `IV_A_RUN_DIR`, `IV_A_GATE_DIR`,
`IV_A_GATE_LINE`, `IV_A_BACKEND`, `IV_A_EXPECTED_NEXT_N` and `IV_A_EXPECTED_DEVICE`
(JSON object). The stdout log already contains the backing
address/bytes and process PID. Hooks must preserve raw device/placement/host CPU
records and write one JSON object to stdout. On failure they must exit nonzero.
The ready JSON must contain:

```json
{
  "status": "ok",
  "next_n": 0,
  "next_n_verified": true,
  "page_bytes": 4096,
  "cpu_pinning_verified": true,
  "residency_verified": true,
  "nand_snapshot": {"schema": "femu-nand-reads-v2", "generation": 1},
  "evidence_files": ["absolute paths to actual configuration/placement/counter records"]
}
```

The snapshot above is abbreviated: provide **all** fields returned by the counter
client (`total`, categories, configuration, count point, unmapped programs, etc.).
`prepared`/`measured` need `status: ok` and a complete `nand_snapshot`; preserve host
vCPU/FTL CPU counters in the same evidence object or linked files. Verification
booleans must reflect checks, not constant assertions. The runner stops before GO
on missing/contradictory required verification and preserves failure status/logs.
Counter generations must remain equal between a ready snapshot and its later
snapshots. Reset cache/counters before the ready snapshot, never during a query
stream or between E0 first-touch and probe.

```bash
python3 scripts/run_gated.py --hooks device-hooks.json --backend cmmh \
  --output results/e0-control -- \
  build/page_prepare_microbench 1 0 0 1 results/e0 --gated
```

For compatible host firmware, `scripts/cylon-nand-counters.py snapshot --socket
SOCKET --vm-name NAME --execute` obtains a snapshot. `reset` affects counters only,
not cache/EPT; it requires the explicit `--quiescent --execute` flags. Use the
existing validated device-specific procedure to establish cache/EPT state.

## E2–E5

Edit `configs/iv-a.example.json` to actual paths/CPUs. The query file determines
query count; supply the 10,000-query input and matching ground truth for full runs.
Keep existing large input checksum/provenance records; do not scan the whole index
merely to create a publication manifest. The runner records binary hash, source
commit, commands, environment, hook evidence and failure/completion status.

```bash
# Prepare reviewable commands without starting a process:
python3 scripts/run_iv_a.py --config my-config.json --output results/plan
# A fresh directory is required for each run:
python3 scripts/run_iv_a.py --config my-config.json --output results/performance --execute
```

The matrix defaults to three repetitions, W1/W4, and alternates mode order between
repetitions. It never overwrites a cohort. Keep trace OFF for performance; use a
separate config/output with `trace_count` and `trace_first` for sampled detailed
traces. No per-query cache clear occurs. SSD uses O_DIRECT Linux AIO, optionally
an explicitly configured host FIFO cache; this is not the OS buffer cache.

At each `*_READY`, the runner executes ready verification and sends GO. At
`SEARCH_MEASURED`, it collects device/host counters before sending SAVE, so result
serialization and teardown are outside the external measurement window. Per-query
latency is search entry to exit, including scratch acquisition. Warmup/cache policy
must be identical and recorded by the hooks; the primary cold-start stream resets
once before its first query, not between queries.

Analyze each `result_path_L` with `scripts/analyze_iv_a.py`; pass `--compare` for
bit-exact Top-K/work/digest verification and before/after gate evidence for total
NAND reads. The analyzer rejects generation changes, unexpected Next-N (default zero), counter
rollback and first-touch programs. It reports unverified origin/re-fetch as null.
It does not align guest events to model service times. Record host NAND trace and
host CPU separately until clock offset/drift and origin mapping are validated.

## Gated sessions with a retained graph

`--iv_a_session_plan plan.tsv` keeps one immutable CMM-H backing allocation across cells.
Each line is `label page_mode W L query_count trace_first trace_count`. A session uses one
backend, graph and query file; each cell constructs fresh reader/search objects and reloads PQ/mapping.
Helpers are created only for helper modes: H1 for `helper-*`, HW for `parallel-*`.
Use a `--page_helper_cpus` pool large enough for every cell's H; all selected CPUs
are checked before staging, and pools are recreated only at cell boundaries.
The graph is staged once; the controller must attest identical backing generation/address/PFN samples,
restore normal timing, clear cache/EPT, and zero counters before **every** cell.
`SESSION_NEXT pass=...` waits for `LOAD` before initialization; the existing READY/GO and
SEARCH_MEASURED/SAVE gates delimit measurement; `SESSION_SAVED pass=...` confirms output.
Output stems are `<result_path>_<label>_<L>`. All cells must use explicit IV-A modes, T1,
an explicit identity or partition layout, both measurement gates, and zero long-term SSD host cache.
The normal per-invocation path remains available for independent equivalence checks.
This retention changes setup only; cache warmth is never carried across measured cells.

## Parallel-mode placement evidence and device requirements

Distinct guest vCPUs are insufficient: all W+1 selected vCPUs must map to separate
host **physical cores**, excluding SMT siblings. The ready hook must retain a fresh
QMP `query-cpus-fast` response from the owned VM and run the read-only verifier:

```bash
# In the guest, at READY, before GO:
python3 scripts/verify_page_cpu_map.py guest --pid SEARCH_PID \
  --mode parallel-prefetch --width 4 --main-cpu 0 --helper-cpus 1,2,3,4
# On the host, with the matching live QEMU process and fresh QMP response:
python3 scripts/verify_page_cpu_map.py host --pid QEMU_PID \
  --qmp-cpus query-cpus-fast.json --main-cpu 0 --helper-cpus 1,2,3,4 \
  --reserved-host-cpus FTL_CPU,POLLER_CPU
```

Replace placeholders with actual values. The verifier reads `/proc` affinities and
host package/core topology; it does not set affinity. It checks pool count/names,
thread ownership, single-CPU masks, distinct physical cores and optional reserved
FTL/poller cores. Embed the outputs as `page_guest_cpu_map` and `page_host_cpu_map`
in the ready JSON. `run_gated.py` requires both for parallel modes and checks the
search PID, mode, W/H and selected CPU IDs. Retain QMP peer ownership, VM identity,
source/config and PFN residency evidence in the controller. Do not populate proof
objects with constants. Generic `run_gated.py` runs next to the search process so
its PID matches guest evidence; an SSH wrapper requires a transport-aware adapter.

The new W4 config also supplies `expected_device`. Each ready hook must inspect the
actual device, return `device_configuration_verified: true`, and include a
`device_configuration` object matching each requested field (engine, page size,
cache capacity/ways/policy and NAND latency). Missing/mismatched proof stops before
GO. `next_n` remains independently checked in both ready evidence and counter data.
These gates validate hook evidence, not device registers directly.

The frozen H1 experiment controllers in historical artifacts are not H4 controllers.
Do not launch them unchanged for this plan. In particular, the measured Cylon+ V2
build uses its versioned counter/trace interface; the generic `femu-nand-reads-v*`
snapshot hooks require a device-specific adapter. Preserve native raw counters,
read-and-reset semantics and trace metadata; never silently substitute a different
firmware or claim the generic QMP properties exist. Record the actual Cylon+ source
revision and patches. The native `ispass-events-v2` NAND trace can be analyzed with
`scripts/analyze_nand_overlap.py` independently of the generic counter interface.
