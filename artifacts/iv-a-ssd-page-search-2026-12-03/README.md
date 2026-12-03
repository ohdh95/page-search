# SSD Original Page Search · σ=0과 0.3

BIGANN360M의 같은 identity 인덱스로 `ssd-sync`와 `ssd-async`를 `σ=0`, `σ=0.3`에서
비교했습니다. 각 조합은 32-query 스모크 뒤 10,000-query 본 측정을 한 번 실행했습니다.

[집계 CSV](results.csv) · [원본 압축](raw-results.tar.gz?raw=1) ·
[체크섬](checksums.sha256) · [빌드와 입력 출처](provenance.json) · [실행 코드](run.py)

`ssd-async`의 `σ=0.3`과 `σ=1`에 대해 `L=50, 100, 150, 200, 300, 400`을 비교한 페이지
요청 수, Recall, 지연은 [후속 L 스윕](l-sweep/README.md)에 있습니다.

## 10,000-query 결과

| σ | 접근 모드 | Recall@10 (%) | 평균 지연 (ms) | P95 (ms) | 앱 페이지 요청/쿼리 | 추가 확장/쿼리 |
|---:|---|---:|---:|---:|---:|---:|
| 0 | `ssd-sync` | 96.538 | 8.397 | 8.788 | 324.663 | 0 |
| 0 | `ssd-async` | 96.538 | 7.269 | 7.609 | 324.663 | 0 |
| 0.3 | `ssd-sync` | 96.601 | 11.164 | 11.682 | 324.162 | 1,296.647 |
| 0.3 | `ssd-async` | 96.601 | 7.332 | 7.649 | 324.162 | 1,296.647 |

같은 σ에서 sync와 async의 Top-K ID·거리 바이너리, 쿼리별 알고리즘 digest, 검색 작업량,
그래프 접근 집계가 일치했습니다. σ를 0에서 0.3으로 바꾸면 Recall@10은 0.063%p 올랐고,
평균 지연은 sync에서 33.0%, async에서 0.87% 증가했습니다. async 실행의 쿼리당 대기 시간은
σ=0에서 4.110ms, σ=0.3에서 1.962ms였습니다.

## 측정 방법

- 장치는 물리 NVMe `SHPP41-2000GM`, 파일시스템은 ext4, I/O 스케줄러는 `none`입니다.
  측정 프로그램은 CPU 41에 고정하고 메모리는 NUMA node 0에 할당했습니다.
- 인덱스와 쿼리, 정답의 SHA-256을 [기존 BIGANN360M 실험 입력](../iv-a-selective-2026-12-03/provenance.json)과
  대조했습니다. `T=1`, `H=0`, `W=4`, `L=300`, `K=10`, L2, uint8/128을 사용했습니다.
- 그래프 FD가 `O_DIRECT` 읽기 전용이고 애플리케이션 SSD 캐시가 0 MiB인지 확인했습니다.
  그래프 접근 계측은 두 모드에서 동일하게 켰습니다. 본 측정에서는 상세 trace를 껐습니다.
- 각 실행의 `SSD_READY` 이후 `GO`부터 `SEARCH_MEASURED`까지를 측정했고, PQ 로딩과 결과
  저장은 이 구간 밖입니다. 같은 SSD에서 조건을 순차 실행했습니다. `σ=0`, `σ=0.3` 순서이며
  각 σ에서 `ssd-sync`가 먼저였습니다.
- 지연은 계측을 포함한 단일 실행의 결과입니다. SSD payload는 앱이 제출한 읽기 바이트이고,
  원본의 장치 상태에는 Linux 블록장치 전체 카운터 스냅샷을 담았습니다.

## 재현

`b5b0255afc6911fe2023d65d07876abf83015220`의 검색 소스로 빌드한 바이너리를 사용했습니다.
저장소 루트에서 `PAGE_SEARCH`에는 바이너리 경로를, `DATA`에는 [입력 SHA-256 목록](provenance.json)에
기재된 BIGANN360M 파일의 디렉터리를 지정합니다. `CPU`, `NUMA_NODE`, `SSD_DEVICE`는 측정 호스트의
CPU와 그래프 파일이 올라간 장치에 맞게 지정합니다. `OUT`은 새 측정 결과를 받을 상위 경로입니다.

```bash
for sigma in 0 0.3; do
  PYTHONPATH=scripts python3 artifacts/iv-a-ssd-page-search-2026-12-03/run.py \
    --binary "$PAGE_SEARCH" --data "$DATA" --output "$OUT/sigma-$sigma" \
    --cpu "$CPU" --node "$NUMA_NODE" --device "$SSD_DEVICE" --sigma "$sigma"
done
```

`raw-results.tar.gz`에는 쿼리별 CSV, 그래프 계측, Top-K ID·거리, 스모크 trace, 실행 명령 및
검증 기록이 있습니다. 원본 측정 파일의 바이트는 그대로 보존했고, 환경 기록의 로컬 경로는
공개용으로 치환했습니다. `sha256sum -c checksums.sha256`으로 압축 파일을 확인할 수 있습니다.
압축을 푼 뒤 `sha256sum -c raw-files-sha256.txt`로 원본 측정 파일별 체크섬을 검증합니다.
