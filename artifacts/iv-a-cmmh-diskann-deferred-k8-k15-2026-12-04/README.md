# CMM-H DiskANN Deferred k=8, 15 · W=4, L=300

BIGANN360M의 DiskANN 기본 레이아웃에서 Deferred k=8과 k=15를 조건당 10,000쿼리씩 측정했다. 두 조건은 검증된 `db594fa` 바이너리와 같은 그래프 backing을 사용했다. 각 조건 시작 전 CMM-H 캐시·EPT와 NAND 카운터를 초기화했다.

| 검색 방식 | Recall@10 (%) | NAND 읽기/쿼리 | Graph Payload (KiB/쿼리) | 후보 삽입/쿼리 | 후보 확장/쿼리 | 측정 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Beam | 97.086 | 296.0516 | 81.80622 | — | — | 기존 |
| Original σ=0.3 | 97.105 | 296.0341 | 851.65395 | — | — | 기존 |
| Original σ=1 | 97.115 | 296.0190 | 1297.69080 | — | — | 기존 |
| Deferred k=1 | 97.085 | 296.3337 | 81.84807 | 18.1805 | 2.5578 | 기존 |
| Deferred k=8 | 97.079 | 296.5532 | 81.93945 | 82.5454 | 3.4645 | 신규 |
| Deferred k=15 | 97.079 | 296.5532 | 81.93945 | 113.6872 | 3.4645 | 신규 |

k=8에서 k=15로 늘렸을 때 후보 삽입은 쿼리당 82.5454개에서 113.6872개로 바뀌었다. 실제 확장 수는 각각 3.4645개와 3.4645개였다. 확장률은 4.20%와 3.05%였다.

두 스모크에서 후보 삽입과 후속 확장의 순서 및 원본 레코드 접근을 검증했다. 신규 본 측정과 기존 SSD의 동일 k 조건에서 Top-K ID와 거리, 쿼리별 검색 작업량, semantic graph counters가 일치했다.

Graph Payload는 쿼리별 고유 64바이트 graph cacheline에 기반한 추정량이다. NAND 읽기는 Cylon의 실제 발행 카운터이며, 지연은 graph accounting을 켠 진단값이다. 기존 CMM-H Beam을 동일 바이너리로 재측정했을 때의 NAND 차이와 PQ 재사용 빌드의 비교를 provenance에 기록했다.

- [신규 두 조건](results.csv) · [통합 CMM-H 여섯 조건](iv-a-diskann-w4-l300-combined.csv) · [SSD 참고](ssd-reference.csv)
- [Graph Payload](figures/graph-payload.pdf) · [NAND](figures/nand-reads.pdf) · [Recall](figures/recall.pdf) · [후보 확장](figures/deferred-candidates.pdf)
- [절감률과 변화량](comparisons.csv) · [검증](verification.json) · [출처](provenance.json) · [원본](raw-results.tar.gz) · [SHA-256](checksums.sha256)
