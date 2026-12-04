# IV-A Deferred Page Search 물리 SSD 실험

2026-12-04T02:18:27+09:00에 세 레이아웃, 두 빔 너비, 여섯 검색 방식의 본 측정 36조건을 검증했습니다.
각 조건에서 동일 순서의 BIGANN360M 공개 쿼리 10,000개를 사용했습니다.

[결과 CSV](results.csv) · [Recall CSV](recall.csv) · [스모크 CSV](smoke-results.csv) · [입력 및 환경](provenance.json) · [실행 순서](matrix.json) · [후속 대상](follow-up.csv)

- Graph Payload [PDF](graph-payload.pdf) · [PNG](graph-payload.png)
- Page requests/query [PDF](page-requests.pdf) · [PNG](page-requests.png)

## 실행 환경과 검증

- 물리 NVMe SHPP41-2000GM, `nvme1n1`, ext4, I/O scheduler `[none] mq-deadline`, Linux 6.4.6-cylon-dualslot-fix.
- CPU 63, NUMA node 1, Intel(R) Xeon(R) Gold 6426Y. 각 조건에서 준비 게이트의 affinity, NUMA 메모리 정책, 그래프 FD의 읽기 전용 O_DIRECT를 확인했습니다.
- 검색 소스 `db594faf781324fcbb9490fce35e4503a2347313`, 계획 기준 체크아웃 `8138a2375390af59b85bb33b62f115b97bb83bb8`. 바이너리 SHA-256 `c921770a55d6a606d52852d842421066864c9eed2eb47d5a4692e35f98756512`.
- 원본 벡터, 그래프, PQ, partition, 쿼리, 정답의 SHA-256을 저장했습니다. 재배치 두 파일의 3억 6천만 레코드를 기본 배치와 바이트 단위로 대조했습니다.
- T=1, H=0, L=300, K=10, 물리 SSD `ssd-sync`, 앱 SSD 및 노드 캐시 0, `mem_L=0`입니다.
- [CTest 16개](logs/ctest.log)와 32-query 스모크 42개를 통과했습니다. 레이아웃과 W의 여섯 조합에서 Beam과 Deferred k=0의 Top-K ID·거리, Recall, 논리 이벤트와 그래프 접근 범위가 일치했습니다.
- 순차 실행 순서는 DiskANN, Starling, MARGO이며 각 레이아웃에서 W=1 다음 W=4를 측정했습니다. 36조건의 검색 게이트 시간 합은 97.7분입니다. 그래프는 SSD에서 필요할 때 읽고, 조건마다 시작하는 프로세스의 PQ·페이지 매핑 로드와 결과 저장은 측정 구간 밖입니다.

## 지표

Graph Payload는 쿼리별 고유 그래프 캐시라인 수에 64 B를 곱한 추정치입니다. 원본 벡터·이웃 수·이웃 ID를 포함합니다. SSD page requests는 앱이 제출한 4 KiB 읽기 수입니다. Beam과 Deferred의 요청은 target 노드 기준이고 Original은 frontier의 고유 페이지 기준입니다. 앱 요청 수, O_DIRECT I/O 카운터, 제출 바이트의 일치를 쿼리마다 확인했습니다.

본 측정의 쿼리별 집계는 그래프 계측을 켜고 상세 trace를 끈 상태입니다. 고유 그래프 페이지 수는 같은 조건의 첫 32개 쿼리 trace에서 집계해 `sample_unique_graph_pages_per_query`에 기록했습니다. 검색 지연은 계측을 포함한 진단값입니다. Deferred 삽입률과 확장률은 각각 전체 삽입 수/전체 시도 수 및 전체 확장 수/전체 삽입 수입니다. 분모가 0이면 CSV에서 해당 비율을 비워 둡니다.

## Recall@10

| 레이아웃 | W | Beam | Original σ=0.3 | Original σ=1 | Deferred k=1 | Deferred k=8 | Deferred k=15 |
|---|---:|---:|---:|---:|---:|---:|---:|
| DiskANN | 1 | 97.025% | 97.054% | 97.062% | 97.042% | 97.038% | 97.038% |
| DiskANN | 4 | 97.086% | 97.105% | 97.115% | 97.085% | 97.079% | 97.079% |
| Starling | 1 | 97.025% | 98.548% | 98.707% | 97.278% | 97.281% | 97.281% |
| Starling | 4 | 97.086% | 98.570% | 98.733% | 97.327% | 97.327% | 97.327% |
| MARGO | 1 | 97.025% | 98.466% | 98.588% | 97.220% | 97.212% | 97.212% |
| MARGO | 4 | 97.086% | 98.499% | 98.614% | 97.260% | 97.250% | 97.250% |

## 비교 및 후속 조건

각 레이아웃과 W에서 Recall이 높고, 페이지 요청 수와 Graph Payload가 작은 비지배 관측점을 계산했습니다. 그중 Deferred의 Recall이 가장 높은 조건을 후속 후보로 골랐습니다. 비지배 Deferred가 없는 조합은 Deferred 안에서 같은 기준을 적용했습니다. 동률에서는 페이지 요청 수와 Graph Payload가 작은 순서입니다. Original 비교군은 해당 Deferred와 Recall 차이가 가장 작은 σ를 사용했습니다.

| 레이아웃 | W | Deferred 후보 | Beam 대비 Recall | Beam 대비 읽기/쿼리 | Original 비교군 | Original 대비 Recall | Original 대비 Payload | Original 대비 읽기/쿼리 |
|---|---:|---|---:|---:|---|---:|---:|---:|
| DiskANN | 1 | deferred-k1 | +0.017%p | +0.27 | original-s03 | -0.012%p | -90.4% | +3.07 |
| DiskANN | 4 | deferred-k1 | -0.001%p | +0.17 | original-s03 | -0.020%p | -90.4% | +2.95 |
| Starling | 1 | deferred-k8 | +0.256%p | -0.74 | original-s03 | -1.267%p | -87.6% | +72.75 |
| Starling | 4 | deferred-k1 | +0.241%p | -1.51 | original-s03 | -1.243%p | -87.7% | +73.28 |
| MARGO | 1 | deferred-k1 | +0.195%p | -0.45 | original-s03 | -1.246%p | -87.6% | +71.42 |
| MARGO | 4 | deferred-k1 | +0.174%p | -0.97 | original-s03 | -1.239%p | -87.8% | +72.13 |

후속 L sweep은 표의 후보와 Beam·Original을 같은 레이아웃과 W에서 측정해 공통 Recall 범위를 확인하는 데 사용합니다. 표의 후보와 기준선을 [CMM-H 후속 실험](../cmmh/README.md)에서 측정했습니다. 이 표는 L=300 단일 실행의 관측값입니다.

## 원본과 재현

[SSD 원본 압축 파일](https://github.com/ohdh95/page-search/releases/download/iv-a-deferred-2026-12-04/ssd-raw.tar.gz)을 풀면 각 결과 행의 `result_directory`에 실행 인자, 메타데이터, 쿼리별 CSV, 그래프 계측, Top-K 바이너리, 검증 JSON과 표준 출력이 있습니다. 스모크 입력은 같은 전체 쿼리 파일의 앞 32개를 retained session 게이트로 제한했습니다.

실행 코드와 집계 코드는 원본 압축 파일의 `work/`에 있습니다. [실행 순서](matrix.json) · [실행 로그](logs/runner.log)
