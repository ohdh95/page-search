# IV-H Cylon+ 1차 측정

BIGANN360M의 DiskANN, Starling, MARGO에서 Beam과 Deferred(k=1)를 H0와 H4로 각각 한 번씩 실행했습니다. 모든 조건에서 W=4, L=300, K=10, T=1로 처음부터 동일한 10,000쿼리를 측정했습니다.

같은 레이아웃에서는 그래프와 PQ를 유지하고 조건마다 장치 캐시와 카운터를 초기화했습니다. 본 측정에서는 Graph Payload 계측과 상세 trace를 비활성화했습니다. 다음 두 반복과 200쿼리 NAND 서비스 동시성 진단 결과가 모이면 조건별 반복 편차를 계산할 수 있습니다.

| 레이아웃 | 검색 | H | 평균 지연 (ms) | NAND reads/query | Recall@10 (%) |
|---|---|---:|---:|---:|---:|
| DiskANN | Beam | 0 | 18.837 | 296.07 | 97.086 |
| DiskANN | Beam | 4 | 7.057 | 296.07 | 97.086 |
| DiskANN | Deferred k=1 | 0 | 19.373 | 296.34 | 97.085 |
| DiskANN | Deferred k=1 | 4 | 7.431 | 296.34 | 97.085 |
| Starling | Beam | 0 | 14.723 | 226.53 | 97.086 |
| Starling | Beam | 4 | 6.666 | 226.53 | 97.086 |
| Starling | Deferred k=1 | 0 | 14.931 | 223.16 | 97.327 |
| Starling | Deferred k=1 | 4 | 6.966 | 223.16 | 97.327 |
| MARGO | Beam | 0 | 14.721 | 226.63 | 97.086 |
| MARGO | Beam | 4 | 6.676 | 226.63 | 97.086 |
| MARGO | Deferred k=1 | 0 | 14.960 | 223.74 | 97.260 |
| MARGO | Deferred k=1 | 4 | 6.939 | 223.74 | 97.260 |

## 결합 조건

- Starling Deferred H4의 평균 지연은 DiskANN Beam H0 대비 63.02% 감소했습니다. Recall 차이는 +0.241%p입니다.
- MARGO Deferred H4의 평균 지연은 DiskANN Beam H0 대비 63.16% 감소했습니다. Recall 차이는 +0.174%p입니다.

32쿼리 Cylon+ 검증에서 H0/H4의 Top-K ID, 거리와 검색 작업량이 일치했습니다. IV-A의 Graph Payload는 기존 계측 결과를 그대로 보존했습니다.

- [타이밍과 NAND 카운터](timing-summary.csv)
- [조건별 비교](comparisons.csv)
- [지연 비교 그림](figures/latency.pdf)
- [기존 IV-A Graph Payload](iv-a-graph-payload.csv)
- [실험 설정과 입력 해시](provenance.json)
