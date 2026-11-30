# IV-A 가설 검증을 위한 최소 실험 계획

## 1. 목적 및 범위

SSD용 Starling Page Search의 I/O–Computation Overlap을 CMM-H에 적용할 때 일반적인 demand load만으로 기존 파이프라인의 효과를 얻기 어려운지, 그리고 SW Prefetch를 모사한 실행 방식으로 이를 완화할 수 있는지 확인한다.

- 이번에는 가설 확인을 목적으로 **각 구성 1회만 새로 실행**한다. 이전 성능 및 trace 결과를 이번 측정 결과에 합치거나 재사용하지 않는다.
- IV-A에 직접 필요한 비교만 수행한다. H=1 대조군, 레이아웃 비교, W/L/σ sweep, DEEP180M, Next-N, IV-H Ablation Study는 제외한다.
- 검색 알고리즘이나 장치 바이너리를 추가로 변경하지 않는다. 최신 `page-search` 커밋 `33492d1493370f03e6e40b1296cff0a8614ae1b2`의 Native Controller를 사용한다.
- 한 번의 실행 결과는 가설의 예비 검증이며 반복 간 변동성이나 통계적 유의성을 평가할 수 없다.

## 2. 검증할 가설과 최소 실험 구성

| 실험 | 장치 | 실행 모드 | H | 새 frontier 읽기 실행 | 완료 대기 위치 | 반복 |
|---|---|---|---:|---|---|---:|
| E1 | SSD | `ssd-sync` | 0 | 최대 W개 AIO 요청 함께 발행 | Remaining 처리 전 | 1 |
| E2 | SSD | `ssd-async` | 0 | E1과 동일 | Remaining 처리 후 | 1 |
| E3 | CMM-H | `late-prepare` | 0 | Remaining 처리 후 순차 demand load | Target 처리 전 | 1 |
| E4 | CMM-H | `sync-load` | 0 | Remaining 처리 전 순차 demand load | load 완료 후 Remaining | 1 |
| E5 | CMM-H | `parallel-load` | W | W개 헬퍼로 독립 페이지 준비 | Remaining 처리 전 | 1 |
| E6 | CMM-H | `parallel-prefetch` | W | E5와 동일 | Remaining 처리 후 | 1 |

**총 6개 구성 × 1회 = 6회 본 성능 실험.** 모든 구성은 동일한 10,000개 쿼리를 실행한다. 위 표의 읽기 병렬성은 발행 방식이며 실제 NAND 서비스가 항상 동시에 진행됨을 의미하지 않는다.

| 검증 | 비교 | 확인할 가설 |
|---|---|---|
| H1. SSD에서 중첩 효과 | E1 → E2 | 읽기와 Remaining 처리를 중첩하면 검색 지연이 감소한다. |
| H2. CMM-H에 단순 적용할 때의 한계 | E3 → E4 | 동일한 demand load를 앞당기는 것만으로는 SSD의 비동기 I/O와 같은 명시적 읽기–연산 중첩을 얻기 어렵고, 지연 개선 효과도 제한적이다. |
| H3. SW Prefetch 모사의 효과 | E5 → E6 | 읽기 병렬 발행 방식 및 헬퍼 수를 유지하면서 대기 시점을 늦추면 읽기–연산 중첩으로 검색 지연이 감소한다. |

E3과 E4 모두 명시적인 읽기–연산 중첩이 없는 대조군이다. E4를 실제 Overlap ON이라고 부르지 않는다. E3은 읽기 위치만 바꾼 대조군이지 E1과 동일한 명령 실행 순서를 갖는 것은 아니다.

E4 → E6의 전체 성능 차이도 참고로 산출할 수 있으나, 이 차이에는 읽기 병렬화와 헬퍼 사용 효과가 함께 포함되므로 I/O–Computation Overlap 단독 효과라고 해석하지 않는다. H=1 모드는 위 세 비교에 필수적이지 않으므로 이번에는 실행하지 않는다.

