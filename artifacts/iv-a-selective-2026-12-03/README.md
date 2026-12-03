# IV-A Selective Page Search · 2026-12-03

BIGANN360M identity 인덱스에서 Beam Search, Original Page Search, Selective Page Search를
Cylon V2 CMM-H로 비교했습니다. 32-query 스모크 9개, 10k 파일럿 9개, 10k 스윕 30개,
대표 조건의 10k 반복 15회가 모두 완료됐습니다.

[실험 방법](../../docs/iv-a-selective/experiment-method.md) ·
[오류 해결 기록](../../docs/iv-a-selective/troubleshooting.md) ·
[원본 다운로드](https://github.com/ohdh95/page-search/releases/tag/iv-a-selective-2026-12-03)

## 대표 조건 반복 측정

스윕에서 공통 Recall@10 범위에 포함된 95%를 기준으로, 각 알고리즘에서 해당 기준에
가장 가까운 실제 측정점을 골랐습니다. 다섯 조건 모두 `L=300`으로 선정됐습니다.
아래는 조건당 10,000쿼리를 3회 반복한 결과입니다. 지연은 계측을 켠 상태의 진단값입니다.

| 조건 | Recall@10 (%) | NAND 읽기/쿼리 | 추정 그래프 KiB/쿼리 | 평균 지연 ± 반복 SD (ms) |
|---|---:|---:|---:|---:|
| Beam | 96.547 | 295.928 | 81.72 | 18.992 ± 0.006 |
| Original (σ=1) | 96.600 | 295.920 | 1,296.49 | 29.106 ± 0.004 |
| Selective k=1 | 96.571 | 297.858 | 161.19 | 20.551 ± 0.036 |
| Selective k=8 | 96.603 | 297.332 | 722.84 | 26.585 ± 0.003 |
| Selective k=15 | 96.601 | 297.300 | 1,284.97 | 32.165 ± 0.009 |

각 조건의 Top-K ID와 거리는 파일럿·스윕·3회 반복에서 바이너리 해시가 일치했습니다.
Recall@10과 추정 그래프 접근량도 일치했습니다. NAND 읽기 수는 같은 조건의 3회 반복 내에서
같았으며 기존 파일럿·스윕과의 최대 차이는 쿼리당 0.0262회였습니다. 쿼리 평균 지연의 최대
차이는 0.91%였습니다.

`k=8`은 Original `σ=1`과 Recall@10이 0.003%p 차이였고 추정 그래프 접근량은 약 44.2%
감소했습니다. NAND 읽기는 295.920회에서 297.332회로 약 0.48% 증가했습니다. 그래프
접근량은 쿼리마다 접근한 고유 64 B 캐시라인 수로 추정했고, NAND 읽기는 Cylon 장치 모델의
카운터로 측정했습니다. 두 지표의 측정 범위는 [실험 방법](../../docs/iv-a-selective/experiment-method.md)에 설명합니다.

## 결과 파일

| 파일 | 내용 |
|---|---|
| [파일럿 CSV](pilot-results.csv) | `L=300`의 9개 조건, 각 1회 |
| [스윕 CSV](sweep-results.csv) | `L=50, 100, 150, 200, 300, 400`의 30개 관측점. 재시작 전 24개와 재시작 후 6개에 세션 표기를 붙였습니다. |
| [반복 CSV](repeat-results.csv) | 5개 대표 조건의 평균과 표본 표준편차 |
| [반복 리소스 CSV](repeat-resource-results.csv) | 쿼리·그래프 작업량, 초기화 완료 시점의 게스트 DRAM, CPU 집계 |
| [Recall 기준과 대표 조건](recall-selection.json) | 공통 Recall 구간, 비교 기준, 조건별 선택 L |
| [Recall과 NAND 읽기](recall-vs-nand-reads.pdf) · [Recall과 추정 그래프 접근량](recall-vs-graph-payload.pdf) | 스윕 관측점. VM 재시작 경계에서 선을 끊고 마커를 구분했습니다. |
| [재현 정보](provenance.json) · [원본 압축 파일 체크섬](checksums.sha256) | 입력과 실행 바이너리의 SHA-256, Cylon 소스 버전, Release 첨부 파일 검증값 |

## 원본 다운로드와 검증

Release에는 `smoke-raw.tar.gz`, `pilot-raw.tar.gz`, `sweep-raw.tar.gz`, `repeat-raw.tar.gz`가
있습니다. 쿼리별 CSV, Top-K 바이너리, 원시 NAND 카운터 텍스트와 스모크 trace는 측정 파일의
바이트를 보존합니다. JSON 환경·실행 기록의 서버 경로는 공개용으로 치환했습니다.
압축 파일 내부에는 원본과 바이트가 일치하는 파일의 `raw-files-sha256.txt`와 세션별
완료 범위를 나타내는 `coverage.json`이 있습니다.

```bash
sha256sum -c checksums.sha256
mkdir -p repeat-raw
tar -xzf repeat-raw.tar.gz -C repeat-raw
(cd repeat-raw && sha256sum -c raw-files-sha256.txt)
```

스윕의 `before-restart`는 원시 상태 파일에 `RUNNING`이 남아 있습니다. 실제 완료 범위는
해당 상태의 24개 완료 목록과 아카이브의 `coverage.json`에 기록했습니다. 중단된 조건은
`after-restart`에서 처음부터 다시 측정했습니다.
