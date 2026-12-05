# IV-H Original σ=1과 Deferred k=15

BIGANN360M의 Starling BNF와 MARGO 레이아웃에서 Original Page Search(σ=1)와 Selective Page Search의 Deferred 구현(k=15)을 비교했습니다. W=4, L=300, K=10, T=1, H=0, Next-N=0으로 조건별 10,000쿼리를 한 번 측정했습니다.

Cylon+는 8채널 × 8 LUN, 40µs NAND 읽기와 4,915 MiB 16-way FIFO 캐시를 사용했습니다. 그래프와 PQ는 레이아웃마다 한 번 적재했고 각 구간 전에 장치 캐시·EPT와 NAND 카운터를 초기화했습니다. Graph Payload 계측을 켰으며 본 측정의 상세 trace는 껐습니다.

| 레이아웃 | 검색 | Recall@10 (%) | NAND reads/query | Graph Payload (KiB/query) | 논리 페이지 요청/query |
|---|---|---:|---:|---:|---:|
| Starling | Original σ=1 | 98.733 | 229.1004 | 1011.4528 | 252.8632 |
| Starling | Deferred k=15 | 97.327 | 222.8380 | 81.4818 | 325.9270 |
| MARGO | Deferred k=15 | 97.250 | 223.2975 | 81.5329 | 326.1317 |
| MARGO | Original σ=1 | 98.614 | 228.8793 | 1017.1104 | 254.2776 |

## 비교

- Starling의 DiskANN 대비 NAND 읽기 감소율은 Original σ=1에서 22.61%, Deferred k=15에서 24.86%였습니다.
- Starling에서 Original σ=1을 기준으로 Deferred k=15의 Graph Payload 감소율은 91.94%, NAND 읽기 감소율은 +2.73%, Recall 차이는 -1.406%p였습니다.
- Starling에서 Deferred k=1을 기준으로 k=15의 NAND 읽기 감소율은 +0.15%, Recall 차이는 -0.000%p였습니다.
- MARGO의 DiskANN 대비 NAND 읽기 감소율은 Original σ=1에서 22.68%, Deferred k=15에서 24.70%였습니다.
- MARGO에서 Original σ=1을 기준으로 Deferred k=15의 Graph Payload 감소율은 91.98%, NAND 읽기 감소율은 +2.44%, Recall 차이는 -1.364%p였습니다.
- MARGO에서 Deferred k=1을 기준으로 k=15의 NAND 읽기 감소율은 +0.20%, Recall 차이는 -0.010%p였습니다.

## 검증과 해석 범위

신규 4조건의 처음 32쿼리와 전체 10,000쿼리를 기존 물리 SSD 원본과 대조했습니다. Top-K ID와 거리 파일은 바이트 단위로 일치했고, 쿼리별 PQ·exact 계산과 Graph Payload의 계측 카운터도 일치했습니다. Deferred trace에서 첫 페이지당 삽입 시도는 최대 15회였고 삽입 후보의 벡터 읽기는 후속 정규 확장 시에만 발생했습니다.

기존 CMM-H 11조건과 신규 4조건은 입력 해시와 Cylon 장치 설정을 대조했습니다. 비교는 고정 L에서 수행했습니다. NAND 읽기는 CMM-H 장치 카운터이며, Graph Payload는 고유 그래프 캐시라인으로 계산했습니다. 지연 열은 계측을 포함한 진단값입니다.

- [신규 4조건 CSV](results.csv) · [통합 15조건 CSV](combined-results.csv) · [조건별 비교](comparisons.csv)
- [입력 및 실행 출처](provenance.json) · [검증](verification.json) · [서버에 보존한 원본](raw-manifest.json)
