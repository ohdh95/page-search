# Deferred Page Search 32-query 검증

이 실행은 기존 BIGANN360M DiskANN identity 인덱스와 공개 쿼리의 처음 32개를 사용했습니다.
공통 설정은 L2, T=1, H=0, W=4, K=10, L=300, 32 B PQ입니다.
SSD에서는 `ssd-sync`, O_DIRECT, 앱 SSD 캐시 0을 사용했습니다.
CMM-H에서는 기존 Cylon V2의 `late-load`와 Next-N=0을 사용했습니다.

- [SSD 집계](ssd-smoke.csv)와 [Recall 및 읽기 그래프](ssd-smoke.pdf)
- [CMM-H 집계](cmmh-smoke.csv)
- [소스, 바이너리, 입력 재현 정보](provenance.json)

기반 버전과 비교해 Beam, Original σ=0.3/1, Immediate k=15의 Top-K ID와 거리가
바이트 단위로 일치했고, 논리 이벤트와 그래프 범위도 일치했습니다.
새 바이너리의 Beam과 Deferred k=0도 같은 검증을 통과했습니다.
Deferred k>0은 후보가 검색 후속 라운드에서 target으로 선택될 때 레코드를 읽었습니다.
후보 삽입 라운드에는 그 후보의 레코드 읽기가 발생하지 않았습니다.

CMM-H에서 Beam과 Deferred k=0의 모델 NAND 읽기는 모두 10,264회였습니다.
Deferred k=15에서는 쿼리당 평균 116.38개를 삽입했고 3.81개가 후속 target으로
확장됐습니다. 비교한 네 조건에서 SSD와 CMM-H의 Top-K, 논리 이벤트, 그래프 범위도
일치했습니다.

SSD 4 KiB 읽기는 앱이 제출한 읽기이며 NAND 카운터와 별도입니다.
그래프 payload는 쿼리별 고유 그래프 캐시라인 수에 64 B를 곱한 값입니다.
CMM-H NAND 읽기는 장치 모델의 수치이며, 집계만으로 개별 Deferred 후보의 캐시 히트
여부를 판정할 수 없습니다. 32개 쿼리는 코드와 계측 경로의 검증에 사용했습니다.

## 재현

[기존 입력과 정답 생성 방법](../../docs/iv-a-selective/experiment-method.md)을 따르고,
공개 쿼리와 해당 정답의 첫 32개를 보존한 bin 파일을 사용합니다.
SSD에서는 예를 들어 다음과 같이 실행합니다.

```bash
OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 build/page_search \
  --storage_backend ssd --page_mode ssd-sync --ssd_cache_mib 0 \
  --search_mode deferred --extra_k 15 --graph_access_stats --search_trace --trace_count 32 \
  --data_type uint8 --dist_fn l2 --index_layout identity \
  --index_path_prefix "$DATA/bigann360m" --disk_file_path "$DATA/bigann360m_disk.index" \
  --query_file "$QUERIES_32" --gt_file "$TRUTH_32" \
  -T 1 -W 4 -K 10 -L 300 --result_path "$OUTPUT/deferred-k15"
python3 scripts/analyze_selective.py --stem "$OUTPUT/deferred-k15_300" \
  --output "$OUTPUT/deferred-k15-verified.json"
```

Beam은 `--search_mode beam`에서 `--extra_k`를 생략했고, Original은
`--search_mode page --use_ratio 0.3` 또는 `--use_ratio 1`로 실행했습니다.
Immediate와 Deferred는 각각 k=0, 1, 15를 사용했습니다.
CMM-H는 기존 portable Cylon controller로 Beam, Deferred k=0, Immediate k=15,
Deferred k=15 세션을 실행했습니다. 각 셀에서 검색 전 장치 캐시와 NAND 카운터를
초기화하고 같은 쿼리 순서를 적용했습니다.
