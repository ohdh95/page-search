# Native controller and actual device smoke results

**Implementation and short actual-device verification passed.** No new 10,000-query
× three-repeat performance experiment was run. Run `iv-a-native-smoke-20261130-a1`.
[Conditions and reproduction](README.md) · [validation JSON](validation.json).

## Search smoke

Each mode executes 32 queries with W4/L300/K10/sigma1/T1 on BIGANN360M BNF.
All eight modes have **bit-exact Top-K IDs/distances, equal logical requests,
exact/PQ work, processing-order digests and Recall@10 =99.6875%**. Full logical
event sequences also agree for sampled queries0–15, including across backends.
NAND counts are measured model-issued reads; they are not forced equal across modes
or backends. CMM-H retained address/generation and sampled PFNs match across six modes.

| Backend / mode | H | NAND reads /32 queries | NAND mean active services | NAND peak | Guest load–remaining fraction |
|---|---:|---:|---:|---:|---:|
| CMM-H late-prepare | 0 | 7713 | 1.000000 | 1 | 0 |
| CMM-H sync-load | 0 | 7713 | 1.000000 | 1 | 0 |
| CMM-H helper-prefetch | 1 | 7713 | 1.000000 | 1 | 0.592029 |
| CMM-H parallel-load | 4 | 7713 | 3.175776 | 4 | 0 |
| CMM-H parallel-prefetch | 4 | 7713 | 3.239645 | 4 | 0.993474 |
| CMM-H helper-immediate-wait | 1 | 7713 | 1.000000 | 1 | 0 |
| SSD ssd-sync | 0 | 7891 | 3.329504 | 4 | N/A |
| SSD ssd-async | 0 | 7891 | 3.385688 | 4 | N/A |

NAND values cover the complete32-query trace. Guest fractions cover only queries0–15:
union(load intervals) intersect remaining, divided by union(load intervals). They
include memory stalls, not just CPU calculation. SSD has no corresponding demand-load
intervals in this analyzer; N/A does **not** mean zero SSD I/O–computation overlap.
The clocks are uncalibrated, so no NAND–guest interval intersection is claimed.

Every CMM-H sampled run has1056 frontiers, including39 partial frontiers. The trace
confirms one preparation touch per selected page, with one active helper per page
in parallel modes and no extra touches from unused helpers. Target use follows
completion. Actual guest→QMP host TID→physical-core mapping and FTL/poller exclusion
passed, as did CMM-H NUMA/PFN and SSD O_DIRECT/cache-off verification.

[Equivalence CSV](processed/equivalence.csv) · [Logical work CSV](processed/work.csv) ·
[Guest overlap CSV](processed/overlap.csv) · [NAND concurrency CSV](processed/nand-concurrency.csv) ·
[Separate-domain PDF](processed/figures/separate-overlap-domains.pdf).

## Physical LUN probe

The production persistent H4 PageAccessReader pool was used. The serial mapping
pass issued512 NAND reads. Actual guest PFN→device LPN→native physical channel/LUN
evidence selected each set; no logical-page modulo inference was used.

| Cold set | Native NAND reads | Mean active services | Peak |
|---|---:|---:|---:|
| Four distinct physical LUNs | 4 | 2.222191 | 4 |
| Four pages on one physical LUN | 4 | 1.000000 | 1 |

Both sets used four distinct helper TIDs and exactly four load calls. Mappings
remained stable across cold resets. Same-LUN service intervals never overlap.
[Physical selection](lun-probe-a1/physical-selection.json),
[independent analysis](lun-probe-a1/independent/nand-concurrency.json),
[same-LUN analysis](lun-probe-a1/same/nand-concurrency.json).
The historical same-page E0 premise is reused from the unchanged device binary;
this task does not claim a newly repeated E0 run.

## Verification, recovery and limits

All12 host CTest cases passed: ten existing regressions, including27,216 IV-A and
49,644 legacy equivalence comparisons, plus native-controller and probe tests.
The final native unit suite has8 cases. Both SSD CLI modes and trace-exclusion
aggregation have explicit regressions; affected controller tests were rerun after fixes.
No search loop/reader algorithm or device binary was changed.

Two setup failures were retained and corrected: CMM-H pinning script path
initialization (same-VM scoped retry) and an omitted SSD mode in the read-only
affinity CLI (fresh SSD session `a2` on the same VM). Both failed before GO.
Failure/recovery notices were sent to Slack. CMM-H and SSD VMs are now closed.

These are single short **trace-enabled validation observations**, not full10k
performance estimates or three-repeat averages. The processed primary aggregate
and comparison CSVs intentionally contain no measured performance rows. The report
generator prepares those statistics/PDFs for future trace-OFF three-repeat cohorts.
No absolute SSD-versus-CMM-H speed advantage, pure-compute overlap, exact NAND
origin/refetch attribution, full-index PFN walk or beam-level NAND origin is claimed.
The bounded LUN probe does walk all its candidate PFNs. Full warm middle/late guest
trace runs, cache-conflict probes and optional clock/origin instrumentation remain
outside this implementation-and-smoke execution.
