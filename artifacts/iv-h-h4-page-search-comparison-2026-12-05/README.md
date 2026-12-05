# IV-H H4 Page Search 비교

BIGANN360M에서 W=4, L=300, K=10, T=1, H=4로 고정하고 Cylon+에서 세 검색 방식을 비교했습니다. 각 조건을 같은 순서의 10,000개 쿼리로 한 번 측정했습니다. 이전 코호트에는 CPU 주파수 정책이 기록돼 있지 않아 Beam을 포함한 9조건을 모두 새로 측정했습니다.

한 레이아웃의 세 검색 방식은 같은 그래프/PQ를 유지했고, 조건별 GO 이전에 장치 캐시와 EPT, NAND 카운터를 초기화했습니다. 병렬 준비는 현재 frontier의 페이지를 먼저 읽고, Original은 배리어 이후 이전 페이지 계산을 시작했습니다. 모든 조건의 Next-N은 0입니다.

| 레이아웃 | 검색 | 평균 지연 (ms) | NAND reads/query | Recall@10 (%) | Graph Payload (KiB/query) | 준비·대기 (µs/query) | NAND 동시성 |
|---|---|---:|---:|---:|---:|---:|---:|
| DiskANN | Beam | 7.084 | 296.05 | 97.086 | 81.81 | 6102.3 | 3.269 |
| DiskANN | Original σ=1 | 15.983 | 296.00 | 97.115 | 1297.69 | 6009.7 | 3.224 |
| DiskANN | Deferred k=15 | 7.566 | 296.54 | 97.079 | 81.94 | 6066.2 | 3.281 |
| Starling | Beam | 6.668 | 226.51 | 97.086 | 81.81 | 5660.4 | 2.665 |
| Starling | Original σ=1 | 11.400 | 229.10 | 98.733 | 1011.45 | 4568.9 | 3.218 |
| Starling | Deferred k=15 | 7.033 | 222.84 | 97.327 | 81.48 | 5605.3 | 2.615 |
| MARGO | Beam | 6.661 | 226.64 | 97.086 | 81.81 | 5659.5 | 2.658 |
| MARGO | Original σ=1 | 12.301 | 228.88 | 98.614 | 1017.11 | 4581.6 | 3.197 |
| MARGO | Deferred k=15 | 7.023 | 223.31 | 97.250 | 81.53 | 5592.3 | 2.649 |

## 같은 검색 방식의 DiskANN 대비 변화

| 레이아웃 | 검색 | NAND 읽기 감소율 | 지연 감소율 | NAND 동시성 변화 |
|---|---|---:|---:|---:|
| Starling | Beam | +23.49% | +5.87% | -0.604 |
| Starling | Original σ=1 | +22.60% | +28.67% | -0.006 |
| Starling | Deferred k=15 | +24.85% | +7.05% | -0.666 |
| MARGO | Beam | +23.44% | +5.97% | -0.611 |
| MARGO | Original σ=1 | +22.67% | +23.04% | -0.027 |
| MARGO | Deferred k=15 | +24.70% | +7.18% | -0.632 |

## 같은 레이아웃의 Original과 Deferred

- DiskANN에서 Deferred의 Original 대비 감소율은 지연 +52.66%, NAND 읽기 -0.18%, Graph Payload +93.69%였습니다. Recall 차이는 -0.036%p였습니다.
- Starling에서 Deferred의 Original 대비 감소율은 지연 +38.31%, NAND 읽기 +2.73%, Graph Payload +91.94%였습니다. Recall 차이는 -1.406%p였습니다.
- MARGO에서 Deferred의 Original 대비 감소율은 지연 +42.91%, NAND 읽기 +2.44%, Graph Payload +91.98%였습니다. Recall 차이는 -1.364%p였습니다.

## 준비 시간과 NAND 서비스

- DiskANN에서 Original과 Deferred의 준비·대기 시간은 각각 6010µs와 6066µs, 검색 스레드 CPU 시간은 10825µs와 2325µs였습니다. 별도 진단에서 NAND 서비스 동시성은 3.22와 3.28였습니다.
- Starling에서 Original과 Deferred의 준비·대기 시간은 각각 4569µs와 5605µs, 검색 스레드 CPU 시간은 7468µs와 2240µs였습니다. 별도 진단에서 NAND 서비스 동시성은 3.22와 2.61였습니다.
- MARGO에서 Original과 Deferred의 준비·대기 시간은 각각 4582µs와 5592µs, 검색 스레드 CPU 시간은 8367µs와 2247µs였습니다. 별도 진단에서 NAND 서비스 동시성은 3.20와 2.65였습니다.

## H4에서 레이아웃과 검색 정책의 결합

- DiskANN Beam H4 대비 Starling Deferred H4의 NAND 읽기 감소율은 +24.73%, 지연 감소율은 +0.72%였습니다. Recall 차이는 +0.241%p였습니다.
- DiskANN Beam H4 대비 MARGO Deferred H4의 NAND 읽기 감소율은 +24.57%, 지연 감소율은 +0.86%였습니다. Recall 차이는 +0.164%p였습니다.

## 검증과 측정 범위

- 전체 10,000쿼리의 Top-K ID·거리와 쿼리별 검색 작업량을 H0 원본과 대조했습니다. 첫 32쿼리의 상세 이벤트로 frontier와 확장 순서를 확인했습니다.
- 본 성능 측정은 그래프 계측과 상세 trace를 껐습니다. Graph Payload는 동등성을 확인한 기존 H0의 쿼리별 고유 그래프 캐시라인 추정치입니다. H4 helper touch와 CXL 전송량은 이 값의 측정 범위 밖입니다.
- NAND 동시성은 조건별 cold 첫 200쿼리에서만 구했습니다. 서비스 구간 길이의 합을 활성 서비스 구간의 합집합 길이로 나눴습니다. 기기 모델 시계와 게스트 시계는 독립적으로 사용했습니다.
- 그래프와 PQ 배치, CPU 고정, helper 종료를 검증했고 full-PPA trace의 NAND 카운터를 대조했습니다. 고정 L 1회 측정으로 조건별 반복 편차나 동일 Recall에서의 성능은 추정하지 않았습니다.

[전체 성능 CSV](timing-summary.csv) · [조건별 비교](comparisons.csv) · [NAND 진단 CSV](nand-overlap-summary.csv) · [논문용 그림](figures/latency-nand-overlap.pdf)

[실행 출처](provenance.json) · [검증](verification.json) · [서버 원본 목록](raw-manifest.json)