## 3. 공통 실험 조건

| 항목 | 설정 |
|---|---|
| 데이터셋 / 레이아웃 | BIGANN360M / Starling BNF (동일 graph, partition, PQ, queries, GT) |
| 검색 알고리즘 | Page Search (공통 검색 루프) |
| L / W / K / σ / T | 300 / 4 / 10 / 1.0 / 1 |
| 쿼리 | 동일한 10,000개, 동일 순서 |
| 반복 | 구성당 1회 |
| NAND | 4 KiB, 40 µs, 8 channels × 8 LUNs |
| CMM-H | Cylon+ V2, 4,915 MiB 16-way FIFO 장치 캐시, Next-N=0, FTL bypass OFF |
| SSD | FEMU NVMe, Linux AIO + O_DIRECT, 장치 데이터 캐시 및 추가 host FIFO OFF |
| CPU | 검색 스레드 vCPU 0; E5/E6 헬퍼 vCPU 1~4; 서로 다른 host 물리 코어, FTL/poller 분리 |
| 검색 옵션 | mem_L=0, node cache=0, SQ/reorder OFF |
| 초기화 | 구성마다 cold 시작, 쿼리 스트림 중 캐시/카운터 초기화 금지 |
| 계측 | 본 실험은 guest 상세 trace 및 native NAND trace OFF |

CMM-H 네 구성은 한 retained session에서 동일한 backing을 유지하고, 주소/할당 generation/샘플 PFN 동일성을 검증한다. SSD와 CMM-H는 별도 VM/세션으로 실행한다. 장치별 캐시 구조 및 물리 매핑은 다르므로 SSD와 CMM-H의 절대 지연을 직접 비교하여 인터페이스만의 인과 효과를 주장하지 않는다.

## 4. 실행 방법

