# Native IV-A results

Validated sessions: 2. Performance conditions: 0.

Statistics use three per-run means and sample SD. Trace/smoke latency is excluded. No absolute SSD-versus-CMM-H superiority claim.

| Backend | Mode | Mean ms ± SD | NAND reads/query | Recall@10 (%) | Prepare+wait ms | Remaining ms | Main CPU ms | Helper CPU ms |
|---|---|---:|---:|---:|---:|---:|---:|---:|

Detailed values: [aggregate with sample SD for all metrics](aggregated.csv), [comparisons](comparisons.csv), [equivalence](equivalence.csv), [logical work](work.csv), [guest overlap](overlap.csv), [NAND overlap](nand-concurrency.csv).
Guest remaining includes load stalls. NAND model time and guest time are not calibrated. Helper/main NAND origin and pure-compute overlap are unavailable.
LatePrepare and SyncLoad both have explicit preparation–remaining overlap OFF. CV >5% flags review; no repetitions are silently added or pooled.
