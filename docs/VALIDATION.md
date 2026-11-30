# Validation — native controller and device smoke, 2026-11-30

The new `build-native` passed all 12 CTest cases (ten regression cases plus two
native-controller/probe cases). Subsequent controller-only fixes passed focused
tests, including both SSD affinity CLI modes and exclusion of trace latency from
three-run statistics. The search loop/readers and historical measured builds are unchanged.

Actual BIGANN360M BNF, W4/L300/K10/sigma1/T1 smoke passed: six CMM-H modes and two
SSD modes, 32 queries each. All result IDs/distances, logical work/digests, sampled
processing order and Recall@10 (99.6875%) agree, including across backends.
CMM-H retained backing/address/generation/PFN samples match across H0/H1/H4.
Parallel NAND peak concurrency is 4; the physically selected same-LUN probe is 1.
All VMs were cleanly closed. No full 10k × three-repeat performance rerun was made.

See [raw/processed evidence and limitations](../artifacts/iv-a-native-smoke-20261130-a1/RESULT.md)
and [execution procedure](IV-A_NATIVE_CONTROLLER.md). Earlier validation records follow.

## Historical parallel-helper implementation — 2026-11-30

Scope: host-RAM implementation tests only; no new VM/device performance experiment.
The existing measured binary, raw data and `result.md` were preserved.

| Check | Result |
|---|---|
| Release build and CTest | **10/10 PASS** |
| IV-A vs pinned Starling processing sequence, exact results and work | **27,216 comparisons PASS** |
| Existing Beam/SQ/SSD/CMM-H regression | **49,644 comparisons PASS** |
| W1/W4 forced pending-load test, single and parallel helpers | PASS; all search computation on main |
| Four simultaneous helper callbacks, partial-frontier reuse, pool shutdown | PASS |
| Worker error drains peers and allows next query/generation | PASS |
| Per-helper CPU accounting and CLI affinity metadata | PASS |
| Native identity layout without partition sidecar | PASS; equivalent to identity partition map |
| Retained backing, H0/H1/HW transitions, W1/W4 | PASS |
| Reader ASan/UBSan with leak detection | PASS |
| Native NAND parser, same-LUN exclusion, gate CPU proof and Next-N independence | PASS |
| Real Cylon+ new-mode NAND overlap and 12 ×10k measurements | **NOT RUN** |

The 27,216 comparisons cover nine modes (including SSD controls), W1/2/4/8,
L10/25, sigma0/0.3/1, finite and unlimited I/O limits, seven queries and six
fixtures (uint8 BIGANN128 and float DEEP96 × identity/permuted/singleton-tail).
Assertions include full frontier/remaining/target/Top-K order, distance bits,
logical page requests and exact/PQ work. CLI additionally checks Recall@10.
The public common search loop `src/page_search.cpp` is unchanged from `d240f94`.

Evidence is in [parallel validation](parallel-validation-20261130.json),
[CTest log](parallel-ctest-20261130.txt) and
[tested source hashes](parallel-source-sha256-20261130.json). Raw fixtures and
logs are recreated under `build-parallel`, separate from the original measured build.
See [parallel implementation guide](IV-A_PARALLEL_HELPERS.md) for policies and limits.

## Historical initial implementation — 2026-11-29

**Initial implementation record below; actual-device E0, real-index equivalence and repeated performance results are now in [result.md](../result.md). The measured build passed CTest 10/10, including AIO short-read validation and retained-backing equivalence. Optional LUN/cache-conflict tests, origin attribution and host/guest clock calibration remain unperformed.**

| Check | Result |
|---|---|
| Release build, GCC 11.4.0 | PASS |
| CTest | **8/8 PASS** |
| New IV-A original SSD vs seven access/control modes | **10,584 comparisons PASS** |
| Existing page/beam/SQ/SSD/CMM-H regression suite | **49,644 comparisons PASS** |
| Reader ASan + UBSan, leak detection | PASS |
| Pending helper load overlaps real remaining computation, W1/W4 | PASS |
| Immediate wait controls: computations while pending | 0 |
| Helper exception followed by another query on the same index | PASS |
| Independent brute-force fixture ground truth / Recall output | PASS |
| One page-start load per selected page; no backing mutation | PASS |
| Query scratch: no CMM-H sector/last-page allocation | PASS |
| Release disassembly | `movzbl (%rdi),%eax` present |
| E0 executable host-RAM smoke, main/helper/DRAM cases | PASS, **NAND not measured** |
| Controller/analysis unit tests and 36-cell matrix dry run | PASS |
| Actual device E0 / full 10k performance / LUN-cache conflict validation | **NOT RUN** |

The 10,584 comparisons cover W1/W4, L10/L25, use_ratio0/0.3/1, finite I/O limits
and unlimited search, seven queries per fixture, two data types and three layouts
per type. R31 records match BIGANN128 (256 B, 16/page) and DEEP96 (512 B, 8/page).
Fixtures include exact ties, repeated/shared neighbors, partial last pages and a
singleton last page. K=10 is checked with unlimited search, K=1 with finite limits.

The build creates an observation-only copy of the pinned original search source.
`make_reference_observer.py` adds event/digest calls without changing search choices.
The original files remain byte-for-byte frozen; a separate unchanged reference test
also checks result bits, request batches and legacy work counts. New comparisons
check the complete frontier/remaining exact/remaining expansion/target/Top-K sequence,
not only recall or the digest. The digest is only a compact check for larger runs.

Forced-delay results (test controller, not a device latency measurement):

| W | pipeline | submitted / collected batches | distance computations while helper load pending |
|---:|---|---:|---:|
| 1 | ON | 133 / 133 | 793 |
| 1 | immediate wait | 133 / 133 | 0 |
| 4 | ON | 48 / 48 | 751 |
| 4 | immediate wait | 48 / 48 | 0 |

The test controller releases blocked helper loads only at the main completion wait.
The actual common search loop is observed through build-only callbacks. All search
computation is asserted to execute on the main thread. This proves the software
schedule can overlap; it does not predict actual device speedup.

Evidence: [CTest](ctest.txt), [machine-readable summary](validation-summary.json),
[source hashes](validation-source-sha256.json), [optimized demand load](demand-load-disassembly.txt),
[upstream/import provenance](import-provenance.json). Test raw fixtures/logs are
recreated under `build/equivalence-results` and `build/iv-a-validation` and are not
committed. The validation hash list identifies the exact tested code independently
of build-directory paths or Git metadata embedded in the executable.

No VM was booted or reconfigured, no sudo was used, and no previous experiment
results were replaced. Device configuration, PFN mapping, same/different-LUN behavior,
cache-set conflicts, helper/main NAND origin and host/guest clock calibration remain
external measurements. See [DEVICE_RUNS.md](DEVICE_RUNS.md) for executable gates,
NAND counter collection and explicit limits on interpretation.
