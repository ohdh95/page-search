# IV-A Deferred Page Search CMM-H 후속 실험

물리 SSD L=300 결과에서 선택한 Original σ와 Deferred k를 Cylon V2에서 비교했습니다. 각 레이아웃·W별 Beam, Original, Deferred를 10,000개 쿼리로 한 번씩 실행했습니다.

[결과 CSV](results.csv) · [차이 CSV](comparison.csv) · [SSD 조건 선정](../ssd/follow-up.csv)

설정은 L2, T=1, H=0, W=1/4, K=10, L=300, late-load, Next-N=0입니다. 장치 모델은 4 KiB NAND 페이지와 40 µs 읽기, 8채널 × 8 LUN, 4,915 MiB 16-way FIFO 캐시를 사용했습니다.

같은 레이아웃의 셀은 retained CMM-H backing을 재사용했습니다. 각 측정 전 캐시·EPT 초기화와 0으로 돌아온 NAND 카운터를 확인했습니다. 그래프 적재 횟수는 레이아웃마다 1회입니다. [DiskANN 검증](diskann/verified.json) · [Starling 검증](starling/verified.json) · [MARGO 검증](margo/verified.json)

6개 레이아웃·W 조합의 32쿼리에서 Beam과 Deferred k=0의 Top-K, 논리 이벤트, 그래프 접근 범위와 모델 NAND 읽기 수가 일치했습니다.

| 레이아웃 | W | Deferred | Beam 대비 Recall | Beam 대비 NAND reads/query | Original | Original 대비 Recall | Original 대비 NAND reads/query | Original 대비 Graph Payload |
|---|---:|---|---:|---:|---|---:|---:|---:|
| diskann | 1 | deferred-k1 | +0.017%p | +0.03 | original-s03 | -0.012%p | +0.39 | -90.4% |
| diskann | 4 | deferred-k1 | -0.001%p | +0.28 | original-s03 | -0.020%p | +0.30 | -90.4% |
| starling | 1 | deferred-k8 | +0.256%p | -3.13 | original-s03 | -1.267%p | -4.88 | -87.6% |
| starling | 4 | deferred-k1 | +0.241%p | -3.38 | original-s03 | -1.243%p | -5.57 | -87.7% |
| margo | 1 | deferred-k1 | +0.195%p | -2.45 | original-s03 | -1.246%p | -4.18 | -87.6% |
| margo | 4 | deferred-k1 | +0.174%p | -2.89 | original-s03 | -1.239%p | -4.98 | -87.8% |

NAND 읽기 수는 Cylon 장치 모델의 발행 카운터입니다. 그래프 payload는 쿼리별 고유 캐시라인의 추정치이며, 지연은 그래프 계측을 포함합니다. 비교표는 같은 L에서 관측된 Recall 차이를 함께 표시합니다.

[검증 JSON](verification.json) · [실행 로그](logs/runner.log) · [CMM-H 원본 압축 파일](https://github.com/ohdh95/page-search/releases/download/iv-a-deferred-2026-12-04/cmmh-raw.tar.gz)
