# IV-A Deferred Page Search · 2026-12-04

BIGANN360M의 DiskANN, Starling, MARGO 레이아웃을 같은 논리 그래프와 PQ로 비교했습니다.
본 측정은 `L=300`, `W=1/4`, `K=10`, `T=1`, `H=0`에서 조건당 공개 쿼리
10,000개를 한 번씩 실행했습니다.

| 실험 | 본 측정 | 스모크 | 결과와 방법 |
|---|---:|---:|---|
| 물리 SSD `ssd-sync` | 36조건 | 32쿼리 × 42조건 | [요약](ssd/README.md) · [CSV](ssd/results.csv) |
| Cylon V2 CMM-H `late-load` | 18조건 | 32쿼리 × 12조건 | [요약](cmmh/README.md) · [CSV](cmmh/results.csv) |

SSD는 Beam, Original σ=0.3/1, Deferred k=1/8/15를 측정했습니다. CMM-H는 각 레이아웃·W에서
SSD 결과로 선정한 Original과 Deferred를 Beam과 비교했습니다. 두 환경에서 대응하는
18조건의 10,000쿼리 Top-K ID와 거리 바이너리가 바이트 단위로 일치했습니다.

- 물리 SSD의 Starling·MARGO에서 선정한 Deferred는 Beam보다 Recall@10이 0.17~0.26%p 높았고, 앱의 4 KiB 읽기 요청은 쿼리당 0.45~1.51건 적었습니다. [SSD 비교](ssd/follow-up.csv)
- CMM-H의 같은 비교에서 모델 NAND 읽기는 쿼리당 2.45~3.38회 적었습니다. Original σ=0.3과 비교하면 Graph Payload가 약 88% 작았고, Recall@10은 1.24~1.27%p 낮았습니다. 이 관측점들은 같은 L에서 측정했습니다. [CMM-H 비교](cmmh/comparison.csv)
- CMM-H는 레이아웃마다 그래프를 한 번 적재했습니다. 각 조건에서 같은 backing을 재사용하고 캐시·EPT 및 NAND 카운터 초기화를 확인했습니다. [CMM-H 검증](cmmh/verification.json)

## 원본 다운로드

| 압축 파일 | 내용 |
|---|---|
| [ssd-raw.tar.gz](https://github.com/ohdh95/page-search/releases/download/iv-a-deferred-2026-12-04/ssd-raw.tar.gz) | SSD 본 측정 36조건과 스모크 42조건의 쿼리별 계측, Top-K, 트레이스, 검증 자료 |
| [cmmh-raw.tar.gz](https://github.com/ohdh95/page-search/releases/download/iv-a-deferred-2026-12-04/cmmh-raw.tar.gz) | CMM-H 본 측정 18조건과 스모크 12조건의 쿼리별 계측, Top-K, 모델 NAND 카운터와 트레이스, retained backing과 초기화 증거 |

[Release](https://github.com/ohdh95/page-search/releases/tag/iv-a-deferred-2026-12-04) · [압축 파일 SHA-256](checksums.sha256)

쿼리별 CSV, Top-K 바이너리와 트레이스는 측정 당시 바이트를 보존했습니다. 공개용 환경 기록은
서버 경로를 치환했고, 적용 내역은 각 압축 파일 안의 `coverage.json`에 있습니다. 원본 경로는
각 CSV의 `result_directory` 열에서 찾을 수 있습니다. 입력의 SHA-256과 그래프 배치 정보는
[SSD 재현 정보](ssd/provenance.json)에 있습니다.

```bash
sha256sum -c checksums.sha256
mkdir -p ssd-raw cmmh-raw
tar -xzf ssd-raw.tar.gz -C ssd-raw
tar -xzf cmmh-raw.tar.gz -C cmmh-raw
(cd ssd-raw && sha256sum -c raw-files-sha256.txt)
(cd cmmh-raw && sha256sum -c raw-files-sha256.txt)
```