[Native Controller 문서](https://github.com/ohdh95/page-search/blob/33492d1493370f03e6e40b1296cff0a8614ae1b2/docs/IV-A_NATIVE_CONTROLLER.md)의 절차에 따라 VM, 실제 경로, 바이너리 SHA-256, 장치/입력 provenance를 준비한다. 이전 smoke VM은 종료된 상태이므로 기존 실행 디렉터리를 그대로 재사용하지 않는다.

기존 예제 설정 파일을 복사한 후 실제 실행 설정에 다음 항목을 반영한다. 아래 JSON은 **변경할 필드만** 나타낸 것으로 독립적인 전체 설정 파일이 아니다.

SSD (`configs/iv-a-ssd-w4.example.json`):

```json
{
  "modes": ["ssd-sync", "ssd-async"],
  "W": 4,
  "L": 300,
  "use_ratio": 1.0,
  "query_count": 10000,
  "repetitions": 1
}
```

CMM-H (`configs/iv-a-cmmh-w4.example.json`):

```json
{
  "modes": ["late-prepare", "sync-load", "parallel-load", "parallel-prefetch"],
  "W": 4,
  "L": 300,
  "use_ratio": 1.0,
  "query_count": 10000,
  "repetitions": 1
}
```

```bash
# prepared-*.json은 실제 VM/경로/해시로 완성한 설정 파일이다.
# --execute를 생략해 계획만 먼저 생성하고 SSD 2개, CMM-H 4개 cell인지 확인한다.
python3 scripts/run_native_iv_a.py --config prepared-ssd.json \
  --phase performance --output results/iv-a-pilot-ssd-plan
python3 scripts/run_native_iv_a.py --config prepared-cmmh.json \
  --phase performance --output results/iv-a-pilot-cmmh-plan

# 준비된 각 백엔드 VM에서 실행 (새 host/guest output 경로 사용).
python3 scripts/run_native_iv_a.py --config prepared-ssd.json \
  --phase performance --output results/iv-a-pilot-ssd --execute
python3 scripts/run_native_iv_a.py --config prepared-cmmh.json \
  --phase performance --output results/iv-a-pilot-cmmh --execute
```

**주의:** 현재 `report_native_iv_a.py`는 primary report에서 모드당 정확히 3회의 10k 측정을 요구한다. 이번 1회 실험에서는 이를 그대로 실행하지 않고, 각 cell의 새 `summary.json` 및 원본 CSV에서 결과를 취합하는 간단한 pilot 전용 후처리를 사용한다. 기존 3회 결과를 섞거나 표준편차를 0으로 대체하지 않는다. 기존 정식 분석 경로의 검증 조건은 유지한다.

## 5. 반드시 확보할 결과

### 5.1. 구성별 측정값

| 지표 | 단위 | 필요한 이유 |
|---|---|---|
| 평균 검색 지연 | ms/query | 세 비교의 개선 효과 산출 |
| Page preparation/submit 시간 | ms/query | 페이지 준비 및 요청 발행 비용 |
| Completion wait 시간 | ms/query | 검색 경로에 남아 있는 대기 비용 |
| Preparation + Wait | ms/query | 노출된 페이지 준비·완료 대기 비용 비교 (순수 NAND 시간은 아님) |
| Remaining 처리 시간 | ms/query | 중첩 가능한 처리 구간 및 변화 확인 (메모리 stall 포함) |
| Target, cached node, other 시간 | ms/query | 전체 검색 지연 breakdown 검산 |
| NAND reads/query 및 총 reads | count | NAND 작업량 변화 확인 |
| Recall@10, Top-K IDs/distances | %, binary | 동일 검색 정확도 및 결과 검증 |
| Logical pages/query, Exact/PQ distance counts, Target/Remaining/Extra expand counts 및 algorithm digest | count / digest | 검색 작업량 및 탐색 순서 동일성 검증 |
| Main/Helper CPU time | ms/query | 추가 헬퍼 사용 비용 확인 (guest CPU 시간; 물리 CPU 사용량과 구분) |

각 결과는 새로운 session의 `runs/<label>/summary.json`, `run_queries.csv`, `run_metadata.json`, Top-K binary, `nand-window.json` 및 검증 기록에서 확보한다. 같은 레이아웃/조건에서 여섯 모드의 query별 작업량/digest와 Top-K 결과를 대조한다. 백엔드 간에는 입력 provenance가 동일한지도 확인한다. NAND 읽기 횟수는 실행 순서와 캐시 상태에 따라 달라질 수 있으므로 강제로 동일하다고 가정하지 않는다.

### 5.2. 결과 표 (실측값으로 채우기)

| 장치 | Mode | Mean latency (ms) | NAND reads/query | Recall@10 (%) | Prepare/Submit (ms) | Wait (ms) | Remaining (ms) | Main CPU (ms) | Helper CPU (ms) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| SSD | ssd-sync | TBD | TBD | TBD | TBD | TBD | TBD | TBD | TBD |
| SSD | ssd-async | TBD | TBD | TBD | TBD | TBD | TBD | TBD | TBD |
| CMM-H | late-prepare | TBD | TBD | TBD | TBD | TBD | TBD | TBD | TBD |
| CMM-H | sync-load | TBD | TBD | TBD | TBD | TBD | TBD | TBD | TBD |
| CMM-H | parallel-load | TBD | TBD | TBD | TBD | TBD | TBD | TBD | TBD |
| CMM-H | parallel-prefetch | TBD | TBD | TBD | TBD | TBD | TBD | TBD | TBD |

검색 결과 및 작업량의 동일성 검증 결과와 장치/CPU/backing 검증 PASS 여부도 별도로 기록한다.

### 5.3. 핵심 비교 결과 및 그래프

개선율 = (기준 평균 검색 지연 − 비교 평균 검색 지연) / 기준 평균 검색 지연 × 100 (%). 음수이면 지연 증가이다.

| 비교 | 정규화 기준 | 검색 지연 감소율 | NAND 읽기 변화율 | 예상 경향 (가설, 실측 아님) |
|---|---|---:|---:|---|
| SSD-Sync → SSD-Async | SSD-Sync | TBD | TBD | 유의미한 지연 감소 경향 |
| LatePrepare → SyncLoad | LatePrepare | TBD | TBD | SSD 대비 지연 개선이 작거나 없음; 음수도 가능 |
| ParallelLoad → ParallelPrefetch | ParallelLoad | TBD | TBD | 지연 감소, 노출된 읽기 대기 비용 감소 |

필요한 그래프는 두 종류만 작성한다.

1. **정규화된 평균 검색 지연:** 위 세 비교를 각각 별도 기준(=1)으로 나타낸 3개 패널. 각 패널에 실제 감소율 표기. 1회 결과이므로 반복 오차 막대 없음.
2. **검색 지연 breakdown:** 여섯 구성의 preparation/submit, wait, remaining, target, cached node, other wall time을 누적 막대로 표현. 헬퍼 CPU 시간은 wall-time 막대에 더하지 않는다.

이번 6회 본 실험에서는 trace를 끄므로 NAND 서비스 중첩도와 Load–Remaining 중첩률의 새로운 실측값을 제공하지 않는다. 이전 smoke 결과를 이번 결과 표에 끌어오지 않는다. 검색 루프의 대기 위치와 phase breakdown으로 가설을 예비 판단하되, 실제 중첩 시간 자체를 측정했다고 서술하지 않는다. 중첩의 직접적인 확인이 필요하거나 결과 원인이 불분명하면 후속 단계에서 해당 비교군의 짧은 native/guest trace를 별도로 새로 측정한다. 이는 이번 최소 성능 실험 6회에 포함하지 않는다.

## 6. 가설 판정 기준

- H1: E2가 E1보다 빠르고, 검색 작업량과 NAND 읽기 수가 동일하거나 차이가 작으며, 준비/완료 대기 비용이 감소하는가?
- H2: E4의 E3 대비 개선율이 E2의 E1 대비 개선율보다 작은가? 두 CMM-H 모드는 명시적 중첩 OFF이며, 차이가 크다면 캐시 적재 순서, NAND 읽기 수, Remaining 처리 비용 등을 확인한다.
- H3: E6가 E5보다 빠르고, 동일한 헬퍼 수와 읽기 발행 방식에서 준비/완료 대기 비용이 감소하는가? SSD 개선율과 CMM-H 개선율의 크기도 비교하되, 유사한 개선율이 반드시 나와야 한다고 가정하지 않는다.

기대하는 전체 흐름은 **SSD에서 중첩 효과 확인 → 일반 load로 단순 적용할 때 효과 제한 → SW Prefetch 모사로 지연 감소**이다. 수치가 예상과 다르면 그대로 보고하고 원인을 조사한다. 실제 CMM-H에서 모든 load 동안 CPU의 다른 명령 실행이 불가능하다고 일반화하지 않는다. 일반 demand load로 명시적인 비동기 발행/완료 분리를 구현하는 문제와 Cylon+의 동기식 EPT fault 제약을 구분하며, 헬퍼는 실제 장치 SW Prefetch API 자체가 아니라 실행 방식의 모사이다.

## 7. 이번 작업의 최종 산출물

- 새로 측정한 6개 cell의 raw 결과 및 provenance
- `pilot-summary.csv` (구성별 측정값), `pilot-comparisons.csv` (세 비교), 검색 결과/작업량 동일성 검증 기록
- 정규화 지연 그래프 및 지연 breakdown 그래프
- H1/H2/H3에 대한 예비 판단과 예상과 다른 결과 또는 실행 실패의 기록

이후 결과를 바탕으로 정식 반복 실험 및 상세 trace 수집 여부를 결정한다. 이번에는 IV-H 실험을 실행하지 않는다.
