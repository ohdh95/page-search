# IV-H Selective-DP

BIGANN360M의 DiskANN, Starling BNF, MARGO에서 Beam, Original σ=1, Selective node 및 Selective-DP를 비교했습니다. W=4, L=300, K=10, T=1, H=4, Next-N=0을 고정했습니다. 레이아웃마다 그래프와 PQ를 유지했고 각 구간의 GO 전에 장치 캐시·EPT와 NAND 카운터를 초기화했습니다.

Selective-DP는 현재 빔에서 같은 페이지의 후순위 후보를 건너뛰고 다른 페이지의 후보를 선택합니다. 건너뛴 후보의 확장 여부는 그대로 두므로 다음 빔에서도 선택될 수 있습니다. Deferred의 페이지 후보 삽입과 이후 target 확장 규칙은 기존과 같습니다.

## 10,000쿼리 본 측정

| 레이아웃 | 검색 | 지연 (ms/query) | NAND reads/query | Recall@10 (%) | H0 Graph Payload (KiB/query) | 활성 NAND 동시성 |
|---|---|---:|---:|---:|---:|---:|
| DiskANN | Beam | 7.077 | 296.070 | 97.086 | 81.806 | 3.256 |
| DiskANN | Original σ=1 | 15.560 | 296.007 | 97.115 | 1297.691 | 3.225 |
| DiskANN | Selective node | 7.608 | 296.538 | 97.079 | 81.939 | 3.269 |
| DiskANN | Selective-DP | 7.488 | 296.324 | 97.082 | 81.845 | 3.293 |
| Starling | Beam | 6.692 | 226.516 | 97.086 | 81.806 | 2.656 |
| Starling | Original σ=1 | 13.817 | 229.096 | 98.733 | 1011.453 | 3.236 |
| Starling | Selective node | 7.057 | 222.844 | 97.327 | 81.482 | 2.637 |
| Starling | Selective-DP | 6.961 | 223.263 | 97.333 | 81.452 | 2.638 |
| MARGO | Beam | 6.659 | 226.626 | 97.086 | 81.806 | 2.657 |
| MARGO | Original σ=1 | 11.574 | 228.877 | 98.614 | 1017.110 | 3.168 |
| MARGO | Selective node | 7.030 | 223.305 | 97.250 | 81.533 | 2.642 |
| MARGO | Selective-DP | 6.940 | 223.931 | 97.261 | 81.582 | 2.649 |

## Selective-DP와 기존 Selective 비교

| 레이아웃 | 본 측정 반복/방식 | 지연 감소율 | NAND 읽기 감소율 | Graph Payload 감소율 | Recall 차이 (%p) | 콜드 NAND reads/batch |
|---|---:|---:|---:|---:|---:|---:|
| DiskANN | 1 | +1.58% | +0.07% | +0.12% | +0.003 | 3.792 → 3.795 |
| Starling | 1 | +1.37% | -0.19% | +0.04% | +0.006 | 2.866 → 2.874 |
| MARGO | 1 | +1.27% | -0.28% | -0.06% | +0.011 | 2.866 → 2.875 |

모든 본 측정 비교는 조건당 10,000쿼리 1회에 기반합니다. 반복 표준편차는 미계측입니다.

## 검증과 해석

- 기존 정책의 Top-K, 거리, 검색 작업량과 표본 확장 순서를 이전 H4 원본과 대조했습니다. Selective-DP는 새 H0 계측과 H4 본 측정에서 10,000쿼리의 Top-K·거리와 쿼리별 검색 작업량을 대조했습니다.
- Graph Payload는 검색의 고유 캐시라인 집합을 H0에서 계측한 값입니다. 페이지를 준비하는 helper의 touch와 CXL 전송량은 이 지표의 측정 범위 밖입니다.
- 준비 배치별 선택 노드와 고유 페이지는 게스트 trace에서 셌습니다. NAND reads/batch는 동일한 콜드 200쿼리 구간의 장치 읽기 수를 준비 배치 수로 나눈 집계값입니다. 버퍼 히트·미스는 장치 콜백의 카운터이며 게스트 전체 접근량은 EPT에 따라서도 달라집니다.
- 장치 trace는 full PPA와 동일 LUN 직렬화, 발행·완료 및 NAND 카운터 일치를 검증했습니다. 게스트와 장치의 시계는 별도로 분석했습니다. Recall 차이는 고정 L에서 관측한 값입니다.
- 원본 보존 위치와 해시는 raw manifest에 있습니다. 서버에서는 이 manifest와 같은 이름의 디렉터리에서 원본을 확인할 수 있습니다. 해당 디렉터리의 work/run.sh가 검증된 VM, 바이너리 및 기존 원본을 인자로 넘깁니다.

[전체 본 측정](timing-summary.csv) · [조건별 비교](comparisons.csv) · [NAND 진단](nand-overlap-summary.csv) · [frontier 진단](frontier-summary.csv)

[Graph Payload 출처](graph-payload-reference.csv) · [검증](verification.json) · [실행 출처](provenance.json) · [원본 manifest](raw-manifest.json) · [그림](figures/latency-nand-overlap.pdf)
